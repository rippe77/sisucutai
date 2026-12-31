"""Motion context for editing. All times use the source video clock."""
import math
from statistics import median
from typing import NamedTuple

import numpy as np

from .speed import G, STEP


class Lever(NamedTuple):
    arm: np.ndarray
    weights: np.ndarray
    fit: float


def _lever_model(arm, force, gyro, design, band):
    """Check the rigid-arm model on all windows, including rejected fits."""
    # The lever fit used for mount hints is intentionally left unchanged.
    # Check both angular acceleration and the centripetal term before
    # using the arm for translation. Gravity and slow travel are band limited.
    w2 = (gyro*gyro).sum(axis=1, keepdims=True)
    radial = gyro*(gyro@arm)[:, None]-arm*w2
    prediction = design.reshape(-1, 3, 3)@arm+band(radial)
    energy = (force**2).reshape(-1, 600).sum(1)
    residual = ((force-prediction)**2).reshape(-1, 600).sum(1)
    scores = np.where(energy >= 24., 1-residual/np.maximum(energy, .001), 0.)
    fit = float(np.median(scores))
    if fit < .65:
        return None
    # Taper out in quiet, inconsistent or non-rigid sections.
    return Lever(arm, np.clip((scores-.4)/.4, 0., 1.), fit)


def mount_estimate(s):
    return mount_model(s)[0]


def mount_model(s):
    """Fit tangential acceleration = angular acceleration cross effective lever.

    Reject quiet, single-axis and inconsistent windows. Translation, flex and
    head movements make the lever a cue, not a physical camera measurement.
    """
    n = len(s.t)//4000
    if n < 3:
        return None, None
    acc, gyro = (v[:n*4000].reshape(-1, 20, 3).mean(1, dtype=float) for v in (s.accel, s.gyro))

    def mean(v, m):
        sums = np.cumsum(np.pad(v, ((m+1, m), (0, 0)), mode="edge"), axis=0)
        return (sums[2*m+1:]-sums[:-2*m-1])/(2*m+1)

    def band(v):
        return mean(v, 2)-mean(v, 10)

    force = band(acc)*G
    x, y, z = band(np.gradient(gyro, .02, axis=0)).T
    zero = np.zeros_like(x)
    design = np.stack((zero, -z, y, z, zero, -x, -y, x, zero), 1)
    vectors, fits = [], []
    for mat, target in zip(design.reshape(n, -1, 3), force.reshape(n, -1)):
        if target@target < len(target)*.04:
            continue
        lever, _, _, singular = np.linalg.lstsq(mat, target, rcond=None)
        quality = 1-np.linalg.norm(mat@lever-target)**2/(target@target)
        if singular[-1] > .1*singular[0] and quality > .4:
            vectors.append(lever)
            fits.append(quality)
    if len(fits) < max(3, n*.35):
        return None, None
    arm = np.median(vectors, axis=0)
    length = np.linalg.norm(arm)
    error = np.median(np.linalg.norm(vectors-arm, axis=1))
    up = np.median(acc, axis=0)
    vertical = abs(arm@up)/max(length*np.linalg.norm(up), .001)
    if error > .32*length or not .07 < length < 1.3:
        return None, None
    # A pole held upright can resemble a backpack. Look for large changes
    # of attitude across two-second blocks before trusting the median pose.
    poses = acc.reshape(-1, 100, 3).mean(1)
    poses /= np.maximum(.001, np.linalg.norm(poses, axis=1, keepdims=True))
    centre = np.median(poses, axis=0)
    centre /= max(.001, np.linalg.norm(centre))
    spread = float(np.percentile(np.degrees(np.arccos(np.clip(poses@centre, -1, 1))), 90))
    hint = None
    if length < .2:
        hint = "chest"
    elif .28 < length < .46:
        hint = "helmet"
    elif length > .5 and median(fits) >= .65:
        if vertical >= .75 and spread <= (30 if vertical >= .88 else 20):
            hint = "backpack"
        elif vertical <= .65 or (vertical < .85 and spread >= 45):
            hint = "selfie"
    estimate = dict(hint=hint, pose_spread_deg=round(spread, 1), windows=len(fits),
                    effective_lever_m=round(float(length), 3), scatter_m=round(float(error), 3),
                    vertical_fraction=round(float(vertical), 2), fit=round(float(median(fits)), 2))
    lever = _lever_model(arm, force, gyro, design, band) if error <= .2*length else None
    return estimate, lever


