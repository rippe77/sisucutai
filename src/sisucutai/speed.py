"""Inertial speed, uncertainty and turns on the video clock."""
from collections import Counter, defaultdict
import math
from statistics import median
from typing import NamedTuple

import numpy as np

from .core import ScoutError, require

STEP = 200
G = 9.80665
SETTINGS = dict(gap_ms=4000, anchored_gap_ms=6000, forecast_ms=6000, speed_step_ms=STEP, stop_rms_g=.07, stop_rad_s=.25, stop_ms=1600, stop_step_g=.09,
                bias_pair_ms=3000, max_bias_deg_s=2., coast_kmh=6., max_drift_ms=12000,
                reliable_ms=6000, flow_stop=.18, flow_support_ms=1600, turn_min_deg=15)


class Swing(NamedTuple):
    acceleration_g: np.ndarray
    velocity_kmh: np.ndarray
    gain: np.ndarray


def _swing(lever, rotations, gyro, n, size):
    """Rotational velocity and its change in the common inertial frame.

    d(R (omega x r))/dt includes both angular acceleration x r and
    omega x (omega x r). Differences at bin faces avoid differentiating
    noisy gyro samples and keep integrated corrections bounded.
    """
    count = n*size
    velocity = np.einsum("nij,nj->ni", rotations[:count], np.cross(gyro[:count], lever.arm))
    boundaries = np.arange(n+1)*size
    # Average 50 ms around each face. Use the actual one-sided edge samples.
    sums = np.vstack((np.zeros(3), velocity.cumsum(axis=0)))
    left, right = np.maximum(0, boundaries-5), np.minimum(count, boundaries+5)
    faces = (sums[right]-sums[left])/(right-left)[:, None]
    centres = (np.arange(len(lever.weights))+.5)*4000
    gain = np.interp(np.arange(n+1)*STEP, centres, lever.weights)
    faces *= gain[:, None]
    correction = np.diff(faces, axis=0)*(1000/(STEP*G))
    # Keep a speed scale for weighting scalar image flow. Direction of
    # travel relative to the pole is unknown, so never subtract magnitudes.
    swing = velocity.reshape(n, size, 3).mean(1)*3.6
    return Swing(correction, swing, .5*(gain[:-1]+gain[1:]))


def _world(s):
    return kinematics(s, None)[0]


def kinematics(s, lever):
    """Integrate gyro rotations between 5 ms sample centres, retaining sustained acceleration.

    Use a parallel prefix product of Rodrigues rotations. The resulting frame has
    arbitrary tilt. Each quiet interval supplies its own gravity reference below.
    """
    n = len(s.t)//5
    a, w = (v[:n*5].reshape(n, 5, 3).mean(axis=1, dtype=float) for v in (s.accel, s.gyro))
    v = np.zeros_like(w)
    v[1:] = (w[1:]+w[:-1])*.0025
    x, y, z = v.T
    zero = np.zeros(n)
    k = np.stack([zero, -z, y, z, zero, -x, -y, x, zero], axis=1).reshape(n, 3, 3)
    angle = np.linalg.norm(v, axis=1)[:, None, None]/np.pi
    rotations = np.eye(3)+np.sinc(angle)*k+.5*np.sinc(angle*.5)**2*(k@k)
    width = 1
    while width < n:
        groups, tail = divmod(n, 2*width)
        if groups:
            block = rotations[:n-tail].reshape(groups, 2*width, 3, 3)
            block[:, width:] = block[:, width-1:width] @ block[:, width:]
        if tail > width:
            j = n-tail+width
            rotations[j:] = rotations[j-1] @ rotations[j:]
        width *= 2
    n = len(s.t)//STEP
    size = STEP//5
    world = (rotations @ a[:, :, None])[:, :, 0]
    raw = (world[:n*size].reshape(n, size, 3).mean(axis=1),
           rotations[:n*size].reshape(n, size, 3, 3).mean(axis=1))
    return raw, _swing(lever, rotations, w, n, size) if lever is not None else None


def _gyro_bias(accel, axes, rms, rate, stops):
    """Estimate a constant gyro offset from the apparent motion of gravity."""
    # A small offset b turns the world frame by integral(R dt) @ b. In quiet
    # spans the resulting change in gravity is that angle crossed with up.
    # Work locally so an earlier shock cannot rotate a whole recording's fit.
    gap = SETTINGS["bias_pair_ms"]//STEP
    starts = [np.arange(i, j-gap) for i, j in stops if j-i > gap]
    if sum(map(len, starts))*STEP < SETTINGS["stop_ms"]:
        return np.zeros(3)
    left = np.concatenate(starts)
    right = left+gap
    trust = 1/(1+(rms/SETTINGS["stop_rms_g"])**2+(rate/SETTINGS["stop_rad_s"])**2)
    reach = (np.cumsum(axes, axis=0)-.5*axes)*(STEP/1000)
    angle = reach[right]-reach[left]
    up = .5*(accel[right]+accel[left])
    design = np.cross(angle.transpose(0, 2, 1), up[:, None, :]).transpose(0, 2, 1)
    delta = accel[right]-accel[left]
    weight = trust[right]*trust[left]
    bias = np.zeros(3)
    # Downweight bumps inside a stop. A single pose cannot constrain
    # rotation about gravity, so regularise unobserved components to zero.
    for _ in range(3):
        residual = delta-design@bias
        w = weight/(1+np.sum(residual**2, axis=1)/.05**2)
        weighted = (design*w[:, None, None]).reshape(-1, 3)
        bias = np.linalg.solve(weighted.T@design.reshape(-1, 3)+np.eye(3), weighted.T@delta.ravel())
    # Outside the small-angle regime the fit is unsafe to extrapolate.
    return bias if np.linalg.norm(bias) <= np.radians(SETTINGS["max_bias_deg_s"]) else np.zeros(3)


def _integrate(accel, gravity):
    """Horizontal velocity in km/h, starting at rest. Both inputs use the same inertial axes."""
    up = gravity / max(1e-6, np.linalg.norm(gravity))
    horizontal = accel - (accel @ up)[:, None]*up
    return (horizontal.cumsum(axis=0)-.5*horizontal)*(G*3.6*STEP/1000)


