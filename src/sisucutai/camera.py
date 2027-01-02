"""Camera-specific frame extraction and preview adapters."""
from bisect import bisect_left
from fractions import Fraction
from functools import lru_cache
from io import BytesIO
import json
import os
from pathlib import Path
import stat
import tempfile

from PIL import Image, ImageDraw, ImageOps

from .core import REFERENCE_FRAMES, SPHERICAL_KINDS, digest, fingerprint, publish, require, run

VIEWS = {f"v{i}": {"yaw": yaw, "pitch": -5, "roll": 0, "fov": 110}
         for i, yaw in enumerate((0, 90, 180, -90), 1)}
FIT = {"mode": "fit", "rotation_applied": True}
REC709 = "format=yuv420p,setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
EQUIRECT_PROJECTION = "equirect-projection-4"
MAX_PROJECTION = "max-eac-world-cori-v1"
DEFAULT_PROJECTION = "stereographic"
FOV_LIMITS = {"rectilinear": 145, "panini": 175, "fisheye": 220, "stereographic": 340}


def check_projection(name, widths):
    """Keep film optics within the native renderer's horizontal field of view limits."""
    require(isinstance(name, str) and name in FOV_LIMITS,
            "Choose rectilinear, panini, fisheye or stereographic.")
    require(all(type(f) in (float, int) and 5 <= f <= FOV_LIMITS[name] for f in widths),
            f"{name} requires horizontal angles from 5 to {FOV_LIMITS[name]} degrees.",
            "Adjust the shot guide or choose another projection.")


def reference_key(key, frame):
    """Keep existing world-space pixels and measurements reusable."""
    return key if frame == "world" else digest(key, "reference-frame-v1", frame)


def projection_key(asset, key):
    """Keep earlier camera-relative MAX evidence out of world-space edits."""
    return digest(key, MAX_PROJECTION) if asset.get("kind") == "gopro_max" else key


def max_preview_source(a):
    """Return the indexed companion and whether to suppress native sibling discovery."""
    source = Path(a["path"])
    siblings = {p for p in (source.with_suffix(".LRV"), source.with_suffix(".lrv")) if os.path.lexists(p)}
    if not siblings:
        return None, False
    entry = a.get("max_lrv")
    if entry and siblings == {Path(entry["path"])}:
        candidate = Path(entry["path"])
        try:
            attributes = getattr(candidate.lstat(), "st_file_attributes", 0)
            if (not attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT and not candidate.is_symlink()
                    and candidate.is_file() and candidate.resolve().parent == source.parent.resolve()
                    and fingerprint(candidate) == entry["quick"]):
                return candidate, False
        except OSError:
            pass
    # A companion appeared or changed since import. Re-index before trusting it.
    return None, True


def preview_key(a, key):
    """Vary local preview pixels without invalidating completed observations or final renders."""
    if a.get("kind") == "gopro_max" and a.get("max_lrv") and max_preview_source(a)[0]:
        return digest(key, "max-lrv-v1", a["max_lrv"]["sha256"])
    return key


def view_map(a):
    return VIEWS if a["kind"] in SPHERICAL_KINDS else {"flat": FIT}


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
    if m.get("kind") == "gopro_max":
        # MAX has two constant-rate tracks. Ignore any unpaired frame at the end.
        period = 1 / Fraction(m["nominal_rate"])
        ticks = period / Fraction(m["time_base"])
        return [[ms, m["start_pts"] + round(i*ticks)] for i in range(m["paired_frames"])
                if lo <= (ms := round(i * period * 1000)) < hi]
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
    require(shot["kind"] in SPHERICAL_KINDS, "Flat clips cannot have camera keys.")
    return [dict(t=(shot["source_in_ms"] + k["offset_ms"]) / 1000,
                 **{p: k[p] for p in ("yaw", "pitch", "roll", "fov")},
                 **({"ease": "linear"} if shot.get("ease") == "linear" else {}))
            for k in shot["keyframes"]]


def yaw_steps(shot):
    keys = shot["keyframes"]
    return [(b["yaw"] - a["yaw"] + 180) % 360 - 180 for a, b in zip(keys, keys[1:])]


