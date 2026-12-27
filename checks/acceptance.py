"""Check the pilot kit, rehearse a synthetic edit or exercise an implemented CLI. Python 3.11+."""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib

from rehearsal import (assemble, check_rehearsal, check_streams, load, make_inputs,
                       read_text, require, run, signature, write_review)

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("sisucutai", "video-director", "camera-director", "video-editor", "video-review")


def validate_example(plan):
    expected = load(ROOT / "examples/recording-times.expected.json")
    mapped = {}
    cursor = 0
    for shot in plan["shots"]:
        a, b = shot["source_in_ms"], shot["source_out_ms"]
        require(0 <= a <= shot["peak_ms"] < b <= 16000, "Invalid source range")
        require(shot["timeline_in_ms"] == cursor, "Timeline gap or overlap")
        cursor += b - a
        require(shot["timeline_out_ms"] == cursor, "Wrong shot duration")
        kind = shot["kind"]
        require(kind == {"A": "flat", "B": "x4", "C": "flat"}[shot["asset_id"]], "Asset kind mismatch")
        if kind == "flat":
            require("keyframes" not in shot and shot["framing"]["mode"] == "fit", "Flat routing")
            continue
        require("framing" not in shot, "Two framing methods specified")
        keys = shot["keyframes"]
        offsets = [k["offset_ms"] for k in keys]
        require(offsets == sorted(set(offsets)) and offsets[0] == 0 and offsets[-1] == b-a,
                "Invalid keyframe boundaries")
        mapped[shot["shot_id"]] = [
            {"t": (a + k["offset_ms"]) / 1000, **{x: k[x] for x in ("yaw", "pitch", "roll", "fov")}}
            for k in keys
        ]
        steps = [(y["yaw"] - x["yaw"] + 180) % 360 - 180 for x, y in zip(keys, keys[1:])]
        require(steps == [9, 9], "Expected short yaw path")
    require(mapped == expected and mapped["s2"][1]["t"] == 7.5, "Incorrect recording clock")
    require(cursor == 25000, "Expected 25-second example")


def pack():
    profiles = {p.stem: load(p) for p in (ROOT / "profiles").glob("*.json")}
    require({"general", "powder", "travel", "bjj"} <= profiles.keys(), "Missing profile")
    for key, p in profiles.items():
        require(key == p["id"] and 0 < p["shot_ms"][0] <= p["shot_ms"][1], key)
        require(all(0 <= v <= 1 for v in [*p["boost"].values(), *p["penalize"].values()]), key)
    briefs = {p.stem: load(p) for p in (ROOT / "briefs").glob("*.json")}
    required = {"general-60", "travel-75", "powder-pilot-25", "powder-150", "powder-reel-45", "bjj-30"}
    require(required <= briefs.keys(), "Missing brief")
    for key, b in briefs.items():
        require(b["profile"] in profiles and b["id"] == key and b["aspect"] in ("16:9", "9:16"), key)
        require(b["sections"] and all(s["seconds"] > 0 for s in b["sections"]), key)
        require(sum(s["seconds"] for s in b["sections"]) == b["target_s"], key)
    settings = tomllib.loads(read_text(ROOT / "settings.example.toml"))
    cfg = settings["sampling"]
    require((cfg["pilot_max_assets"], cfg["pilot_max_source_s"], cfg["coarse_step_ms"]) == (3, 600, 2000),
            "Pilot scope")
    require(settings["vision"]["workers"] == 1 and settings["resources"]["exclusive_heavy_jobs"], "GPU jobs")
    require(settings["privacy"]["redact_source_paths"] and not settings["privacy"]["include_media_in_json"]
            and not settings["privacy"]["allow_codex_images"], "Privacy defaults")
    require(settings["pilot"]["max_candidates"] == 20 and settings["pilot"]["max_revisions"] == 3, "Limits")
    b = load(ROOT / settings["pilot"]["brief"])
    require((b["profile"], b["aspect"], b["target_s"]) == ("powder", "16:9", 25), "Wrong pilot brief")
    for role in ROLES:
        doc = read_text(ROOT / ".agents" / "skills" / role / "SKILL.md")
        require(doc.startswith(f"---\nname: {role}\ndescription: "), role)
    schema = load(ROOT / "templates/observation.schema.json")
    require(set(load(ROOT / "examples/observation.example.json")) == set(schema["required"]), "Observation")
    require("{view_ids}" in read_text(ROOT / "templates/observation-prompt.txt"), "Prompt")
    plan = load(ROOT / "examples/plan.example.json")
    require([s["section"] for s in plan["shots"]] == [s["name"] for s in b["sections"]], "Shot order")
    validate_example(plan)
    for i, patch in [(0, {"keyframes": []}), (1, {"kind": "flat"}), (3, {"timeline_in_ms": 19999})]:
        bad = deepcopy(plan)
        bad["shots"][i].update(patch)
        try:
            validate_example(bad)
        except RuntimeError:
            continue
        raise RuntimeError(f"Bad plan accepted for shot {i+1}")
    print(f"PASS kit | {len(profiles)} profiles, {len(briefs)} briefs, 5 roles, mixed plan and recording clock")
    return plan