def _stops(a, rms, rate, blocked, flow, *, pole=False):
    from .motion import runs
    quiet = (rms < SETTINGS["stop_rms_g"]) & (rate < SETTINGS["stop_rad_s"]) & ~blocked
    # A horizontal push can have almost unit load. Split quiet runs at changes
    # of direction in the inertial frame, even when the camera also turns.
    change = np.linalg.norm(np.diff(a, axis=0), axis=1) > SETTINGS["stop_step_g"]
    quiet[:-1] &= ~change
    quiet[1:] &= ~change
    # A stabilised view can veto a smooth glide, or corroborate rest while the wearer looks around.
    visible = np.isfinite(flow)
    quiet[visible] = ((flow < SETTINGS["flow_stop"]) & (rms < .12) & (rate < .65) & ~blocked)[visible]
    # Tolerate one noisy bin inside an otherwise quiet interval.
    quiet[1:-1] |= quiet[:-2] & quiet[2:] & ~blocked[1:-1] & ~visible[1:-1]
    result = []
    for i, j in runs(quiet):
        if (j-i)*STEP < SETTINGS["stop_ms"]:
            continue
        # A pole can be held steady mid-run. Require a longer quiet span
        # unless at least one full stop interval has ground confirmation.
        if pole and (j-i)*STEP < 2*SETTINGS["stop_ms"] and visible[i:j].sum()*STEP < SETTINGS["stop_ms"]:
            continue
        if result and not visible[i:j].any():
            # A push followed by a smooth glide looks quiet too. Keep integrating
            # when the preceding stop predicts substantial speed and no braking.
            last, end = result[-1]
            if (i-end)*STEP <= SETTINGS["max_drift_ms"] and not blocked[end:i].any():
                gravity = a[max(last, end-10):end].mean(0)
                mismatch = np.linalg.norm(a[i:min(j, i+4)].mean(0)-gravity)
                if mismatch > SETTINGS["stop_step_g"]:
                    continue
                v = _integrate(a[end:i], gravity)
                speed = np.linalg.norm(v, axis=1)
                # A rider can brake hard and still glide. Trust the remaining
                # velocity only for a short integral with stable gravity.
                short = (i-end)*STEP <= SETTINGS["reliable_ms"] and mismatch < .025
                if speed[-1] > SETTINGS["coast_kmh"] and (short or speed[-1] > .75*speed.max()):
                    continue
        result.append((i, j))
    return result


def _fit(a, axes, k, swing=None):
    """Fit a constant camera-to-travel angle and a local speed from changes of heading."""
    up = a.mean(0)
    up /= max(float(np.linalg.norm(up)), 1e-6)
    x = np.cross(up, np.eye(3)[np.argmin(abs(up))])
    x /= max(float(np.linalg.norm(x)), 1e-6)
    plane = x+1j*np.cross(up, x)
    velocity = (a.cumsum(axis=0)-.5*a) @ plane*(G*3.6*STEP/1000)
    facing = np.einsum("ijk,j->ik", axes, plane)
    heading = facing[:, np.argmax(np.mean(abs(facing), axis=0))]
    heading = heading/np.maximum(abs(heading), .01)
    # Smooth quick handlebar and head movements before fitting the direction of travel.
    n = len(heading)
    heading = np.convolve(np.pad(heading, 2, mode="edge"), np.ones(5)/5, mode="valid")
    heading = heading/np.maximum(abs(heading), .01)
    # Quadratic nuisance terms absorb initial velocity, tilt error and steady gyro drift.
    design = np.vander(np.linspace(-1, 1, n), 3)
    y = np.column_stack((velocity, heading))
    residual = y-design@np.linalg.lstsq(design, y, rcond=None)[0]
    v, h = residual.T
    power = float(np.mean(abs(h)**2))
    z = np.mean(v*h.conj())/max(power, .00001)
    noise = np.sqrt(np.mean(abs(v-z*h)**2))
    gain = np.sqrt(power)
    ratio = noise/max(np.std(v), .01)
    j = slice(max(k-2,0),k+3)
    estimate = np.mean((v+z*(heading-h))[j])
    uncertainty = 3+noise*.45/max(gain, .01)+abs(estimate-z*heading[k])*.5
    i0, i1 = max(0,k-4), min(n-1,k+4)
    turn = np.angle(heading[i1]*heading[i0].conjugate())
    delta = v[i1]-v[i0]
    expected = z*(h[i1]-h[i0])
    diff = abs(delta-expected)
    # Small heading excursions leave the velocity poorly constrained.
    uncertainty += max(0., .03-gain)*350
    accelerating = np.linalg.norm(np.std(a[max(0, k-8):k+9], axis=0)) > .01
    observable = accelerating and gain >= .005 and np.std(v) >= .1 and ratio < .98 and abs(estimate) <= 120
    supported = (gain >= .03 and ratio < .9 and abs(delta) >= 3 and diff <= .8*abs(expected)
                 and abs(estimate) >= 6 and i1-i0 == 8)
    # Keep observability and the travel direction fit on the camera
    # measurements. Subtract the arm velocity in that same horizontal
    # plane and over the same averaging window as the speed estimate.
    if observable and swing is not None:
        estimate -= (swing[j]@plane).mean()
    return (abs(estimate) if observable else np.nan, uncertainty,
            float(np.degrees(turn)) if observable and supported else 0.)


def _nearest_ms(indices, known):
    """Time to the nearest available measurement in either direction."""
    pos = np.searchsorted(known, indices)
    left = known[np.maximum(0, pos-1)]
    right = known[np.minimum(len(known)-1, pos)]
    return np.minimum(abs(left-indices), abs(right-indices))*STEP


def _blend(accel, label, age, v, err, model, uncertainty):
    """Fade between anchored velocity and local speed within one moving interval."""
    good = np.flatnonzero(np.isfinite(model))
    if not len(good):
        return
    # A shift of the fit window can imply a speed change larger than the
    # entire measured impulse between bin centres. Soften only that excess.
    bound = np.linalg.norm((accel[:-1]+accel[1:])*.5, axis=1)*(G*3.6*STEP/1000)
    dv = np.diff(model)
    excess = np.nan_to_num(dv-np.clip(dv, -bound, bound))
    model[:-1] += .25*excess
    model[1:] -= .25*excess

    fit = np.isfinite(model) & (label == "unknown")
    v[fit], err[fit], label[fit] = model[fit], uncertainty[fit], "model"
    drift = np.flatnonzero(label == "drift")
    if not len(drift):
        return
    # Use the same fit on both sides of the limit even when its uncertainty
    # exceeds its speed. Fade its influence across missing observations too.
    target = np.interp(drift, good, model[good])
    gap = _nearest_ms(drift, good)
    spread = np.interp(drift, good, uncertainty[good])+gap/1000
    span = SETTINGS["max_drift_ms"]-SETTINGS["reliable_ms"]
    elapsed = age[drift]*1000-SETTINGS["reliable_ms"]
    weight = np.clip(np.minimum(elapsed, span-gap)/span, 0, 1)
    diff = target-v[drift]
    v[drift] += diff*weight
    err[drift] += (spread-err[drift])*weight + abs(diff)*weight*(1-weight)


