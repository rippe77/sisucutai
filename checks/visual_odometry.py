"""Offline OpenCV 5.1 visual odometry experiment on reduced rectilinear previews."""
import argparse
import json
import math
import os
from pathlib import Path
from statistics import median
import time

import cv2 as cv
import numpy as np

from sisucutai.speed import STEP


def centre(pose):
    """OpenCV returns world-to-camera. Translation alone rotates with the camera."""
    return -pose[:3, :3].T @ pose[:3, 3]


def track(movie, fov, count, model=None):
    """Keep contiguous poses separate. A new map has its own arbitrary scale."""
    w, h = (int(movie.get(k)) for k in (cv.CAP_PROP_FRAME_WIDTH, cv.CAP_PROP_FRAME_HEIGHT))
    focal = w / (2 * math.tan(math.radians(fov / 2)))
    intrinsics = np.array([[focal, 0, (w-1)/2], [0, focal, (h-1)/2], [0, 0, 1.]])
    if model:
        detector = cv.XFeat_create(str(model), 900, .05, (640, 640))
        norm = cv.NORM_L2
    else:
        detector = cv.ORB_create(750, edgeThreshold=15, fastThreshold=9)
        norm = cv.NORM_HAMMING
    matcher = cv.BFMatcher(norm, crossCheck=True)
    params = cv.slam.OdometryParams()
    params.essentialRansacConfidence = .98
    vo = cv.slam.VisualOdometry_create(detector, matcher, intrinsics, None, params)
    poses = []
    failures = 0
    missing = 0
    for _ in range(count):
        ok, image = movie.read()
        if not ok:
            raise ValueError("Incomplete preview")
        point = None
        try:
            if vo.processFrame(cv.cvtColor(image, cv.COLOR_BGR2GRAY)):
                point = centre(vo.getLastPose())
                if not np.isfinite(point).all():
                    point = None
        except cv.error as exc:
            # Degenerate essential matrices can trip the polynomial solver.
            if exc.func != "solvePoly":
                raise
            failures += 1
            vo.reset()
        poses.append(point)
        missing = missing+1 if point is None else 0
        if missing >= 15:
            vo.reset()
            missing = 0
    return poses, failures


def intervals(poses, fps, start_ms, rows):
    """Measure 3D chords in map units per second over complete source-clock bins."""
    segment = 0
    labels = []
    for p in poses:
        if p is None:
            segment += 1
        labels.append(segment if p is not None else None)
    for row in rows:
        t = row["t_ms"]
        a, b = [round((t+dt-start_ms)*fps/1000) for dt in (-STEP//2, STEP//2)]
        if a < 0 or b >= len(poses) or b <= a or labels[a] is None or labels[a] != labels[b]:
            continue
        rate = float(np.linalg.norm(poses[b]-poses[a]))*fps/(b-a)
        yield labels[a], row, rate


def compare(samples):
    """Freeze scale from 1.6 s of GPS-free speed, score only later overlapping bins."""
    scale = last = None
    anchors = []
    errors = []
    measured = calibrated = 0
    for segment, row, rate in samples:
        measured += 1
        t = row["t_ms"]
        if last != (segment, t-STEP):
            scale = None
            anchors.clear()
        last = segment, t
        baseline = row.get("gps_free_kmh")
        if scale is None:
            if (rate <= 1e-8 or baseline is None or baseline < 6 or row.get("disrupted")
                    or row.get("pole_swing") or row.get("height_uncertain")):
                anchors.clear()
                continue
            anchors.append(baseline/rate)
            if len(anchors)*STEP >= 1600:
                scale = median(anchors)
            continue
        calibrated += 1
        reference = row.get("gps_kmh")
        if reference is not None and baseline is not None:
            errors.append((abs(baseline-reference), abs(scale*rate-reference)))
    result = dict(complete_bins=measured, scaled_bins=calibrated, paired_gps_bins=len(errors))
    if errors:
        old, trial = np.mean(errors, axis=0)
        result.update(baseline_mae_kmh=round(float(old), 3), odometry_mae_kmh=round(float(trial), 3))
    return result


def benchmark(path, fov, seconds, rows=(), start_ms=0, model=None):
    cap = cv.VideoCapture(str(path))
    try:
        fps = cap.get(cv.CAP_PROP_FPS)
        if (not cap.isOpened() or not math.isfinite(fps) or fps < 5 or not 0 < fov < 180
                or not math.isfinite(seconds) or seconds <= 0 or start_ms < 0):
            raise ValueError("Use a readable rectilinear preview, positive duration and horizontal FOV in (0, 180)")
        count = min(round(seconds*fps), int(cap.get(cv.CAP_PROP_FRAME_COUNT)))
        if count < 2:
            raise ValueError("Need at least two frames")
        before = time.perf_counter()
        poses, failures = track(cap, fov, count, model)
        elapsed = time.perf_counter()-before
    finally:
        cap.release()
    longest = current = 0
    for p in poses:
        current = current+1 if p is not None else 0
        longest = max(longest, current)
    return dict(opencv=cv.__version__, threads=cv.getNumThreads(),
                detector="XFeat" if model else "ORB", frames=count,
                poses=sum(p is not None for p in poses), longest_run_s=round(longest/fps, 3),
                solver_errors=failures, wall_seconds=round(elapsed, 2),
                **compare(intervals(poses, fps, start_ms, rows)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("preview", type=Path, help="Reduced fixed-lens CFR clip at recording speed")
    parser.add_argument("--fov", required=True, type=float, help="Horizontal field of view in degrees")
    parser.add_argument("--seconds", type=float, default=5, help="Limit analysis to the first N seconds")
    parser.add_argument("--start-ms", type=int, default=0, help="Source timestamp of preview frame zero")
    parser.add_argument("--trace", type=Path, help="Matching single-asset speed --json report")
    parser.add_argument("--xfeat", type=Path, help="Optional trusted 640x640 XFeat ONNX weights")
    args = parser.parse_args()
    rows = []
    if args.trace:
        trace = json.loads(args.trace.read_text(encoding="utf-8-sig"))
        data = trace.get("data", trace) if isinstance(trace, dict) else None
        rows = data.get("items") if isinstance(data, dict) else None
        if not rows or not all(isinstance(r, dict) and "t_ms" in r and "gps_free_kmh" in r for r in rows):
            parser.error("Expected a single-asset speed trace with items")
    cv.ocl.setUseOpenCL(False)
    cv.setRNGSeed(42)
    available = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    cv.setNumThreads(min(3, available))
    print(json.dumps(benchmark(args.preview, args.fov, args.seconds, rows, args.start_ms, args.xfeat),
                     allow_nan=False, indent=2))


if __name__ == "__main__":
    main()
