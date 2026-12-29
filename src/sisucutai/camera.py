"""Camera-specific frame extraction and preview adapters."""
from bisect import bisect_left
from fractions import Fraction
from functools import lru_cache
from io import BytesIO
import json
from pathlib import Path
import tempfile

from PIL import Image, ImageDraw, ImageOps

from .core import digest, publish, require, run

VIEWS = {f"v{i}": {"yaw": yaw, "pitch": -5, "roll": 0, "fov": 110}
         for i, yaw in enumerate((0, 90, 180, -90), 1)}
FIT = {"mode": "fit", "rotation_applied": True}
REC709 = "format=yuv420p,setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
EQUIRECT_PROJECTION = "equirect-projection-4"
DEFAULT_PROJECTION = "stereographic"
FOV_LIMITS = {"rectilinear": 145, "panini": 175, "fisheye": 220, "stereographic": 340}


def check_projection(name, widths):
    """Keep film optics within the native renderer's horizontal field of view limits."""
    require(isinstance(name, str) and name in FOV_LIMITS,
            "Choose rectilinear, panini, fisheye or stereographic.")
    require(all(type(f) in (float, int) and 5 <= f <= FOV_LIMITS[name] for f in widths),
            f"{name} requires horizontal angles from 5 to {FOV_LIMITS[name]} degrees.",
            "Adjust the shot guide or choose another projection.")


def view_map(a):
    return VIEWS if a["kind"] in ("x4", "equirect") else {"flat": FIT}


def _probe_frames(cfg, path, video_index, start_s, start_pts, time_base, lo, hi, _source_id=None):
    data = cfg.probe(path, "-select_streams", str(video_index),
                     "-read_intervals", f"{start_s+lo/1000}%{start_s+hi/1000+.1}",
                     "-show_entries", "packet=pts")
    unit = 1000 * Fraction(time_base)
    times = sorted({int(p["pts"]) for p in data["packets"] if "pts" in p})
    frames = [[ms, pts] for pts in times if lo <= (ms := round((pts - start_pts) * unit)) < hi]
    require(frames, "No usable presentation timestamps in this range.")
    return frames


# A stitched recording can supply dozens of individually sought views per batch.
_stitched_frames = lru_cache(maxsize=4)(_probe_frames)


def probe_frames(cfg, m, lo, hi):
    args = (cfg, m["path"], m["video_index"], m["start_s"], m["start_pts"], m["time_base"], lo, hi)
    if m.get("kind") == "equirect":
        # A file can be replaced at the same path between imports.
        return _stitched_frames(*args, m.get("sha256") or tuple(m["quick"]))
    return _probe_frames(*args)


def presentation(cat, a):
    """Return original-clock milliseconds and actual PTS of the media being decoded."""
    m = a.get("proxy", a)
    lo, hi = a["range"]
    key = digest(m["sha256"], lo, hi, "pts2")
    frames = cat.get("pts", key)
    if frames is None:
        frames = probe_frames(cat.cfg, m, lo, hi)
        cat.put("pts", key, frames)
    return frames


def nearest(frames, t):
    ix = bisect_left(frames, [t])
    return min(frames[max(0, ix-1):ix+1], key=lambda v: abs(t-v[0]))


def size(a):
    sar = a["sar"]
    aspect = float(Fraction(sar.replace(":", "/"))) if sar and sar not in ("N/A", "0:1") else 1
    w, h = a["width"] * aspect, a["height"]
    return (h, w) if a["rotation"] in (90, 270) else (w, h)


def fit_size(w, h, width, height):
    scale = min(width/w, height/h)
    return tuple(max(2, 2 * round(x * scale / 2)) for x in (w, h))