def _extend(accel, axes, shock, status, value, age, swing=None):
    """Continue through long gaps with local fits. Never integrate tilt error for a whole descent."""
    from .motion import runs
    error = 1.+(.22*age)**2
    angles = np.zeros(len(value))
    for lo, hi in runs(~shock):
        if hi-lo < 2:
            continue
        model = np.full(hi-lo, np.nan)
        uncertainty = np.full(hi-lo, np.nan)
        for i in range(lo, hi):
            a, b = max(lo, i-50), min(hi, i+50)
            if b-a >= 20 and status[i] != "stop":
                shift = swing[a:b] if swing is not None else None
                model[i-lo], uncertainty[i-lo], angles[i] = _fit(accel[a:b], axes[a:b], i-a, shift)
        section = slice(lo, hi)
        v, label, err = value[section], status[section], error[section]
        # Never borrow a model across a stop or a shock.
        for start, end in runs((label == "drift") | (label == "unknown")):
            part = slice(start, end)
            window = slice(lo+start, lo+end)
            _blend(accel[window], label[part], age[window], v[part], err[part], model[part], uncertainty[part])
        known = np.flatnonzero(np.isfinite(v))
        missing = np.flatnonzero(~np.isfinite(v))
        if not len(missing) or not len(known):
            continue
        v[missing] = np.interp(missing, known, v[known])
        # A long straight glide may offer no new constraint. Retain the
        # speed but increase its uncertainty with distance from a reference.
        gap = _nearest_ms(missing, known)/1000
        err[missing] = np.interp(missing, known, err[known])+gap
        label[missing] = "carried"
    return error, angles


def turns(series):
    """Keep distinct direction changes with matching yaw and lateral impulse."""
    from .motion import runs
    out = []
    angles = np.array([r.get("heading_change_deg", 0.) for r in series])
    for sign, direction in ((1, "left"), (-1, "right")):
        for i, j in runs(angles*sign >= SETTINGS["turn_min_deg"]):
            if j-i < 2:
                continue
            row = max(series[i:j], key=lambda r: abs(r["heading_change_deg"]))
            t = row["t_ms"]
            angle = row["heading_change_deg"]
            out.append(dict(kind="turn", start_ms=t-800, end_ms=t+800, peak_ms=t, direction=direction,
                            heading_change_deg=angle, imu_kmh=row["imu_kmh"], imu_error_kmh=row["imu_error_kmh"],
                            score=round(abs(angle)/SETTINGS["turn_min_deg"], 2)))
    return out


def _event_mask(t, events):
    blocked = np.zeros(len(t), bool)
    for e in events:
        blocked |= (t >= e["start_ms"]-STEP) & (t < e.get("landing_ms", e["end_ms"])+2*STEP)
    return blocked


def resolve_headings(series, pending, air, hits):
    """Unloading in a bend can resemble flight. Keep the disruption for speed and stops."""
    if not pending:
        return
    protected = hits + [e for e in air if e.get("jump_supported") is not False]
    blocked = _event_mask(np.array([series[i]["t_ms"] for i in pending]), protected)
    for (i, angle), masked in zip(pending.items(), blocked):
        if not masked:
            series[i]["heading_change_deg"] = angle
            series[i]["heading_restored"] = True


