"""SisuCutAI command line for Windows."""
import argparse
import json
from pathlib import Path
import shutil
import sys
import time

from . import providers
from .core import Catalog, Config, ScoutError, encode, identifier, load, require, run


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ScoutError("INVALID_ARGUMENT", message, "Run sisucutai --help for command syntax.")

    def print_help(self, file=None):
        if "--json" in sys.argv:
            print(encode(dict(ok=True, data=dict(help=self.format_help()))), file=file)
        else:
            super().print_help(file)


def parser():
    p = Parser(description="SisuCutAI | Search video libraries, reframe shots and edit films")
    p.add_argument("--config", type=Path, help="Local TOML settings file")
    p.add_argument("--json", action="store_true", help="Write one UTF-8 JSON object")
    subs = p.add_subparsers(dest="command", required=True)
    for name, help_text in [
        ("doctor", "Check executable versions, storage, configured vision backend and GPU"),
        ("projects", "List registered libraries and pilots"),
        ("upgrade", "Back up the catalogue and fill missing recording metadata locally"),
        ("query", "Run one read-only SQL query over the local catalogue"),
        ("index", "Discover full recordings recursively and queue missing analysis"),
        ("status", "Report progress, time estimate and recorded model usage"),
        ("pause", "Stop scheduling batches and keep completed observations"),
        ("summary", "Search cached recording summaries, people, settings and highlights"),
        ("recap", "List timecoded trip observations from the adaptive library pass"),
        ("audio", "Analyse sound and speech locally. Resume missing windows only"),
        ("feedback", "List or record project preferences by viewing time, shot, source range or tag"),
        ("moments", "List jumps, impacts, turns, strong forces, shouts and laughter found locally on import"),
        ("speed", "Read a speed trace, compare with GPS and optionally measure ground motion"),
        ("multicam", "Find overlapping angles, align a pair or correct a camera clock"),
        ("graphics", "Render trusted local HyperFrames HTML to transparent film artwork"),
        ("music", "Find the tempo, bars and sections of a local music file"),
        ("vision", "Show or choose the service that looks at reduced images: Codex or Claude"),
        ("published", "List or mark published edits so that later cuts can report reused footage"),
        ("transcript", "Search saved speech and sound events on the source clock"),
        ("film", "Prepare, review or render an explicitly named trip revision"),
        ("export-timeline", "Export a reviewed film as individual MP4 clips and a DaVinci Resolve OTIO timeline"),
        ("init", "Register a read-only sample folder"),
        ("scan", "Inventory up to three recordings"),
        ("catalog", "List stored observations per recording and edits for the active backend"),
        ("analyze", "Resume missing observations using the configured vision backend"),
        ("framing", "Analyse placement, activity and framing for X4 or ordinary recordings"),
        ("select", "Rank events for a pilot brief"),
        ("candidates", "List shortlisted events"),
        ("review", "Build an offline review with contact sheets"),
        ("plan", "Create or import a new camera plan revision"),
        ("preview", "Inspect camera moves and flat framing"),
        ("draft", "Render one revision with natural sound"),
        ("qa", "Decode and measure the rendered draft"),
    ]:
        sub = subs.add_parser(name, help=help_text, description=help_text)
        if name not in ("doctor", "projects", "query", "upgrade"):
            sub.add_argument("--project", required=True, type=identifier)
        if name == "doctor":
            sub.add_argument("--updates", action="store_true", help="Check public releases and the native fork online")
            sub.add_argument("--deep", action="store_true", help="Render and verify a local Three.js sample")
        if name == "query":
            sub.add_argument("--sql-file", type=Path, help="UTF-8 SELECT file. Default reads standard input")
            sub.add_argument("--limit", type=int, default=100, help="Output row limit, from 1 to 1000")
        if name in ("select", "candidates", "review", "plan", "preview", "draft", "qa"):
            sub.add_argument("--edit", required=True, type=identifier)
        if name in ("index", "scan"):
            sub.add_argument("--gpx-utc-offset", metavar="OFFSET",
                             help="Interpret camera wall time for GPX matching, e.g. +09:00 or -07:00. "
                                  "Use auto to clear the saved project offset.")
            sub.add_argument("--projection", action="append", default=[], metavar="ASSET_ID=MODE",
                             help="Set an untagged 2:1 MP4 to equirect (360°) or flat. Use auto to reset. "
                                  "Repeat for multiple recordings.")
        if name == "index":
            sub.add_argument("--source", type=Path, action="append",
                             help="Add a recursive source folder or an individual GPX file. Repeat for more sources.")
            sub.add_argument("--replace-roots", action="store_true", help="Relink the library to the supplied roots")
            sub.add_argument("--verify", action="store_true", help="Recompute full file hashes and stream metadata")
        if name in ("film", "export-timeline"):
            sub.add_argument("--edit", required=True, type=identifier)
            sub.add_argument("--revision", type=int, required=True)
        if name == "export-timeline":
            sub.add_argument("--overlay", action="store_true",
                             help="Include transparent title and credit clips on a separate graphics track")
            sub.add_argument("--handles", type=float, default=2.0, metavar="SECONDS",
                             help="Extra footage on each side of a cut in seconds (default 2, use 0 for none)")
        if name == "film":
            sub.add_argument("--script", required=True, type=Path)
            sub.add_argument("--stage", choices=["preview", "render", "qa", "subtitles"], required=True)
        if name == "feedback":
            from .feedback import ACTIONS
            sub.add_argument("--action", choices=ACTIONS, help="Omit to list active decisions")
            for key in ("asset", "edit", "shot"):
                sub.add_argument("--"+key, type=identifier)
            for key in ("revision", "start-ms", "end-ms"):
                sub.add_argument("--"+key, type=int)
            sub.add_argument("--at", metavar="TIME", help="Viewing time in the edit, such as 0:32 or 1:10-1:14. "
                             "Omit --action to only see which shot it is")
            sub.add_argument("--tag")
            sub.add_argument("--note", default="")
            sub.add_argument("--history", action="store_true")
        if name == "multicam":
            sub.add_argument("--action", default="list",
                             choices=["list", "assign", "label", "clock", "sync", "confirm", "reject", "reset"],
                             help="List overlaps by default. Only sync reads original audio")
            sub.add_argument("--pair", nargs=2, type=identifier, metavar=("A", "B"), help="Two recording IDs")
            sub.add_argument("--at-ms", nargs=2, type=int, metavar=("A_MS", "B_MS"),
                             help="Shared instant on both source clocks. Exact for confirm, approximate for sync")
            sub.add_argument("--asset", action="append", type=identifier, help="Recording to assign. Repeat for a batch")
            sub.add_argument("--camera", type=identifier, help="Physical camera ID. Assign can create a new ID")
            sub.add_argument("--label", help="Display name for this camera")
            sub.add_argument("--day", help="Scope a clock correction to a camera date (YYYY-MM-DD)")
            sub.add_argument("--offset-ms", type=int, help="Signed milliseconds to add to camera time")
            sub.add_argument("--clear", action="store_true", help="Remove a manual assignment, label or clock correction")
        if name == "moments":
            from .moments import KINDS
            from .viewpoint import MOUNTS
            sub.add_argument("--mount", choices=MOUNTS, help="Confirmed motion mount for --update --asset. Use unknown to reset.")
            sub.add_argument("--kind", choices=(*KINDS, "fall", "stop_turn"), action="append", default=[],
                             help="Use fall for likely falls within impacts or stop_turn for braking turns ending in a probable stop. Repeat for several kinds.")
            sub.add_argument("--asset", type=identifier)
            sub.add_argument("--limit", type=int, default=20)
            sub.add_argument("--update", action="store_true",
                             help="Compute missing results for footage imported with an earlier version")
        if name == "speed":
            sub.add_argument("--asset", required=True, type=identifier, action="append",
                             help="Recording ID. Repeat for batch summaries and overlapping visual scans")
            sub.add_argument("--visual", action="store_true",
                             help="Measure ground motion locally and refine the recording's motion results")
            sub.add_argument("--calibrate", action="store_true",
                             help="Evaluate ground scale on held-out recordings with GPS and confirmed mounts")
            sub.add_argument("--refresh-ground", action="store_true",
                             help="Recompute ground motion including clearance on the specified recordings")
            heights = sub.add_mutually_exclusive_group()
            heights.add_argument("--height-m", type=float, help="Nominal camera height above ground in metres")
            heights.add_argument("--height-at", nargs=2, type=float, action="append", metavar=("SECONDS", "METRES"),
                                 help="Repeat for measured heights on one recording's original clock")
        if name == "graphics":
            sub.add_argument("--html", help="Trusted inline HTML inside the data root")
            sub.add_argument("--objects", help="JSON object prompts and optional layers for a local --track-video")
            sub.add_argument("--split-layers", action="store_true",
                             help="Keep RGBA layers for Resolve with --objects or --mask-select")
            sub.add_argument("--aspect", choices=("16:9", "9:16"), required=True)
            sub.add_argument("--frames", type=int, required=True, help="Number of frames at 30 fps")
            sub.add_argument("--hd", action="store_true", help="Render at 1080p instead of 4K")
            sub.add_argument("--three", action="store_true", help="Load local Three.js and check WebGL 2")
            sub.add_argument("--track-video", help="Local 30 fps flat shot or proof with matching framing")
            sub.add_argument("--behind-object", "--behind-person", dest="behind_person", action="store_true",
                             help="Mask artwork behind a prompted object or region with local SAM 2.1 Large")
            sub.add_argument("--mask-select", nargs=3, action="append", metavar=("ID", "X", "Y"),
                             help="Select objects or regions by point inside one shared --mask-box. Repeat for more points")
            sub.add_argument("--mask-box", type=int, nargs=5, action="append", metavar=("FRAME", "L", "T", "R", "B"),
                             help="Full subject box in thousandths. Repeat to reset SAM. Defaults to --track-box")
            sub.add_argument("--mask-point", type=int, nargs=4, action="append", metavar=("FRAME", "X", "Y", "LABEL"),
                             help="Guide SAM on a box frame in thousandths. Repeat with 1 to include or 0 to exclude")
            sub.add_argument("--mask-group", action="store_true", default=None,
                             help="Follow all substantial regions of a shared mask together")
            sub.add_argument("--mask-device", choices=("auto", "cpu", "cuda"), help="SAM inference device (default auto)")
            sub.add_argument("--mask-follow", type=float, help="Recenter using the previous mask (0 fixed to 1, default 0.5)")
            sub.add_argument("--mask-margin", type=float, help="Safety margin per side, 0 to 0.25 (default 0.10, zero disables growth)")
            sub.add_argument("--mask-min-area", type=float, help="Minimum visible fraction of initial mask for following (0 to 1, default 0.20)")
            sub.add_argument("--mask-buffer", type=int, help="Recent frames to keep inside the crop (1 to 60, default 8)")
            sub.add_argument("--mask-min-size", type=int, help="Minimum crop side in source pixels (default 1024)")
            sub.add_argument("--mask-resize", choices=("area", "cubic"), help="SAM input interpolation (default area for all crop sizes)")
            region = sub.add_mutually_exclusive_group()
            region.add_argument("--mask-crop", type=int, nargs=4, metavar=("L", "T", "R", "B"),
                                help="Fixed source crop in thousandths covering all mask boxes")
            region.add_argument("--mask-full-frame", dest="mask_crop", action="store_const", const=[0, 0, 1000, 1000],
                                help="Use the entire frame for SAM instead of a moving crop")
            region.add_argument("--mask-padding", type=float, help="Crop side in prompt lengths (1 to 5, default 1.33)")
            sub.add_argument("--mask-softness", type=float, help="Edge transition half-width in logits (0 to 8, default 0.65)")
            sub.add_argument("--mask-expand", type=int, help="Grow or shrink in mask pixels (-24 to 24, default 0)")
            sub.add_argument("--mask-feather", type=float, help="Edge blur sigma in mask pixels (0 to 12, default 0.65)")
            sub.add_argument("--mask-threshold", type=float, help="Pixel cutoff (0 to 1 exclusive, lower includes more, default 0.45)")
            sub.add_argument("--mask-presence", type=float, help="SAM subject presence cutoff (0.5 to <1, default 0.5)")
            sub.add_argument("--mask-smoothing", type=float, help="Weight of motion-aligned previous mask (0–0.9, default 0)")
            sub.add_argument("--mask-on-lost", choices=("hide", "show", "error"),
                             help="Hide the overlay, keep it unmasked or fail on a missing mask (default hide)")
            sub.add_argument("--track-start", type=int, default=0, help="Video frame at overlay frame zero")
            sub.add_argument("--track-box", type=int, nargs=5, action="append",
                             metavar=("FRAME", "LEFT", "TOP", "RIGHT", "BOTTOM"),
                             help="Seed or correct one target at an overlay frame, in thousandths of the view")
        if name == "music":
            sub.add_argument("--track", required=True, help="File inside the data root, such as music/score.wav")
            sub.add_argument("--bpm", type=float, help="Known tempo, for example to choose half or double time")
            sub.add_argument("--beats-per-bar", type=int, default=4)
            sub.add_argument("--first-downbeat", type=float, help="Known time of a first beat of a bar in seconds")
        if name == "vision":
            sub.add_argument("--use", choices=["codex", "claude", "ask"],
                             help="Save the editor's answer for this project. Use ask to clear it")
        if name == "published":
            sub.add_argument("--edit", type=identifier, help="Omit to list published edits")
            sub.add_argument("--revision", type=int)
            sub.add_argument("--name", help="Public title. Default is the name in the film script")
            sub.add_argument("--date", help="Publication date for your own records")
            sub.add_argument("--note", default="")
            sub.add_argument("--remove", action="store_true", help="Remove the mark from this revision")
        if name in ("audio", "transcript"):
            sub.add_argument("--asset", type=identifier)
            sub.add_argument("--limit", type=int, help="Recording limit for audio or result limit for transcript")
        if name == "audio":
            sub.add_argument("--language", help="Whisper language code, e.g. fi. Default is automatic")
            sub.add_argument("--mode", choices=["levels", "events", "full"], default="full")
        if name == "transcript":
            sub.add_argument("--query", default="")
        if name == "summary":
            sub.add_argument("--asset", type=identifier)
            sub.add_argument("--query", default="", help="Match all terms in stored English observations")
            sub.add_argument("--limit", type=int, default=20)
        if name == "recap":
            sub.add_argument("--refresh-sweeps", action="store_true",
                             help="Update camera sweep candidates from cached X4 snow images and refresh the gallery")
            sub.add_argument("--query", help="Rank stored moments by activity, camera or visual evidence")
            sub.add_argument("--limit", type=int, default=20)
        if name == "framing":
            from .viewpoint import MOUNTS
            sub.add_argument("--asset", type=identifier, help="Restrict camera analysis to one recording")
            sub.add_argument("--mount", choices=["auto", *MOUNTS],
                             help="Set a project override for --asset. Use auto to restore inference.")
        if name == "status":
            sub.add_argument("--quota", action="store_true", help="Also read shared Codex account usage windows")
        if name == "init":
            sub.add_argument("--source", type=Path, required=True)
        if name == "scan":
            sub.add_argument("--options", type=Path, help="JSON ranges and kind overrides by relative filename")
        if name == "catalog":
            sub.add_argument("--backup", action="store_true", help="Snapshot the entire local SQLite catalogue")
        if name == "analyze":
            sub.add_argument("--recap", action="store_true", help="Use adaptive trip analysis on the current index")
            sub.add_argument("--sampling", choices=["general","legacy"], help=(
                "General uses up to five context samples for new full recordings by default. "
                "Medium effort checks action and framing together in one thread per recording. "
                "High reviews difficult events. Legacy resumes the original ski pass."))
            sub.add_argument("--asset", type=identifier, help="Restrict general adaptive analysis to one recording")
            sub.add_argument("--start-ms", type=int, help="Targeted range start on source clock")
            sub.add_argument("--end-ms", type=int, help="Exclusive range end, up to 30 seconds from start")
            mode = sub.add_mutually_exclusive_group(required=True)
            mode.add_argument("--pilot", action="store_true")
            mode.add_argument("--library", action="store_true", help="Rescan and resume queued recordings")
            sub.add_argument("--limit", type=int, help="Process at most this many library recordings")
        if name == "select":
            sub.add_argument("--brief", type=Path, required=True)
            sub.add_argument("--refine", action="store_true")
        if name == "candidates":
            sub.add_argument("--limit", type=int, default=20)
        if name == "plan":
            sub.add_argument("--import", type=Path, dest="proposal", help="Revised JSON plan")
        if name in ("preview", "draft", "qa"):
            sub.add_argument("--revision", type=int, required=True)
        if name == "qa":
            sub.add_argument("--local-review", action="store_true",
                             help="Describe decoded draft frames with the local Ollama model")
    return p


