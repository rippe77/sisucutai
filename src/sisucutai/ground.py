"""Optional local ground motion from a stabilised downward preview."""
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
import math
import os
from pathlib import Path
import tempfile

import cv2
import numpy as np

from . import camera, speed
from .core import ScoutError, require

FOV = 130
SIZE = 448
FOCAL = SIZE/(2*math.tan(math.radians(FOV/2)))


def _geometry(points):
    """Fit translation and expansion separately in the stabilised nadir view.

    For a locally planar surface, the affine part of the displacement is
    approximately radial scale plus translation times a slope vector.
    Zoom along travel measures the change in camera-to-surface clearance.
    """
    if len(points) < 10:
        return None
    xy = points[:, [1, 0]]-112.
    shifts = points[:, 2:]
    design = np.column_stack((xy, np.ones(len(xy))))
    mask = np.ones(len(xy), bool)
    for _ in range(2):
        centered = xy[mask]-xy[mask].mean(0)
        if np.linalg.eigvalsh(centered.T@centered/len(centered))[0] < 25**2:
            return None
        fit = np.linalg.lstsq(design[mask], shifts[mask], rcond=None)[0]
        residual = np.linalg.norm(design@fit-shifts, axis=1)
        mask = residual < 1.
        if mask.sum() < max(10, .8*len(xy)):
            return None
    shift = fit[2]
    length = float(np.linalg.norm(shift))
    if length < 3 or np.median(residual) > .55:
        return None
    along = shift/length
    across = np.array([-along[1], along[0]])
    matrix = fit[:2].T
    scale = float(along@matrix@along)
    # Large transverse rotation suggests a moving foreground or bad stabilisation.
    if abs(scale) > .07 or abs(across@matrix@along) > .009:
        return None
    radial = across@matrix@across
    slope = np.linalg.norm(along@(matrix-radial*np.eye(2)))*FOCAL/(2*length)
    if slope > 1:
        return None
    return -math.log1p(scale), math.degrees(math.atan(slope))


def displacement(a, b, *, details=False):
    """Match textured ground tiles, allowing a stationary bike or skier in the foreground."""
    # High-pass half-size frames leave room to search a wide range of speeds.
    def texture(im):
        small = cv2.resize(im, (224, 224), interpolation=cv2.INTER_AREA)
        return cv2.addWeighted(small, 1., cv2.GaussianBlur(small, (0, 0), 2.), -1., 128)

    def peak(l, c, r):
        return .5*(l-r)/(l+r-2*c) if c > max(l, r) else 0.

    x, y = texture(a), texture(b)
    matches = []
    for i in range(22, 210, 30):
        for j in range(22, 210, 30):
            if (i-112)**2+(j-112)**2 < 33**2:
                continue
            u, v = max(0, i-53), max(0, j-53)
            block = x[i-12:i+12, j-12:j+12]
            # This runs once per tile. Keep the strided uint8 reduction in OpenCV.
            if cv2.meanStdDev(block)[1].item() < 1.5:
                continue
            corr = cv2.matchTemplate(y[u:i+53, v:j+53], block, cv2.TM_CCOEFF_NORMED)
            _, score, _, (dx, dy) = cv2.minMaxLoc(corr)
            if score < .45 or not (0 < dy < len(corr)-1 and 0 < dx < corr.shape[1]-1):
                continue
            tx = dx+v+12-j+peak(*corr[dy, dx-1:dx+2])
            ty = dy+u+12-i+peak(*corr[dy-1:dy+2, dx])
            matches.append([i, j, tx, ty])
    if len(matches) < 4:
        return None
    pts = np.array(matches)
    shift = pts[:, 2:]
    mag = np.linalg.norm(shift, axis=1)
    dist = np.linalg.norm(shift[:, None]-shift[None, :], axis=2)
    agree = dist < np.maximum(1.5, mag[:, None]*.32)
    # A stationary foreground may cover half the view. First seek a coherent
    # moving surface. Accept slow or stationary flow only with wide consensus.
    for moving in (True, False):
        group = (mag > 5) == moving
        if not group.any():
            continue
        best = agree[np.argmax(np.where(group, agree.sum(axis=1), 0))]
        if best.sum() < (4 if moving else 27):
            continue
        spread = np.ptp(pts[best, :2], axis=0)
        if spread.max() >= 60 and spread.min() >= 30:
            pixels = float(np.linalg.norm(np.median(shift[best], axis=0)))*2
            if details:
                return pixels, _geometry(pts[best])
            return pixels
    return None


