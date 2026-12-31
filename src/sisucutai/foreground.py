"""Track a prompted object and stream its matte for compositing."""
from dataclasses import asdict, dataclass
import math

import cv2
import numpy as np
from PIL import Image, ImageChops

from . import mask_runtime as runtime
from .core import ScoutError, digest, fingerprint, load, promote_folder, publish, require, run
from .install import staging


@dataclass(frozen=True)
class MaskOptions:
    padding: float = 1.33
    group: bool = False
    follow: float = .5
    margin: float = .10
    min_area: float = .2
    min_size: int = 1024
    buffer: int = 8
    crop: list | None = None
    point: list | None = None
    device: str = "auto"
    resize: str = "area"
    expand: int = 0
    feather: float = .65
    threshold: float = .45
    presence: float = .5
    softness: float = .65
    smoothing: float = 0.
    on_lost: str = "hide"

    def __post_init__(self):
        require(type(self.group) is bool, "Use a boolean for --mask-group.")
        require(type(self.min_size) is int and self.min_size >= 1024, "Use --mask-min-size of at least 1024.")
        require(type(self.buffer) is int and 1 <= self.buffer <= 60, "Use --mask-buffer from 1 to 60 frames.")
        require(0 <= self.min_area <= 1, "Use --mask-min-area from 0 to 1.")
        require(0 <= self.margin <= .25, "Use --mask-margin from 0 to 0.25.")
        require(0 <= self.follow <= 1, "Use --mask-follow from 0 to 1.")
        require(1 <= self.padding <= 5, "Use --mask-padding from 1 to 5.")
        require(self.resize in ("area", "cubic"), "Use --mask-resize area or cubic.")
        require(self.device in ("auto", "cuda", "cpu"), "Use --mask-device auto, cuda or cpu.")
        require(type(self.expand) is int and -24 <= self.expand <= 24, "Use an integer --mask-expand from -24 to 24.")
        require(0 <= self.feather <= 12, "Use --mask-feather from 0 to 12.")
        require(.5 <= self.presence < 1, "Use --mask-presence from 0.5 to less than 1.")
        require(0 < self.threshold < 1, "Use --mask-threshold strictly between 0 and 1.")
        require(0 <= self.softness <= 8, "Use --mask-softness from 0 to 8.")
        require(0 <= self.smoothing <= .9, "Use --mask-smoothing from 0 to 0.9.")
        require(self.on_lost in ("hide", "show", "error"), "Use --mask-on-lost hide, show or error.")


def options(controls):
    """Resolve fixed and moving crop controls for both CLI and JSON prompts."""
    controls = dict(controls)
    if "crop" in controls:
        require("padding" not in controls and "min_size" not in controls and not controls.get("follow")
                and not controls.get("margin"),
                "Use a fixed --mask-crop without padding, following or margin.")
        controls["follow"] = 0.
    if controls.get("follow") == 0:
        require(not controls.get("margin") and not {"min_area", "buffer"}.intersection(controls),
                "Use margin, area and buffer controls with a moving crop.")
        controls["margin"] = 0.
    return MaskOptions(**controls)


def window(boxes, size, options):
    """Initial crop in source fractions. Reserve enough space for every prompt."""
    left, top, right, bottom = zip(*boxes.values())
    bounds = [min(left), min(top), max(right), max(bottom)]
    if options.crop is not None:
        x, y, r, b = options.crop
        require(0 <= x <= bounds[0] and 0 <= y <= bounds[1] and bounds[2] <= r <= 1000 and bounds[3] <= b <= 1000,
                "Use --mask-crop in thousandths covering all mask boxes.")
        return [v/1000 for v in options.crop]
    w, h = size
    initial = boxes[min(boxes)] if options.follow else bounds
    x, y, r, b = [v*n/1000 for v, n in zip(initial, size*2)]
    regions = boxes.values() if options.follow else [bounds]
    longest = max(max((right-left)*w, (bottom-top)*h) for left, top, right, bottom in regions)
    side = longest*options.padding/1000
    x = max(0., min((x+r-side)/2, w-side))
    y = max(0., min((y+b-side)/2, h-side))
    return [x/w, y/h, min(1., (x+side)/w), min(1., (y+side)/h)]