def doctor(cfg, *, deep=False, updates=False):
    from . import components, maintenance, sisu360_adapter
    from .audio import status as audio_status
    from .vision import model, usage
    versions = {}
    for name in cfg.tools:
        try:
            flag = "--version" if name == "reframe360" else "-version"
            versions[name] = run([cfg.tool(name), flag], 10).decode(errors="replace").splitlines()[0]
        except (ScoutError, IndexError):
            versions[name] = None
    disk = next(p for p in (cfg.root, *cfg.root.parents) if p.exists())
    free = round(shutil.disk_usage(disk).free / 2**30, 2)
    flat = bool(versions["ffmpeg"] and versions["ffprobe"])
    backend, services = cfg.vision["backend"], {}
    if providers.service(cfg):
        found = providers.ready()
        services = dict(vision_services=providers.describe(cfg, found))
        usable = [s.model for k, s in providers.SERVICES.items() if k in found and backend in (k, "auto")]
        model_id = ", ".join(usable) or None
        name = model_id if backend == "auto" else providers.SERVICES[backend].model
    else:
        name, model_id = cfg.vision["model"], model(cfg)
    status = dict(config=str(cfg.path), data_root=str(cfg.root), database_dir=str(cfg.database_dir),
                tools=cfg.tools, versions=versions, audio=audio_status(cfg),
                gopro_max_available=flat and bool(versions["reframe360"]) and cfg.renderer.gopro_max,
                flat_available=flat, x4_available=flat and bool(versions["reframe360"]) and cfg.renderer.shots,
                reframe360_reference_frames=list(cfg.renderer.reference_frames),
                reframe360_nvenc=cfg.native_codecs.nvenc, reframe360_nvdec=cfg.native_codecs.nvdec,
                reframe360_preview_nvdec=cfg.native_nvdec(original=False),
                free_gib=free, space_ok=free >= cfg.settings["resources"]["min_free_gib"],
                backend=backend, model=name, model_digest=model_id, **services,
                workers=cfg.vision["workers"], allow_codex_images=cfg.settings["privacy"]["allow_codex_images"],
                model_available=bool(model_id), resources=usage(cfg, bool(model_id)),
                encoder=cfg.encode_args()[1], decoder="nvdec" if cfg.codecs.nvdec else "software")
    status["native_inspection"] = sisu360_adapter.diagnostics(cfg)
    status["components"] = components.report(cfg, status, deep)
    if updates:
        status["updates"] = maintenance.check(cfg, status["components"], versions)
    status["maintenance"] = maintenance.reminder(cfg)
    return status


