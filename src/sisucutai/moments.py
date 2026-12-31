"""Compute, store and search moments found by the local motion and sound detectors.

A row in the detections table records which detector, version, signal, model and thresholds produced a
result. Its findings are in the moments table. Results belong to the recording's content, so every
project and edit shares them. Older results stay as history when a detector changes.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import re
import time

import numpy as np

from . import audio, motion, published, voices
from .core import ScoutError, encode, require
from .inventory import file_hash

KINDS = ("jump", "impact", "g_force", "surge", "action", "still", "shout", "laughter", "turn", "braking_turn", "turn_series", "spray")
WORDS = {"jump": "jump", "jumps": "jump", "jumping": "jump", "airborne": "jump",
         "fall": "fall", "falls": "fall", "crash": "fall", "crashes": "fall", "impact": "impact",
         "shout": "shout", "shouting": "shout", "whoop": "shout", "scream": "shout", "yell": "shout",
         "laugh": "laughter", "laughing": "laughter", "laughter": "laughter",
         "braking": "surge", "brake": "surge", "acceleration": "surge", "deceleration": "surge",
         "braking_turn": "braking_turn", "stop_turn": "stop_turn",
         "turn_series": "turn_series", "spray": "spray", "sprays": "spray",
         "compression": "g_force", "turn": "turn", "turns": "turn", "turning": "turn"}
WORKERS = 4
MIN_CUE_GAP_MS = 450


DETECTORS = {"motion": motion, "voices": voices}


def latest(cat, a, detector):
    """Return the newest stored run that covers the asset's range."""
    row = cat.db.execute(
        "SELECT id, version, input, model, settings, computed FROM detections WHERE content=? AND detector=? "
        "AND start_ms<=? AND end_ms>=? ORDER BY id DESC LIMIT 1", (a["sha256"], detector, *a["range"])).fetchone()
    return dict(zip(("id", "version", "input", "model", "settings", "computed"), row)) if row else None


def motion_mount(run):
    return json.loads(run["settings"]).get("mount", "unknown") if run else "unknown"


def _settings(code, mount):
    return encode(dict(code.SETTINGS, mount=mount) if mount != "unknown" else code.SETTINGS)


def current(cat, a, detector, model="", *, mount=None):
    run = latest(cat, a, detector)
    code = DETECTORS[detector]
    # Installing the sound model later adds laughter to earlier results.
    if mount is None:
        mount = motion_mount(run) if detector == "motion" else "unknown"
    return bool(run and run["version"] == code.VERSION and run["settings"] == _settings(code, mount)
                and (run["model"] or not model))


def save(cat, a, detector, signal, found, model="", span=None, series=None, mount="unknown"):
    code = DETECTORS[detector]
    cat.db.execute("BEGIN IMMEDIATE")
    try:
        run = cat.db.execute(
            "INSERT INTO detections(content,detector,version,input,model,settings,start_ms,end_ms,computed) "
            "VALUES(?,?,?,?,?,?,?,?,?)", (a["sha256"], detector, code.VERSION, signal, model, _settings(code, mount),
                                          *(span or a["range"]), time.time())).lastrowid
        cat.db.executemany(
            "INSERT INTO moments(detection,kind,start_ms,end_ms,score,details) VALUES(?,?,?,?,?,?)",
            [(run, e["kind"], e["start_ms"], e["end_ms"], e["score"],
              encode({k: v for k, v in e.items() if k not in ("kind", "start_ms", "end_ms", "score")})) for e in found])
        if series is not None:
            cat.put("speed" if detector == "motion" else "sound_levels", str(run), series)
        cat.db.commit()
    except BaseException:
        cat.db.rollback()
        raise


def sound_model(cfg):
    """Load the optional sound model for laughter if it is installed. Return it with its identity."""
    if not audio.status(cfg)["yamnet"]:
        return None, ""
    model = audio.LocalModels(cfg, "events")
    model.scores(np.zeros(audio.RATE, np.float32))  # Load once before the worker threads share it.
    return model, "yamnet "+file_hash(model.sounds/"yamnet.onnx")[:16]