def plan(path, start, frames, boxes, size, options):
    job = dict(start=start, frames=frames, boxes=boxes, aspect=size[0]/size[1],
               crop=window(boxes, size, options), device=options.device)
    if options.point:
        points = {}
        for i, x, y, label in options.point:
            require(i in boxes and 0 <= x < 1000 and 0 <= y < 1000 and label in (0, 1),
                    "Use --mask-point on a box frame, coordinates 0 to 999 and label 1 or 0.")
            group = points.setdefault(i, [])
            require(all(p[:2] != [x, y] for p in group), "Choose distinct --mask-point positions on each frame.")
            group.append([x, y, label])
        job["points"] = points
    if options.resize != "area":
        job["resize"] = options.resize
    job["min_size"] = options.min_size
    if options.crop is not None:
        job["fixed_crop"] = True
    elif options.follow:
        if options.group:
            job["group"] = True
        job.update(follow=options.follow, margin=options.margin, min_area=options.min_area,
                   buffer=options.buffer, padding=options.padding)
    key = digest("sam-video-2", runtime.REVISION, runtime.TORCH, runtime.PACKAGES, fingerprint(path), job)
    return key, job


ERRORS = {
    "fps": "Use a readable 30 fps video for SAM.",
    "aspect": "Mask video aspect does not match the graphic.",
    "seek": "Could not seek to the selected mask frame.",
    "short": "Mask video ends before the graphic.",
    "crop": "Choose a larger mask box or crop.",
    "small": "Use a fixed crop of at least 1024 source pixels per side, or the full side on smaller sources.",
    "point": "A --mask-point is outside the SAM crop. Widen the crop or move the point.",
    "scores": "Invalid SAM output.",
    "cuda": "CUDA unavailable. Try --mask-device cpu.",
    "memory": "Insufficient device memory for SAM. Try --mask-device cpu.",
}


def cached(root, parent, path, key, job):
    dest = (parent/"masks"/key).resolve()
    require(dest.is_relative_to(parent), "Invalid mask cache location.")
    count = job["frames"]-min(job["boxes"])
    expected = count*256*256*2
    reused = dest.exists()
    if not reused:
        model, python = runtime.locations(root)
        require(python.is_file(), "Missing SAM 2.1 Large runtime.", runtime.SETUP)
        runtime.verify(model)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with staging(dest.parent) as stage:
            publish(stage/"job.json", dict(job, model=str(model), video=str(path)))
            run([python, "-I", runtime.WORKER], cwd=stage, timeout=300+count*90)
            result = load(stage/"result.json")
            require(not result["error"], ERRORS.get(result["error"], "SAM inference failed."))
            require((stage/"scores.bin").stat().st_size == expected, "Incomplete SAM output.")
            (stage/"job.json").unlink()
            promote_folder(stage, dest)
    require((dest/"scores.bin").is_file() and (dest/"scores.bin").stat().st_size == expected
            and (dest/"result.json").is_file(), "Incomplete SAM cache. Move the invalid mask cache aside.")
    try:
        info = load(dest/"result.json")
        windows = info.get("windows") if isinstance(info, dict) else None
        presence = info.get("presence") if isinstance(info, dict) else None
        require(isinstance(presence, list) and len(presence) == count and all(
                    isinstance(p, (int, float)) and 0 <= p <= 1 for p in presence)
                and isinstance(windows, list) and len(windows) == count and info.get("device") in ("cuda", "cpu")
                and all(isinstance(rect, list) and len(rect) == 4 and
                        all(isinstance(x, (int, float)) and 0 <= x <= 1 for x in rect) for rect in windows),
                "Invalid SAM cache metadata. Move the invalid mask cache aside.")
    except (OSError, ValueError) as exc:
        raise ScoutError("TOOL_ERROR", "Could not read the SAM cache metadata.") from exc
    return dest/"scores.bin", dict(info, reused=reused)


