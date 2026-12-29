"""Source-relative SDR adjustments and reduced-frame comparisons for trip films."""
from io import BytesIO
from pathlib import Path
import tempfile

import cv2
import numpy as np
from PIL import Image, ImageOps

from . import camera, looks, retime
from .core import publish, require


RANGES = dict(exposure_ev=(-2, 2), temperature=(-1, 1), tint=(-1, 1), shadows=(-1, 1),
              highlights=(-1, 1), contrast=(.5, 1.5), saturation=(0, 2))


def validate(script, shots):
    grades = script.get("shot_grades", {})
    reference = script.get("colour_reference", "auto")
    require(reference == "auto" or any(s["shot_id"] == reference for s in shots),
            "Choose a colour_reference shot ID or auto.")
    if "colour_intent" in script:
        note = script["colour_intent"]
        require(isinstance(note, str) and 1 <= len(note.strip()) <= 500, "Supply a short colour_intent.")
    require(type(script.get("colour_review", False)) is bool, "Use a boolean colour_review.")
    require(isinstance(grades, dict) and grades.keys() <= {s["shot_id"] for s in shots},
            "Use shot IDs in shot_grades.")
    for sid, controls in grades.items():
        require(isinstance(controls, dict) and controls.keys() <= RANGES.keys(), f"Unknown grade control on {sid}.")
        for key, value in controls.items():
            lo, hi = RANGES[key]
            require(type(value) in (float, int) and lo <= value <= hi, f"Use {lo} to {hi} for {sid} {key}.")


def filters(settings, enable=""):
    """Build the same RGB curves and Rec.709 saturation matrix for proof and master."""
    g = settings.get
    ops = []
    temperature, tint = g("temperature", 0), g("tint", 0)
    if any(v != (1 if k == "contrast" else 0) for k, v in settings.items() if k != "saturation"):
        # Work in display-referred SDR. Taper shadow and highlight adjustments at black and white.
        x = np.linspace(0, 1, 9)
        base = (x*2**(g("exposure_ev", 0)/2.2)-.5)*g("contrast", 1)+.5
        base += x*(1-x)*(.8*g("shadows", 0)*(1-x)+.8*g("highlights", 0)*x)
        channels = []
        for name, shift in zip("rgb", [temperature+.5*tint, -tint, -temperature+.5*tint]):
            y = np.clip(base*(1+.12*shift), 0, 1)
            points = " ".join(f"{a:g}/{b:.5f}" for a,b in zip(x,y))
            channels.append(f"{name}='{points}'")
        ops.append("curves="+":".join(channels)+enable)
    sat = g("saturation", 1)
    if sat != 1:
        channels = [f"{i}{j}={(i==j)*sat+(1-sat)*w:.6f}" for i in "rgb"
                    for j,w in zip("rgb", (.2126, .7152, .0722))]
        ops.append("colorchannelmixer="+":".join(channels)+enable)
    return ops


def timeline(data):
    """Gate corrections on the 30 fps assembly clock, before the global look and artwork."""
    grades = data["script"].get("shot_grades", {})
    ops = []
    for shot in data["shots"]:
        settings = grades.get(shot["shot_id"])
        if settings:
            start, end = [retime.frames(shot[k]) for k in ("timeline_in_ms", "timeline_out_ms")]
            ops.extend(filters(settings, f":enable='between(n,{start},{end-1})'"))
    return ",".join(["format=gbrp", *ops, "format=yuv420p", ""]) if ops else ""


def film_filter(data, folder):
    """Apply the shared contrast and saturation before an optional creative LUT."""
    contrast, saturation = data["script"].get("grade", [1.025, 1.075])
    require(.5 <= contrast <= 1.5 and 0 <= saturation <= 2, "Invalid film grade.")
    return f"eq=contrast={contrast}:saturation={saturation}"+looks.filter_for(data, folder)


def measure(frames):
    """Measure the actual crop, excluding only persistent black padding at the edges."""
    pixels = np.stack([cv2.resize(np.asarray(im), (160,90), interpolation=cv2.INTER_AREA) for im in frames])
    active = pixels.max(axis=(0,3)) > 4
    if active.any():
        y,x = np.where(active)
        pixels = pixels[:, y.min():y.max()+1, x.min():x.max()+1]
    rgb = pixels.reshape(-1,3).astype(float)
    luma = rgb @ [.2126,.7152,.0722]
    neutral = rgb[(luma > 125) & (luma < 242) & (np.ptp(rgb, axis=1) < 30)]
    white = np.median(neutral, axis=0).round(1).tolist() if len(neutral) > .05*len(rgb) else None
    return dict(percentiles=np.percentile(luma, [5,50,95]).round(1).tolist(),
                histogram=np.histogram(luma, 16, (0,256))[0].tolist(),
                black_pct=round(float(np.mean(luma <= 3))*100, 2),
                white_pct=round(float(np.mean(luma >= 252))*100, 2),
                mean_rgb=rgb.mean(axis=0).round(1).tolist(), neutral_rgb=white,
                chroma=round(float(np.median(np.ptp(rgb, axis=1))), 2))