LENS_PROFILES = ("auto", "bare", "guard", "nd")


def shot_spec(media, keys, size, original, *, lens_profile="auto", projection=DEFAULT_PROJECTION,
              reference_frame="world"):
    """Translate keys in the selected reference frame into curves at recording speed."""
    require(reference_frame in REFERENCE_FRAMES, "Unknown native camera reference frame.")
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
    return dict(version=1, recording=str(media["path"]), reference_frame=reference_frame,
                width=size[0], height=size[1], projection=projection, lens_profile=lens_profile,
                frame_rate=dict(frames=rate.numerator, seconds=rate.denominator), duration_frames=count,
                source_time_s=[dict(frame=i, value=start+i/fps, ease="linear") for i in (0, count)],
                yaw_deg=channel("yaw"), pitch_deg=channel("pitch"), roll_deg=channel("roll"),
                horizontal_fov_deg=channel("fov"), virtual_shutter_angle_deg=[dict(frame=0,value=0,ease="linear")],
                sound="none" if original else "clip")


def video_options(cfg, original):
    options = []
    if cfg.native_nvdec(original):
        options.extend(["--decoder", "nvdec"])
    if cfg.native_codecs.nvenc:
        options.extend(["--encoder", "nvenc"])
    return options


def verify_codecs(cfg, facts, original):
    if cfg.native_codecs.nvenc:
        require(facts.get("encoder") == "h264_nvenc", "Unexpected native hardware encoder.")
    if cfg.native_nvdec(original):
        require(facts.get("decoder") == "nvdec", "Unexpected native hardware decoder.")


def x4_clip(cfg, media, path, keys, size, original, *, lens_profile="auto", projection=DEFAULT_PROJECTION,
            reference_frame="world"):
    exe = cfg.native_tool("x4")
    spec = shot_spec(media, keys, size, original, lens_profile=lens_profile, projection=projection,
                     reference_frame=reference_frame)
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        shot = Path(tmp)/"shot.json"
        publish(shot, spec)
        action = ["clip", "export"] if original else ["shot", "preview"]
        facts = json.loads(run([exe, *action, shot, *video_options(cfg, original),
                                "--color-grade", "rec709", "-o", path], 1800 if original else 900))
    require(path.is_file() and path.stat().st_size and
            Path(facts["rendered_from"]).resolve() == Path(media["path"]).resolve(),
            "Unexpected native video output or projection source.")
    verify_codecs(cfg, facts, original)
    require(facts["validation"]["valid"] and not facts.get("interpolated_frames"), "Invalid native video or timing.")
    if original:
        check = facts.get("verification", {})
        require(check.get("verified") and
                check.get("frame_count") == spec["duration_frames"] and
                (check.get("width"), check.get("height")) == size, "Native video verification failed.")
    else:
        require(facts.get("is_preview") and facts.get("source_quality") == "proxy",
                "Expected a proxy preview.")
    return dict(decoder=facts.get("decoder", "software"), encoder=facts.get("encoder", "libx264"),
                verification=facts.get("verification"), is_preview=not original,
                lens_profile=lens_profile, projection=projection, reference_frame=reference_frame)


def inspect_frames(exe, source, frames, path, *, max_original=False):
    flags = ["--original"] if max_original else []
    facts = json.loads(run([exe, "recording", "inspect", source, *flags, "--reference-frame", "world",
                            "--frames", ",".join(map(str, frames)), "-o", path], 900))
    require(facts.get("shown_frames") == frames and (not max_original or facts.get("camera") == "GoPro MAX")
            and Path(facts["looked_at"]).resolve() == source.resolve() and path.is_file(),
            "Unexpected inspection source or frame numbers.")
    return {"shown_at": facts["shown_at_s"], "swings": facts.get("swings", [])}


