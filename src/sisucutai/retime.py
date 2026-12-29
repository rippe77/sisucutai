"""A shot's playback clock. Script times are output seconds, camera measurements are source ms."""
from fractions import Fraction
import math

import numpy as np

from .core import require


def number(value):
    return type(value) in (float, int) and math.isfinite(value)


def controls(script):
    ids = {f"s{i+1:02d}" for i in range(len(script["cuts"]))}
    for key in ("shot_speed", "frame_sampling", "flat_zooms", "sync_events", "cut_offsets_ms"):
        rows = script.get(key, {})
        require(isinstance(rows, dict) and rows.keys() <= ids, f"Use shot IDs in {key}.")
    offsets = script.get("cut_offsets_ms", {})
    require("s01" not in offsets and all(type(v) is int for v in offsets.values()),
            "Use integer offsets at incoming cuts after s01.")
    edges = [offsets.get(f"s{i+1:02d}", 0) for i in range(len(ids))]+[0]
    return edges


def keys(rows, length, columns, name):
    require(isinstance(rows, list) and 2 <= len(rows) <= 16, f"Use 2 to 16 keys in {name}.")
    out = []
    for row in rows:
        require(isinstance(row, list) and len(row) == columns and all(number(v) for v in row[1:]),
                f"Invalid {name} key.")
        t = row[0]
        require(t == "end" or number(t), f"Invalid {name} time.")
        at = length if t == "end" else round(t*1000)
        require(0 <= at <= length and (not out or at > out[-1][0]), f"Increase {name} times.")
        out.append([at, *row[1:]])
    require(out[0][0] == 0 and out[-1][0] == length, f"Span the output shot in {name}.")
    return out


def plan(script, sid, length, mode, asset):
    """Integrate piecewise linear playback rates. Round only the final source boundary."""
    spec = script.get("shot_speed", {}).get(sid, 1)
    if number(spec):
        spec = [[0, spec], ["end", spec]]
    points = keys(spec, length, 2, "shot_speed")
    require(all(.25 <= rate <= 4 for _,rate in points), "Use speeds from 0.25 to 4.")
    sampling = script.get("frame_sampling", {}).get(sid, "frames")
    require(sampling in ("frames", "blend", "motion"), "Choose frames, blend or motion.")
    result = {}
    if any(v != 1 for _,v in points):
        curve = [[0, points[0][1], 0]]
        for (t, v), (end, w) in zip(points, points[1:]):
            curve.append([end, w, curve[-1][2]+(end-t)*(v+w)/2])
        result.update(speed_curve=curve, frame_sampling=sampling,
                      source_fps=float(Fraction(asset["nominal_rate"])))
        consumed = round(curve[-1][2])
    else:
        require(sampling == "frames", "Interpolation needs a speed change.")
        consumed = length
    if sid in script.get("flat_zooms", {}):
        require(mode == "flat", "Use flat_zooms on flat shots. Use camera keys for 360 video.")
        zoom = keys(script["flat_zooms"][sid], length, 4, "flat_zooms")
        require(all(1 <= z <= 4 and 0 <= x <= 1 and 0 <= y <= 1 for t,z,x,y in zoom),
                "Use zoom 1 to 4 and centres in the unit square.")
        result["zoom_keys"] = zoom
    return consumed, result


def duration_ms(shot):
    """Only retimed shots have different source and screen durations."""
    if "speed_curve" in shot:
        return shot["speed_curve"][-1][0]
    return shot["source_out_ms"]-shot["source_in_ms"]


def source_ms(shot, t):
    """Output offset to recording offset. Continue the edge rate across split audio cuts."""
    curve = shot.get("speed_curve")
    if not curve:
        return t
    if t < 0:
        return t*curve[0][1]
    for (a,v,s), (b,w,_) in zip(curve,curve[1:]):
        if t < b:
            return s+(t-a)*(v+.5*(w-v)*(t-a)/(b-a))
    b,w,end = curve[-1]
    return end+(t-b)*w


def output_ms(shot, value):
    """Invert the integrated rate without subtracting nearly equal square roots."""
    curve = shot.get("speed_curve")
    if not curve:
        return value
    if value < 0:
        return value/curve[0][1]
    for (a,v,s), (b,w,end) in zip(curve,curve[1:]):
        if value < end:
            return a+2*(value-s)/(v+math.sqrt(max(0, v*v+2*(w-v)*(value-s)/(b-a))))
    b,w,end = curve[-1]
    return b+(value-end)/w


