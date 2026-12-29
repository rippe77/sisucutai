"""Local estimates of jumps, impacts, g-force, speed changes and still spans from the motion sensor.

A reader returns 1 kHz samples on the video clock. The detectors know nothing about the camera.
To support another camera, write a reader that returns Samples and add it to READERS.
"""
from dataclasses import dataclass
import math
from pathlib import Path
import struct

import numpy as np

from . import gpmf
from .core import require

VERSION = "1"
# Saved with every result. Change the version or a threshold and the next import computes a new result.
SETTINGS = dict(free_fall_g=.5, min_air_ms=180, merge_ms=60, impact_shake_g=1.5, tumble_deg=180,
                action_energy=.25, still_rad_s=.08, still_ms=4000, g_force=1.8, surge_g=.6)
RATE = 1000
G = 9.80665
INSTA360 = b"8db42d694ccc418790edff439fe026bf"


@dataclass(frozen=True)
class Samples:
    source: str
    t: np.ndarray       # Milliseconds from the first video frame.
    accel: np.ndarray   # Three axes in g. A camera at rest reads 1 g.
    gyro: np.ndarray    # Three axes in rad/s.


def _fields(data):
    """Read the numeric and nested fields of a small protobuf message."""
    i, out = 0, {}

    def varint():
        nonlocal i
        value = shift = 0
        while True:
            byte = data[i]
            i += 1
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value
    while i < len(data):
        key = varint()
        kind = key & 7
        if kind == 0:
            value = varint()
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
            value = struct.unpack("<d" if kind == 1 else "<f", data[i:i+size])[0]
            i += size
        else:
            require(kind == 2, "Unsupported camera metadata.")
            size = varint()
            value = data[i:i+size]
            i += size
        out[key >> 3] = value
    return out


def insta360(path):
    """Read the INSV trailer without decoding video. Verified on X4 recordings."""
    with path.open("rb") as file:
        end = file.seek(0, 2)
        require(end > 78, "Missing camera trailer.")
        file.seek(end-78)
        tail = file.read(78)
        if tail[46:] != INSTA360:
            return None
        length, = struct.unpack("<I", tail[38:42])
        kind, size = struct.unpack("<HI", tail[:6])
        require(78+size <= length <= end and size % 10 == 0, "Damaged camera trailer.")
        file.seek(end-78-size)
        table = file.read(size)
        parts = {}
        for i in range(0, size, 10):
            kind, _, count, offset = struct.unpack("<BBII", table[i:i+10])
            if kind in (1, 3) and count:
                require(offset+count <= length, "Damaged camera trailer.")
                file.seek(end-length+offset)
                parts[kind] = file.read(count)
    if 3 not in parts:
        return None
    info = _fields(parts.get(1, b""))
    ranges = _fields(info[65]) if isinstance(info.get(65), bytes) else {}
    # Older cameras store floating point rows without a range. Add them after testing real files.
    require(ranges.get(1) and ranges.get(2) and info.get(24) and len(parts[3]) % 20 == 0,
            "Unsupported motion sensor record.")
    rows = np.frombuffer(parts[3], [("t", "<u8"), ("v", "<u2", (6,))])
    values = rows["v"].astype(np.float32)-32768
    return Samples("insta360", (rows["t"].astype(np.int64)-info[24])/1000,
                   values[:, :3]*(ranges[1]/32768), values[:, 3:]*(math.radians(ranges[2])/32768))


def x4(asset, cfg):
    samples = insta360(Path(asset["path"]))
    return resample(samples) if samples else None


def gopro_max(asset, cfg):
    times, accel, gyro = gpmf.max_motion(cfg, asset)
    return Samples("GoPro MAX", times, accel / G, gyro)


READERS = {"x4": x4, "gopro_max": gopro_max}


def read(asset, cfg=None):
    reader = READERS.get(asset["kind"])
    return reader(asset, cfg) if reader else None


def resample(s):
    """Interpolate sensors that share a sampling clock onto the 1 kHz grid."""
    keep = np.flatnonzero(np.diff(s.t, prepend=-np.inf) > 0)
    require(len(keep) > 1 and np.isfinite(s.accel).all() and np.isfinite(s.gyro).all(), "Invalid motion samples.")
    t = s.t[keep]
    require(np.median(np.diff(t)) <= 20, "Motion samples are too sparse for these estimates.")
    grid = np.arange(math.ceil(t[0]), t[-1])
    accel, gyro = (np.column_stack([np.interp(grid, t, v[keep, i]) for i in range(3)]).astype(np.float32)
                   for v in (s.accel, s.gyro))
    return Samples(s.source, grid, accel, gyro)