def dispatch(cat, args):
    from . import inventory, library, scout
    cmd, p, e = args.command, getattr(args, "project", None), getattr(args, "edit", None)
    if cmd == "projects":
        from .maintenance import reminder
        return library.projects(cat) | dict(maintenance=reminder(cat.cfg))
    if cmd == "graphics":
        from . import graphics
        require(cat.get("manifest", p), "Choose an indexed project.")
        return graphics.render(cat.cfg, p, args.html, args.aspect, args.frames, args.hd,
                               three=args.three, video=args.track_video, start=args.track_start, boxes=args.track_box,
                               behind_person=args.behind_person, objects=args.objects, split_layers=args.split_layers,
                               mask_options={k.removeprefix("mask_"): v for k, v in vars(args).items()
                                             if k.startswith("mask_") and v is not None})
    if cmd == "index":
        auto = providers.resolve(cat, p)
        result = library.index(cat, p, args.source, args.replace_roots, args.verify, projections=args.projection,
                               gpx_offset=args.gpx_utc_offset)
        return result | (providers.import_note(cat, p) if auto else {})
    if cmd == "init":
        require(not cat.get("roots", p), "Choose a separate ID for the pilot.")
        return inventory.register(cat, p, args.source)
    if cmd != "film":
        require(cat.get("source", p) is not None, "Unknown project.", "Use projects to list IDs.", "PROJECT_NOT_FOUND")
    if cmd == "multicam":
        from . import multicam
        return multicam.command(cat, args)
    if cmd == "vision":
        return providers.command(cat, p, args.use)
    pilot_refine = cmd == "select" and args.refine and not cat.get("roots", p)
    auto = providers.resolve(cat, p, work=cmd in ("analyze", "framing") or pilot_refine)
    if cmd == "feedback":
        from . import feedback
        return feedback.command(cat, args)
    if cmd == "moments":
        from . import moments
        require(not args.mount or args.update, "Changing the motion mount requires --update and --asset.")
        done = dict(update=moments.update(cat, p, args.asset, mount=args.mount)) if args.update else {}
        return done | moments.search(cat, p, args.kind, args.asset, args.limit)
    if cmd == "speed":
        from . import speed
        if len(args.asset) == 1:
            require(not args.calibrate, "Use --calibrate with at least two different recordings.")
            return speed.report(cat, p, args.asset[0], args.visual, args.height_m, args.refresh_ground,
                                height_at=args.height_at)
        require(not args.height_at, "Use --height-at with one recording at a time.")
        return speed.batch(cat, p, args.asset, args.visual, args.height_m, args.refresh_ground,
                           calibrate=args.calibrate)
    if cmd == "music":
        from . import music
        grid = music.analyze(cat, args.track, args.bpm, args.beats_per_bar, args.first_downbeat)
        return {k: v for k, v in grid.items() if k != "beats"}
    if cmd == "published":
        from . import published
        return published.command(cat, args)
    if cmd in ("audio", "transcript"):
        from . import audio
        if cmd == "transcript":
            return audio.search(cat, p, args.asset, args.query, 20 if args.limit is None else args.limit)
        return audio.analyze(cat, p, args.asset, args.mode, args.language, args.limit)
    if cmd == "recap":
        from .recap import report, search
        if args.refresh_sweeps:
            from .adaptive import _report
            with cat.job(p, "refresh-sweeps"):
                data, _ = _report(cat, p, refresh_sweeps=True)
        else:
            data = report(cat, p)
        if args.query is None:
            return data
        from . import moments
        from .feedback import active
        found = search(data, args.query, args.limit, active(cat,p))
        if kinds := moments.requested(args.query):
            found["moments"] = moments.search(cat, p, kinds, limit=args.limit)["items"]
        return found
    if cmd == "export-timeline":
        from . import timeline
        return timeline.export(cat, p, e, args.revision, args.handles, overlay=args.overlay)
    if cmd == "film":
        from . import film
        if args.stage == "subtitles":
            from . import audio, soundtrack
            folder = cat.edit_dir(p,e)/f"v{args.revision:03d}"
            data = load(folder/"plan.json")
            inv = film.inventory_for_plan(cat, data)
            require(data["script"] == load(args.script), "Choose a matching plan and script.")
            cues = (data["speech"] if "speech" in data else
                    audio.timeline(cat, inv, soundtrack.audible(data["script"], data["shots"])))
            return audio.subtitles(folder, cues)
        folder, data = film.plan(cat, p, load(args.script), e, args.revision)
        if args.stage == "preview":
            return film.preview(cat, data, folder)
        from . import finish
        if args.stage == "render":
            return finish.render(cat, data, folder)
        return finish.qa(cat, data, folder)
    if cmd == "status":
        from .maintenance import reminder
        result = library.status(cat, p)
        result["maintenance"] = reminder(cat.cfg)
        if progress := cat.get("recap_progress", p):
            from .recap import report, overview
            result["recap"] = dict(**overview(report(cat, p)), last_run=progress)
        if film_progress := cat.get("film_progress", p):
            result["film"] = film_progress
        if args.quota:
            from .luna import quota
            # Claude Code shows its usage windows only in its own /usage view.
            result["account_windows"] = quota() if cat.cfg.vision["backend"] == "codex" else None
        return result
    if cmd == "pause":
        return library.pause(cat, p)
    if cmd == "summary":
        return library.summaries(cat, p, args.asset, args.query, args.limit)
    if cmd == "scan":
        result = inventory.scan(cat, p, load(args.options) if args.options else None,
                                projections=args.projection, gpx_offset=args.gpx_utc_offset)
        return result | (providers.import_note(cat, p) if auto else {})
    if cmd == "catalog":
        data = scout.catalogue(cat, p)
        if "gps" in cat.get("manifest", p, {}).get("summary", {}):
            from . import gps
            data["gps"] = gps.coverage(cat, p)
        if cat.get("recap_progress", p):
            from .recap import report, overview
            data["recap"] = overview(report(cat, p))
        if args.backup:
            data["backup_path"] = str(cat.backup())
        return data
    if cmd == "framing":
        from . import tracking
        return tracking.analyze(cat, p, args.asset, args.mount)
    if cmd == "analyze":
        specific = args.asset or args.start_ms is not None or args.end_ms is not None
        require(args.recap or not (args.sampling or specific), "Use --library --recap for adaptive options.")
        if args.recap:
            from .recap import recap
            from . import adaptive
            require(args.library, "Use --library --recap with an indexed library.")
            require(not (specific and args.sampling == "legacy"), "Use general sampling for targeted work.")
            default = cat.get("adaptive_strategy",p)
            if not default:
                default = "legacy" if cat.get("recap_progress",p) else "general"
            strategy = args.sampling or ("general" if specific else default)
            cat.put("adaptive_strategy",p,default if specific else strategy)
            if strategy == "general":
                return adaptive.analyze(cat,p,args.limit,args.asset,args.start_ms,args.end_ms)
            return recap(cat, p, args.limit)
        if args.library:
            return library.Queue(cat, p).run(args.limit)
        require(not cat.get("roots", p) and args.limit is None, "Use --library for a library queue or limit.")
        start = time.monotonic()
        result = scout.analyze(cat, p)
        if providers.service(cat.cfg) and not result["failed_count"]:
            from . import tracking
            result["framing"] = tracking.analyze(cat, p)
            result["vision_calls"] += result["framing"]["vision_calls"]
            for batch in result["framing"]["usage"]:
                result["resources"]["batches"].append(dict(stage="framing", **batch))
                for field in ("input_tokens", "cached_input_tokens", "output_tokens"):
                    result["resources"][field] += batch[field]
            result["elapsed_s"] = round(time.monotonic()-start, 3)
        return result
    if cmd == "select":
        return scout.select(cat, p, e, args.brief, args.refine)
    if cmd == "candidates":
        require(0 <= args.limit <= 20, "Choose a limit between 0 and 20.")
        return dict(items=scout.selection(cat, p, e)["items"][:args.limit])
    from . import evidence, plan
    if cmd == "review":
        return evidence.review(cat, p, e)
    if cmd == "plan":
        return plan.save(cat, p, e, args.proposal)
    saved, folder = plan.read(cat, p, e, args.revision)
    if cmd == "preview":
        return evidence.preview(cat, p, saved, folder)
    from . import assembly
    if cmd == "draft":
        return assembly.draft(cat, p, saved, folder)
    return assembly.qa(cat, saved, folder, args.local_review)


