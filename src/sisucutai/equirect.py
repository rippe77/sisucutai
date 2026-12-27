"""Local virtual-camera projections from spherical video."""
from io import BytesIO
from fractions import Fraction
from math import atan, ceil, cos, degrees, radians, sin, tan
from subprocess import DEVNULL, PIPE, Popen

import cv2
import numpy as np

from PIL import Image

from . import gopro_max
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


def frame(cfg, asset, keys, time, size):
    if asset["kind"] == "gopro_max":
        picture, level = max_frame(cfg, asset, time)
        return max_view(picture, level, aim(keys, time), size)
    duration = asset["duration_ms"] / 1000
    last_frame = asset.get("last_frame_s", duration - 1 / float(Fraction(asset["frame_rate"])))
    # The catalogue rounds PTS and duration to milliseconds. Seek just before
    # the rounding interval so FFmpeg does not skip the selected frame at EOF.
    seek = max(0, min(time, last_frame) + asset["start_s"] - asset["format_start"] - .000501)
    raw = cfg.ff("-ss", f"{seek:.6f}", "-i", asset["path"],
                 "-map", f"0:{asset['video_index']}", "-frames:v", 1,
                 "-vf", filter_for(aim(keys, time), size),
                 "-c:v", "png", "-f", "image2pipe", "-")
    require(raw, "Could not decode the requested spherical frame.")
    return Image.open(BytesIO(raw)).convert("RGB")


def max_frame(cfg, asset, time):
    index = gopro_max.frame_number(asset, time)
    levels = gopro_max.levels(cfg, asset)
    raw = cfg.ff(*gopro_max.decoder(asset, index), "-frames:v", 1, "-an",
                 "-pix_fmt", "bgr24", "-f", "rawvideo", "-")
    require(len(raw) == 2 * asset["height"] * asset["width"] * 3,
            "Could not decode both GoPro MAX rows.")
    return gopro_max.unpack(raw), levels[index] if levels is not None else None


def max_view(picture, level, pose, size):
    directions = rays(size, pose["fov"])
    mapping = gopro_max.projection_map(rotate(directions, pose, level))
    view = cv2.remap(picture, *mapping, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    return Image.fromarray(cv2.cvtColor(view, cv2.COLOR_BGR2RGB))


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


def rays(size, fov):
    width, height = size
    scale = 2 * tan(radians(fov / 4)) / width
    x = (np.arange(width, dtype=np.float32) + .5 - width / 2) * scale
    y = (height / 2 - .5 - np.arange(height, dtype=np.float32)) * scale
    radius = x[None, :] ** 2 + y[:, None] ** 2
    divisor = 1 + radius
    return np.stack((2 * x[None, :] / divisor, 2 * y[:, None] / divisor,
                     (1 - radius) / divisor), axis=-1)


def rotate(directions, pose, level=None):
    yaw, pitch, roll = (radians(pose.get(axis, 0)) for axis in ("yaw", "pitch", "roll"))
    cy, sy = cos(yaw), sin(yaw)
    cp, sp = cos(pitch), sin(pitch)
    cr, sr = cos(roll), sin(roll)
    # Rotate camera-space directions around roll, pitch and yaw, in that order.
    # Positive pitch looks upward. The image's row coordinate increases downward.
    matrix = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]], dtype=np.float32) @ np.array(
        [[1, 0, 0], [0, cp, sp], [0, -sp, cp]], dtype=np.float32) @ np.array(
        [[cr, -sr, 0], [sr, cr, 0], [0, 0, 1]], dtype=np.float32)
    if level is not None:
        matrix = level @ matrix
    return cv2.transform(directions, matrix)


def projection_map(directions, pose, width, height):
    world = rotate(directions, pose)
    x, y, z = (world[:, :, axis] for axis in range(3))
    longitude = np.arctan2(x, z)
    latitude = np.arcsin(np.clip(y, -1, 1))
    map_x = (longitude / (2 * np.pi) + .5) * width - .5
    map_y = np.clip((.5 - latitude / np.pi) * height - .5, 0, height - 1)
    return cv2.convertMaps(map_x, map_y, cv2.CV_16SC2)


def clip(cfg, asset, path, keys, size):
    start = keys[0]["t"]
    length = keys[-1]["t"] - start
    fps = Fraction(asset["nominal_rate"])
    count = max(1, round(length * fps))
    seek = max(0, start + asset["start_s"] - asset["format_start"])
    width, height = asset["width"], asset["height"]
    ffmpeg = [cfg.tool("ffmpeg"), "-nostdin", "-v", "error", "-xerror"]
    native_max = asset["kind"] == "gopro_max"
    border = cv2.BORDER_REPLICATE if native_max else cv2.BORDER_WRAP
    levels = None
    if native_max:
        first = gopro_max.frame_number(asset, start)
        count = min(count, asset["paired_frames"] - first)
        levels = gopro_max.levels(cfg, asset)
        inputs = gopro_max.decoder(asset, first)
        height *= 2
    else:
        inputs = ["-ss", f"{seek:.6f}", "-i", asset["path"],
                  "-map", f"0:{asset['video_index']}", "-vf", f"fps={fps}:start_time=0"]
    decode = [*ffmpeg, *inputs, "-frames:v", count, "-an", "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    encode = [*ffmpeg, "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{size[0]}x{size[1]}",
              "-framerate", fps, "-i", "-", "-vf", "scale=out_color_matrix=bt709:out_range=tv,"
              "format=yuv420p,setparams=range=limited:color_primaries=bt709:color_trc=bt709:colorspace=bt709",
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
                            directions = rays(size, pose["fov"])
                        if pose != previous or (levels is not None and
                                                not np.array_equal(levels[first+i], levels[first+i-1])):
                            if native_max:
                                level = levels[first + i] if levels is not None else None
                                mapping = gopro_max.projection_map(rotate(directions, pose, level))
                            else:
                                mapping = projection_map(directions, pose, width, height)
                        if native_max:
                            picture = gopro_max.unpack(raw)
                        else:
                            picture = np.frombuffer(raw, np.uint8).reshape(height, width, 3)
                        view = cv2.remap(picture, *mapping, cv2.INTER_LINEAR, borderMode=border)
                        writer.stdin.write(view.tobytes())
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
