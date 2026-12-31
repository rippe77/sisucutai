"""Local estimates of jumps, impacts, g-force, speed changes and still spans from the motion sensor.

A reader returns 1 kHz samples on the video clock. The detectors know nothing about the camera.
To support another camera, write a reader that returns Samples and add it to READERS.
"""
from dataclasses import dataclass
import math
from pathlib import Path
import struct

import numpy as np

from . import gpmf, maneuvers, riding, speed
from .core import require

VERSION = "13"
# Saved with every result. Change the version or a threshold and the next import computes a new result.
SETTINGS = dict(recovery_ms=30000, adaptive_quiet_g=.16, adaptive_quiet_rad_s=.55, aftermath_ms=4500,
                drop_tilt_deg=50, soft_approach_kmh=10, free_fall_g=.5, min_air_ms=180,
                merge_ms=60, impact_shake_g=1.5, tumble_deg=180,
                action_energy=.25, still_rad_s=.08, still_ms=4000, g_force=1.8, surge_g=.6,
                fall_tilt_deg=60, fall_turn_deg=150, soft_shake_g=.9, soft_tilt_deg=75,
                landing_g=1.5, low_fraction=.75, gyro_step_noise=.0005, tilt_noise=.1,
                quiet_tilt_noise=.004, quiet_load_g=.04, recovery_fraction=.35,
                braking_kmh=6., carry_fraction=.65, **speed.SETTINGS, **maneuvers.SETTINGS)
RATE = 1000
STEP_MS = 100
WINDOW_MS = 2000
G = speed.G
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
        landing = b + int(np.argmax(low[b:b+500]))
        fraction = float(np.mean(low[a:b] < SETTINGS["free_fall_g"]))
        supported = fraction >= SETTINGS["low_fraction"] and low[landing] >= SETTINGS["landing_g"]
        out.append(dict(kind="jump", start_ms=round(s.t[a]), end_ms=round(s.t[b-1]), air_s=round(air, 2),
                        rise_m=round(G*air**2/8, 2), drop_m=round(G*air**2/2, 2),
                        landing_g=round(float(low[landing]), 1), landing_ms=round(s.t[landing]),
                        low_fraction=round(fraction, 2), landing_supported=bool(supported), lowest_g=round(floor, 2),
                        turn_deg=round(math.degrees(turn)),
                        score=round((b-a)/SETTINGS["min_air_ms"]*(1 if floor < .3 else .8), 2)))
    return out


def windows(s, load):
    """Two-second windows at 100 ms steps. Accumulate in double precision."""
    rate = np.linalg.norm(s.gyro, axis=1)
    sway = average(load, 250)
    length = min(len(load), WINDOW_MS)
    starts = np.arange(0, len(load)-length+1, STEP_MS)

    def mean(values):
        sums = np.cumsum(np.r_[0, values], dtype=np.float64)
        return (sums[starts+length]-sums[starts])/length

    return np.column_stack((s.t[starts], np.sqrt(mean((load-1)**2)), mean(rate),
                            np.sqrt(np.maximum(0, mean(sway**2)-mean(sway)**2))))


def peaks(rows, score, floor, gap):
    """Keep the strongest separate windows, best first."""
    kept = []
    for i in np.argsort(-score, kind="stable"):
        if score[i] < floor:
            break
        if all(abs(rows[i, 0]-rows[j, 0]) >= gap for j in kept):
            kept.append(i)
    return kept


