"""Local virtual-camera projections from a stitched 360-degree recording."""
from bisect import bisect_left
from io import BytesIO
from fractions import Fraction
from math import atan, ceil, cos, degrees, radians, sin, tan
from subprocess import DEVNULL, PIPE, Popen

import cv2
import numpy as np

from PIL import Image

from .camera import DEFAULT_PROJECTION, REC709, check_projection, probe_frames
from .core import require


def aim(keys, time):
    a = keys[0]
    for b in keys[1:]:
        if time <= b["t"]:
            fraction = max(0, (time - a["t"]) / (b["t"] - a["t"]))
            if a.get("ease") != "linear":
                fraction = fraction * fraction * (3 - 2 * fraction)
            delta = (b.get("yaw", 0) - a.get("yaw", 0) + 180) % 360 - 180
            yaw = (a.get("yaw", 0) + fraction * delta + 180) % 360 - 180
            pose = {"yaw": yaw}
            for name in ("pitch", "roll", "fov"):
                first = a.get(name, 0)
                pose[name] = first + fraction * (b.get(name, 0) - first)
            return pose
        a = b
    return a


def vertical_fov(horizontal, size):
    return 4 * degrees(atan(tan(radians(horizontal / 4)) * size[1] / size[0]))


def filter_for(pose, size):
    width, height = size
    # v360 measures roll in image coordinates, where the vertical axis points down.
    return (f"v360=input=equirect:output=sg:w={width}:h={height}:"
            f"yaw={pose.get('yaw', 0)}:pitch={pose.get('pitch', 0)}:"
            f"roll={-pose.get('roll', 0)}:h_fov={pose['fov']}:"
            f"v_fov={vertical_fov(pose['fov'], size)},setsar=1,"
            "sidedata=mode=delete:type=SPHERICAL")


def frame_window(cfg, asset, keys):
    """Find the frames inside [start, end) using the same clock as the catalogue."""
    lo, hi = asset.get("range", (0, asset["duration_ms"]))
    frames = probe_frames(cfg, asset, lo, hi)
    first = bisect_left(frames, [round(keys[0]["t"] * 1000)])
    end = round(keys[-1]["t"] * 1000) if len(keys) > 1 else hi
    stop = bisect_left(frames, [end])
    require(first < stop, "No spherical frames in the selected interval.")
    return frames, first, stop


def seek_time(asset, pts):
    # Seek to the actual packet, allowing for FFmpeg's microsecond rounding.
    return max(0, float(pts * Fraction(asset["time_base"])) - asset["format_start"] - .000001)


def output_index(asset, first_pts, pts):
    """Match the render's zero-based, constant-rate camera timeline."""
    return round((pts - first_pts) * Fraction(asset["time_base"]) * Fraction(asset["nominal_rate"]))


def frame(cfg, asset, keys, time, size):
    frames, first, stop = frame_window(cfg, asset, keys)
    # Show the frame still on screen at this instant, never the next shot.
    index = max(first, bisect_left(frames, [round(time * 1000) + 1], first, stop) - 1)
    seek = seek_time(asset, frames[index][1])
    position = output_index(asset, frames[first][1], frames[index][1])
    pose_time = keys[0]["t"] + position / float(Fraction(asset["nominal_rate"]))
    raw = cfg.ff("-ss", f"{seek:.6f}", "-i", asset["path"],
                 "-map", f"0:{asset['video_index']}", "-frames:v", 1,
                 "-vf", filter_for(aim(keys, pose_time), size),
                 "-c:v", "png", "-f", "image2pipe", "-")
    require(raw, "Could not decode the requested spherical frame.")
    return Image.open(BytesIO(raw)).convert("RGB")


