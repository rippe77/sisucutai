"""Decode GoPro MAX dual-track equi-angular cubemaps in camera coordinates."""
from fractions import Fraction
from functools import lru_cache
import struct

import cv2
import numpy as np

from .core import ScoutError, require


# The 5.6K mode stores three faces per track. Each outer face includes a
# 64-pixel overlap at its centre. The middle face has no lens boundary.
WIDTH = 4096
SIDE = 1344
OVERLAP = 64
OUTER = (WIDTH - SIDE) // 2
BLENDED = OUTER - OVERLAP


def describe(videos, streams):
    """Validate the native layout and restrict coverage to complete pairs."""
    require(len(videos) == 2 and all(
        v.get("codec_name") == "hevc" and (v["width"], v["height"]) == (WIDTH, SIDE)
        and "GoPro" in v.get("tags", {}).get("handler_name", "")
        and not any(entry.get("rotation") for entry in v.get("side_data_list", []))
        for v in videos), "Expected two GoPro MAX 4096 x 1344 HEVC tracks.")
    first, second = videos
    rate = Fraction(first["r_frame_rate"])
    starts = [int(v["start_pts"]) * Fraction(v["time_base"]) for v in videos]
    counts = [int(v["nb_frames"]) for v in videos]
    require(rate > 0 and starts[0] == starts[1] and min(counts) > 0
            and abs(counts[0] - counts[1]) <= 1
            and all(Fraction(v["avg_frame_rate"]) == rate == Fraction(v["r_frame_rate"])
                    and int(v["duration_ts"]) * Fraction(v["time_base"]) * rate == count
                    for v, count in zip(videos, counts, strict=True)),
            "GoPro MAX tracks have incompatible frame clocks.")
    require(all(first.get(key) == second.get(key) for key in
                ("pix_fmt", "color_range", "color_space", "color_transfer", "color_primaries")),
            "GoPro MAX tracks have different colour formats.")
    gravity_track = next((s["index"] for s in streams if s.get("codec_tag_string") == "gpmd"), None)
    return dict(second_video_index=second["index"], paired_frames=min(counts), gravity_track=gravity_track,
                duration_ms=round(min(counts) * 1000 / rate), spherical=True)


def gravity_samples(data, depth=0):
    """Read only signed GRAV vectors from the nested, four-byte-aligned GPMF records."""
    cursor = 0
    while cursor + 8 <= len(data):
        key, kind, size, count = struct.unpack_from(">4scBH", data, cursor)
        cursor += 8
        length = size * count
        if cursor + length > len(data):
            return
        payload = data[cursor:cursor + length]
        if key in (b"DEVC", b"STRM") and kind == b"\0" and depth < 2:
            yield from gravity_samples(payload, depth + 1)
        elif key == b"GRAV" and kind == b"s" and size == 6 and count:
            yield np.frombuffer(payload, dtype=">i2").reshape(count, 3)
        cursor += (length + 3) & ~3


def level_matrices(gravity):
    """Make an upright camera basis while preserving the original heading."""
    up = gravity.astype(np.float32) * np.array([-1, 1, -1], dtype=np.float32)
    lengths = np.linalg.norm(up, axis=1, keepdims=True)
    gaps = np.flatnonzero(lengths[:, 0] == 0)
    if len(gaps) == len(up) or np.any(np.diff(gaps) == 1):
        return None
    up /= np.where(lengths == 0, 1, lengths)
    for i in gaps:
        # Interpolate isolated bad samples only. Larger gaps have no reliable basis.
        value = up[max(i-1, 0)] + up[min(i+1, len(up)-1)]
        length = np.linalg.norm(value)
        if length < .001:
            return None
        up[i] = value / length
    right = np.cross(up, np.array([0, 0, 1], dtype=np.float32))
    horizontal = np.linalg.norm(right, axis=1)
    right /= np.maximum(horizontal[:, None], 1e-6)
    # Within 20 degrees of a vertical lens the projected heading is unstable.
    # Transport the right axis on the sphere and recover the closest heading
    # gradually on exit. Crossing the pole must not turn a held key by 180°.
    near = np.flatnonzero(horizontal < .342)
    if len(near):
        if near[0] == 0:
            right[0] = [1, 0, 0] - up[0, 0] * up[0]
            right[0] /= np.linalg.norm(right[0])
        for i in range(max(1, near[0]), len(up)):
            previous, current = up[i-1], up[i]
            denom = 1 + previous @ current
            if denom < .001:
                return None
            carried = right[i-1] - (right[i-1] @ current / denom) * (previous + current)
            if horizontal[i] < .342:
                right[i] = carried
            else:
                target = right[i] if right[i] @ carried >= 0 else -right[i]
                delta = target - carried
                right[i] = carried + delta * (.1 / max(.1, np.linalg.norm(delta)))
            right[i] /= np.linalg.norm(right[i])
    forward = np.cross(right, up)
    forward /= np.linalg.norm(forward, axis=1, keepdims=True)
    return np.stack((np.cross(up, forward), up, forward), axis=2)