def _update_motion(cat, a, samples, mount=None):
    """Reuse an earlier opt-in visual pass without opening the video again."""
    signal = f"{samples.source} motion sensor" if samples else "no motion sensor data"
    model = ""
    options = {}
    previous = latest(cat, a, "motion")
    mount = mount or motion_mount(previous)
    if samples and previous and previous["model"] == "ground":
        from .speed import STEP
        trace = cat.get("speed", str(previous["id"]), [])
        optical = {r["t_ms"]//STEP: r for r in trace if "flow_per_s" in r
                   or "contrast_drop" in r or "partial_contrast_drop" in r}
        scenes = {(e["start_ms"], e["end_ms"]): (e["scene_before_px"], e["scene_after_px"])
                  for e in events(cat, a) if "scene_before_px" in e}
        options = dict(optical=optical, surroundings=lambda h: scenes.get((h["start_ms"], h["end_ms"])))
        signal, model = previous["input"], previous["model"]
    found, series = motion.analyze(samples, a["duration_ms"], mount=mount, **options) if samples else ([], [])
    save(cat, a, "motion", signal, found, model, span=(0, a["duration_ms"]), series=series, mount=mount)


def update(cat, project, asset=None, tick=None, *, mount=None):
    """Fill in missing results. A problem with one recording never blocks the others or an import."""
    inv = cat.get("manifest", project)
    require(inv and (not asset or asset in inv["assets"]), "Unknown recording or inventory.")
    require(mount is None or asset and inv["assets"][asset]["kind"] in motion.READERS,
            "Set a motion mount for one supported --asset at a time.")
    assets = [a for aid, a in inv["assets"].items() if asset in (None, aid)]
    computed, failed, unsupported = Counter(), [], 0
    online = {}

    def available(a):
        aid = a["asset_id"]
        if aid not in online:
            try:
                cat.check_media(project, [a])
                online[aid] = None
            except (ScoutError, OSError) as exc:
                online[aid] = str(exc)
        return online[aid] is None

    def problem(a, part, exc):
        failed.append(dict(asset_id=a["asset_id"], part=part,
                           reason=str(exc) if isinstance(exc, ScoutError) else type(exc).__name__))

    for a in assets:
        if tick:
            tick()
        if a["kind"] not in motion.READERS:
            unsupported += 1
        elif not current(cat, a, "motion", mount=mount):
            if not available(a):
                problem(a, "motion", ScoutError("OFFLINE", online[a["asset_id"]]))
                continue
            try:
                samples = motion.read(a, cat.cfg)
                _update_motion(cat, a, samples, mount)
                computed["motion"] += 1
            except Exception as exc:  # An unknown trailer must not stop the import.
                problem(a, "motion", exc)

    installed = audio.status(cat.cfg)["yamnet"]
    pending = [a for a in assets if a.get("audio") and not current(cat, a, "voices", installed)]
    queue = []
    for a in pending:
        if available(a):
            queue.append(a)
        else:
            problem(a, "sound", ScoutError("OFFLINE", online[a["asset_id"]]))
    model, identity = None, ""
    if queue and installed:
        try:
            model, identity = sound_model(cat.cfg)
        except Exception as exc:
            # A broken optional model must not block import or repeat pitch-only work.
            installed = False
            for a in queue:
                problem(a, "sound_model", exc)
            queue = [a for a in queue if not current(cat, a, "voices")]
    pool = ThreadPoolExecutor(WORKERS)
    try:
        tasks = [(a, pool.submit(voices.analyze, cat.cfg, a, model, with_levels=True)) for a in queue]
        for a, task in tasks:
            if tick:
                tick()
            try:
                found, levels = task.result()
                save(cat, a, "voices", "camera sound", found, identity,
                     series=levels if a["kind"] in motion.READERS else None)
                computed["sound"] += 1
            except Exception as exc:
                problem(a, "sound", exc)
    finally:
        pool.shutdown(cancel_futures=True)
    counts = Counter(e["kind"] for a in assets for e in events(cat, a))
    return dict(computed=dict(computed), without_motion_reader=unsupported, failed=failed,
                sound_model=installed, counts={k: counts[k] for k in KINDS if counts[k]})


def events(cat, a):
    """Return the newest findings inside the asset's range, each with its origin."""
    lo, hi = a["range"]
    out = []
    levels = None
    for detector in DETECTORS:
        run = latest(cat, a, detector)
        if run:
            origin = dict(detector=detector, version=run["version"], input=run["input"], run=run["id"],
                          **({"model": run["model"]} if run["model"] else {}))
            if detector == "motion":
                origin["mount"] = motion_mount(run)
            elif any(e["kind"] in ("impact", "jump") for e in out):
                levels = cat.get("sound_levels", str(run["id"]))
            out += [dict(json.loads(details), kind=kind, start_ms=start, end_ms=end, score=score, source=origin)
                    for kind, start, end, score, details in cat.db.execute(
                        "SELECT kind, start_ms, end_ms, score, details FROM moments "
                        "WHERE detection=? AND start_ms<? AND end_ms>?", (run["id"], hi, lo))]
    # Join at read time so installing the optional model never invalidates motion runs.
    voices_found = [e for e in out if "sound_model" in e.get("evidence", [])]
    for event in out:
        if event["kind"] in ("impact", "jump"):
            if levels and ("peak_ms" in event or "landing_ms" in event):
                voices.contact(event, levels, lo, hi)
            peak = event.get("peak_ms", event.get("landing_ms", event["end_ms"]))
            anchors = {peak, event.get("fall_ms", peak)}
            nearby = sorted({v["kind"] for anchor in anchors for v in voices_found
                             if v["end_ms"] > max(anchor, lo) and v["start_ms"] < min(anchor+3000, hi)})
            if nearby:
                event["nearby_voice"] = nearby
    return sorted(out, key=lambda e: (e["start_ms"], e["kind"]))