def _workers():
    # Leave room for preview rendering. More workers compete for the same small tiles.
    cpus = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    return max(1, min(4, cpus // 2))


def _pair(a, b):
    gray = cv2.cvtColor(a, cv2.COLOR_BGR2GRAY)
    match = displacement(gray, cv2.cvtColor(b, cv2.COLOR_BGR2GRAY), details=True)
    small = cv2.resize(gray, (64, 64), interpolation=cv2.INTER_AREA)
    # A thin veil can hide fine texture while the skier still dominates the contrast.
    edges = (cv2.norm(small[1:], small[:-1], cv2.NORM_L1)
             + cv2.norm(small[:, 1:], small[:, :-1], cv2.NORM_L1))/(2*64*63)
    light, contrast = cv2.meanStdDev(small)
    return dict(match=match, surface=(light.item(), contrast.item(), edges))


def _whiteouts(surface, result):
    """Mark a transient bright veil with textured ground on both sides."""
    stats = {i: np.median(pairs, axis=0) for i, pairs in surface.items()}
    faint = set()
    candidates = {}
    partial = {}
    for i, values in stats.items():
        light, contrast = values[:2]
        if light < 145 or contrast > 40:
            continue
        sides = []
        for sign in (-1, 1):
            nearby = [stats[i+sign*d] for d in range(2, 8) if i+sign*d in stats]
            if len(nearby) >= 3:
                sides.append(np.median(nearby, axis=0))
        if len(sides) != 2:
            continue
        baseline = min(s[1] for s in sides)
        drop = 1-contrast/max(1., baseline)
        gain = light-max(s[0] for s in sides)
        texture = min(s[2] for s in sides) if len(values) == 3 else 0.
        if contrast <= 28 and drop >= .4 and gain >= 10 and baseline >= 14:
            candidates[i] = (drop, gain)
        elif drop >= .42 and gain >= 5 and baseline >= 10 and contrast <= 12:
            # Snow can already be bright. Require persistence for small gains.
            faint.add(i)
            candidates[i] = (drop, gain)
        elif baseline >= 16 and drop >= .16 and gain >= 3 and texture >= 2 and values[2] <= .8*texture:
            partial[i] = (drop, gain)
    # Keep weaker evidence separate. Only a full whiteout can affect the speed estimate.
    for i, (drop, gain) in (candidates | partial).items():
        if i in partial and i-1 not in partial and i+1 not in partial:
            continue
        if i in faint and i-1 not in candidates and i+1 not in candidates:
            continue
        slot = result.setdefault(i, {})
        if not isinstance(slot, dict):
            slot = result[i] = dict(flow_per_s=slot)
        slot["partial_contrast_drop" if i in partial else "contrast_drop"] = round(float(drop), 3)
        slot["brightness_gain"] = round(float(gain), 1)


def _matches(movie, workers):
    """Keep only two pairs per worker in flight. Consume in frame order."""
    pending = deque()
    index = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        while True:
            ok, a = movie.read()
            if not ok:
                break
            index += 1
            ok, b = movie.read()
            if not ok:
                break
            index += 1
            if workers == 1:
                yield index-1, _pair(a, b)
            else:
                pending.append((index-1, pool.submit(_pair, a, b)))
                if len(pending) >= 2*workers:
                    frame, task = pending.popleft()
                    yield frame, task.result()
        require(index >= 2 and index == round(movie.get(cv2.CAP_PROP_FRAME_COUNT)),
                "Incomplete ground preview.")
        for frame, task in pending:
            yield frame, task.result()


def measure(path):
    """Track adjacent frames at their native cadence. Return camera heights per second."""
    movie = cv2.VideoCapture(str(path))
    samples, geometry, surface = defaultdict(list), defaultdict(list), defaultdict(list)
    threads = cv2.getNumThreads()
    try:
        # Keep each small OpenCV operation single-threaded inside the pair pool.
        cv2.setNumThreads(1)
        fps = movie.get(cv2.CAP_PROP_FPS)
        require(movie.isOpened() and fps > 0, "Cannot read the stabilised ground preview.")
        for index, pixels in _matches(movie, _workers()):
            slot = int((index-.5)*1000/fps/speed.STEP)
            if isinstance(pixels, dict):
                surface[slot].append(pixels["surface"])
                pixels = pixels["match"]
            if pixels is not None:
                if isinstance(pixels, tuple):
                    pixels, fit = pixels
                    if fit is not None:
                        geometry[slot].append((pixels*fps/FOCAL, fit[0]*fps, fit[1]))
                samples[slot].append(pixels*fps/FOCAL)
    finally:
        cv2.setNumThreads(threads)
        movie.release()
    result = {}
    for i, current in samples.items():
        nearby = samples.get(i-1, [])+current+samples.get(i+1, [])
        mid = float(np.median(nearby))
        good = [v for v in nearby if abs(v-mid) <= max(.3, .35*mid)]
        if len(good) >= 3 and any(v in good for v in current):
            result[i] = round(float(np.median(good)), 4)
            # Only use expansion from the same surface in the current bin.
            pairs = [(r, s) for v, r, s in geometry[i] if v in good]
            if len(pairs) >= 2 and np.ptp([r for r, _ in pairs]) < .45:
                rate, slope = np.median(pairs, axis=0)
                result[i] = dict(flow_per_s=result[i], clearance_rate=round(float(rate), 4),
                                 apparent_slope_deg=round(float(slope), 1))
    _whiteouts(surface, result)
    return result


def _render(cfg, a, path):
    require(a["kind"] in ("x4", "gopro_max"), "Ground tracking needs an X4 or GoPro MAX recording.")
    require(list(a["range"]) == [0, a["duration_ms"]], "Use a full recording for ground tracking.")
    keys = [dict(t=t/1000, yaw=0, pitch=-90, fov=FOV) for t in a["range"]]
    camera.native(cfg, a, "reframe-clip", path, keys, size=(SIZE, SIZE), projection="rectilinear")


def scan(cfg, a):
    """Keep only the measurements. The temporary MP4 stays inside the private data root."""
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        path = Path(tmp)/"ground.mp4"
        _render(cfg, a, path)
        return measure(path)


def scan_many(cfg, assets):
    """Render one preview while matching the previous one. Yield (asset, flow, error) in order."""
    def collect(a, task, path):
        try:
            return a, task.result(), None
        except (ScoutError, OSError, cv2.error) as exc:
            return a, None, exc
        finally:
            path.unlink(missing_ok=True)

    # The caller owns SQLite and all reframe360 calls, including any extra scene checks.
    # Drain the measuring thread before cleaning up its files on early exit.
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp, ThreadPoolExecutor(max_workers=1) as pool:
        pending = None
        for i, a in enumerate(assets):
            path = Path(tmp)/f"ground-{i}.mp4"
            try:
                _render(cfg, a, path)
                error = None
            except (ScoutError, OSError) as exc:
                error = exc
                path.unlink(missing_ok=True)
            if pending:
                yield collect(*pending)
                pending = None
            if error:
                yield a, None, error
            else:
                pending = a, pool.submit(measure, path), path
        if pending:
            yield collect(*pending)


def _scene_motion(frames):
    """Relative peripheral motion in pixels per 125 ms. Nearby objects can change the scale."""
    shifts = []
    mask = np.zeros((300, 300), np.uint8)
    cv2.circle(mask, (150, 150), 140, 255, -1)
    cv2.circle(mask, (150, 150), 76, 0, -1)
    opts = dict(winSize=(19, 19), maxLevel=3)
    for a, b in zip(frames, frames[1:]):
        p = cv2.goodFeaturesToTrack(a, 140, .01, 8, mask=mask)
        if p is None:
            continue
        q, found, error = cv2.calcOpticalFlowPyrLK(a, b, p, None, **opts)
        back, ok, _ = cv2.calcOpticalFlowPyrLK(b, a, q, None, **opts)
        valid = (found & ok).astype(bool) & (error < 22) & (np.linalg.norm(back-p, axis=2) < 1.5)
        if valid.sum() >= 12:
            shifts.append(np.median(np.linalg.norm(q-p, axis=2)[valid]))
    return round(float(np.median(shifts)), 2) if len(shifts) >= 6 else None


def surroundings(cfg, a, hit):
    """Look beyond the ground when snow or spray hides the surface during a possible fall."""
    from .recap import tiles
    lo, hi = a["range"]
    starts = hit["start_ms"]-1550, hit["end_ms"]+300
    if starts[0] < lo or starts[1]+1500 > hi:
        return None
    keys = [dict(t=t/1000, yaw=0, pitch=-90, fov=240) for t in (lo, hi)]
    with tempfile.TemporaryDirectory(dir=cfg.root) as tmp:
        values = []
        for i, start in enumerate(starts):
            path = Path(tmp)/f"wide{i}.jpg"
            times = [start-lo+125*j for j in range(12)]
            camera.native(cfg, a, "preview-reframe", path, keys, times, size=(640, 640))
            frames = [cv2.resize(np.asarray(im.convert("L")), (300, 300)) for im in tiles(path, 12, 1, 1)]
            values.append(_scene_motion(frames))
    return values if None not in values else None