def impacts(s, load, rows, forces_found):
    """Keep hard shocks. Look for falls with simultaneous rotation and a change of apparent vertical.

    Compare 1.2 s averages either side of the central 1.4 s. This avoids counting a
    fast pan or back-and-forth shake as a posture change. Acceleration and pole
    movement can still bias the estimate. Never infer the rider's rotation.
    """
    hard = rows[:, 1] >= SETTINGS["impact_shake_g"]
    turns = np.degrees(rows[:, 2]*min(len(load), WINDOW_MS)/RATE)
    tilt = np.zeros(len(rows))
    falling = np.zeros(len(rows), dtype=bool)
    for i in np.flatnonzero(rows[:, 1] >= SETTINGS["soft_shake_g"]):
        center = int(i)*STEP_MS + WINDOW_MS//2
        if center < 1900 or center+1900 > len(load):
            continue
        before = s.accel[center-1900:center-700].mean(axis=0)
        after = s.accel[center+700:center+1900].mean(axis=0)
        norms = np.linalg.norm(before), np.linalg.norm(after)
        if min(norms) < .3:
            continue
        tilt[i] = math.degrees(math.acos(np.clip(before @ after / math.prod(norms), -1, 1)))
        if hard[i]:
            falling[i] = turns[i] >= SETTINGS["fall_turn_deg"] and tilt[i] >= SETTINGS["fall_tilt_deg"]
        else:
            falling[i] = turns[i] >= SETTINGS["tumble_deg"] and tilt[i] >= SETTINGS["soft_tilt_deg"]

    # Merge overlapping two-second windows, including brief dips below threshold.
    groups = []
    for i in np.flatnonzero(hard | falling).tolist():
        if groups and (i-groups[-1][-1])*STEP_MS <= WINDOW_MS:
            groups[-1].append(i)
        else:
            groups.append([i])
    out = []
    for indices in groups:
        part = rows[indices]
        turn = float(turns[indices].max())
        first = indices[0]*STEP_MS
        last = min(len(load), indices[-1]*STEP_MS+WINDOW_MS)
        peak = first + int(np.argmax(average(load[first:last], 40)))
        # A camera set down abruptly can also turn through a large angle. Preserve
        # the impact and flag the quiet aftermath for review.
        q = indices[-1]+WINDOW_MS//STEP_MS
        settled = bool(q < len(rows) and rows[q, 1] < .08 and rows[q, 2] < SETTINGS["still_rad_s"])
        # A soft hit or a camera coming to complete rest needs a sustained
        # compression as well. A short pole swing alone can mimic both signals.
        compression = any(e["kind"] == "g_force" and s.t[first] <= e["peak_ms"] <= s.t[last-1]
                          for e in forces_found)
        strong = bool(hard[indices].any())
        fall = bool(falling[indices].any() and (compression or (strong and not settled)))
        if not (strong or fall):
            continue
        out.append(dict(kind="impact", start_ms=round(s.t[first]), end_ms=round(s.t[last-1])+1,
                        peak_ms=round(s.t[peak]), tilt_deg=round(float(tilt[indices].max())),
                        fall_candidate=fall, settled=settled, compression=compression,
                        shake_g=round(float(part[:, 1].max()), 2), peak_g=round(float(load[first:last].max()), 1),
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


def level(s):
    """Separate gravity from movement at 50 Hz.

    The gyroscope carries the vertical direction and one horizontal reference through turns of the
    camera. Use a scalar Kalman gain for the direction correction, assuming the
    same uncertainty on both tilt axes. An accelerometer gives a much better
    reference in quiet spans than in a turn. It gives none in free fall.
    Return the times, the vertical load and two horizontal components in a frame that does not turn.
    """
    n = len(s.t)//20*20
    accel, gyro = (v[:n].reshape(-1, 20, 3).mean(axis=1) for v in (s.accel, s.gyro))
    out = np.empty((len(accel), 3))
    if not len(out):
        return s.t[:0], out
    quiet = ((average(np.linalg.norm(gyro, axis=1), 30) < SETTINGS["still_rad_s"]) &
             (average((np.linalg.norm(accel, axis=1)-1)**2, 30) < SETTINGS["quiet_load_g"]**2))
    variance = SETTINGS["tilt_noise"]**2
    process = SETTINGS["gyro_step_noise"]**2
    noise = np.where(quiet, SETTINGS["quiet_tilt_noise"]**2, SETTINGS["tilt_noise"]**2).tolist()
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
        size = math.sqrt(ax*ax+ay*ay+az*az)
        variance += process
        trust = max(0., 1-abs(size-1)/.5)
        gain = trust*variance / (noise[i]+trust*variance)
        variance *= 1-gain
        size = size or 1.  # Zero load has zero gain and no measured direction.
        u = unit(u[0]+gain*(ax/size-u[0]), u[1]+gain*(ay/size-u[1]), u[2]+gain*(az/size-u[2]))
        d = r[0]*u[0]+r[1]*u[1]+r[2]*u[2]
        r = unit(r[0]-d*u[0], r[1]-d*u[1], r[2]-d*u[2])
        q = (u[1]*r[2]-u[2]*r[1], u[2]*r[0]-u[0]*r[2], u[0]*r[1]-u[1]*r[0])
        out[i] = (ax*u[0]+ay*u[1]+az*u[2], ax*r[0]+ay*r[1]+az*r[2], ax*q[0]+ay*q[1]+az*q[2])
    return s.t[:n:20], out


def forces(s, levelled=None):
    """Find sustained load and strong horizontal acceleration. Vibration cancels out in both.

    A horizontal push can be a launch, braking or a corner. The sensor alone cannot tell which,
    because it has no direction of travel.
    """
    t, parts = levelled if levelled is not None else level(s)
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


def _speed_context(event, series, before, after):
    """Compare like measurements on either side. Never turn vector change into speed loss."""
    pre = [r for r in series if before-1400 <= r["t_ms"] < before-200]
    post = [r for r in series if after+200 <= r["t_ms"] < after+1400]
    for key in ("flow_per_s", "imu_kmh"):
        sides = [[r[key]*(r.get("height_ratio", 1.) if key == "flow_per_s" else 1.)
                  for r in group if r.get(key) is not None and not r.get("pole_swing")
                  and not (key == "flow_per_s" and r.get("height_uncertain"))] for group in (pre, post)]
        if min(map(len, sides)) < 4:
            continue
        x, y = (float(np.median(v)) for v in sides)
        optical = key == "flow_per_s"
        unit = "flow_per_s" if optical else "kmh"
        event["before_"+unit] = round(x, 2)
        event["after_"+unit] = round(y, 2)
        if not optical:
            event["speed_delta_kmh"] = round(y-x, 1)
            errors = [float(np.median([r.get("imu_error_kmh", 0) for r in group if r[key] is not None and not r.get("pole_swing")]))
                      for group in (pre, post)]
            event["delta_error_kmh"] = round(sum(errors), 1)
            if sum(errors) > .5*x:
                continue
        if x < (1. if optical else SETTINGS["braking_kmh"]):
            continue
        if y >= x*SETTINGS["carry_fraction"]:
            return "carried"
        if y <= .5*x and (optical or x-y >= SETTINGS["braking_kmh"]):
            return "slowed"
    return "unknown"


def _fall_sequences(s, load, series, hits, pole, levelled=None):
    """Find a lasting change of posture followed by quiet, even without a hard hit."""
    n = len(series)
    if n < 20:
        return
    step = speed.STEP
    def bins(x):
        return x[:n*step].reshape(n, step, -1).mean(1)
    def mean(x, width):
        sums = np.cumsum(np.vstack((np.zeros((1, x.shape[1])), x)), axis=0)
        return (sums[width:]-sums[:-width])/width

    rate = bins(np.linalg.norm(s.gyro, axis=1))
    shake = bins((load-1)**2)
    pose = mean(bins(s.accel), 5)
    norms = np.linalg.norm(pose, axis=1)
    pose /= np.maximum(.01, norms[:, None])
    # One second of posture on each side, separated by one second of motion.
    dot = (pose[:-10]*pose[10:]).sum(1)
    tilt = np.degrees(np.arccos(np.clip(dot, -1., 1.)))
    turn = np.degrees(mean(rate, 10)[2:2+len(dot), 0]*2)
    # Adapt to the quieter parts of this recording, within physical limits.
    quiet_rate, quiet_load = SETTINGS["adaptive_quiet_rad_s"], SETTINGS["adaptive_quiet_g"]
    if n >= 100:
        quiet_rate = float(np.clip(np.percentile(rate, 25)*2, .4, .65))
        quiet_load = float(np.clip(np.percentile(np.sqrt(shake), 25)*2, .12, .18))
    rotation, energy = mean(rate, 5)[:, 0], mean(shake, 5)[:, 0]
    quiet = (rotation < quiet_rate) & (energy < quiet_load**2)
    # Keep borderline cases searchable when a quiet recording tightens
    # either threshold. They still need the same braking and pose evidence.
    marginal = ((rotation < SETTINGS["adaptive_quiet_rad_s"]) &
                (energy < SETTINGS["adaptive_quiet_g"]**2))
    possible = ((tilt >= SETTINGS["drop_tilt_deg"]) & (turn >= 120) &
                (norms[:-10] > .6) & (norms[10:] > .6))
    candidates = []
    for lo, hi in runs(possible):
        i = lo+int(np.argmax((tilt*turn)[lo:hi]))
        j = i+7
        rest = np.flatnonzero(quiet[j+3:j+13])
        if not len(rest):
            rest = np.flatnonzero(marginal[j+3:j+13])
            if not len(rest):
                continue
        ms = series[j]["t_ms"]
        q = j+3+int(rest[0])
        candidates.append((float(tilt[i]*turn[i]), ms, q, i, j))
    for _, ms, q, i, j in sorted(candidates, reverse=True):
        calm = series[q]["t_ms"]
        nearest = min(hits, key=lambda h: abs(ms-h["peak_ms"]), default=None)
        gap = ms-nearest["peak_ms"] if nearest else None
        if nearest and -2000 <= gap <= SETTINGS["aftermath_ms"]:
            if (gap >= 1600 and tilt[i] >= 65 and not pole and not nearest.get("soft_fall")
                    and not nearest.get("fall_ms")):
                nearest.update(fall_ms=ms, quiet_after_ms=calm, aftermath_tilt_deg=round(float(tilt[i])),
                               aftermath_turn_deg=round(float(turn[i])))
                nearest["end_ms"] = max(nearest["end_ms"], ms+1000)
                nearest["fall_candidate"] = True
            continue
        # A quiet ending alone is also common when putting a camera down.
        # Require travel and corroborated braking through the change of posture.
        evidence = {}
        trend = _speed_context(evidence, series, ms-800, ms+900)
        if trend == "unknown" and not pole and levelled is not None:
            evidence["peak_ms"] = ms
            trend = maneuvers.impact(evidence, levelled, series, trend, pole)
        if trend != "slowed" or evidence.get("before_flow_per_s", 1.) < 1.:
            continue
        # Picking up or lowering a pole at walking pace can produce a
        # plausible short integral. Require a faster approach without flow.
        if evidence.get("braking_before_kmh", evidence.get("before_kmh", np.inf)) < SETTINGS["soft_approach_kmh"]:
            continue
        stopped = any(r["status"] == "stop" for r in series[j+4:j+21])
        if not stopped and "after_flow_per_s" not in evidence:
            continue
        if pole and (tilt[i] < 80 or not stopped or "after_flow_per_s" not in evidence):
            continue
        if any(r["status"] == "stop" for r in series[max(0, j-12):j-5]):
            continue
        a, b = max(0, j-10)*step, (j+5)*step
        rms = float(np.sqrt(shake[j-5:j+5].mean()))
        peak = a+int(np.argmax(average(load[a:b], 40)))
        hits.append(dict(kind="impact", start_ms=round(s.t[a]), end_ms=ms+1000, peak_ms=round(s.t[peak]),
                         fall_ms=ms, quiet_after_ms=calm, soft_fall=True, stopped_after=stopped,
                         marginal_quiet=not quiet[q],
                         fall_candidate=True, compression=False, settled=False, tumble=bool(turn[i] >= 180),
                         tilt_deg=round(float(tilt[i])), turn_deg=round(float(turn[i])),
                         shake_g=round(rms, 2), peak_g=round(float(load[a:b].max()), 1),
                         score=round(rms+float(turn[i])/360, 2)))


def _recovery(s, series, hits, pole):
    """Report a possible return to the approach pose, independently of resuming travel."""
    if pole or not series:
        return
    step = speed.STEP
    bins = s.accel[:len(series)*step].reshape(-1, step, 3).mean(1)
    times = np.array([r["t_ms"] for r in series])
    for h in hits:
        if not h["fall_candidate"]:
            continue
        peak = h["peak_ms"]
        drop = h.get("fall_ms", peak)
        limit = min([drop+SETTINGS["recovery_ms"]] +
                    [other["peak_ms"] for other in hits if other["peak_ms"] > drop])
        before = bins[(times >= peak-2400) & (times < peak-800)]
        if len(before) < 5:
            continue
        up = np.median(before, axis=0)
        if np.linalg.norm(up) < .6:
            continue
        up /= np.linalg.norm(up)
        down = restored = 0
        for i in np.flatnonzero((times >= drop) & (times < limit)):
            pose = bins[i]
            norm = np.linalg.norm(pose)
            alignment = pose@up/max(norm, .01)
            if "down_pose_ms" not in h:
                down = down+1 if .65 < norm < 1.4 and alignment < .55 else 0
                if down >= 5:
                    h["down_pose_ms"] = int(times[i-4])
                continue
            if "pose_return_ms" not in h:
                restored = restored+1 if .65 < norm < 1.4 and alignment > .86 else 0
                if restored >= 5:
                    h["pose_return_ms"] = int(times[i-4])
                continue
            if times[i] < h["pose_return_ms"]+1600:
                continue
            span = series[i-7:i+1]
            if all(r.get("flow_supported") and r["flow_per_s"] >= 1. and
                   not r.get("height_uncertain") and not r.get("disrupted") for r in span):
                h["travel_after_ms"] = span[0]["t_ms"]
                break


def _jump_loads(air, load, origin):
    """Magnitude impulses tolerate temporary attitude drift, but include lateral forces."""
    for event in air:
        a, b = event["start_ms"]-origin, event["end_ms"]+1-origin
        if a < 500 or b+450 > len(load):
            continue
        for name, window in (("launch", load[a-500:a][::-1]), ("landing", load[b:b+450])):
            impulse = np.max(np.cumsum(window-1., dtype=float), initial=0)*G/RATE
            event[name+"_load_m_s"] = round(float(impulse), 2)


def _jump_trend(jump, series, hits):
    start, end = jump["start_ms"], jump["landing_ms"]
    trend = _speed_context(jump, series, start, end)
    if trend != "unknown" or any(h["start_ms"] < end+3000 and h["end_ms"] > start-3000 for h in hits):
        return trend
    # Search a wider window for texture. Only infer continued travel, since a
    # delayed slowdown may have nothing to do with the landing.
    sides = []
    for lo, hi in ((start-3000, start-200), (end+200, end+3000)):
        rows = [r for r in series if lo <= r["t_ms"] < hi]
        if any(r["status"] == "stop" or r.get("pole_swing") for r in rows):
            return trend
        flow = [r["flow_per_s"]*r.get("height_ratio", 1.) for r in rows
                if "flow_per_s" in r and not r.get("height_uncertain") and not r.get("disrupted")]
        if len(flow) < 4:
            return trend
        centre = float(np.median(flow))
        if centre < .8 or np.median(np.abs(np.array(flow)-centre)) > .3*centre:
            return trend
        sides.append(centre)
    if sides[0] >= 1. and SETTINGS["carry_fraction"] <= sides[1]/sides[0] <= 1.6:
        jump.update(before_flow_per_s=round(sides[0], 2), after_flow_per_s=round(sides[1], 2),
                    flow_window_ms=3000)
        return "carried"
    return trend


def _pole_swing(jump, series):
    """Flag sustained rotation from apparent takeoff through landing on a known pole."""
    start, landing = jump["start_ms"], jump["landing_ms"]
    half = speed.STEP//2
    span = [r for r in series if r["t_ms"]+half > start and r["t_ms"]-half <= landing]
    if (len(span) < 2 or span[0]["t_ms"]-half > start or span[-1]["t_ms"]+half <= landing
            or any(b["t_ms"]-a["t_ms"] != speed.STEP for a, b in zip(span, span[1:]))
            or not all(r.get("pole_swing") for r in span)):
        return
    jump["pole_swing"] = True
    # A speed carried through a gap can look slow throughout a descent.
    # Only use a short integration anchored at a stop to weaken support.
    if jump["speed_trend"] == "unknown" and all(
            r["status"] == "short" and r["imu_kmh"] is not None and r["imu_kmh"] < SETTINGS["coast_kmh"]
            for r in span):
        jump["possible_handling"] = True


def _classify(levelled, air, hits, series, surroundings=None, *, pole=False):
    t, parts = levelled
    for h in hits:
        peak = h["peak_ms"]
        drop = h.get("fall_ms", peak)
        before, after = (drop-800, drop+900) if "fall_ms" in h else (peak-500, peak+800)
        trend = _speed_context(h, series, before, after)
        if surroundings and trend == "unknown" and h["fall_candidate"]:
            scene = surroundings(h)
            if scene is not None:
                before, after = scene
                h.update(scene_before_px=before, scene_after_px=after)
                if before >= 2. and after <= before*.35:
                    trend = "scene_slowed"
                elif before >= 2. and after >= before*.8:
                    trend = "scene_carried"
        trend = maneuvers.impact(h, levelled, series, trend, pole)
        h["speed_trend"] = trend
        x, y = np.searchsorted(t, [peak-750, peak+750])
        if y-x >= 74:
            h["horizontal_dv_kmh"] = round(float(np.linalg.norm(parts[x:y, 1:].sum(0))*.02*G*3.6), 1)
        # A substantial loss of speed can support a borderline change of posture.
        # Continued travel weakens the same evidence. Keep every impact searchable.
        if (trend == "slowed" and h["compression"] and h["tumble"] and h["tilt_deg"] >= 45):
            h["fall_candidate"] = True
        elif trend in ("carried", "scene_carried") and h["tilt_deg"] < SETTINGS["soft_tilt_deg"]:
            h["fall_candidate"] = False
        if h["fall_candidate"]:
            # Picking up a stationary camera can mimic a tumble. The stop
            # detector masks the bin just before the impact window.
            end = h.get("start_ms", peak)-speed.STEP
            approach = [r for r in series if end-SETTINGS["stop_ms"] <= r["t_ms"] < end]
            h["stopped_before"] = (len(approach)*speed.STEP >= SETTINGS["stop_ms"]
                                   and all(r["status"] == "stop" for r in approach))
            weak = (h.get("marginal_quiet") or (pole and trend not in ("slowed", "scene_slowed")) or trend in ("carried", "scene_carried") or h["settled"] or
                    (h["stopped_before"] and trend == "unknown") or
                    (not h.get("rapid_braking") and h.get("horizontal_dv_kmh", 10) < 5 and h["tilt_deg"] < 90))
            h["fall_support"] = ("weak" if weak else "strong" if trend in ("slowed", "scene_slowed")
                                 else "possible")
    for jump in air:
        start, end = jump["start_ms"], jump["end_ms"]
        jump["speed_trend"] = _jump_trend(jump, series, hits)
        maneuvers.flight(jump, levelled, series, hits, pole)
        # Downward velocity gained in flight and regained upward on landing,
        # along the gravity axis. A single high-g spike may have little impulse.
        x, y, z = np.searchsorted(t, [start, end, end+650])
        if y > x and z-y >= 25:
            down = float((1-parts[x:y, 0]).sum()*.02*G)
            up = float(np.max(np.cumsum(parts[y:z, 0]-1), initial=0)*.02*G)
            jump.update(air_dv_m_s=round(down, 2), recovery_m_s=round(up, 2))
            jump["recovery_supported"] = bool(down > 0 and up >= SETTINGS["recovery_fraction"]*down)
        jump["near_fall"] = any(h["fall_candidate"] and h["start_ms"] <= jump["landing_ms"] < h["end_ms"]
                                for h in hits)
        # A substantial launch and landing can corroborate borderline
        # vertical recovery. A swinging selfie stick can mimic both impulses.
        down = jump.get("air_dv_m_s", 0)
        paired = (not pole and not jump.get("recovery_supported") and down >= 2.
                  and jump.get("recovery_m_s", 0) >= .28*down
                  and jump.get("launch_load_m_s", 0) >= .45*down
                  and jump.get("landing_load_m_s", 0) >= .35*down
                  and jump.get("turn_deg", 360) <= 35)
        jump["paired_impulses"] = paired
        # A swinging camera can unload and recover even while its wearer
        # is walking. Preserve the measured impulses and searchable event.
        if pole:
            _pole_swing(jump, series)
        jump["jump_supported"] = (jump["landing_supported"] and not jump["near_fall"]
                                  and (jump.get("recovery_supported", False) or paired)
                                  and jump["speed_trend"] != "slowed" and not jump.get("possible_handling"))


def analyze(s, duration_ms=None, *, optical=None, surroundings=None, mount="unknown"):
    # Some camera trailers run several seconds beyond the final usable picture.
    start, stop = np.searchsorted(s.t, [0, duration_ms if duration_ms is not None else np.inf])
    if start == stop:
        return [], []
    s = Samples(s.source, s.t[start:stop], s.accel[start:stop], s.gyro[start:stop])
    load = np.linalg.norm(s.accel, axis=1)
    rows = windows(s, load)
    levelled = level(s)
    forces_found = forces(s, levelled)
    hits = impacts(s, load, rows, forces_found)
    air = jumps(s, load)
    pole = mount == "selfie"
    estimate, lever = None, None
    if mount in ("unknown", "selfie", "helmet", "backpack"):
        estimate, lever = riding.mount_model(s)
    world, swing = speed.kinematics(s, lever) if len(s.t) >= speed.STEP else (None, None)
    pending = {}
    series = speed.estimate(s, load, air, hits, optical, pole=pole, world=world, swing=swing,
                            pending_headings=pending)
    if lever is not None:
        series[0]["lever_model"] = dict(arm_m=np.round(lever.arm, 4).tolist(), fit=round(lever.fit, 3))
    _fall_sequences(s, load, series, hits, pole, levelled)
    for event in forces_found:
        if event["kind"] == "surge":
            event["impact_overlap"] = any(h["start_ms"] < event["end_ms"] and event["start_ms"] < h["end_ms"]
                                          for h in hits)
    _jump_loads(air, load, round(s.t[0]))
    _classify(levelled, air, hits, series, surroundings, pole=pole)
    speed.resolve_headings(series, pending, air, hits)
    _recovery(s, series, hits, pole)
    coarse = rows[::500//STEP_MS]
    events = [*air, *hits, *action(coarse), *still(coarse), *forces_found, *speed.turns(series)]
    if world is not None and not pole:
        events.extend(maneuvers.braking_turns(series, world, levelled, air+hits))
    riding.describe(s, series, events, world, levelled, mount, estimate=estimate)
    for event in events:
        event["end_ms"] = min(event["end_ms"], round(s.t[-1])+1)
    return sorted(events, key=lambda e: (e["start_ms"], e["kind"])), series


def detect(s, duration_ms=None):
    return analyze(s, duration_ms)[0]
