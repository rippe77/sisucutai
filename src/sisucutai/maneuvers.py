"""Short horizontal impulses and braking turns on the recording clock."""
import math
from statistics import median

import numpy as np

from . import speed

SETTINGS = dict(local_tilt_g=.04, small_change_kmh=6., rapid_loss_kmh=9.,
                braking_turn_deg=30, braking_window_ms=2000, stop_follow_ms=4000)


def impulse(levelled, begin, end):
    """Integrate horizontal acceleration in a non-rotating frame at 50 Hz.

    The norm bounds a change of speed in either direction. A large norm
    alone cannot distinguish a bend from braking. Include the sensitivity
    to endpoint placement and a local tilt allowance, independent of any
    long-term velocity offset. The error scale is heuristic.
    """
    t, parts = levelled
    a, b, c, d = np.searchsorted(t, [begin-100, begin+100, end-100, end+100])
    if b-a != 10 or d-c != 10 or c < b or d-a > 125 or np.any(np.diff(t[a:d]) != 20):
        return None
    acc = parts[a:d, 1:]
    v = (acc.cumsum(0)-.5*acc)*(.02*speed.G*3.6)
    edges = np.array([v[:10], v[-10:]])
    means = edges.mean(1)
    scatter = np.linalg.norm(edges-means[:, None], axis=2).mean(1).sum()
    error = SETTINGS["local_tilt_g"]*speed.G*3.6*(end-begin)/1000+scatter
    return dict(local_dv_kmh=round(float(np.linalg.norm(means[1]-means[0])), 2),
                local_dv_error_kmh=round(float(error), 2), local_dv_ms=(begin+end)//2,
                local_window_ms=end-begin)


def flight(jump, levelled, series, hits, pole):
    """Look for a small impulse across launch and landing, even at unknown speed."""
    begin, end = jump["start_ms"]-200, jump["landing_ms"]+300
    measured = impulse(levelled, begin, end)
    if not measured:
        return
    jump.update(measured)
    if (pole or jump["speed_trend"] != "unknown" or jump.get("turn_deg", 360) > 35
            or measured["local_dv_kmh"]+measured["local_dv_error_kmh"] > SETTINGS["small_change_kmh"]
            or any(h["start_ms"] < end+500 and h["end_ms"] > begin-500 for h in hits)
            or any(r["status"] == "stop" and begin-800 <= r["t_ms"] < end+800 for r in series)):
        return
    jump["speed_trend"] = "small_change"


def impact(hit, levelled, series, trend, pole):
    """Braking can precede the peak load or occur during a delayed fall."""
    peak = hit["peak_ms"]
    centres = {anchor+offset for anchor in (peak, hit.get("fall_ms", peak))
               for offset in range(-1000, 501, 100)}
    candidates = [m for centre in sorted(centres)
                  if (m := impulse(levelled, centre-500, centre+500))]
    if not candidates:
        return trend
    best = max(candidates, key=lambda m: m["local_dv_kmh"]-m["local_dv_error_kmh"])
    hit.update(best)
    if pole or best["local_dv_kmh"]-best["local_dv_error_kmh"] < SETTINGS["small_change_kmh"]:
        return trend
    if trend == "unknown":
        # A nearby rest can constrain a short braking interval even when
        # the wider comparison around a long fall lacks coverage.
        centre = best["local_dv_ms"]
        pre = [r for r in series if centre-1200 <= r["t_ms"] < centre-600]
        post = [r for r in series if centre+600 <= r["t_ms"] < centre+1200]
        if (len(pre) == len(post) == 3 and all(r["status"] == "short" for r in pre)
                and all(r["status"] in ("short", "stop") for r in post)
                and all(r["status"] in ("short", "stop") for r in series
                        if centre-600 <= r["t_ms"] < centre+600)
                and any(r["status"] == "stop" and centre < r["t_ms"] < centre+2500 for r in series)):
            x, y = (median(r["imu_kmh"] for r in side) for side in (pre, post))
            if (SETTINGS["rapid_loss_kmh"] <= x-y <= best["local_dv_kmh"]+best["local_dv_error_kmh"]
                    and y <= .5*x):
                trend = "slowed"
                hit.update(braking_before_kmh=x, braking_after_kmh=y)
    if trend in ("slowed", "scene_slowed"):
        hit["rapid_braking"] = True
    return trend


def _rotation(axes, up, i, j):
    # Signed horizontal rotation of the camera. The two axes perpendicular
    # to the local vertical contribute equally regardless of mount orientation.
    rotation = axes[j-1:j+2].mean(0) @ axes[i-1:i+2].mean(0).T
    skew = np.array([rotation[2, 1]-rotation[1, 2], rotation[0, 2]-rotation[2, 0],
                     rotation[1, 0]-rotation[0, 1]])
    dot = up @ rotation @ up
    return math.degrees(math.atan2(skew@up, np.trace(rotation)-dot)), math.degrees(math.acos(np.clip(dot, -1, 1)))


def _flow(rows):
    values = [r["flow_per_s"] for r in rows if "flow_per_s" in r and not r.get("height_uncertain")]
    return median(values) if len(values) >= 2 else None