def exercise(exe, base, media, ffmpeg, ffprobe):
    """Test the installed CLI on flat footage with the local mock backend only."""
    overrides = dict(data_root=str(base / "data"), profiles_dir=str(ROOT / "profiles"),
                     brief=str(ROOT / "briefs/powder-pilot-25.json"),
                     reframe360=str(base / "no-reframe360.exe"), ffmpeg=ffmpeg, ffprobe=ffprobe, backend="mock")
    cfg = base / "settings.test.toml"
    lines = []
    for line in read_text(ROOT / "settings.example.toml").splitlines():
        if line.startswith("["):
            section = line.strip()
        key = line.split("=", 1)[0].strip()
        if key in overrides and (key != "backend" or section == "[vision]"):
            line = f"{key} = " + json.dumps(overrides[key], ensure_ascii=False)
        lines.append(line)
    cfg.write_text("\n".join(lines)+"\n", encoding="utf-8")
    tomllib.loads(read_text(cfg))
    prefix = [exe, "--config", cfg]
    project = ["--project", "probe"]
    edit = [*project, "--edit", "pilot"]

    def cli(*args):
        reply = json.loads(run([*prefix, "--json", *args], timeout=300))
        require(reply.get("ok") is True, f"Bad response for {args[0]}")
        return reply["data"]

    def output(data, key):
        p = Path(data[key])
        require(p.is_absolute() and p.resolve().is_relative_to((base / "data").resolve())
                and p.is_file() and p.stat().st_size > 0, f"Invalid {key}")
        return p

    for command in ["", "doctor", "init", "scan", "analyze", "select", "candidates", "review",
                    "plan", "preview", "draft", "qa"]:
        require(run([*prefix, *command.split(), "--help"]).strip(), "Missing help")
    cli("init", *project, "--source", media)
    bad = subprocess.run([*prefix, "--json", "scan", "--project", "missing"], capture_output=True,
                         encoding="utf-8", timeout=30, shell=False)
    require(bad.returncode == 2, "Wrong unknown project exit code")
    failure = json.loads(bad.stdout)
    require(failure.get("ok") is False and failure["error"]["code"] == "PROJECT_NOT_FOUND"
            and failure["error"]["hint"] and failure["error"]["message"], "Error contract")
    require(cli("scan", *project)["asset_count"] == 3, "Scan count")
    r1 = cli("analyze", *project, "--pilot")
    require(r1["backend"] == "mock" and r1["vision_calls"] == r1["sample_count"] == 24, "Mock run")
    require(cli("scan", *project)["asset_count"] == 3, "Rescan count")
    r2 = cli("analyze", *project, "--pilot")
    require(r2["vision_calls"] == 0 and r2["cache_hits"] == 24, "Cache reuse")
    picked = cli("select", *edit, "--brief", overrides["brief"])
    require(picked["vision_calls"] == 0 and 3 <= picked["candidate_count"] <= 20, "Selection")
    items = cli("candidates", *edit, "--limit", 20)["items"]
    require(len(items) == picked["candidate_count"] and all(s["kind"] == "flat" for s in items)
            and len({s["asset_id"] for s in items}) == 3, "Flat candidate routing")
    report = cli("review", *edit)
    output(report, "report_path")
    require(report["sheet_count"] == len(items), "Event sheets")
    plan = cli("plan", *edit)
    saved = load(output(plan, "plan_path"))
    require(saved["shots"] and all(s["kind"] == "flat" and "keyframes" not in s and "framing" in s
                                  for s in saved["shots"]), "Camera path on ordinary footage")
    rev = [*edit, "--revision", str(plan["revision"])]
    cli("preview", *rev)
    video = output(cli("draft", *rev), "draft_path")
    check_streams(video, ffmpeg, ffprobe)
    qa = cli("qa", *rev)
    output(qa, "qa_path")
    output(qa, "output_sheet_path")
    print("PASS CLI | mock, 24 calls then zero, flat-only plan, draft and output checks")


def process(base, args, plan):
    ffmpeg, ffprobe = shutil.which(args.ffmpeg), shutil.which(args.ffprobe)
    require(ffmpeg and ffprobe, "Add FFmpeg and FFprobe to PATH or set --ffmpeg and --ffprobe")
    media = base / "Clips – test"
    files = make_inputs(media, ffmpeg, ffprobe)
    before = signature(media)
    if args.cli:
        exercise(args.cli.resolve(strict=True), base, media, ffmpeg, ffprobe)
    else:
        video = assemble(base, files, plan, ffmpeg)
        check_rehearsal(base, video, ffmpeg, ffprobe)
        write_review(base, plan)
    require(signature(media) == before, "Source files were changed")
    print("PASS inputs unchanged | contents and modification times")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--fixtures", action="store_true", help="rehearse a 25-second edit using synthetic inputs")
    mode.add_argument("--cli", type=Path, help="path to the implemented SisuCutAI executable")
    parser.add_argument("--out", type=Path, help="new directory for retained rehearsal files")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    args = parser.parse_args()
    if args.out and not args.fixtures:
        parser.error("--out requires --fixtures")
    plan = pack()
    if not args.fixtures and not args.cli:
        return
    if args.out:
        directory = args.out.resolve()
        directory.mkdir(parents=True, exist_ok=False)
        process(directory, args, plan)
        print("Saved synthetic rehearsal in", directory)
    else:
        with tempfile.TemporaryDirectory(prefix="scout-pilot-") as tmp:
            process(Path(tmp).resolve(), args, plan)


if __name__ == "__main__":
    main()