def execute(args):
    cfg = Config(args.config)
    if args.command == "doctor":
        return doctor(cfg, deep=args.deep, updates=args.updates)
    if args.command == "upgrade":
        from .upgrade import upgrade
        return upgrade(cfg)
    if args.command == "query":
        from . import archive
        if args.sql_file:
            with args.sql_file.open(encoding="utf-8-sig") as file:
                sql = file.read(archive.MAX_SQL+1)
        else:
            sql = sys.stdin.buffer.read(archive.MAX_SQL+1).decode("utf-8-sig")
        return archive.query(cfg, sql, args.limit)
    sources = []
    if args.command == "init":
        sources = [args.source]
    elif args.command == "index":
        sources = args.source or []
    for path in sources:
        source = path.resolve()
        track = args.command == "index" and source.suffix.lower() == ".gpx" and source.is_file()
        require((source.is_dir() or track) and cfg.allows_source(source),
                "Missing source or overlap with the data directory.", "Use separate source and data roots.")
    cat = Catalog(cfg)
    try:
        if (args.command in ("catalog", "projects", "status", "pause", "summary", "recap", "transcript")
                or args.command == "feedback" and not args.action
                or args.command == "moments" and not args.update
                or args.command == "speed" and not (args.visual or args.refresh_ground)
                or args.command == "multicam" and args.action == "list"
                or args.command == "published" and not args.edit
                or args.command == "vision" and not args.use):
            return dispatch(cat, args)
        with cat.job(args.project, args.command) as result:
            result.update(dispatch(cat, args))
            return result
    finally:
        cat.db.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        args = parser().parse_args()
        reply = dict(ok=True, data=execute(args))
        status = 0
    except (Exception, KeyboardInterrupt) as exc:
        if isinstance(exc, KeyboardInterrupt):
            exc = ScoutError("CANCELLED", "Operation interrupted.", "Repeat to resume.", 130)
        elif isinstance(exc, (ValueError, KeyError, TypeError, IndexError, FileNotFoundError)):
            exc = ScoutError("INVALID_INPUT", "Malformed or missing input.", "Check settings, IDs and JSON files.")
        elif not isinstance(exc, ScoutError):
            exc = ScoutError("RUNTIME_ERROR", f"Operation failed ({type(exc).__name__}).",
                             "Check available space, tools and file permissions.", 1)
        status = exc.status
        reply = dict(ok=False, error=dict(code=exc.code, message=str(exc), hint=exc.hint))
    print(encode(reply) if "--json" in sys.argv else json.dumps(reply, indent=2, ensure_ascii=False))
    return status


if __name__ == "__main__":
    sys.exit(main())