def x4_sheet(cfg, a, command, path, keys, times, size, reference_frame):
    """Use the verified X4 proxy directly with the shared shot CLI."""
    exe = cfg.native_tool("x4")
    media = a["proxy"]
    source = Path(media["path"])
    fps = float(Fraction(media["nominal_rate"]))
    require(times, "Expected X4 preview times.")
    if command == "inspect-sphere":
        require(all(a["range"][0] <= t < a["range"][1] for t in times),
                "Expected absolute X4 inspection times within the recording.")
        return inspect_frames(exe, source, [int(t*fps/1000+.5) for t in times], path)
    require(command == "preview-reframe", "Unsupported X4 still operation.")
    require(all(0 <= t <= (keys[-1]["t"]-keys[0]["t"])*1000+.01 for t in times), "Invalid X4 preview times.")
    spec = shot_spec(media, keys, size, False, reference_frame=reference_frame)
    count = spec["duration_frames"]
    first = int(keys[0]["t"] * fps + .5)
    frames = [min(count-1, max(0, int((keys[0]["t"]+t/1000)*fps+.5)-first)) for t in times]
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        shot = Path(tmp)/"shot.json"
        publish(shot, spec)
        facts = json.loads(run([exe, "shot", "preview", shot, "--frames", ",".join(map(str, frames)),
                                "--color-grade", "rec709", "-o", path], 900))
    require(facts.get("is_preview") and facts.get("source_quality") == "proxy"
            and Path(facts["rendered_from"]).resolve() == source.resolve() and facts["validation"]["valid"]
            and path.is_file() and path.stat().st_size, "Unexpected X4 preview source or output.")
    return {"source_quality": "proxy", "reference_frame": reference_frame}


def max_native(cfg, a, command, path, keys, times, size, original, projection, reference_frame):
    """Keep the original MAX clock and attitude even when reframe360 selects LRV pixels."""
    exe = cfg.native_tool("gopro_max")
    source = Path(a["path"])
    require(source.suffix.lower() == ".360" and a["mapping"].get("projection") == "gopro_eac",
            "Expected a verified GoPro MAX camera original.")
    fps = float(Fraction(a["nominal_rate"]))
    if command == "inspect-sphere":
        require(times and all(a["range"][0] <= t < a["range"][1] for t in times),
                "Expected absolute MAX inspection times within the recording.")
        frames = [min(int(t*fps/1000+.5), a["paired_frames"]-1) for t in times]
        return inspect_frames(exe, source, frames, path, max_original=True)

    require(command in ("preview-reframe", "reframe-clip"), "Unsupported MAX operation.")
    spec = shot_spec(a, keys, size, original, projection=projection, reference_frame=reference_frame)
    spec["sound"] = "none"  # SisuCutAI mixes the original stereo track separately.
    # Quantise the start once, on the same clock as reframe360's nearest_frame.
    first = int(keys[0]["t"] * fps + 0.5)
    count = min(spec["duration_frames"], a["paired_frames"] - first)
    require(count > 0 and spec["duration_frames"] - count <= 1, "MAX shot exceeds paired frames.")
    spec["duration_frames"] = count
    spec["source_time_s"] = [dict(frame=f, value=(first+f)/fps, ease="linear") for f in (0, count)]
    action = ["clip", "export"] if original else ["shot", "preview"]
    options = video_options(cfg, original) if command == "reframe-clip" else []
    if command == "preview-reframe":
        require(times and not original and all(0 <= t <= (keys[-1]["t"]-keys[0]["t"])*1000+.01
                                              for t in times), "Invalid MAX preview times.")
        frames = [min(count-1, max(0, int((keys[0]["t"]+t/1000)*fps+.5)-first)) for t in times]
        options = ["--frames", ",".join(map(str, frames))]
    companion, force = (None, False) if original else max_preview_source(a)
    # Earlier MAX builds only read originals and lack the preview override.
    if force and cfg.renderer.original_preview:
        options.append("--original")
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        shot = Path(tmp)/"shot.json"
        publish(shot, spec)
        facts = json.loads(run([exe, *action, shot, *options, "--color-grade", "rec709", "-o", path],
                               1800 if original else 900))
    validation = facts.get("validation", {})
    if command == "reframe-clip":
        verify_codecs(cfg, facts, original)
    quality = facts.get("source_quality", "original" if original else None)
    expected = source
    if quality == "proxy":
        require(not original and companion and max_preview_source(a)[0] == companion
                and validation.get("recording"), "Unexpected MAX preview companion.")
        expected = companion
    require(path.is_file() and path.stat().st_size and facts.get("rendered_from")
            and Path(facts["rendered_from"]) == expected
            and Path(validation.get("recording", source)) == source
            and validation.get("valid") and not facts.get("interpolated_frames"),
            "Unexpected MAX source, interpolation or output.")
    if original:
        verified = facts.get("verification", {})
        require(quality == "original" and not facts.get("is_preview")
                and verified.get("verified") and verified.get("frame_count") == count
                and (verified.get("width"), verified.get("height")) == size,
                "MAX export failed verification.")
    else:
        require(facts.get("is_preview") and quality in ("original", "proxy")
                and facts.get("start_frame") == 0 and facts.get("end_frame") == count,
                "Expected a verified MAX preview.")
    return dict(projection=projection, reference_frame=reference_frame, decoder=facts.get("decoder", "software"),
                encoder=facts.get("encoder", "libx264" if command == "reframe-clip" else None), source_quality=quality,
                verification=facts.get("verification"), is_preview=not original,
                warnings=facts["validation"].get("warnings", []))


