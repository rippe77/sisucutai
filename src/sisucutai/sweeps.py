"""Local candidates for a moving viewpoint over a stationary subject on snow."""
from math import atan2, degrees, hypot, tan, radians, atan

import cv2
import numpy as np
from PIL import Image

from .core import digest


def foreground(image, fov):
    """Estimate a compact dark foreground region in the downward X4 panel."""
    if image.size != (640,680):
        return None
    tile = np.asarray(image.crop((160,360,480,680)).convert("L"))
    centre = 159.5
    y,x = np.ogrid[:320,:320]
    radius = np.hypot(x-centre,y-centre)
    if np.median(tile[radius<64]) < 146:
        return None
    mask = ((tile<102) & (radius<110)).astype("uint8")
    mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((3,3), np.uint8))
    _,_,stats,points = cv2.connectedComponentsWithStats(mask)
    choices = []
    for (_,_,w,h,area), (cx,cy) in zip(stats[1:],points[1:]):
        dx,dy = cx-centre,centre-cy
        r = hypot(dx,dy)
        if 52 <= area <= 3400 and 5 <= min(w,h) and max(w,h) <= 84 and 17 <= r <= 103:
            pitch = degrees(2*atan(r*tan(radians(fov/4))/160))-90
            choices.append((area,round(degrees(atan2(dx,dy)),1),round(pitch,1)))
    if not choices:
        return None
    choices.sort(reverse=True)
    if len(choices)>1 and choices[1][0] > choices[0][0]*.78:
        return None
    _,yaw,pitch = choices[0]
    return yaw,pitch


def intervals(points):
    """Require vertical lift or sustained rotation. Never infer the physical rig from motion."""
    found = []
    for i, (start,y0,p0) in enumerate(points):
        group = [(start,y0,p0)]
        for j in range(i+1, len(points)):
            t,y,p = points[j]
            if t-start>12500 or t-group[-1][0]>5100:
                break
            if t-group[-1][0]>=450:
                group.append((t,y,p))
        if len(group)<3 or group[-1][0]-start<2400:
            continue
        _,yaw,pitch = np.asarray(group).T
        delta = (np.diff(yaw)+180)%360-180
        arc = abs(delta.sum())
        lift = float(np.ptp(pitch))
        if pitch.min()>-19:
            continue
        if arc>=75 and arc>=.76*abs(delta).sum() and abs(delta).max()<168:
            tags = ["camera_sweep","orbit_candidate"]
        elif lift>=32 and abs(delta).max()<100:
            tags = ["camera_sweep","height_change_candidate"]
        else:
            continue
        found.append(dict(start_ms=start,end_ms=group[-1][0],tags=tags,
                          estimated_arc_deg=round(float(arc)),pitch_range_deg=round(lift),
                          evidence=[list(q) for q in group]))
    # Keep one representative window per overlapping move.
    selected = []
    for move in sorted(found, key=lambda x: (-len(x["evidence"]), -x["pitch_range_deg"])):
        if not any(other["start_ms"] < move["end_ms"] and move["start_ms"] < other["end_ms"]
                   for other in selected):
            selected.append(move)
    return sorted(selected, key=lambda x: x["start_ms"])


def cache_key(video, fov):
    return digest("snow-sweep-v2", fov, video["asset_id"], video.get("corrections", []),
                  [b.get("key") for b in video["batches"]],
                  [b.get("key") for b in video.get("reviews", [])])


def candidates(video, folder, fov):
    samples = [(item,b["key"]) for b in video["batches"] for item in b["items"] if b.get("key")]
    cues = " ".join(" ".join([s.get("setting",""),s["cue"],*s.get("tags",[])]) for s,k in samples).lower()
    if not any(w in cues for w in ("snow","skiing","skis","wind_ripples")):
        return []
    stationary = ("standing","scenery","posing","pose","stopped","stop","panorama","stationary")
    if not any(word in cues for word in ("person","ski","jacket","pants","rider","figure")):
        return []
    points, moves = [], []
    for item,key in sorted(samples,key=lambda row:row[0]["t"]):
        if not item["activity"].lower().replace(" ","_").startswith(stationary):
            # A change of activity breaks continuity even when the image gap is short.
            moves.extend(intervals(points))
            points = []
            continue
        path = folder / f"{key}-{item['t']}.jpg"
        try:
            with Image.open(path) as im:
                fit = foreground(im,fov)
        except OSError:
            continue
        if fit:
            points.append((item["t"], *fit))
    return moves + intervals(points)


def attach(cat, result, fov, refresh=False):
    """Report reading uses SQLite only. A refresh uses cached reduced sheets and no model."""
    folder = cat.cfg.root/"projects"/result["project"]/"recap-frames"
    for video in result["videos"]:
        video.pop("sweeps", None)
        if not video.get("adaptive_complete") or not video["asset_id"].startswith("x4-"):
            continue
        key = cache_key(video, fov)
        if refresh:
            hints = candidates(video, folder, fov)
            if hints:
                cat.put("sweep_candidates", key, hints)
        hints = cat.get("sweep_candidates", key, [])
        if hints:
            video["sweeps"] = hints