def reference_shot(stats, requested):
    """Prefer a representative midtone and usable neutral highlights over a whiteout."""
    if requested != "auto":
        return requested
    valid = [sid for sid, v in stats.items() if v["percentiles"][1] >= 28
             and v["percentiles"][2]-v["percentiles"][0] >= 20]
    if not valid:
        return None
    centre = np.median([stats[sid]["percentiles"] for sid in valid], axis=0)

    def distance(sid):
        s = stats[sid]
        return (np.abs(centre-s["percentiles"]).mean() + min(20, s["white_pct"]+s["black_pct"])
                + (8 if s["neutral_rgb"] is None else 0))

    return min(valid, key=distance)


def match(stats, target):
    """Offer small changes against one fixed shot without chasing the preceding correction."""
    low, mid, high = stats["percentiles"]
    if target is None or mid < 28 or high-low < 20:
        return {}, "insufficient_tones"
    dark, other, bright = target["percentiles"]
    if (other < 28 or bright-dark < 20 or abs(other-mid) >= 40 or abs(bright-high) >= 32
            or not .5 <= (bright-dark)/(high-low) <= 2):
        return {}, "different_light"
    changes = dict(exposure_ev=suggest(stats, target).get("exposure_ev", 0))
    if high > 244 and bright < high-5:
        changes["highlights"] = -.18
    if low < 25 and mid > 65 and dark > low+5:
        changes["shadows"] = .14
    if stats["neutral_rgb"] and target["neutral_rgb"]:
        r,g,b = np.subtract(target["neutral_rgb"], stats["neutral_rgb"])
        changes.update(temperature=np.clip((r-b)/100, -.15, .15), tint=np.clip(((r+b)/2-g)/90, -.12, .12))
    # Match contrast and colour intensity only for broadly similar distributions.
    changes["contrast"] = np.clip(1+.2*((bright-dark)/(high-low)-1), .94, 1.06)
    if stats["chroma"] >= 10 and target["chroma"] >= 10:
        changes["saturation"] = np.clip(1+.15*(target["chroma"]/stats["chroma"]-1), .94, 1.06)
    return {k:round(float(v),3) for k,v in changes.items()
            if abs(v-(1 if k in ("contrast","saturation") else 0)) >= .015}, "comparable"


def suggest(stats, previous=None):
    """Conservative suggestions only. Leave very dark scenes and strongly coloured light alone."""
    low, mid, high = stats["percentiles"]
    if mid < 28 or high-low < 20:
        return {}
    ev = 0.
    if previous:
        _, other, bright = previous["percentiles"]
        if abs(bright-high) < 32 and abs(other-mid) < 40:
            ev = float(np.clip(np.log2((other+1)/(mid+1))*.45, -.18, .18))
    if high > 240:
        ev = min(0., ev)
    values = dict(exposure_ev=ev, highlights=-.18 if high > 244 else 0,
                  shadows=.14 if low < 25 and mid > 65 else 0)
    if stats["neutral_rgb"]:
        r,g,b = stats["neutral_rgb"]
        values.update(temperature=np.clip((b-r)/100, -.15, .15), tint=np.clip((g-(r+b)/2)/90, -.12, .12))
    return {k:round(float(v),3) for k,v in values.items() if abs(v) >= .02}


def proof(cfg, image, controls, folder, look=None):
    ops = filters(controls)
    if look:
        ops.extend(("format=yuv420p", look))
    if not ops:
        return image
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        path = Path(temp)/"frame.png"
        image.save(path)
        raw = cfg.ff("-i", path.resolve(), "-vf", ",".join(["format=gbrp", *ops]), "-frames:v", 1,
                     "-c:v", "png", "-f", "image2pipe", "-", cwd=folder)
    return Image.open(BytesIO(raw)).convert("RGB")


def review(cfg, data, frames, folder):
    """Show neighbouring shots in order, with proposals separate from the selected settings."""
    script = data["script"]
    portrait = script["aspect"] == "9:16"
    size = (216,384) if portrait else (448,252)
    images, labels, report, paths = [], [], {}, []
    measured = {sid:measure(samples) for sid,samples in frames.items()}
    reference = reference_shot(measured, script.get("colour_reference", "auto"))
    grades = script.get("shot_grades", {})
    target = measured.get(reference)
    if reference and grades.get(reference):
        target = measure([proof(cfg, frame, grades[reference], folder) for frame in frames[reference]])
    look = film_filter(data, folder)
    for shot in data["shots"]:
        sid = shot["shot_id"]
        samples = frames[sid]
        stats = measured[sid]
        settings = grades.get(sid, {})
        idea, reason = (settings, "reference") if sid == reference else match(stats, target)
        report[sid] = dict(measurements=stats, suggested=idea, selected=settings, standalone=suggest(stats),
                           reference=reference, match=reason)
        source = ImageOps.pad(samples[len(samples)//2], size)
        suggested = proof(cfg, source, idea, folder)
        chosen = suggested if settings == idea else proof(cfg, source, settings, folder)
        final = proof(cfg, source, settings, folder, look)
        images.extend((source, suggested, chosen, final))
        labels.extend(f"{sid}   {label}" for label in ("Source", "Reference" if sid==reference else "Suggested",
                                                      "Selected", "Film look"))
    for i in range(0, len(images), 20):
        path = folder/f"colour-{i//20+1:02d}.jpg"
        camera.mosaic(images[i:i+20], labels[i:i+20], 4, size).save(path, quality=92)
        paths.append(str(path))
    publish(folder/"colour.json", report)
    return dict(report=str(folder/"colour.json"), sheets=paths, reference=reference,
                intent=script.get("colour_intent"), lut=data.get("lut"))