def matte(scores, options, previous=None):
    """Filter the signed SAM logits at the model's input resolution."""
    require(np.isfinite(scores).all(), "Invalid cached SAM scores.")
    z = cv2.resize(scores.astype(np.float32), (1024, 1024))-math.log(options.threshold/(1-options.threshold))
    if not np.any(z > 0) or np.all(z > 0):
        return None
    if options.softness:
        mask = cv2.convertScaleAbs(np.clip(.5+z/(2*options.softness), 0, 1), alpha=255)
    else:
        mask = (z > 0).astype(np.uint8)*255
    if options.expand:
        diameter = abs(options.expand)*2+1
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (diameter, diameter))
        adjust = cv2.dilate if options.expand > 0 else cv2.erode
        mask = adjust(mask, kernel)
        if mask.max() < 128:
            return None
    if options.feather:
        mask = cv2.GaussianBlur(mask, (0, 0), options.feather)
    if options.smoothing and previous is not None:
        x, y, w, h = cv2.boundingRect((mask > 127).astype(np.uint8))
        px, py, pw, ph = cv2.boundingRect((previous > 127).astype(np.uint8))
        if min(w*h, pw*ph) > .7*max(w*h, pw*ph):
            transform = np.float32([[1, 0, x-px+(w-pw)/2], [0, 1, y-py+(h-ph)/2]])
            prior = cv2.warpAffine(previous, transform, (1024, 1024))
            mask = cv2.addWeighted(mask, 1-options.smoothing, prior, options.smoothing, 0)
    return mask


def mattes(scores, info, job, size, options, stats):
    """Stream crop-local mattes and fill the report when exhausted."""
    rects = [tuple(round(v*n) for v, n in zip(crop, size*2)) for crop in info["windows"]]
    require(all(0 <= x < r <= size[0] and 0 <= y < b <= size[1] for x, y, r, b in rects),
            "Invalid mask crop or too small for output.")
    visible = below_presence = 0
    first_missing = first_contact = previous = None
    first = min(job["boxes"])
    with scores.open("rb") as stream:
        for i in range(job["frames"]):
            if i in job["boxes"]:
                previous = None
            mask = None
            if i >= first:
                raw = np.fromfile(stream, dtype="<f2", count=256*256).reshape(256, 256)
                if info["presence"][i-first] < options.presence:
                    below_presence += 1
                else:
                    mask = matte(raw, options, previous)
            previous = mask
            if mask is None:
                if first_missing is None:
                    first_missing = i
                require(options.on_lost != "error", f"Missing object mask at overlay frame {i}.",
                        "Add a --mask-box or choose another --mask-on-lost policy.")
                rect = None
            else:
                visible += 1
                rect = rects[i-first]
                x, y, r, b = rect
                # A cut at the source frame edge cannot be fixed by a wider crop.
                if first_contact is None and (
                        (x > 0 and mask[:, 0].max() >= 128) or (r < size[0] and mask[:, -1].max() >= 128)
                        or (y > 0 and mask[0].max() >= 128) or (b < size[1] and mask[-1].max() >= 128)):
                    first_contact = i
            yield rect, mask
    require(visible, "No usable object mask. Check the mask box and selected frames.")
    stats.update(visible=visible, first_missing=first_missing, model=runtime.MODEL, revision=runtime.REVISION,
                 options=asdict(options), boxes={str(i): box for i, box in job["boxes"].items()},
                 crop_pixels=rects[0], moving=len(set(rects)) > 1, first_crop_contact=first_contact,
                 min_crop_size=[min(r-x for x, _, r, _ in rects), min(b-y for _, y, _, b in rects)],
                 max_crop_size=[max(r-x for x, _, r, _ in rects), max(b-y for _, y, _, b in rects)],
                 min_presence=min(info["presence"]), below_presence=below_presence, device=info["device"],
                 fallback=info.get("fallback"), scores_reused=info["reused"])


def apply(folder, scores, info, job, size, options):
    """Attenuate only the artwork alpha."""
    stats = {}
    for i, (rect, mask) in enumerate(mattes(scores, info, job, size, options, stats)):
        if mask is None and options.on_lost == "show":
            continue
        filename = folder/f"{i:04d}.png"
        with Image.open(filename) as im:
            art = im.copy()
        if mask is None:
            art.putalpha(0)
        else:
            x, y, r, b = rect
            alpha = art.getchannel("A")
            keep = Image.fromarray(255-mask).resize((r-x, b-y), Image.Resampling.BILINEAR)
            alpha.paste(ImageChops.multiply(alpha.crop(rect), keep), rect)
            art.putalpha(alpha)
        art.save(filename, compress_level=2)
    return stats