def average(x, n):
    """Centred moving average that does not droop at the ends."""
    padded = np.pad(x.astype(float), (n//2, n-1-n//2), mode="edge")
    total = np.cumsum(np.r_[0, padded])
    return (total[n:]-total[:-n])/n


def runs(mask):
    edges = np.flatnonzero(np.diff(np.r_[0, mask.astype(np.int8), 0]))
    return [list(pair) for pair in zip(edges[::2].tolist(), edges[1::2].tolist())]


def jumps(s, load):
    """A freely falling camera reads close to zero g. A long low reading suggests air time.

    The height range covers two cases: rise_m for a pop and landing at the same level, and drop_m for
    a fall straight off an edge. The skier's real path is usually between them.
    """
    low = average(load, 40)
    spans = []
    for a, b in runs(low < SETTINGS["free_fall_g"]):
        if spans and a-spans[-1][1] < SETTINGS["merge_ms"]:
            spans[-1][1] = b
        else:
            spans.append([a, b])
    out = []
    for a, b in spans:
        # A low reading at either end of the file has no visible take-off or landing.
        if b-a < SETTINGS["min_air_ms"] or a == 0 or b == len(low):
            continue
        air = (b-a)/RATE
        turn = np.linalg.norm(s.gyro[a:b].sum(axis=0))/RATE
        floor = float(low[a:b].min())
        out.append(dict(kind="jump", start_ms=round(s.t[a]), end_ms=round(s.t[b-1]), air_s=round(air, 2),
                        rise_m=round(G*air**2/8, 2), drop_m=round(G*air**2/2, 2),
                        landing_g=round(float(low[b:b+500].max()), 1), lowest_g=round(floor, 2),
                        turn_deg=round(math.degrees(turn)),
                        score=round((b-a)/SETTINGS["min_air_ms"]*(1 if floor < .3 else .8), 2)))
    return out


def windows(s, load):
    """Summarise two-second windows every half second."""
    length, step = 2*RATE, RATE//2
    rate = np.linalg.norm(s.gyro, axis=1)
    sway = average(load, 250)
    rows = []
    for a in range(0, max(1, len(load)-length+1), step):
        part = slice(a, a+length)
        rows.append((s.t[a], np.sqrt(((load[part]-1)**2).mean()), rate[part].mean(), sway[part].std(),
                     load[part].max()))
    return np.array(rows)


def peaks(rows, score, floor, gap):
    """Keep the strongest separate windows, best first."""
    kept = []
    for i in np.argsort(-score, kind="stable"):
        if score[i] < floor:
            break
        if all(abs(rows[i, 0]-rows[j, 0]) >= gap for j in kept):
            kept.append(i)
    return kept


def impacts(rows):
    """Hard shaking suggests a fall, a collision or a dropped camera. Rotation makes a fall more likely."""
    out = []
    for a, b in runs(rows[:, 1] >= SETTINGS["impact_shake_g"]):
        part = rows[a:b]
        turn = math.degrees(part[:, 2].max()*2)
        out.append(dict(kind="impact", start_ms=max(0, round(part[0, 0])), end_ms=round(part[-1, 0]+2000),
                        shake_g=round(float(part[:, 1].max()), 2), peak_g=round(float(part[:, 4].max()), 1),
                        turn_deg=round(turn), tumble=turn >= SETTINGS["tumble_deg"],
                        score=round(float(part[:, 1].max())/SETTINGS["impact_shake_g"]+turn/360, 2)))
    return out


def action(rows):
    """Rank energetic riding. Large snow clouds usually fall in these windows."""
    energy = np.sqrt(rows[:, 2]*rows[:, 3]/SETTINGS["action_energy"])
    return [dict(kind="action", start_ms=max(0, round(rows[i, 0])), end_ms=round(rows[i, 0]+2000),
                 score=round(float(energy[i]), 2)) for i in peaks(rows, energy, 1, 5000)]


def still(rows):
    """Long quiet spans suggest a camera that was set down or held steadily."""
    return [dict(kind="still", start_ms=max(0, round(rows[a, 0])), end_ms=round(rows[b-1, 0]+2000),
                 score=round(float(rows[b-1, 0]-rows[a, 0]+2000)/SETTINGS["still_ms"], 2))
            for a, b in runs((rows[:, 2] < SETTINGS["still_rad_s"]) & (rows[:, 1] < .08))
            if rows[b-1, 0]-rows[a, 0]+2000 >= SETTINGS["still_ms"]]


def level(s, seconds=4.):
    """Separate gravity from movement at 50 Hz.

    The gyroscope carries the vertical direction and one horizontal reference through turns of the
    camera. The accelerometer corrects slow drift while the load is close to 1 g.
    Return the times, the vertical load and two horizontal components in a frame that does not turn.
    """
    n = len(s.t)//20*20
    accel, gyro = (v[:n].reshape(-1, 20, 3).mean(axis=1) for v in (s.accel, s.gyro))
    out = np.empty((len(accel), 3))
    if not len(out):
        return s.t[:0], out
    rows, turns = accel.tolist(), (gyro*.02).tolist()

    def unit(x, y, z):
        size = math.sqrt(x*x+y*y+z*z) or 1.
        return x/size, y/size, z/size
    u = unit(*accel[:50].mean(axis=0))
    axis = [0., 0., 0.]
    axis[min(range(3), key=lambda i: abs(u[i]))] = 1.
    r = tuple(axis)
    # Go through the opening ten seconds and back first. A recording can start in the middle of a move.
    opening = range(min(500, len(rows)))
    for i, way in (*((i, 1) for i in opening), *((i, -1) for i in reversed(opening)),
                   *((i, 1) for i in range(len(rows)))):
        (ax, ay, az), (wx, wy, wz) = rows[i], (way*w for w in turns[i])
        u = (u[0]-wy*u[2]+wz*u[1], u[1]-wz*u[0]+wx*u[2], u[2]-wx*u[1]+wy*u[0])
        r = (r[0]-wy*r[2]+wz*r[1], r[1]-wz*r[0]+wx*r[2], r[2]-wx*r[1]+wy*r[0])
        size = math.sqrt(ax*ax+ay*ay+az*az) or 1.
        k = .02/seconds*max(0., 1-abs(size-1)/.5)
        u = unit(u[0]+k*(ax/size-u[0]), u[1]+k*(ay/size-u[1]), u[2]+k*(az/size-u[2]))
        d = r[0]*u[0]+r[1]*u[1]+r[2]*u[2]
        r = unit(r[0]-d*u[0], r[1]-d*u[1], r[2]-d*u[2])
        q = (u[1]*r[2]-u[2]*r[1], u[2]*r[0]-u[0]*r[2], u[0]*r[1]-u[1]*r[0])
        out[i] = (ax*u[0]+ay*u[1]+az*u[2], ax*r[0]+ay*r[1]+az*r[2], ax*q[0]+ay*q[1]+az*q[2])
    return s.t[:n:20], out


def forces(s):
    """Find sustained load and strong horizontal acceleration. Vibration cancels out in both.

    A horizontal push can be a launch, braking or a corner. The sensor alone cannot tell which,
    because it has no direction of travel.
    """
    t, parts = level(s)
    if len(t) < 100:
        return []
    out = []
    world = np.column_stack([average(parts[:, i], 20) for i in range(3)])
    load = np.linalg.norm(world, axis=1)
    side = np.column_stack([average(parts[:, i], 30) for i in (1, 2)])
    push = np.linalg.norm(side, axis=1)
    for kind, value, floor in (("g_force", load, SETTINGS["g_force"]), ("surge", push, SETTINGS["surge_g"])):
        value[:15] = value[-15:] = 0  # The average is incomplete at both ends of the file.
        rows = np.column_stack([t, value])
        for i in peaks(rows, value, floor, 3000):
            half = 1+(value[i]-1)/2 if kind == "g_force" else value[i]/2
            a = b = i
            while a and i-a < 100 and value[a-1] >= half:
                a -= 1
            while b+1 < len(value) and b-i < 100 and value[b+1] >= half:
                b += 1
            if b-a < 5:
                continue
            event = dict(kind=kind, start_ms=max(0, round(t[a])), end_ms=round(t[b]+20),
                         peak_ms=max(0, round(t[i])), peak_g=round(float(value[i]), 2),
                         score=round(float(value[i]/floor), 2))
            if kind == "surge":
                change = np.linalg.norm(parts[a:b+1, 1:].sum(axis=0))*.02*G
                event["speed_change_kmh"] = round(float(change*3.6), 1)
            out.append(event)
    return out


def detect(s):
    load = np.linalg.norm(s.accel, axis=1)
    rows = windows(s, load)
    events = [*jumps(s, load), *impacts(rows), *action(rows), *still(rows), *forces(s)]
    return sorted(events, key=lambda e: (e["start_ms"], e["kind"]))