def _yaw(world):
    """Signed yaw in degrees per bin about the locally averaged gravity axis."""
    acc, axes = world
    sums = np.cumsum(np.pad(acc, ((11, 10), (0, 0)), mode="edge"), axis=0)
    up = sums[21:]-sums[:-21]
    up /= np.maximum(np.linalg.norm(up, axis=1, keepdims=True), .001)
    rotation = axes[1:] @ axes[:-1].transpose(0, 2, 1)
    skew = rotation-rotation.transpose(0, 2, 1)
    sin = (skew[:, [2, 0, 1], [1, 2, 0]]*up[1:]).sum(1)
    cos = rotation.trace(axis1=1, axis2=2)-np.einsum("ni,nij,nj->n", up[1:], rotation, up[1:])
    degrees = np.degrees(np.arctan2(sin, cos))
    return np.convolve(np.pad(degrees, 2), [.125, .375, .375, .125], mode="valid")


def _curve_fit(yaw, xy, i, j):
    """Estimate speed from horizontal acceleration and yaw rate over an arc.

    For uniform travel, acceleration is tangential to the changing heading
    vector. A complex coefficient absorbs the unknown camera mounting angle.
    Include both shoulders and remove a constant gravity leakage term.
    """
    if j-i+1 < 5 or abs(yaw[i:j+1].sum()) < 23:
        return None
    lo, hi = max(0, i-3), min(len(yaw), j+4)
    rad = np.deg2rad(yaw[lo:hi])
    heading = rad.cumsum()-.5*rad
    curve = rad*(1000/STEP)*np.exp(1j*heading)
    accel = (xy[lo:hi, 0]+1j*xy[lo:hi, 1])*G

    def smooth(signal):
        return .25*(signal[:-2]+2*signal[1:-1]+signal[2:])

    x, y = smooth(curve), smooth(accel)
    x, y = x-x.mean(), y-y.mean()
    power, energy = np.vdot(x, x).real, np.vdot(y, y).real
    if power < .01*len(x) or energy < .1*len(y):
        return None
    coefficient = np.vdot(x, y)/power
    residual = y-coefficient*x
    quality = float(1-np.vdot(residual, residual).real/energy)
    v = float(abs(coefficient))
    if quality < .65 or not 2 <= v <= 30:
        return None
    return v, quality


def _turn_break(row):
    # A rejected flight can retain a validated heading. Keep the disruption
    # for speed, radius and stop estimates, which need reliable translation.
    return row["status"] == "stop" or (row.get("disrupted") and not row.get("heading_restored"))