def audio(samples, shot):
    """Sample stereo at the picture's instantaneous source time. Pitch follows speed."""
    curve = shot["speed_curve"]
    first = shot.get("audio_start_offset_ms", 0)
    last = shot.get("audio_end_offset_ms", curve[-1][0])
    offset = shot["source_in_ms"]-shot.get("audio_in_ms",shot["source_in_ms"])
    result = np.empty(((last-first)*48,2),np.float32)
    # Suppress foldback on fast sections. Vary the low-pass cutoff with the local rate.
    for i in range(0,len(result),48000):
        block = result[i:i+48000]
        t = first+(i+np.arange(len(block)))/48
        pos = np.interp(t, [p[0] for p in curve], [p[1] for p in curve])
        x = np.where(t < 0, t*curve[0][1], curve[-1][2]+(t-curve[-1][0])*curve[-1][1])
        for (a,v,s), (b,w,_) in zip(curve,curve[1:]):
            mask = (t >= a) & (t < b)
            d = t[mask]-a
            x[mask] = s+d*(v+.5*(w-v)*d/(b-a))
        x = (x+offset)*48
        # A windowed sinc gives fractional sample positions and avoids zipper noise on ramps.
        radius = 12
        centre = np.floor(x).astype(int)
        width = np.maximum(1., pos)
        total = np.zeros(len(x))
        mix = np.zeros(block.shape)
        for k in range(1-radius,radius+1):
            delta = centre+k-x
            weight = np.sinc(delta/width)*np.sinc(delta/radius)
            mix += samples[np.clip(centre+k,0,len(samples)-1)]*weight[:,None]
            total += weight
        block[:] = mix/total[:,None]
    return result


def frames(ms):
    """Convert integer milliseconds to a 30 fps frame count or boundary, rounding halves up."""
    return (ms*3+50)//100


def output_clock(shot):
    """Sample exactly the shot's frames at 30 fps. Repeat the last one if a recording ends just short."""
    return (f"fps=30,tpad=stop_mode=clone:stop_duration=0.25,trim=end_frame={frames(duration_ms(shot))},"
            "setpts=N/(30*TB)")


def interpolated_fps(shot):
    """The rate needed to fill the slowest part, or None when the recorded frames suffice."""
    if shot.get("frame_sampling", "frames") == "frames":
        return None
    fps = math.ceil(30/min(v for _,v,_ in shot["speed_curve"]))
    return fps if fps > shot["source_fps"] else None


def lookahead_ms(shot, stop):
    """Recording to read past the cut, up to stop. The last pictures need a later frame to move towards."""
    if not interpolated_fps(shot):
        return 0
    return max(0, min(round(4000/shot["source_fps"]), stop-shot["source_out_ms"]))


def playback_filter(shot):
    """Retimestamp native frames before sampling the output clock at 30 fps."""
    curve = shot["speed_curve"]
    filters = ["settb=AVTB", "setpts=PTS-STARTPTS"]
    # Hold the last frame if the recording ends here. The output clock drops anything past the cut.
    filters.append("tpad=stop_mode=clone:stop_duration=0.25")
    if fps := interpolated_fps(shot):
        filters.append(f"framerate=fps={fps}" if shot["frame_sampling"] == "blend"
                       else f"minterpolate=fps={fps}:mi_mode=mci")
    b,w,end = curve[-1]
    expr = f"({b}+(T*1000-{end:.12g})/{w:.12g})"
    for (a,v,s), (b,w,end) in reversed(list(zip(curve,curve[1:]))):
        d = f"(T*1000-{s:.12g})"
        inside = f"{v*v:.12g}+({2*(w-v)/(b-a):.12g})*{d}"
        expr = f"if(lt(T*1000,{end:.12g}),{a}+2*{d}/({v:.12g}+sqrt(max(0,{inside}))),{expr})"
    filters.extend(["settb=AVTB", f"setpts='{expr}/1000/TB'", output_clock(shot)])
    return ",".join(filters)


def zoom_filter(shot, width, height):
    """Zoom about a chosen point in a centre-filled delivery frame, after retiming."""
    rows = shot["zoom_keys"]

    def channel(index):
        expr = f"{rows[0][index]:.10g}"
        for a,b in zip(rows,rows[1:]):
            delta = b[index]-a[index]
            if delta:
                # A cosine ease holds at each chosen composition.
                u = f"clip((in*1000/30-{a[0]})/{b[0]-a[0]},0,1)"
                expr += f"+({delta/2:.10g})*(1-cos(PI*{u}))"
        return expr

    x = f"clip(iw*({channel(2)})-iw/zoom/2,0,iw-iw/zoom)"
    y = f"clip(ih*({channel(3)})-ih/zoom/2,0,ih-ih/zoom)"
    return (f"crop='trunc(min(iw,ih*{width}/{height})/2)*2':'trunc(min(ih,iw*{height}/{width})/2)*2',"
            f"zoompan=z='{channel(1)}':x='{x}':y='{y}':d=1:s={width}x{height}:fps=30,setsar=1")