@lru_cache(maxsize=2)
def _levels(cfg, path, source_hash, track, count):
    # The source hash invalidates the cache when a file is replaced in place.
    try:
        raw = cfg.ff("-i", path, "-map", f"0:{track}", "-c", "copy", "-f", "data", "-")
    except ScoutError:
        return None
    groups = list(gravity_samples(memoryview(raw)))
    if not groups:
        return None
    samples = np.concatenate(groups)
    if len(samples) == count - 1:
        samples = np.concatenate((samples, samples[-1:]))
    if not count <= len(samples) <= count + 2:
        return None
    return level_matrices(samples[:count])


def levels(cfg, asset):
    track = asset.get("gravity_track")
    if track is not None:
        return _levels(cfg, asset["path"], asset["sha256"], track, asset["paired_frames"])


def frame_number(asset, time):
    return min(round(time * Fraction(asset["nominal_rate"])), asset["paired_frames"] - 1)


def decoder(asset, first, filters=""):
    """Stack simultaneous rows, stopping with the shorter stream."""
    fps = Fraction(asset["nominal_rate"])
    seek = max(0, first / float(fps) + asset["start_s"] - asset["format_start"] - .00001)
    stack = f"[0:{asset['video_index']}][0:{asset['second_video_index']}]vstack=shortest=1"
    if filters:
        stack += "," + filters
    return ["-ss", f"{seek:.6f}", "-noautorotate", "-i", asset["path"],
            "-filter_complex", stack + "[packed]", "-map", "[packed]"]


def unpack(raw):
    """Cross-fade each lens overlap once on both rows of the cubemap."""
    frame = np.frombuffer(raw, np.uint8).reshape(2 * SIDE, WIDTH, 3)
    weight = np.linspace(0, 1, OVERLAP, dtype=np.float32)[None, :, None]
    parts = []
    start = 0
    for boundary in (OUTER // 2, WIDTH - OUTER // 2):
        left = frame[:, boundary-OVERLAP:boundary]
        right = frame[:, boundary:boundary+OVERLAP]
        blend = np.rint(left * (1 - weight) + right * weight).astype(np.uint8)
        parts.extend((frame[:, start:boundary-OVERLAP], blend))
        start = boundary + OVERLAP
    parts.append(frame[:, start:])
    return np.concatenate(parts, axis=1)


def projection_map(world):
    """Map right/up/forward rays directly to the two unpacked EAC rows."""
    x, y, z = (world[:, :, axis] for axis in range(3))
    depth = np.maximum(np.maximum(np.abs(x), np.abs(y)), np.abs(z))
    side = np.abs(x) == depth
    pole = (np.abs(y) == depth) & ~side
    back = (z < 0) & ~(side | pole)
    # Top row: left, front, right. The bottom row is stored sideways:
    # down and up rotate opposite to the rear face.
    u = np.where(side, np.where(x < 0, z, -z),
                 np.where(pole, np.where(y < 0, -z, z), np.where(back, y, x)))
    v = np.where(pole | back, -x, -y)
    left = (side & (x < 0)) | (pole & (y < 0))
    outer = side | pole
    width = np.where(outer, BLENDED, SIDE).astype(np.float32)
    origin = np.where(left, 0, np.where(outer, BLENDED + SIDE, BLENDED)).astype(np.float32)
    # Clamp interpolation at each face boundary. Neighbours in the packed
    # raster are not necessarily adjacent on the sphere.
    px = origin + np.clip((.5 + (2 / np.pi) * np.arctan(u / depth)) * width - .5, 0, width - 1)
    py = np.clip((.5 + (2 / np.pi) * np.arctan(v / depth)) * SIDE - .5, 0, SIDE - 1)
    py[pole | back] += SIDE
    return cv2.convertMaps(px, py, cv2.CV_16SC2)