def priority(event):
    """Rank the best corroborated moments first, keeping weaker candidates searchable."""
    evidence = event.get("evidence", [])
    score = -event["score"]
    if event.get("fall_candidate"):
        if event.get("fall_support") == "strong":
            return -1, score
        return (1 if event.get("settled") or event.get("fall_support") == "weak" else 0), score
    if event["kind"] == "jump":
        if event.get("near_fall") or not event.get("jump_supported", event.get("landing_supported", True)):
            return 2, score
        if event.get("speed_trend") == "carried" or event.get("contact_audio"):
            return 0, score
        if event.get("speed_trend") == "small_change":
            return .5, score
    if event["kind"] == "shout" and "pitch" in evidence:
        if "sound_model" in evidence:
            return 0, score
        return (3 if event.get("speech_overlap") else 2), score
    return 1, score


def search(cat, project, kinds=(), asset=None, limit=20):
    """List the best supported moments first. A score of 1 is the detection threshold of that kind.

    Scores of different kinds are not comparable. A mixed list takes the best of each kind in turn.
    """
    from .recap import ordered
    inv = cat.get("manifest", project)
    require(inv and (not asset or asset in inv["assets"]), "Unknown recording or inventory.")
    require(1 <= limit <= 500, "Choose a limit from 1 to 500.")
    used = published.ranges(cat)
    installed = audio.status(cat.cfg)["yamnet"]
    rows, pending = [], 0
    for number, a in enumerate(ordered(inv), 1):
        if asset and asset != a["asset_id"]:
            continue
        pending += (a["kind"] in motion.READERS and not current(cat, a, "motion") or
                    bool(a.get("audio")) and not current(cat, a, "voices", installed))
        for e in events(cat, a):
            if (not kinds or e["kind"] in kinds or ("fall" in kinds and e.get("fall_candidate"))
                    or ("stop_turn" in kinds and e["kind"] == "braking_turn" and e.get("stopped_after"))):
                names = published.names(used, a, e["start_ms"], e["end_ms"])
                rows.append(dict(e, asset_id=a["asset_id"], number=number,
                                 **({"published_in": names} if names else {})))
    rows.sort(key=lambda e: (priority(e), e["number"], e["start_ms"]))
    counts, order = Counter(), []
    for e in rows:
        order.append((counts[e["kind"]], KINDS.index(e["kind"])))
        counts[e["kind"]] += 1
    rows = [rows[i] for i in sorted(range(len(rows)), key=order.__getitem__)]
    return dict(items=rows[:limit], counts={k: counts[k] for k in KINDS if counts[k]}, recordings_pending=pending,
                note="Local estimates. Check each moment in the picture and sound.")


def requested(query):
    """Map ordinary search words to detector kinds."""
    words = query.lower().replace("_", " ").replace("-", " ")
    words = re.sub(r"\b(braking|stop)\s+turns?\b", r"\1_turn", words)
    words = re.sub(r"\bturn series\b", "turn_series", words)
    return sorted({WORDS[w] for w in words.split() if w in WORDS})


def cues(cat, a, limit=2):
    """Return times worth an extra look in a new visual analysis, at most two per 36 seconds."""
    lo, hi = a["range"]
    blocks = Counter()
    picked = []
    for e in sorted(events(cat, a), key=priority):
        if e["kind"] not in ("jump", "impact", "shout", "laughter"):
            continue
        t = e.get("peak_ms")
        if t is None or not lo <= t < hi:
            t = (max(lo, e["start_ms"])+min(hi, e["end_ms"]))//2
        block = (t-lo)//36000
        # A shout and a laugh can describe the same sound. The visual pass skips samples this close.
        if blocks[block] < limit and all(abs(t-other) >= MIN_CUE_GAP_MS for other in picked):
            picked.append(t)
            blocks[block] += 1
    return sorted(picked)