def native(cfg, a, command, path, keys, times=(), *, size=(1280, 720), original=False, lens_profile="auto",
           projection=DEFAULT_PROJECTION, reference_frame="world"):
    require(a["kind"] in SPHERICAL_KINDS and a["mapping"]["verified"], "Unverified spherical input.")
    if reference_frame != "world":
        require(a["kind"] in ("x4", "gopro_max") and command in ("preview-reframe", "reframe-clip"),
                "Camera reference frames require a native X4 or GoPro MAX shot.")
        require(reference_frame in REFERENCE_FRAMES, "Unknown native camera reference frame.")
        require(reference_frame in cfg.renderer.reference_frames,
                f"The selected reframe360 build does not advertise {reference_frame} support.",
                "Check reframe360_reference_frames in doctor or install a compatible build.")
    if projection != DEFAULT_PROJECTION:
        require(command == "reframe-clip", "Choose alternative projections in a film preview or render.")
        check_projection(projection, (k["fov"] for k in keys))
    if a["kind"] == "gopro_max":
        require(lens_profile == "auto", "Explicit lens profiles apply only to X4 recordings.")
        return max_native(cfg, a, command, path, keys, times, size, original, projection, reference_frame)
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
    if command == "reframe-clip":
        return x4_clip(cfg, a if original else a["proxy"], path, keys, size, original,
                       lens_profile=lens_profile, projection=projection, reference_frame=reference_frame)
    return x4_sheet(cfg, a, command, path, keys, times, size, reference_frame)


def analysis_sheet_size(count):
    cols = 1
    while True:
        w = 1536 // cols // 2 * 2
        h = w * 9 // 16 // 2 * 2
        rows = (count + cols - 1) // cols
        if rows * (h + 20) <= 1536:
            break
        cols += 1
    return cols, rows, w, h


def tiles(sheet, count):
    # Native sheets place each caption in a 20 pixel band above the picture.
    cols, rows, w, h = analysis_sheet_size(count)
    require(sheet.size == (min(cols, count)*w, rows*(h+20)), "Unknown native preview layout.",
            "Verify the reframe360 sheet format before using frames for vision.")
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


def capture_analysis(capture, samples):
    """Produce the scout's four-view sheets from the exact selected PTS."""
    _, _, width, height = analysis_sheet_size(len(samples))
    positions = [pts for _, pts in samples]
    for rasters in capture.render(positions, VIEWS.values(), (width, height)):
        images = [Image.fromarray(bgr[..., ::-1]).resize((384, 216), Image.Resampling.LANCZOS)
                  for bgr in rasters]
        yield mosaic(images, list(VIEWS), 2, (384, 216))


def offsets(shot):
    length = shot["source_out_ms"] - shot["source_in_ms"]
    keys = [k["offset_ms"] for k in shot.get("keyframes", [])] or [0, length]
    times = keys[:-1] + [length - 1, shot["peak_ms"] - shot["source_in_ms"]]
    times.extend((x+y)//2 for x, y in zip(keys, keys[1:]))
    return sorted(set(times))