def estimate(s, load, air, hits, optical=None, *, pole=False, world=None, swing=None, pending_headings=None):
    """One local estimate per 200 ms. Leave unsupported speeds unknown and retain the evidence."""
    from .motion import runs
    n = len(s.t)//STEP
    if not n:
        return []
    t = s.t[:n*STEP:STEP].astype(int)+STEP//2
    accel, axes = _world(s) if world is None else world
    # An arm correction can make a moving pole look quiet. Keep the
    # original rest, gravity and shock evidence independent of the model.
    translation = accel if swing is None else accel-swing.acceleration_g
    rms = np.sqrt(((load[:n*STEP]-1)**2).reshape(n, STEP).mean(axis=1))
    rate = np.linalg.norm(s.gyro[:n*STEP], axis=1).reshape(n, STEP).mean(axis=1)
    blocked = _event_mask(t, air+hits)
    # A violent spin or a shock can corrupt the attitude estimate. Restart on the other side.
    shock = (rms > 4) | (rate > 6)
    bins = [(optical or {}).get(int(x//STEP)) for x in t]
    flow = np.array([v.get("flow_per_s", np.nan) if isinstance(v, dict) else v if v is not None else np.nan
                     for v in bins], dtype=float)
    # A moving hand or pole can match across several adjacent frame pairs.
    # Keep every measurement for inspection, but require sustained coverage
    # before preferring a height-based speed. Evaluate before range clipping.
    supported = np.zeros(n, bool)
    swinging = (rate > .8) & pole
    for i, j in runs(np.isfinite(flow) & ~swinging):
        if (j-i)*STEP >= SETTINGS["flow_support_ms"]:
            supported[i:j] = True
    stops = _stops(accel, rms, rate, blocked | shock, flow, pole=pole)
    status = np.full(n, "unknown", object)
    value = np.full(n, np.nan)
    edges = {}
    for i, j in stops:
        value[i:j], status[i:j] = 0., "stop"
        edges[i] = slice(i, min(i+10, j))
        edges[j] = slice(max(i, j-10), j)
    bias = _gyro_bias(accel, axes, rms, rate, stops)
    # Correct only gravity leakage in the short integrals. Keep the
    # attitude used for stop detection and heading fits unchanged.
    rate_bias = axes@bias
    reach = (np.cumsum(rate_bias, axis=0)-.5*rate_bias)*(STEP/1000)
    limit = SETTINGS["max_drift_ms"]//STEP
    age = np.full(n, SETTINGS["max_drift_ms"]/1000)
    age[status == "stop"] = 0.
    for i, j in runs(np.isnan(value) & ~shock):
        left = i > 0 and status[i-1] == "stop"
        right = j < n and status[j] == "stop"
        if not (left or right):
            continue
        # Integrate in both directions. Crossfade the two velocity vectors only
        # where both endpoints are close enough to constrain accumulated bias.
        total = np.zeros((j-i, 3))
        weights = np.zeros(j-i)
        distance = np.full(j-i, limit+1)
        for forward in (True, False):
            if not (left if forward else right):
                continue
            edge = edges[i if forward else j]
            up = accel[edge].mean(0)
            m = min(limit, j-i)
            dest = slice(0, m) if forward else slice(-m, None)
            part = slice(i, i+m) if forward else slice(j-m, j)
            corrected = translation[part]-np.cross(reach[part]-reach[edge].mean(0), up)
            v = _integrate(corrected if forward else -corrected[::-1], up)
            if not forward:
                v = v[::-1]
            d = np.arange(1, m+1) if forward else np.arange(m, 0, -1)
            w = (limit+1-d)/d
            total[dest] += v*w[:, None]
            weights[dest] += w
            distance[dest] = np.minimum(distance[dest], d)
        good = weights > 0
        speed = np.linalg.norm(total[good], axis=1)/weights[good]
        value[i:j][good] = speed
        age[i:j][good] = distance[good]*STEP/1000
        status[i:j][good] = np.where(distance[good]*STEP <= SETTINGS["reliable_ms"], "short", "drift")
    shift = None
    if swing is not None:
        shift = swing.velocity_kmh*swing.gain[:, None]
        magnitude = np.linalg.norm(swing.velocity_kmh, axis=1)
    error, angles = _extend(accel, axes, shock, status, value, age, shift)
    if swing is not None:
        error += (.25+.75*(1-swing.gain))*magnitude
    if pole:
        # Heading fits assume that the camera follows the direction of travel.
        # A hand can rotate independently and add tangential velocity.
        angles[:] = 0.
        error += 3.6*rate + np.where(np.isin(status, ["model", "carried", "drift"]), .5*value, 0.)
    rows = []
    for i, (ms, v, state, f) in enumerate(zip(t, value, status, flow)):
        imu = round(float(v), 1) if np.isfinite(v) else None
        row = dict(t_ms=int(ms), imu_kmh=imu, status=state,
                   imu_error_kmh=round(float(error[i]), 1) if imu is not None else None)
        for seconds in (1, 3):
            j = i-seconds*1000//STEP
            if j >= 0 and np.isfinite(value[j:i+1]).all():
                row[f"delta_{seconds}s_kmh"] = round(float(v-value[j]), 1)
        if (SETTINGS["turn_min_deg"] <= abs(angles[i]) < 150
                and imu is not None and imu >= max(6, .8*error[i])
                and (abs(angles[i]) < 90 or imu >= 12)):
            angle = round(float(angles[i]), 1)
            if not blocked[i]:
                row["heading_change_deg"] = angle
            elif pending_headings is not None and not shock[i]:
                pending_headings[i] = angle
        if blocked[i] or shock[i]:
            row["disrupted"] = True
        if isinstance(bins[i], dict):
            row.update({k: bins[i][k] for k in ("clearance_rate", "apparent_slope_deg",
                                                "contrast_drop", "partial_contrast_drop", "brightness_gain")
                        if k in bins[i]})
        if swinging[i]:
            row["pole_swing"] = True
        if swing is not None:
            row.update(lever_kmh=round(float(magnitude[i]), 2), lever_gain=round(float(swing.gain[i]), 3))
        if np.isfinite(f):
            row["flow_per_s"] = round(float(f), 3)
            row["flow_supported"] = bool(supported[i])
        rows.append(row)
    if pole:
        # Without a known moving mount, slope and residual rotation can
        # dominate expansion. Keep those measurements as diagnostics only.
        _clearance(rows)
        _heave(rows, accel)
    return rows


def _clearance(series):
    """Estimate short changes about a nominal height, with no global scale claim."""
    from .motion import runs
    valid = np.array(["clearance_rate" in r and not r.get("disrupted") and not r.get("pole_swing")
                      and r["status"] != "stop" for r in series], dtype=bool)
    for i, j in runs(valid):
        if j-i < 5:
            continue
        rates = np.array([r["clearance_rate"] for r in series[i:j]])
        log_height = (np.cumsum(rates)-.5*rates)*STEP/1000
        flow = np.array([r["flow_per_s"] for r in series[i:j]])
        # Reject sustained zoom drift. Do not integrate across missing texture.
        for k, row in enumerate(series[i:j]):
            span = slice(max(0, k-10), k+11)
            local = log_height[span]
            delta = log_height[k]-np.median(local)
            if np.ptp(local) > .8 or abs(delta) > .4:
                row["height_uncertain"] = True
                continue
            # A real lift reduces image speed at constant travel speed.
            # Apply only a material correction that reduces local variation.
            if flow[k] < 1. or abs(delta) < .04:
                continue
            ratio = float(np.exp(.85*delta))
            centre = np.median(flow[span])
            if abs(flow[k]*ratio-centre) < abs(flow[k]-centre):
                row["height_ratio"] = round(ratio, 4)


def _heave(series, accel):
    """Short relative lift about the chord between two neighbouring poses.

    Project onto a local vertical. The triangular kernel integrates twice
    and cancels initial position and velocity. Beware of sustained turns,
    changes of grade and vertical travel of the skier.
    """
    half = 4
    dt = STEP/1000
    kernel = (half-np.abs(np.arange(1-half, half)))*(.5*G*dt**2)
    for i in range(half, len(series)-half):
        window = series[i-half:i+half+1]
        if any(r.get("disrupted") or r.get("pole_swing") or not r.get("flow_supported")
               or r["status"] == "stop" for r in window):
            continue
        a = accel[i-half:i+half+1]
        up = a.mean(0)
        if abs(np.linalg.norm(up)-1) > .09:
            continue
        up /= np.linalg.norm(up)
        vertical = a@up
        if np.max(abs(vertical-1)) > .45 or np.max(np.linalg.norm(a-vertical[:, None]*up, axis=1)) > .35:
            continue
        lift = float(kernel@(1-vertical[1:-1]))
        if abs(lift) < .045 or abs(lift) > .5:
            continue
        row = series[i]
        row["heave_m"] = round(lift, 3)
        # Compare lift to a temporary dip in image speed, or vice versa.
        left, right = window[0]["flow_per_s"], window[-1]["flow_per_s"]
        mid = row["flow_per_s"]
        if min(left, right, mid) < 1. or abs(left-right) > .2*min(left, right):
            continue
        change = (left+right)*.5/mid-1
        if abs(change) < .04 or abs(change) > .4:
            continue
        if change*lift > 0 and .5 <= lift/change <= 3.5:
            row["lift_supported"] = True
        elif change*lift < 0:
            row["height_uncertain"] = True


def _height(row, height):
    if isinstance(height, dict):
        return height[row["t_ms"]]
    if row.get("height_uncertain"):
        return height
    if row.get("lift_supported"):
        # Shrink an isolated estimate toward the nominal height. Never stack
        # two corrections for the same movement.
        offset = np.clip(row["heave_m"], -.3*height, .3*height)
        return float(height+.7*offset)
    return height*row.get("height_ratio", 1.)


def _ground_speed(row, height):
    return row["flow_per_s"]*_height(row, height)*3.6


def _mix(row, visual, noise, *, sustained):
    """Combine independent speed candidates using heuristic error scales in km/h."""
    imu = row["imu_kmh"]
    error = row.get("imu_error_kmh")
    noise = math.hypot(noise, row.get("lever_kmh", 0))
    if row.get("contrast_drop"):
        noise = math.hypot(noise, .5*visual)
    row["ground_error_kmh"] = round(noise, 2)
    weight = 1.
    if imu is not None and error:
        # A local fit can be confidently wrong on straight travel. Do not
        # let it veto a sustained image sequence solely on a small error.
        if sustained:
            error = math.hypot(error, .4*(visual-imu))
        if row.get("disrupted"):
            error = math.hypot(error, 5.)
        weight = error**2/(error**2+noise**2)
        if sustained and weight >= .96:
            weight = 1.
    row["ground_weight"] = round(weight, 3)
    disagreement = 0. if imu is None else abs(visual-imu)
    row["gps_free_error_kmh"] = round(math.hypot(noise*weight, (error or 0)*(1-weight),
                                                disagreement*weight*(1-weight)), 2)
    return visual if weight == 1 else round(imu+weight*(visual-imu), 1)


def _sustained(rows, i, height):
    row = rows[i]
    visual = row["visual_kmh"]
    nearby = [_ground_speed(other, height) for other in rows[max(0, i-2):i+3]
              if other.get("flow_supported") and "flow_per_s" in other
              and not other.get("height_uncertain") and abs(other["t_ms"]-row["t_ms"]) <= 2*STEP]
    residual = abs(visual-median(nearby)) if len(nearby) >= 3 else 0.
    noise = math.hypot(.7, .07*visual, residual)
    value = _mix(row, visual, noise, sustained=True)
    return value, "visual" if row["ground_weight"] == 1 else "fused"


def _fused_speed(rows, i, height):
    """Use nearby ground motion to constrain an uncertain inertial speed during travel."""
    row = rows[i]
    imu, error = row["imu_kmh"], row.get("imu_error_kmh")
    if row["status"] not in ("drift", "model", "carried") or imu is None or error is None:
        return None
    # Reserve this fallback for travel above walking pace. Continuous
    # ground measurements remain eligible at any speed.
    moving = 10.
    if imu < moving or error < .25*imu:
        return None

    # Seek the same amount of evidence as a continuous match, allowing gaps
    # in texture. Stop at a clock break, shock, slow travel or conflicting speed.
    needed = SETTINGS["flow_support_ms"]//STEP
    matches = []
    for direction in (-1, 1):
        for step in range(1 if direction < 0 else 0, 2*needed+1):
            j = i+direction*step
            if not 0 <= j < len(rows):
                break
            other = rows[j]
            v = other["imu_kmh"]
            if v is None or v < moving or other["t_ms"] != row["t_ms"]+direction*step*STEP:
                break
            if other.get("pole_swing") or other.get("height_uncertain"):
                break
            if "flow_per_s" not in other or other.get("contrast_drop"):
                continue
            visual = _ground_speed(other, height)
            if visual < moving or abs(visual-v) > min(.5*v, other.get("imu_error_kmh") or 0):
                if step == 0:
                    return None
                break
            matches.append((step, visual))
    if len(matches) < needed:
        return None
    centre = median(v for _, v in matches)
    # A relative tolerance also limits the weight of an uncertain camera height.
    # Both uncertainty scales are heuristic.
    spread = .2*centre
    close = [step for step, v in matches if abs(v-centre) <= spread]
    if len(close) < needed or min(close) > needed or abs(centre-imu) > min(error, .5*imu):
        return None
    return _mix(row, centre, spread, sustained=False)


def _gps_free(rows, i, height):
    """Choose the measurement independently of GPS at the requested camera height."""
    row = rows[i]
    imu = row["imu_kmh"]
    if height is not None:
        if "flow_per_s" in row:
            row["visual_kmh"] = round(_ground_speed(row, height), 1)
            if isinstance(height, dict) or (("height_ratio" in row or row.get("lift_supported"))
                                           and not row.get("height_uncertain")):
                row["height_m"] = round(_height(row, height), 3)
            if row.get("flow_supported") and not row.get("height_uncertain"):
                return _sustained(rows, i, height)
        fused = None if row.get("pole_swing") or row.get("height_uncertain") else _fused_speed(rows, i, height)
        if fused is not None:
            return fused, "fused"
    row["ground_weight"] = 0.
    row["gps_free_error_kmh"] = row.get("imu_error_kmh")
    return imu, "imu" if imu is not None else None


def _smooth_gap(block, left, right):
    """Scalar Kalman filter and RTS backward pass for one bracketed speed gap.

    Speeds are in km/h. Process variance grows during measured manoeuvres.
    Adjacent IMU fits share data, so discount their repeated observations.
    """
    state, variance = left, 1.
    states, variances, predicted = [], [], []
    for row in [*block, None]:
        if row is None:
            measured, noise, process = right, 1., 1.
        else:
            measured = row["imu_kmh"]
            noise = max(4., row["imu_error_kmh"])**2*5
            process = 1.+(.2*row.get("delta_1s_kmh", 0))**2
        variance += process
        predicted.append(variance)
        gain = variance/(variance+noise)
        state += gain*(measured-state)
        variance *= 1-gain
        states.append(state)
        variances.append(variance)
    for i in reversed(range(len(block))):
        gain = variances[i]/predicted[i+1]
        states[i] += gain*(states[i+1]-states[i])
        variances[i] += gain**2*(variances[i+1]-predicted[i+1])
    return zip(states[:-1], variances[:-1])


def _bridge(rows, estimates):
    """Repair only a loss of fusion. Never bootstrap from a repaired value."""
    from .motion import runs
    original = estimates.copy()
    # Prefer sustained image matches. For patchy ground, two established
    # fused spans can still bracket a shorter IMU-only hole.
    gaps = ((3, [not r.get("flow_supported") for r in rows]),
            (5, [src == "imu" for _, src in original]))
    for width, missing in gaps:
        for i, j in runs(np.array(missing)):
            if (i < width or len(rows)-j < width or (j-i)*STEP > SETTINGS["anchored_gap_ms"]
                    or not any(src == "imu" for _, src in estimates[i:j])):
                continue
            anchors = []
            for side in (range(i-width, i), range(j, j+width)):
                if width == 3:
                    if all(rows[k].get("flow_supported") and "visual_kmh" in rows[k] for k in side):
                        anchors.append(median(rows[k]["visual_kmh"] for k in side))
                elif all(original[k][1] in ("visual", "fused") for k in side):
                    centre = median(original[k][0] for k in side)
                    direct = [rows[k]["visual_kmh"] for k in side if "visual_kmh" in rows[k]]
                    if len(direct) >= 2 and all(abs(v-centre) <= .15*centre for v in direct):
                        anchors.append(centre)
            if len(anchors) != 2:
                continue
            window = rows[i-width:j+width]
            if any(b["t_ms"]-a["t_ms"] != STEP for a, b in zip(window, window[1:])):
                continue
            _repair(rows, estimates, window, i, j, *anchors)


def _repair(rows, estimates, window, i, j, left, right):
    """Require similar speeds and reliable, uninterrupted travel throughout."""
    low, high = sorted((left, right))
    if low < 12 or high > 1.25*low:
        return
    if any(r["status"] in ("unknown", "stop") or r.get("pole_swing") or r.get("height_uncertain") or r.get("disrupted")
           or abs(r.get("heading_change_deg", 0)) >= 45 for r in window):
        return
    block = rows[i:j]
    # Only two stable, directly measured shoulders justify a longer gap
    # or a less certain local speed fit. Do not extrapolate these rules.
    sides = (rows[max(0, i-6):i], rows[j:j+6])
    anchored = (not any("visual_kmh" in r for r in block)
                and all(len(side) == 6 and all(r.get("flow_supported")
                        and abs(r["visual_kmh"]-centre) <= .2*centre
                        and not r.get("disrupted") and not r.get("height_uncertain")
                        and not r.get("pole_swing") and r["status"] != "stop" for r in side)
                        for side, centre in zip(sides, (left, right)))
                and all(r["t_ms"] == rows[i]["t_ms"]+(k-i)*STEP for k, r in
                        enumerate(rows[i-6:j+6], i-6)))
    if not anchored and (j-i)*STEP > SETTINGS["gap_ms"]:
        return
    if any(r["status"] not in ("model", "drift", "carried") or r["imu_kmh"] is None
           or r["imu_kmh"] < (6 if anchored else 10) or (r.get("imu_error_kmh") or 0) < .25*r["imu_kmh"]
           or r.get("phase") in ("braking", "possible_fall")
           or abs(r.get("delta_1s_kmh", 0)) > 10
           or "visual_kmh" in r and not .7*low < r["visual_kmh"] < 1.3*high for r in block):
        return
    fit = list(_smooth_gap(block, left, right))
    if any(abs(v-r["imu_kmh"]) > (1.5 if anchored else 1)*r["imu_error_kmh"] for r, (v, _) in zip(block, fit)):
        return
    for k, (v, var) in enumerate(fit, i):
        # Repeated IMU fits share data. Include model disagreement in the
        # uncertainty, especially when both anchors differ from the trace.
        disagreement = abs(v-rows[k]["imu_kmh"])
        rows[k]["rts_error_kmh"] = round((var+(.15*v)**2+(.5*disagreement)**2)**.5, 1)
        rows[k]["before_rts_kmh"] = estimates[k][0]
        estimates[k] = (round(v, 1), "rts")


def _forecast(rows, estimates):
    """Continue a stable ground speed briefly through weak inertial estimates."""
    from .motion import runs

    def unsafe(row):
        return (row.get("disrupted") or row.get("pole_swing") or row.get("height_uncertain")
                or row.get("heading_change_deg") or row.get("phase") in ("braking", "starting", "turning")
                or row["status"] == "stop" or abs(row.get("delta_1s_kmh", 0)) > 8)

    for i, j in runs(np.array([src == "imu" for _, src in estimates])):
        if i < 12 or j-i < 2 or (j < len(rows) and (j-i)*STEP <= SETTINGS["forecast_ms"]):
            continue
        anchor = rows[i-12:i]
        recent = [v for v, src in estimates[i-12:i] if src in ("visual", "fused")]
        if len(recent) != 12 or any(map(unsafe, anchor)):
            continue
        centre = median(recent)
        direct = [r["visual_kmh"] for r in anchor if "visual_kmh" in r]
        if (centre < 12 or max(recent)-min(recent) > .2*centre or len(direct) < 2
                or any(abs(v-centre) > .2*centre for v in direct)
                or any(b["t_ms"]-a["t_ms"] != STEP for a, b in zip(anchor, anchor[1:]))):
            continue
        base = anchor[-1]["imu_kmh"]
        if base is None or abs(base-centre) > .35*centre:
            continue
        uncertainty = max(3., .12*centre, max(abs(v-centre) for v in direct))
        for k in range(i, min(j, i+SETTINGS["forecast_ms"]//STEP)):
            row = rows[k]
            age = (k-i+1)*STEP
            imu = row["imu_kmh"]
            if (unsafe(row) or row["status"] not in ("model", "drift", "carried")
                    or row["t_ms"]-rows[k-1]["t_ms"] != STEP or abs(imu-base) > .4*centre
                    or abs(row.get("visual_kmh", centre)-centre) > .3*centre):
                break
            # Shrink uncertain changes, then taper back to the IMU as the anchor ages.
            uncertainty += .35 + .5*min(1., row.get("horizontal_g", 0.))
            if (row.get("imu_error_kmh") or 0) <= uncertainty:
                break
            weight = min(1., (SETTINGS["forecast_ms"]-age)/2000)
            if weight <= 0:
                break
            value = centre+.3*(imu-base)
            row.update(forecast_ms=age, forecast_error_kmh=round(uncertainty, 1))
            estimates[k] = (round(imu+weight*(value-imu), 1), "predicted")


def _continuous(rows, estimates):
    """Limit unsupported jumps in ground estimates, preserving the raw measurements.

    Work from both ends of each optical interval. An adjacent inertial sample
    anchors the transition. A measured impulse may exceed the ordinary slew.
    Never change an IMU-only estimate or bridge missing samples.
    """
    from .motion import runs
    values = [v for v, _ in estimates]
    for lo, hi in runs(np.array([src in ("visual", "fused", "rts", "predicted") for _, src in estimates])):
        # A single bad correspondence can spoil even a long textured run.
        for i in range(lo+1, hi-1):
            w = min(2, i-lo, hi-1-i)
            if all(rows[j+1]["t_ms"]-rows[j]["t_ms"] == STEP for j in range(i-w, i+w)):
                values[i] = median(v for v, _ in estimates[i-w:i+w+1])
        for indices, step in ((range(lo, hi), 1), (range(hi-1, lo-1, -1), -1)):
            for i in indices:
                j = i-step
                if not 0 <= j < len(rows) or values[j] is None or rows[i]["t_ms"]-rows[j]["t_ms"] != step*STEP:
                    continue
                a, b = rows[i]["imu_kmh"], rows[j]["imu_kmh"]
                bound = max(5., abs(a-b) if None not in (a, b) else 0.)
                values[i] = round(max(values[j]-bound, min(values[j]+bound, values[i])), 1)
    return [(v, source if v == raw else "smoothed") for v, (raw, source) in zip(values, estimates)]


def _with_gps(row, readings):
    """Prefer a good fix. DOP is a quality cue, not a velocity variance."""
    speeds, dilution = zip(*readings)
    reference = float(np.median(speeds))
    row["gps_kmh"] = round(reference, 1)
    estimate = row["gps_free_kmh"]
    error = row.get("gps_free_error_kmh")
    weight = 1.
    if estimate is not None and error:
        dop = median(d for d in dilution if d is not None) if any(d is not None for d in dilution) else 0.
        spread = median(abs(v-reference) for v in speeds)
        penalty = math.hypot(1.5*max(0., dop-2.), max(0., spread-1.))
        weight = error**2/(error**2+penalty**2)
    row["gps_weight"] = round(weight, 3)
    if weight == 1:
        row.update(speed_kmh=row["gps_kmh"], source="gps")
    else:
        row.update(speed_kmh=round(estimate+weight*(reference-estimate), 1), source="gps_fused")
    return reference


def compare(rows, fixes, height=None, *, span=None):
    """Compare only simultaneous readings. Never bridge missing fixes or feed GPS into detection."""
    gps = defaultdict(list)
    errors = defaultdict(list)
    if not rows:
        return {}
    origin = rows[0]["t_ms"]-STEP//2
    for t, kmh, *quality in fixes:
        gps[(t-origin)//STEP].append((kmh, quality[0] if quality else None))
    for row in rows:
        for key in ("visual_kmh", "height_m", "rts_error_kmh", "before_rts_kmh",
                    "forecast_ms", "forecast_error_kmh", "ground_weight", "ground_error_kmh",
                    "gps_weight", "gps_free_error_kmh"):
            row.pop(key, None)
    estimates = [_gps_free(rows, i, height) for i in range(len(rows))]
    if height is not None:
        _bridge(rows, estimates)
        _forecast(rows, estimates)
    continuous = _continuous(rows, estimates) if height is not None else estimates
    for i, row in enumerate(rows):
        if span is not None and not span[0] <= row["t_ms"] < span[1]:
            continue
        # A caller may compare the same trace again without fixes or height.
        row.pop("gps_kmh", None)
        value, source = continuous[i]
        row.pop("unsmoothed_kmh", None)
        if source == "smoothed":
            row["unsmoothed_kmh"] = estimates[i][0]
        if "rts_error_kmh" in row or "forecast_error_kmh" in row:
            row["gps_free_error_kmh"] = row.get("rts_error_kmh", row.get("forecast_error_kmh"))
            row["ground_weight"] = None  # The neighbours affect these estimates.
        if source == "smoothed" and row.get("gps_free_error_kmh") is not None:
            row["gps_free_error_kmh"] = round(math.hypot(row["gps_free_error_kmh"], value-estimates[i][0]), 2)
        row.update(gps_free_kmh=value, gps_free_source=source)
        readings = gps.get((row["t_ms"]-origin)//STEP)
        if readings:
            reference = _with_gps(row, readings)
            for name, key in ((row["status"], "imu_kmh"), ("visual", "visual_kmh"), ("gps_free", "gps_free_kmh")):
                if row.get(key) is not None:
                    errors[name].append(abs(row[key]-reference))
        else:
            row.update(speed_kmh=value, source=source)
    return {k: dict(samples=len(v), mae_kmh=round(float(np.mean(v)), 2)) for k, v in errors.items()}


def _scale_check(rows):
    """Report a GPS cross-check separately, never calibrate the measured trace with it."""
    samples = [r["gps_kmh"]/(3.6*r["flow_per_s"]) for r in rows
               if r.get("gps_kmh", 0) >= 10 and r.get("flow_supported") and r["flow_per_s"] >= 1
               and not (r.get("height_uncertain") or r.get("disrupted") or r.get("pole_swing"))]
    if len(samples)*STEP < 5000:
        return None
    low, middle, high = np.percentile(samples, [10, 50, 90])
    return dict(samples=len(samples), p10_m=round(float(low), 2), median_m=round(float(middle), 2),
                p90_m=round(float(high), 2), note="Effective ground scale from simultaneous GPS. "
                "Includes slope, pole movement and tracking errors. Not applied to GPS-free speeds.")


def _refine(cat, a, optical=None):
    from . import ground, moments, motion
    samples = motion.read(a, cat.cfg)
    require(samples is not None, "No supported motion samples on this recording.")
    if optical is None:
        optical = ground.scan(cat.cfg, a)
    mount = moments.motion_mount(moments.latest(cat, a, "motion"))
    found, series = motion.analyze(samples, a["duration_ms"], optical=optical, mount=mount,
                                   surroundings=lambda hit: ground.surroundings(cat.cfg, a, hit))
    require(optical or any("scene_before_px" in e for e in found), "No reliable image motion in this recording.")
    moments.save(cat, a, "motion", samples.source+" motion sensor and ground flow", found,
                 model="ground", series=series, mount=mount)


def _assets(cat, project, ids, height):
    inv = cat.get("manifest", project)
    require(inv and ids and all(key in inv["assets"] for key in ids), "Unknown recording or inventory.")
    require(height is None or 0 < height <= 10, "Choose a camera height above 0 and up to 10 metres.")
    return [inv["assets"][key] for key in dict.fromkeys(ids)]


def _measured(cat, a):
    from . import moments
    return moments.current(cat, a, "motion") and moments.latest(cat, a, "motion")["model"] == "ground"


def report(cat, project, asset, visual=False, height=None, refresh=False, *, height_at=None):
    a, = _assets(cat, project, [asset], height)
    if height_at:
        times, heights = zip(*height_at)
        require(height is None and len(times) >= 2 and 0 <= times[0] and times[-1]*1000 <= a["duration_ms"]
                and all(b > a for a, b in zip(times, times[1:])) and all(0 < h <= 10 for h in heights),
                "Provide at least two increasing source times in seconds and heights above 0 and up to 10 metres.")
    if refresh or visual and not _measured(cat, a):
        cat.check_media(project, [a])
        _refine(cat, a)
    return _trace(cat, project, a, height, height_at)


def _training_scale(target, recordings, assets):
    """Leave out the whole target content, including aliases and trims."""
    mount = target["mount"]
    asset = assets[target["asset_id"]]
    if mount == "unknown":
        return None
    scales = {}
    for other in recordings:
        a = assets[other["asset_id"]]
        check = other["gps_scale_check"]
        if (a["sha256"] != asset["sha256"] and a["kind"] == asset["kind"] and other["mount"] == mount
                and check and .2 <= check["median_m"] <= 10
                and check["p90_m"]-check["p10_m"] <= .6*check["median_m"]):
            scales.setdefault(a["sha256"], check["median_m"])
    return (len(scales), round(median(scales.values()), 3)) if scales else None


def _validate_scale(series, scale):
    """Score paired bins only. Never supply validation GPS to the predictor."""
    reference = {r["t_ms"]: (r["gps_kmh"], r["gps_free_kmh"]) for r in series
                 if "gps_kmh" in r and r.get("gps_free_kmh") is not None}
    trial = [r.copy() for r in series]
    compare(trial, [], scale)
    groups = defaultdict(list)
    for r in trial:
        if r["t_ms"] not in reference or r["gps_free_kmh"] is None:
            continue
        gps, before = reference[r["t_ms"]]
        bucket = "under_10" if gps < 10 else "10_to_30" if gps < 30 else "30_plus"
        labels = ["all", bucket, "phase_"+r.get("phase", "unknown")]
        if r.get("contrast_drop"):
            labels.append("spray_cue")
        if "forecast_ms" in r:
            labels.append("forecast")
        for key in labels:
            groups[key].append((abs(before-gps), abs(r["gps_free_kmh"]-gps)))
    result = {}
    for key, pairs in groups.items():
        before, after = np.mean(pairs, axis=0)
        result[key] = dict(samples=len(pairs), baseline_mae_kmh=round(float(before), 2),
                           calibrated_mae_kmh=round(float(after), 2))
    return result


def batch(cat, project, ids, visual=False, height=None, refresh=False, *, calibrate=False):
    """Keep full traces in the catalogue. Process only explicitly requested recordings."""
    from . import ground
    assets = _assets(cat, project, ids, height)
    if calibrate:
        require(height is not None and len({a["sha256"] for a in assets}) >= 2,
                "Use --calibrate with --height-m and at least two distinct recordings.")
    errors = {}
    def reason(exc):
        return str(exc) if isinstance(exc, ScoutError) else type(exc).__name__

    pending = {}
    if visual or refresh:
        for a in assets:
            if not refresh and _measured(cat, a):
                continue
            try:
                cat.check_media(project, [a])
                pending.setdefault(a["sha256"], a)
            except (ScoutError, OSError) as exc:
                errors[a["sha256"]] = reason(exc)
    if pending:
        for a, flow, error in ground.scan_many(cat.cfg, pending.values()):
            if error is not None:
                errors[a["sha256"]] = reason(error)
                continue
            try:
                _refine(cat, a, flow)
            except (ScoutError, OSError) as exc:
                errors[a["sha256"]] = reason(exc)
    recordings, failed = [], []
    for a in assets:
        aid = a["asset_id"]
        if a["sha256"] in errors:
            failed.append(dict(asset_id=aid, reason=errors[a["sha256"]]))
            continue
        try:
            trace = _trace(cat, project, a, height)
            trace["samples"] = len(trace.pop("items"))
            recordings.append(trace)
        except (ScoutError, OSError) as exc:
            failed.append(dict(asset_id=aid, reason=reason(exc)))
    if calibrate:
        by_id = {a["asset_id"]: a for a in assets}
        for target in recordings:
            comparison = target["gps_comparison"]
            if not (comparison.get("gps_free") and comparison.get("visual")):
                target["gps_calibration"] = dict(skipped="No overlapping GPS and ground measurements.")
                continue
            training = _training_scale(target, recordings, by_id)
            if training is None:
                target["gps_calibration"] = dict(skipped="Need another stable ground scale with the same "
                                                         "camera type and confirmed mount.")
                continue
            count, scale = training
            report = _trace(cat, project, by_id[target["asset_id"]], height, validation_scale=scale)
            target["gps_calibration"] = dict(training_recordings=count, effective_height_m=scale,
                                             groups=report["validation"])
    return dict(recordings=recordings, failed=failed)


def _trace(cat, project, a, height, height_at=None, *, validation_scale=None):
    from . import archive, moments, riding
    asset = a["asset_id"]
    run = moments.latest(cat, a, "motion")
    require(run and moments.current(cat, a, "motion"), "Run moments --update for this recording first.")
    series = cat.get("speed", str(run["id"]), [])
    lo, hi = a["range"]
    rows = [r for r in series if lo <= r["t_ms"] < hi]
    require(rows, "No speed samples in this interval.")
    archive.install_views(cat.db)
    fixes = cat.db.execute(
        "SELECT t_ms,speed_kmh,dop FROM archive_gps WHERE project=? AND asset_id=? AND speed_kmh IS NOT NULL "
        "AND (dop IS NULL OR dop<=5)", (project, asset))
    # Use the same neighbours for a trim as for the full recording. Only
    # coincident GPS readings in the requested interval count in the report.
    scale = height
    if height_at:
        # Apply the same curve to each neighbour used by fusion, including
        # samples outside the trim. Do not double-count automatic corrections.
        seconds, metres = zip(*height_at)
        times = [r["t_ms"] for r in series]
        scale = dict(zip(times, np.interp(times, np.array(seconds)*1000, metres).tolist()))
    comparison = compare(series, fixes, scale, span=(lo, hi))
    if validation_scale is not None:
        return dict(validation=_validate_scale(series, validation_scale))
    return dict(asset_id=asset, run=run["id"], input=run["input"], mount=moments.motion_mount(run), step_ms=STEP, height_m=height,
                mount_estimate=series[0].get("mount_estimate"), lever_model=series[0].get("lever_model"),
                phases=riding.intervals(rows, lo, hi),
                status_counts=dict(Counter(r["status"] for r in rows)), gps_comparison=comparison,
                height_at=height_at, gps_scale_check=_scale_check(rows),
                note="Horizontal estimates. Stops are tentative. Error is a heuristic scale. "
                     "Deltas are signed changes of inertial speed. "
                     "Visual speed uses nominal height and optional short-range clearance corrections. "
                     "Use gps_free_kmh to compare the estimate with GPS.", items=rows)