def _stop_after(rows, j, slowest, events):
    """Allow a quiet stop to settle, without joining two separate manoeuvres."""
    follow = SETTINGS["stop_follow_ms"]
    limit = (follow+speed.SETTINGS["stop_ms"])//speed.STEP
    moving = near_rest = 0
    sliding = False
    slowing = True
    previous_flow = None
    for offset, r in enumerate(rows[j:j+limit+1]):
        if (r.get("disrupted") or r["imu_kmh"] is None or r["imu_kmh"] > slowest+3
                or r["t_ms"] != rows[j]["t_ms"]+offset*speed.STEP
                or any(e["start_ms"] <= r["t_ms"] < e["end_ms"] for e in events)):
            break
        # Extend only if the rider had already spent a second near rest.
        if offset*speed.STEP > follow and (near_rest < 1000 or r["imu_kmh"] > 3):
            break
        near_rest = near_rest+speed.STEP if r["imu_kmh"] <= 3 else 0
        slowest = min(slowest, r["imu_kmh"])
        # A low IMU estimate can precede the end of a sliding stop. Allow
        # residual travel only while reliable flow keeps falling from exit.
        # A gap, level glide or renewed push ends this exception.
        flow = r.get("flow_per_s", 0.)
        slowing = (slowing and flow >= 1. and not r.get("height_uncertain")
                   and (previous_flow is None or flow < previous_flow))
        previous_flow = flow
        moving = moving+1 if slowest < 6 and flow >= 1. else 0
        if moving >= 3:
            if not slowing or flow > .8*rows[j+offset-2]["flow_per_s"]:
                break
            sliding = True
        elif sliding and moving:
            # Motion has returned after a dip or missing measurement. Do
            # not grant a second three-bin grace period on the same slide.
            break
        if r["status"] == "stop":
            return r["t_ms"]
    return None


def braking_turns(rows, world, levelled, events):
    """Find rapid speed losses with corroborating rotation and impulse."""
    accel, axes = world
    width = SETTINGS["braking_window_ms"]//speed.STEP
    candidates = []
    for i in range(1, len(rows)-width-1):
        j = i+width
        start, end = rows[i]["t_ms"], rows[j]["t_ms"]
        pre, post = rows[i-1:i+2], rows[j-1:j+2]
        if any(r["imu_kmh"] is None for r in pre+post):
            continue
        x, y = (median(r["imu_kmh"] for r in side) for side in (pre, post))
        loss = x-y
        if x < 12 or loss < max(SETTINGS["rapid_loss_kmh"], .35*x):
            continue
        window = rows[i-1:j+2]
        if (any(r.get("disrupted") or r["status"] == "unknown" for r in window)
                or any(r["status"] == "stop" for r in pre)
                or any(e["start_ms"] < end+600 and e["end_ms"] > start-600 for e in events)):
            continue
        before, after = _flow(pre), _flow(post)
        if before is not None and (before < 1. or after is not None and after > .8*before):
            continue
        optical = before is not None and after is not None and after <= .65*before
        anchored = all(r["status"] in ("short", "stop") for r in window)
        if not (anchored or optical or max(r["imu_error_kmh"] for r in pre+post) < loss*.5):
            continue
        up = accel[max(0, i-15):j+16].mean(0)
        up /= max(float(np.linalg.norm(up)), 1e-6)
        angle, tilt = _rotation(axes, up, i, j)
        if not SETTINGS["braking_turn_deg"] <= abs(angle) <= 135 or tilt > 40:
            continue
        m = impulse(levelled, start, end)
        if (not m or m["local_dv_kmh"]-m["local_dv_error_kmh"] < 4.
                or m["local_dv_kmh"]+m["local_dv_error_kmh"] < loss):
            continue
        # Locate the strongest 600 ms of braking. A later stop is
        # relevant only if travel has not resumed in between.
        k = max(range(i, j-2), key=lambda k: rows[k]["imu_kmh"]-rows[k+3]["imu_kmh"])
        peak = (rows[k]["t_ms"]+rows[k+3]["t_ms"])//2
        # A pan before a straight stop should not count as a braking turn.
        concurrent, _ = _rotation(axes, up, max(i, k-2), min(j, k+5))
        if concurrent*math.copysign(1, angle) < 10:
            continue
        stop = _stop_after(rows, j, y, events)
        score = loss/SETTINGS["rapid_loss_kmh"]*min(abs(angle)/SETTINGS["braking_turn_deg"], 2.)
        event = dict(kind="braking_turn", start_ms=start, end_ms=end, peak_ms=peak,
                     before_kmh=x, after_kmh=y, speed_delta_kmh=round(-loss, 1),
                     heading_change_deg=round(angle, 1), direction="left" if angle > 0 else "right",
                     rapid_braking=True, stopped_after=stop is not None, score=round(score, 2),
                     flow_slowed=optical, **m)
        if stop is not None:
            event["stop_ms"] = stop
        candidates.append(event)
    out = []
    for event in sorted(candidates, key=lambda e: -e["score"]):
        if all(abs(e["peak_ms"]-event["peak_ms"]) > SETTINGS["braking_window_ms"] for e in out):
            out.append(event)
    return out
