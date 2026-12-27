from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from sisucutai import camera, finish, inventory, luna
from sisucutai.core import Config, ROOT, ScoutError, digest
from sisucutai.equirect import aim, frame, projection_map, rays


def test_virtual_camera_wraps_at_the_longitude_seam():
    keys = [
        {"t": 0, "yaw": 170, "pitch": 0, "fov": 100, "ease": "linear"},
        {"t": 2, "yaw": -170, "pitch": 20, "fov": 100},
    ]
    size = (5, 3)
    directions = rays(size, 100)
    centers = []
    for time in (0, 0.5, 1, 1.5, 2):
        fixed, fractions = projection_map(directions, aim(keys, time), 360, 180)
        longitude, latitude = cv2.convertMaps(fixed, fractions, cv2.CV_32FC1)
        centers.append(((longitude[1, 2] + .5) % 360, latitude[1, 2] + .5))
    assert [x for x, _ in centers] == pytest.approx([350, 355, 0, 5, 10], abs=.04)
    assert [y for _, y in centers] == pytest.approx([90, 85, 80, 75, 70], abs=.04)


def test_spherical_inspection_uses_absolute_times(tmp_path, monkeypatch):
    a = dict(kind="equirect", mapping={"verified": True}, range=[500, 3000])
    moments = [1200, 1560]

    def project(cfg, asset, times, views):
        assert times == moments and views == camera.VIEWS
        return {t: {v: Image.new("RGB", (16, 9)) for v in views} for t in times}

    monkeypatch.setattr(camera, "project", project)
    path = tmp_path / "inspect.jpg"
    camera.native(None, a, "inspect-sphere", path, [dict(t=1.2)], moments)
    with Image.open(path) as sheet:
        assert sheet.size == (4 * 320, 2 * 204)


def test_alias_keeps_existing_codex_cache_keys(monkeypatch):
    cfg = SimpleNamespace(vision={"workers": 1})
    engine = luna.Luna(SimpleNamespace(cfg=cfg))
    legacy = {key: luna.LAYOUT[key] for key in ("x4", "flat")}
    assert engine.key == digest(engine.backend, luna.MODEL, luna.EFFORT, luna.PROMPT, legacy,
                                luna.SCHEMA, luna.schema(["flat"], luna.LIMIT), "jpeg90-v1")
    monkeypatch.setattr(luna, "invoke", lambda prompt, *args: prompt)
    assert luna.request([None], "equirect", list(camera.VIEWS)) == luna.request(
        [None], "x4", list(camera.VIEWS))


def test_only_pad_verified_stitched_audio_tail():
    a = dict(kind="equirect", audio=True, start_s=0, format_start=0, path="test.mp4")
    packets = [dict(pts_time="1.98", duration_time="0.02")]
    cfg = SimpleNamespace(ff=lambda *args: b"", probe=lambda *args: dict(packets=packets))
    report = {}
    with pytest.raises(ScoutError, match="audio ended"):
        finish.sound(cfg, a, 1, finish.RATE)
    silence = finish.sound(cfg, a, 2, finish.RATE, report=report)
    assert silence.shape == (finish.RATE, 2) and report["padded_tail_ms"] == 1000
    with pytest.raises(ScoutError, match="audio ended"):
        finish.sound(cfg, dict(a, kind="flat"), 2, finish.RATE)


def test_stitched_export_uses_actual_last_pts_when_duration_is_inconsistent():
    packets = [dict(pts_time="78.711967", duration_time="0.033366"),
               dict(pts_time="78.678600", duration_time="0.033367"),
               dict(pts_time="80", flags="_D_")]
    cfg = SimpleNamespace(probe=lambda *args: dict(packets=packets))
    video = dict(index=0, r_frame_rate="30000/1001", nb_frames="2360")
    media = dict(start_s=0, duration_ms=78211)
    inventory.stitched_timing(cfg, "test.mp4", video, media)
    assert media["duration_ms"] == 78745 and media["last_frame_s"] == 78.711967


def test_preview_matches_render_roll_and_decodes_last_frame(tmp_path):
    cfg = Config(ROOT / "settings.example.toml")
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    src = tmp_path / "pattern.mp4"
    cfg.ff("-f", "lavfi", "-i", "testsrc2=s=640x320:r=30000/1001",
           "-frames:v", 32, "-c:v", "libx264", src)
    a = dict(inventory.inspect(cfg, src), kind="equirect")
    pose = dict(t=0, yaw=45, pitch=20, roll=15, fov=110)
    size = (256, 256)
    raw = cfg.ff("-i", src, "-frames:v", 1, "-f", "rawvideo", "-pix_fmt", "bgr24", "-")
    image = np.frombuffer(raw, np.uint8).reshape(320, 640, 3)
    maps = projection_map(rays(size, pose["fov"]), pose, 640, 320)
    rendered = cv2.remap(image, *maps, cv2.INTER_LINEAR, borderMode=cv2.BORDER_WRAP)
    preview = np.asarray(frame(cfg, a, [pose], 0, size))[:, :, ::-1]
    assert cv2.absdiff(preview, rendered).mean() < 6
    assert frame(cfg, a, [pose], (a["duration_ms"] - 1) / 1000, size).size == size