def framing(a, frame):
    w, h = size(a)
    ops = []
    if frame["mode"] == "crop":
        x, y, rw, rh = frame["rect"]
        w, h = w * rw, h * rh
        ops.append(f"crop=iw*{rw}:ih*{rh}:iw*{x}:ih*{y}:exact=1")
    fw, fh = fit_size(w, h, 1280, 720)
    ops.extend([f"scale={fw}:{fh}:out_color_matrix=bt709:out_range=tv", "setsar=1",
                "pad=1280:720:(ow-iw)/2:(oh-ih)/2:black"])
    return ",".join(ops), [(1280-fw)//2, (720-fh)//2]


def flat_frame(cfg, a, pts, frame=None):
    require(a["kind"] == "flat", "Expected an ordinary video.")
    t = float(pts * Fraction(a["time_base"])) - a["format_start"]
    if frame:
        vf = framing(a, frame)[0] + ",scale=640:360"
    else:
        w, h = size(a)
        width, height = fit_size(w, h, min(w, 768), min(h, 768))
        vf = f"scale={width}:{height},setsar=1"
    raw = cfg.ff("-ss", f"{max(0,t-.00001):.6f}", "-i", a["path"], "-map", f"0:{a['video_index']}",
                 "-frames:v", 1, "-vf", vf, "-c:v", "png", "-f", "image2pipe", "-")
    require(raw, "Frame could not be decoded.")
    return Image.open(BytesIO(raw)).convert("RGB")


def recording_times(shot):
    require(shot["kind"] in ("x4", "equirect"), "Flat clips cannot have camera keys.")
    return [dict(t=(shot["source_in_ms"] + k["offset_ms"]) / 1000,
                 **{p: k[p] for p in ("yaw", "pitch", "roll", "fov")},
                 **({"ease": "linear"} if shot.get("ease") == "linear" else {}))
            for k in shot["keyframes"]]


def yaw_steps(shot):
    keys = shot["keyframes"]
    return [(b["yaw"] - a["yaw"] + 180) % 360 - 180 for a, b in zip(keys, keys[1:])]


LENS_PROFILES = ("auto", "bare", "guard", "nd")


def shot_spec(media, keys, size, original, *, lens_profile="auto", projection=DEFAULT_PROJECTION):
    """Translate world-space keys into 0.6 output-frame curves at recording speed."""
    require(lens_profile in LENS_PROFILES, "Unknown X4 lens profile.")
    check_projection(projection, (k["fov"] for k in keys))
    rate = Fraction(media["nominal_rate"])
    start = keys[0]["t"]
    fps = float(rate)
    count = round((keys[-1]["t"]-start)*fps)
    require(count > 0 and all(x["t"] < y["t"] for x,y in zip(keys, keys[1:])),
            "Camera keys must span a positive interval in order.")

    def channel(name):
        return [dict(frame=(k["t"]-start)*fps, value=k.get(name, 0), ease=k.get("ease", "smooth"))
                for k in keys]

    # Source time stays linear even when the camera rotation has smooth easing.
    return dict(version=1, recording=str(media["path"]), reference_frame="world",
                width=size[0], height=size[1], projection=projection, lens_profile=lens_profile,
                frame_rate=dict(frames=rate.numerator, seconds=rate.denominator), duration_frames=count,
                source_time_s=[dict(frame=i, value=start+i/fps, ease="linear") for i in (0, count)],
                yaw_deg=channel("yaw"), pitch_deg=channel("pitch"), roll_deg=channel("roll"),
                horizontal_fov_deg=channel("fov"), virtual_shutter_angle_deg=[dict(frame=0,value=0,ease="linear")],
                sound="none" if original else "clip")


def nvidia_clip(cfg, media, path, keys, size, original, *, lens_profile="auto", projection=DEFAULT_PROJECTION):
    spec = shot_spec(media, keys, size, original, lens_profile=lens_profile, projection=projection)
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        shot = Path(tmp)/"shot.json"
        publish(shot, spec)
        action = ["clip", "export", shot, "--decoder", "nvdec"] if original else ["shot", "preview", shot]
        facts = json.loads(run([cfg.tool("reframe360_video"), *action, "--encoder", "nvenc",
                                "--color-grade", "rec709", "-o", path], 1800 if original else 900))
    require(path.is_file() and path.stat().st_size and
            Path(facts["rendered_from"]).resolve() == Path(media["path"]).resolve(),
            "Unexpected native video output or projection source.")
    require(facts.get("encoder") == "h264_nvenc" and facts["validation"]["valid"] and
            not facts.get("interpolated_frames"), "Unexpected encoder or timing in native video.")
    if original:
        check = facts.get("verification", {})
        require(facts.get("decoder") == "nvdec" and check.get("verified") and
                check.get("frame_count") == spec["duration_frames"] and
                (check.get("width"), check.get("height")) == size, "Native GPU verification failed.")
    else:
        require(facts.get("is_preview") and facts.get("source_quality") == "proxy",
                "Expected a proxy preview.")
    return {k:facts[k] for k in ("decoder","encoder","verification","is_preview") if k in facts} | {
        "lens_profile": lens_profile, "projection": projection}


def native(cfg, a, command, path, keys, times=(), *, size=(1280, 720), original=False, lens_profile="auto",
           projection=DEFAULT_PROJECTION):
    require(a["kind"] in ("x4", "equirect") and a["mapping"]["verified"], "Unverified spherical input.")
    if projection != DEFAULT_PROJECTION:
        require(command == "reframe-clip", "Choose alternative projections in a film preview or render.")
        check_projection(projection, (k["fov"] for k in keys))
    if a["kind"] == "equirect":
        require(lens_profile == "auto", "Explicit lens profiles apply only to X4 recordings.")
        from . import equirect
        if command == "inspect-sphere" and times:
            samples = project(cfg, a, times, VIEWS)
            images = [samples[t][view] for t in times for view in VIEWS]
            labels = [f"{t / 1000:.3f}s {view}" for t in times for view in VIEWS]
            mosaic(images, labels, 4).save(path, quality=92)
            return {"projection": "four-directions"}
        if command == "reframe-clip":
            equirect.clip(cfg, a, path, keys, size, projection=projection)
            return {"projection": "equirectangular-"+projection, "decoder": "software"}
        require(command == "preview-reframe" and times, "Expected spherical preview timestamps.")
        equirect.sheet(cfg, a, path, keys, times, size)
        return {"projection": "ffmpeg-v360"}
    if command == "reframe-clip" and cfg.nvidia:
        return nvidia_clip(cfg, a if original else a["proxy"], path, keys, size, original,
                           lens_profile=lens_profile, projection=projection)
    require(projection == DEFAULT_PROJECTION, "Alternative X4 projections require the native video adapter.")
    require(lens_profile == "auto", "Explicit lens profiles require the native video adapter.")
    # Feed the exact verified LRV. The 0.5.0 sibling lookup only recognises _01_.
    source = a["path"] if original else a["proxy"]["path"]
    args = [cfg.tool("reframe360"), command, source, "--mode", "world", "--width", size[0],
            "--height", size[1], "--keyframes", json.dumps(keys, separators=(",", ":")), "--output-path", path]
    if command == "reframe-clip":
        args += (["--shutter-angle", "0"] if original else ["--draft"])
        args += ["--grade", "rec709", "--sound", "none" if original else "clip"]
    for t in times:
        args += ["--times", f"{t/1000:.6f}"]
    facts = json.loads(run(args, 1800 if original else 900))
    require(path.is_file() and path.stat().st_size, "No native output.")
    reported = facts.get("looked_at", facts.get("rendered_from"))
    require(reported and Path(reported).resolve() == Path(source).resolve(), "Unexpected projection source.")
    return {k: facts[k] for k in ("swings", "fastest_pan", "shown_at", "colour") if k in facts}


def tiles(sheet, count):
    # Version 0.5.0 places each caption in a 20 pixel band above the picture.
    cols = 1
    while True:
        w = 1536 // cols // 2 * 2
        h = w * 9 // 16 // 2 * 2
        rows = (count + cols - 1) // cols
        if rows * (h + 20) <= 1536:
            break
        cols += 1
    require(sheet.size == (min(cols, count)*w, rows*(h+20)), "Unknown native preview layout.",
            "Verify reframe360 0.5.0 before using frames for vision.")
    for i in range(count):
        x, y = i % cols * w, i // cols * (h+20) + 20
        yield sheet.crop((x, y, x+w, y+h)).resize((384, 216), Image.Resampling.LANCZOS)


def project(cfg, a, moments, view_ids, *, angles=VIEWS):
    result = {t: {} for t in moments}
    lo, hi = a["range"]
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        for name in view_ids:
            keys = [dict(t=t/1000, **angles[name]) for t in (lo, hi)]
            path = Path(tmp) / (name + ".jpg")
            native(cfg, a, "preview-reframe", path, keys, [t-lo for t in moments])
            with Image.open(path) as sheet:
                for t, image in zip(moments, tiles(sheet, len(moments))):
                    result[t][name] = image
    return result


def mosaic(images, labels, cols, size=(320, 180)):
    w, h = size
    canvas = Image.new("RGB", (w*cols, (h+24)*((len(images)+cols-1)//cols)), "#101c24")
    draw = ImageDraw.Draw(canvas)
    for i, (image, label) in enumerate(zip(images, labels, strict=True)):
        x, y = i % cols * w, i // cols * (h+24)
        draw.text((x+5, y+5), label, fill="#a5f8da", font_size=13)
        canvas.paste(ImageOps.pad(image, size, color="black"), (x, y+24))
    return canvas


def extract(cfg, a, samples):
    if a["kind"] == "flat":
        for t, pts in samples:
            yield flat_frame(cfg, a, pts)
    else:
        grouped = project(cfg, a, [t for t, _ in samples], VIEWS)
        for t, _ in samples:
            yield mosaic(list(grouped[t].values()), list(VIEWS), 2, (384, 216))


def offsets(shot):
    length = shot["source_out_ms"] - shot["source_in_ms"]
    keys = [k["offset_ms"] for k in shot.get("keyframes", [])] or [0, length]
    times = keys[:-1] + [length - 1, shot["peak_ms"] - shot["source_in_ms"]]
    times.extend((x+y)//2 for x, y in zip(keys, keys[1:]))
    return sorted(set(times))