def sheet(cfg, asset, path, keys, times, size):
    cols = 1
    while True:
        width = 1536 // cols // 2 * 2
        height = max(2, width * size[1] // size[0] // 2 * 2)
        rows = ceil(len(times) / cols)
        if rows * (height + 20) <= 1536:
            break
        cols += 1
    image = Image.new("RGB", (min(cols, len(times)) * width, rows * (height + 20)))
    for i, offset in enumerate(times):
        tile = frame(cfg, asset, keys, keys[0]["t"] + offset / 1000, (width, height))
        image.paste(tile, (i % cols * width, i // cols * (height + 20) + 20))
    image.save(path)


def rays(size, fov, projection=DEFAULT_PROJECTION):
    """Unit camera directions using the same horizontal coverage as reframe360."""
    check_projection(projection, [fov])
    width, height = size
    if projection != DEFAULT_PROJECTION:
        half = radians(fov/2)
        x = ((np.arange(width, dtype=np.float32)+.5)*2/width-1)[None, :]
        y = ((height-1-2*np.arange(height, dtype=np.float32))/width)[:, None]
        if projection == "rectilinear":
            x, y = x*tan(half), y*tan(half)
            z = 1/np.sqrt(1+x*x+y*y)
            return np.stack((x*z, y*z, z), axis=-1)
        if projection == "panini":
            angle = 2*np.arctan(x*tan(half/2))
            elevation = np.arctan(y*tan(half/2)*(1+np.cos(angle)))
            c = np.cos(elevation)
            return np.stack((np.sin(angle)*c, np.sin(elevation), np.cos(angle)*c), axis=-1)
        radius = np.hypot(x, y)
        angle = np.minimum(radius*half, np.pi)
        scale = np.sin(angle)/np.maximum(radius, 1e-9)
        return np.stack((x*scale, y*scale, np.cos(angle)), axis=-1)
    scale = 2 * tan(radians(fov / 4)) / width
    x = (np.arange(width, dtype=np.float32) + .5 - width / 2) * scale
    y = (height / 2 - .5 - np.arange(height, dtype=np.float32)) * scale
    radius = x[None, :] ** 2 + y[:, None] ** 2
    divisor = 1 + radius
    return np.stack((2 * x[None, :] / divisor, 2 * y[:, None] / divisor,
                     (1 - radius) / divisor), axis=-1)


def projection_map(directions, pose, width, height):
    yaw, pitch, roll = (radians(pose.get(axis, 0)) for axis in ("yaw", "pitch", "roll"))
    cy, sy = cos(yaw), sin(yaw)
    cp, sp = cos(pitch), sin(pitch)
    cr, sr = cos(roll), sin(roll)
    # Rotate camera-space directions around roll, pitch and yaw, in that order.
    # Positive pitch looks upward. The image's row coordinate increases downward.
    matrix = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float32) @ np.array(
        [[1, 0, 0], [0, cp, sp], [0, -sp, cp]], dtype=np.float32) @ np.array(
        [[cr, -sr, 0], [sr, cr, 0], [0, 0, 1]], dtype=np.float32)
    world = cv2.transform(directions, matrix)
    x, y, z = (world[:, :, axis] for axis in range(3))
    longitude = np.arctan2(x, z)
    latitude = np.arcsin(np.clip(y, -1, 1))
    map_x = (longitude / (2 * np.pi) + .5) * width - .5
    map_y = np.clip((.5 - latitude / np.pi) * height - .5, 0, height - 1)
    return cv2.convertMaps(map_x, map_y, cv2.CV_16SC2)


def clip(cfg, asset, path, keys, size, *, projection=DEFAULT_PROJECTION):
    start = keys[0]["t"]
    frames, first, stop = frame_window(cfg, asset, keys)
    fps = Fraction(asset["nominal_rate"])
    count = output_index(asset, frames[first][1], frames[stop - 1][1]) + 1
    seek = seek_time(asset, frames[first][1])
    width, height = asset["width"], asset["height"]
    ffmpeg = [cfg.tool("ffmpeg"), "-nostdin", "-v", "error", "-xerror"]
    decode = [*ffmpeg, "-ss", f"{seek:.6f}", "-i", asset["path"],
              "-map", f"0:{asset['video_index']}", "-vf",
              f"trim=end_frame={stop-first},setpts=PTS-STARTPTS,fps={fps}:start_time=0",
              "-frames:v", count, "-an", "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    encode = [*ffmpeg, "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{size[0]}x{size[1]}",
              "-framerate", fps, "-i", "-", "-vf", f"scale=out_color_matrix=bt709:out_range=tv,{REC709}",
              *cfg.encode_args(), "-pix_fmt", "yuv420p", "-y", path]
    previous = None
    directions = mapping = None
    frame_bytes = width * height * 3
    with Popen(list(map(str, decode)), stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL) as reader:
        try:
            with Popen(list(map(str, encode)), stdin=PIPE, stdout=DEVNULL, stderr=DEVNULL) as writer:
                try:
                    for i in range(count):
                        raw = reader.stdout.read(frame_bytes)
                        require(len(raw) == frame_bytes, "GoPro projection ended before the requested frame.")
                        pose = aim(keys, start + i / float(fps))
                        if previous is None or pose["fov"] != previous["fov"]:
                            directions = rays(size, pose["fov"], projection)
                        if pose != previous:
                            mapping = projection_map(directions, pose, width, height)
                        picture = np.frombuffer(raw, np.uint8).reshape(height, width, 3)
                        writer.stdin.write(cv2.remap(picture, *mapping, cv2.INTER_LINEAR,
                                                    borderMode=cv2.BORDER_WRAP).tobytes())
                        previous = pose
                    writer.stdin.close()
                    require(writer.wait(timeout=120) == 0, "Could not encode the GoPro projection.")
                finally:
                    if writer.poll() is None:
                        writer.kill()
            require(reader.wait(timeout=30) == 0, "Could not decode the GoPro source.")
        finally:
            if reader.poll() is None:
                reader.kill()
