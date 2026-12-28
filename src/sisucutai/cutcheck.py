"""Describe a planned cut: camera variety, fast camera moves and earlier published use."""
from collections import Counter

from . import published

FAST = 90  # Degrees per second. Faster pans are hard to follow in a finished film.
LOST = 800  # Milliseconds without a measurement, usually behind a snow cloud or a tree.


def mounts(cat, project, inv, shots):
    """Look up the camera placement of each shot in the saved visual observations."""
    from .recap import report
    sources = {s.get("source_project", project) for s in shots}
    samples = {(p, v["asset_id"]): [(item["t"], item["mount"]) for b in v["batches"] for item in b["items"]]
               for p in sources if cat.get("roots", p) for v in report(cat, p)["videos"]}
    out = []
    for shot in shots:
        lo, hi = shot["source_in_ms"], shot["source_out_ms"]
        key = (shot.get("source_project", project), shot["asset_id"])
        rows = [r for r in samples.get(key, []) if lo-5000 <= r[0] <= hi+5000]
        inside = [m for t, m in rows if lo <= t < hi]
        near = sorted(rows, key=lambda r: abs(r[0]-(lo+hi)/2))[:3]
        votes = Counter(m for m in inside or [m for _, m in near] if m != "unknown")
        out.append(votes.most_common(1)[0][0] if votes else inv["assets"][shot["asset_id"]]["kind"]
                   if inv["assets"][shot["asset_id"]]["kind"] == "flat" else "unknown")
    return out


def cameras(names, shots):
    """Share of shots and screen time per placement, plus the longest run without a change."""
    total = sum(s["timeline_out_ms"]-s["timeline_in_ms"] for s in shots)
    out = {}
    for name in dict.fromkeys(names):
        chosen = [s for n, s in zip(names, shots, strict=True) if n == name]
        length = sum(s["timeline_out_ms"]-s["timeline_in_ms"] for s in chosen)
        out[name] = dict(shots=len(chosen), seconds=round(length/1000, 2), share=round(length/total, 3))
    longest, run = dict(mount=None, shots=0), 0
    for i, name in enumerate(names):
        run = run+1 if i and names[i-1] == name else 1
        if run > longest["shots"]:
            longest = dict(mount=name, shots=run, first=shots[i-run+1]["shot_id"], last=shots[i]["shot_id"])
    return dict(sorted(out.items(), key=lambda p: -p[1]["seconds"])), longest


def pans(shot):
    """Return the fastest heading change and its time within the shot."""
    keys = shot.get("keyframes", [])
    best = (0, 0)
    for a, b in zip(keys, keys[1:]):
        speed = abs((b["yaw"]-a["yaw"]+180) % 360-180)/(b["offset_ms"]-a["offset_ms"])*1000
        # A smoothly eased segment peaks at 1.5 times its average speed.
        speed *= 1 if shot.get("ease") == "linear" else 1.5
        best = max(best, (speed, a["offset_ms"]))
    return best


def unmeasured(shot, points):
    """Find the longest time without a tracking measurement. The camera holds or drifts through it."""
    lo, hi = shot["source_in_ms"], shot["source_out_ms"]
    times = [lo, *(p[0] for p in points if lo <= p[0] <= hi), hi]
    return max(((b-a, a) for a, b in zip(times, times[1:])), key=lambda gap: gap[0])


def summary(cat, data):
    from . import film
    shots, inv = data["shots"], film.inventory_for_plan(cat, data)
    names = mounts(cat, data["project"], inv, shots)
    share, run = cameras(names, shots)
    warnings = []
    for shot in shots:
        speed, offset = pans(shot)
        if speed > FAST:
            warnings.append(dict(shot_id=shot["shot_id"], issue="fast_pan", degrees_per_s=round(speed),
                                 at_s=round((shot["timeline_in_ms"]+offset)/1000, 2)))
        if shot["mode"] in ("selfie", "route"):
            points = cat.get("film_motion", film.path_for(inv["assets"][shot["asset_id"]], shot), [])
            gap, start = unmeasured(shot, points)
            if gap >= LOST:
                warnings.append(dict(shot_id=shot["shot_id"], issue="tracking_gap", seconds=round(gap/1000, 2),
                                     at_s=round((shot["timeline_in_ms"]+start-shot["source_in_ms"])/1000, 2)))
    total = shots[-1]["timeline_out_ms"]/1000
    for i, cue in enumerate(data["script"].get("cues", []), 1):
        if cue[2] != "end" and cue[0]+cue[2] > total+.001:
            warnings.append(dict(cue=i, issue="music_cue_too_long", seconds=round(cue[0]+cue[2]-total, 2)))
    return dict(seconds=total, cameras=share, longest_same_camera=run, warnings=warnings,
                published=published.reuse(cat, inv["assets"], shots, data["edit"], data["project"]))
