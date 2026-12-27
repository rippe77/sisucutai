import json
from pathlib import Path
import sqlite3
import subprocess
import threading

import pytest
from PIL import Image

from sisucutai import camera, luna, scout, vision
from sisucutai.core import Catalog, Config, ROOT, ScoutError, load, publish


def reply(count, view):
    observations = [dict(vision.fixture(i, [view]), slot=i) for i in range(count, 0, -1)]
    return "\n".join(map(json.dumps, [
        dict(type="item.completed", item=dict(type="agent_message",
             text=json.dumps(dict(items=observations)))),
        dict(type="turn.completed", usage=dict(input_tokens=42, output_tokens=7)),
    ]))


def test_codex_cli_boundary(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    monkeypatch.setenv("CODEX_API_KEY", "unused")
    monkeypatch.setattr(luna.shutil, "which", lambda name: "codex")

    def run(args, **kw):
        assert "OPENAI_API_KEY" not in kw["env"] and "CODEX_API_KEY" not in kw["env"]
        assert "gpt-6-luna" in args and '--no-subagents' in args and "read-only" in args
        assert 'forced_login_method="chatgpt"' in args
        assert "flat" in kw["input"] and "private" not in kw["input"]
        cwd = Path(kw["cwd"])
        assert sorted(p.name for p in cwd.iterdir()) == ["01.jpg", "02.jpg", "shape.json"]
        with Image.open(cwd/"01.jpg") as image:
            assert not image.getexif() and "comment" not in image.info
        return subprocess.CompletedProcess(args, 0, stdout=reply(2, "flat"))

    monkeypatch.setattr(luna.subprocess, "run", run)
    sample = Image.new("RGB", (240, 120))
    sample.info["comment"] = b"private"
    results, stats = luna.request([sample, sample], "flat", ["flat"])
    assert results == [vision.fixture(i, ["flat"]) for i in (1, 2)]
    assert "comment" in sample.info and stats["input_tokens"] == 42
    with pytest.raises(ScoutError):
        luna.request([Image.new("RGB", (769, 480))], "flat", ["flat"])
    with pytest.raises(ScoutError):
        luna.parse(reply(2, "flat").replace('slot\\": 1', 'slot\\": 2'), luna.schema(["flat"], 2), ["flat"])
    with pytest.raises(ScoutError):
        luna.parse(reply(2, "v2"), luna.schema(["flat"], 2), ["flat"])
    with pytest.raises(ScoutError):
        luna.parse(reply(1, "flat"), luna.schema(["flat"], 2), ["flat"])


@pytest.fixture
def catalogue(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"data"
    cfg.vision.update(backend="codex", model="gpt-6-luna", workers=2)
    cfg.settings["privacy"]["allow_codex_images"] = True
    cat = Catalog(cfg)
    assets = {"a": dict(asset_id="a", range=[0, 48000], kind="x4", sha256="a"),
              "b": dict(asset_id="b", range=[0, 4000], kind="flat", sha256="b",
                        width=16, height=8, rotation=0, sar="1:1")}
    inv = dict(id="id", assets=assets, summary=dict(covered_ms=52000))
    cat.put("manifest", "p", inv)
    monkeypatch.setattr(Catalog, "inventory", lambda *_: inv)
    monkeypatch.setattr(scout, "measures", lambda *args: [])
    monkeypatch.setattr(camera, "presentation", lambda cat, a:
                        [[t, t] for t in scout.midpoints(*a["range"])])
    monkeypatch.setattr(camera, "extract", lambda cfg, a, samples:
                        [Image.new("RGB", (16, 8), (t//1000, 0, 0)) for t, _ in samples])
    monkeypatch.setattr(luna, "available", lambda: True)
    try:
        yield cat
    finally:
        cat.db.close()


def test_two_workers_reuse_across_edits_and_processes(catalogue, monkeypatch, tmp_path):
    cat = catalogue
    barrier = threading.Barrier(2, timeout=5)

    def request(images, kind, views):
        if kind == "x4":
            assert len(images) == 12 and views == ["v1", "v2", "v3", "v4"]
            barrier.wait()
        else:
            assert len(images) == 2 and views == ["flat"]
        ticks = [im.getpixel((0, 0))[0] for im in images]
        assert ticks == sorted(ticks)
        return [vision.fixture(t*1000, views) for t in ticks], dict(count=len(images), input_tokens=3)

    monkeypatch.setattr(luna, "request", request)
    report = scout.analyze(cat, "p")
    assert report["vision_calls"] == 3 and report["resources"]["input_tokens"] == 9
    assert report["sample_count"] == 26 and report["failed_count"] == 0
    cat.db.close()
    cat = Catalog(cat.cfg)
    try:
        monkeypatch.setattr(luna, "available", lambda: pytest.fail("No login check for cached work"))
        monkeypatch.setattr(camera, "extract", lambda *args: pytest.fail("Unexpected extraction"))
        cat.cfg.settings["privacy"]["allow_codex_images"] = False
        cat.cfg.vision["workers"] = 1
        cached = scout.analyze(cat, "p")
        assert cached["cache_hits"] == 26 and cached["vision_calls"] == 0
        brief = load(ROOT/"briefs/powder-pilot-25.json")
        first = scout.select(cat, "p", "one", ROOT/"briefs/powder-pilot-25.json", False)
        publish(tmp_path/"second.json", dict(brief, id="second", profile="general"))
        second = scout.select(cat, "p", "two", tmp_path/"second.json", False)
        assert first["vision_calls"] == second["vision_calls"] == 0
        assert first["observation_count"] == second["observation_count"] == 26
        assert scout.selection(cat, "p", "one")["brief"]["id"] != "second"
        assert scout.selection(cat, "p", "two")["brief"]["id"] == "second"
        report = scout.catalogue(cat, "p")
        assert report["edits"] == ["one", "two"] and report["observation_count"] == 26
        assert [v["coarse"] for v in report["videos"]] == [24, 2]
        saved = sqlite3.connect(cat.backup())
        try:
            assert saved.execute("SELECT COUNT(*) FROM records WHERE category='observations'").fetchone()[0] == 26
        finally:
            saved.close()
    finally:
        cat.db.close()


def test_resume_completed_batches_and_block_unapproved_calls(catalogue, monkeypatch):
    cat = catalogue
    cat.cfg.settings["privacy"]["allow_codex_images"] = False
    monkeypatch.setattr(luna, "request", lambda *args: pytest.fail("Upload must be disabled"))
    with pytest.raises(ScoutError) as err:
        scout.analyze(cat, "p")
    assert err.value.code == "CODEX_IMAGES_DISABLED"
    cat.cfg.settings["privacy"]["allow_codex_images"] = True
    cat.cfg.vision["workers"] = 1

    def request(images, kind, views):
        if images[0].getpixel((0,0))[0] > 24:
            raise ScoutError("CODEX_FAILED", "Unavailable")
        return [vision.fixture(0, views) for _ in images], {}

    monkeypatch.setattr(luna, "request", request)
    with pytest.raises(ScoutError) as err:
        scout.analyze(cat, "p")
    assert err.value.code == "CODEX_FAILED"
    monkeypatch.setattr(luna, "request", lambda images, kind, views:
                        ([vision.fixture(0, views) for _ in images], {}))
    resumed = scout.analyze(cat, "p")
    assert resumed["cache_hits"] == 12 and resumed["vision_calls"] == 2