def _arcs(rows, turns, world, xy):
    """Extend supported peaks only while gyro direction agrees."""
    yaw = _yaw(world)
    indices = [(e["peak_ms"]-rows[0]["t_ms"])//STEP for e in turns]
    bounds = [0]+[(a+b+1)//2 for a, b in zip(indices, indices[1:])]+[len(rows)]
    for e, k, lo, hi in zip(turns, indices, bounds, bounds[1:]):
        sign = 1 if e["direction"] == "left" else -1

        def valid(i):
            return yaw[i]*sign > .65 and not _turn_break(rows[i])

        i = j = k
        if not valid(k):
            continue
        while i > max(k-15, lo) and valid(i-1):
            i -= 1
        while j+1 < min(k+16, hi) and valid(j+1):
            j += 1
        angle = float(yaw[i:j+1].sum())
        if j-i < 2 or not 12 <= abs(angle) <= 165:
            continue
        duration = (j-i+1)*STEP
        e.update(start_ms=rows[i]["t_ms"]-STEP//2, end_ms=rows[j]["t_ms"]+STEP//2,
                 duration_ms=duration, arc_deg=round(angle, 1),
                 turn_rate_deg_s=round(abs(angle)*1000/duration, 1))
        for key, part in (("before_kmh", rows[max(0, i-3):i]), ("after_kmh", rows[j+1:j+4])):
            speeds = [r["imu_kmh"] for r in part if r["imu_kmh"] is not None and not r.get("disrupted")]
            if len(speeds) >= 2:
                e[key] = round(median(speeds), 1)
        if "before_kmh" in e and "after_kmh" in e:
            e["speed_delta_kmh"] = round(e["after_kmh"]-e["before_kmh"], 1)
        span = rows[i:j+1]
        if any(r.get("disrupted") for r in span):
            continue
        if all(r["imu_kmh"] and r["imu_kmh"] >= max(6, 4*r["imu_error_kmh"]) for r in span):
            v = median(r["imu_kmh"] for r in span)/3.6
            source = "trace"
        else:
            window = rows[max(0, i-3):j+4]
            if any(r.get("disrupted") or r["status"] == "stop" or
                   abs(r.get("delta_1s_kmh", 0)) > 8 for r in window):
                continue
            fit = _curve_fit(yaw, xy, i, j)
            if not fit:
                continue
            v, quality = fit
            source = "yaw_accel"
        radius = v*duration/1000/abs(math.radians(angle))
        lateral = v*v/(radius*G)
        observed = median(max(.01, r["horizontal_g"]) for r in span)
        if .02 < lateral < 2 and .4 <= lateral/observed <= 2.5:
            e.update(radius_m=round(radius, 1), lateral_g=round(lateral, 2), radius_source=source)
            if source == "yaw_accel":
                e.update(arc_fit=round(quality, 3), arc_kmh=round(3.6*v, 1))


def _spray(rows, turns):
    """Require motion evidence near the visual change. Merge neighbouring dips."""
    found = []
    for i, row in enumerate(rows):
        drop = row.get("contrast_drop", row.get("partial_contrast_drop"))
        if drop is None or row["status"] == "stop" or row.get("pole_swing"):
            continue
        t = row["t_ms"]
        near = [e for e in turns if e["start_ms"]-400 <= t < e["end_ms"]+400]
        if not near and max(r["horizontal_g"] for r in rows[max(0, i-2):i+3]) < .22:
            continue
        for e in near:
            e["spray_candidate"] = True
        if not found or found[-1]["end_ms"] < t-500:
            found.append(dict(kind="spray", start_ms=t-STEP//2, score=0.))
        e = found[-1]
        e["end_ms"] = t+STEP//2
        if drop > e["score"]:
            e.update(peak_ms=t, score=drop, brightness_gain=row["brightness_gain"])
            if "partial_contrast_drop" in row:
                e["partial"] = True
            else:
                e.pop("partial", None)
    return found


def _sequences(rows, turns):
    groups = []
    for turn in turns:
        if groups:
            prev = groups[-1][-1]
            a, b = ((e["peak_ms"]-rows[0]["t_ms"])//STEP for e in (prev, turn))
            if (turn["direction"] != prev["direction"] and 600 <= (b-a)*STEP <= 6000
                    and not any(_turn_break(r) or r["phase"] == "possible_fall"
                                for r in rows[a:b+1])):
                groups[-1].append(turn)
                continue
        groups.append([turn])
    return [dict(kind="turn_series", start_ms=g[0]["start_ms"], end_ms=g[-1]["end_ms"],
                 turn_count=len(g), spray_count=sum(bool(e.get("spray_candidate")) for e in g),
                 peak_ms=max(g, key=lambda e: e["score"])["peak_ms"],
                 score=round(sum(e["score"] for e in g), 2)) for g in groups if len(g) >= 3]


def _phases(rows, events):
    """Decode sustained travel with hysteresis. Short events override the base state."""
    origin = rows[0]["t_ms"]-STEP//2
    state = "unknown"
    start = 0
    for i, row in enumerate(rows):
        v = row["imu_kmh"]
        if row["status"] == "stop":
            state = "stationary"
        elif v is None:
            state = "unknown"
        elif state == "stationary" and v > 1:
            state = "starting"
            start = i
        elif state == "starting":
            if v >= 10 or i-start >= 5:
                state = "riding" if v >= 4 else "unknown"
        elif state != "stationary":
            state = "riding" if v >= (3 if state == "riding" else 6) else "unknown"
        row["phase"] = state
    for kind, label in (("turn", "turning"), ("braking_turn", "braking"), ("jump", "jump"),
                        ("impact", "impact"), ("fall", "possible_fall")):
        for e in events:
            if kind == "fall":
                if not e.get("fall_candidate"):
                    continue
                a = e.get("fall_ms", e["peak_ms"])
                b = a+1000
            elif e["kind"] != kind:
                continue
            elif kind == "jump" and not e.get("jump_supported"):
                continue
            elif kind == "impact":
                a, b = e["peak_ms"], e["peak_ms"]+1
            else:
                a, b = e["start_ms"], e["end_ms"]
            for row in rows[max(0, (a-origin)//STEP):max(0, (b-origin+STEP-1)//STEP)]:
                if label in ("impact", "possible_fall") or row["status"] != "stop":
                    row["phase"] = label


def intervals(rows, lo, hi):
    out = []
    for r in rows:
        phase = r.get("phase", "unknown")
        start = max(lo, r["t_ms"]-STEP//2)
        if not out or out[-1]["phase"] != phase or out[-1]["end_ms"] != start:
            out.append(dict(phase=phase, start_ms=start))
        out[-1]["end_ms"] = min(hi, r["t_ms"]+STEP//2)
    return out


def describe(s, rows, events, world, levelled, mount, *, estimate=None):
    if not rows:
        return
    if mount == "unknown" and estimate:
        rows[0]["mount_estimate"] = estimate
    parts = levelled[1][:10*len(rows), 1:].reshape(-1, 10, 2)
    xy = parts.mean(1)
    for r, g in zip(rows, np.linalg.norm(xy, axis=1)):
        r["horizontal_g"] = round(float(g), 3)
    turns = sorted((e for e in events if e["kind"] == "turn"), key=lambda e: e["peak_ms"])
    if turns:
        _arcs(rows, turns, world, xy)
    _phases(rows, events)
    events.extend(_spray(rows, turns))
    events.extend(_sequences(rows, turns))
