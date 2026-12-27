"""Prepare an indexable fixed view of a stitched spherical recording."""
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .core import require, run
from .inventory import check_colour, inspect


def project_flat(cfg, source, output, yaw, pitch, fov):
    source = source.resolve(strict=True)
    output = output.resolve()
    require(source.is_file() and source.suffix.lower() == output.suffix.lower() == ".mp4",
            "Choose an MP4 source and a new MP4 output.")
    require(not output.is_relative_to(source.parent), "Choose an output outside the source folder.")
    require(not output.exists(), "The output already exists.")
    require(-180 <= yaw <= 180 and -90 <= pitch <= 90 and 1 <= fov < 180,
            "Yaw, pitch or field of view is outside its supported range.")
    require(cfg.tools["ffmpeg"] and cfg.tools["ffprobe"], "FFmpeg and FFprobe are required.")

    media = inspect(cfg, source)
    check_colour(media)
    stream = next(s for s in cfg.probe(source)["streams"] if s["index"] == media["video_index"])
    mapping = next((d for d in stream.get("side_data_list", [])
                    if d.get("side_data_type") == "Spherical Mapping"), {})
    require(mapping.get("projection") == "equirectangular" and len(media["layout"]) == 1
            and media["width"] == 2 * media["height"] and not media["rotation"]
            and all(mapping.get(axis, 0) == 0 for axis in ("yaw", "pitch", "roll"))
            and not any(d.get("side_data_type") == "Stereo 3D" for d in stream.get("side_data_list", [])),
            "Expected one upright, monoscopic, stitched equirectangular stream.")

    output.parent.mkdir(parents=True, exist_ok=True)
    projection = (f"v360=input=equirect:output=flat:w=1920:h=1080:"
                  f"yaw={yaw}:pitch={pitch}:h_fov={fov},setsar=1,sidedata=mode=delete:type=SPHERICAL")
    with TemporaryDirectory(dir=output.parent) as folder:
        temporary = Path(folder) / "projection.mp4"
        run([cfg.tools["ffmpeg"], "-nostdin", "-v", "error", "-xerror", "-i", source,
             "-map", f"0:{media['video_index']}", "-map", "0:a:0?", "-map_metadata", "-1",
             "-vf", projection, "-fps_mode", "passthrough", "-c:v", "libx264",
             "-pix_fmt", "yuv420p", "-c:a", "copy", "-movflags", "+faststart", temporary],
            timeout=max(300, media["duration_ms"] / 100))
        projected = inspect(cfg, temporary)
        require(not projected["spherical"], "FFmpeg retained spherical metadata on the flat output.")
        os.link(temporary, output)
    return dict(output=str(output), duration_ms=projected["duration_ms"],
                width=projected["width"], height=projected["height"])
