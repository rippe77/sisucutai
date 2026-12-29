from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from PIL import Image

from sisucutai import camera, finish, inventory, luna, tracking
from sisucutai.core import Config, ROOT, ScoutError, digest, publish
from sisucutai.equirect import aim, clip, frame, projection_map, rays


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
    media = dict(start_s=0, duration_ms=78211, video_index=0, nominal_rate="30000/1001", nb_frames="2360")
    inventory.stitched_timing(cfg, "test.mp4", media)
    assert media["duration_ms"] == 78745 and media["last_frame_s"] == 78.711967


@pytest.mark.parametrize("stereo, accepted", [(None, True), ("2D", True), ("top and bottom", False)])
def test_stitched_mono_metadata(tmp_path, stereo, accepted):
    source = tmp_path / "source.mp4"
    source.touch()
    tags = [dict(side_data_type="Spherical Mapping", projection="equirectangular")]
    if stereo:
        tags.append(dict(side_data_type="Stereo 3D", type=stereo))
    video = dict(codec_type="video", index=0, width=640, height=320, time_base="1/90000",
                 r_frame_rate="30/1", duration="2", side_data_list=tags)
    cfg = SimpleNamespace(probe=lambda _: dict(streams=[video], format={}))
    assert inventory.inspect(cfg, source)["equirect"] is accepted


def test_stereographic_anchor_round_trip():
    pose = camera.VIEWS["v2"]
    point = dict(t=20, target_confidence=1, mode="detail", view="v2",
                 x=300.5/384, y=75.5/216)
    segment = dict(samples=[point], mode="detail")
    _, yaw, pitch, _ = tracking.anchor_run(segment, 20, stereographic=True)[0]
    maps = projection_map(rays((384, 216), pose["fov"]), pose, 3600, 1800)
    x, y = cv2.convertMaps(*maps, cv2.CV_32FC1)
    assert yaw == pytest.approx((x[75, 300] + .5) / 10 - 180, abs=.01)
    assert pitch == pytest.approx(90 - (y[75, 300] + .5) / 10, abs=.01)


def test_spherical_clip_uses_rec709_for_saturated_colours(tmp_path):
    cfg = Config(ROOT / "settings.example.toml")
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    src, out = tmp_path / "red.mp4", tmp_path / "view.mp4"
    cfg.ff("-f", "lavfi", "-i", "color=red:s=256x128:r=30", "-frames:v", 6,
           "-c:v", "libx264", src)
    a = dict(inventory.inspect(cfg, src), kind="equirect")
    clip(cfg, a, out, [dict(t=t, fov=90) for t in (0, .2)], (160, 90))
    assert inventory.inspect(cfg, out)["colour"] == dict(
        color_space="bt709", color_range="tv", color_transfer="bt709", color_primaries="bt709")
    raw = cfg.ff("-i", out, "-frames:v", 1, "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    assert raw[0] > 245 and max(raw[1:3]) < 8


def test_mixed_film_keeps_all_frames_across_colour_changes(tmp_path, monkeypatch):
    cfg = Config(ROOT / "settings.example.toml")
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    cfg.root = tmp_path
    src, audio = tmp_path / "input.mp4", tmp_path / "silence.wav"
    cfg.ff("-f", "lavfi", "-i", "testsrc2=s=320x160:r=30:d=6", "-c:v", "libx264", src)
    cfg.ff("-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo", "-t", 6.2, audio)
    monkeypatch.setattr(finish, "lettering", lambda size, path, *_: Image.new("RGBA", size).save(path))
    monkeypatch.setattr(finish, "mix", lambda *_: audio)
    base = inventory.inspect(cfg, src)
    assets = {k: dict(base, kind=k, sha256=k, mapping={"verified": True}) for k in ("flat", "equirect")}
    cat = SimpleNamespace(cfg=cfg, inventory=lambda _: dict(id="id", assets=assets),
                          put=lambda *args: None, get=lambda table, key, default: default)
    shots = []
    elapsed = 0
    for kind, start, end in [("flat", 0, 3000), ("equirect", 0, 200), ("flat", 3000, 6000)]:
        elapsed += end - start
        shots.append(dict(shot_id=str(elapsed), kind=kind, asset_id=kind, source_in_ms=start,
                          source_out_ms=end, timeline_out_ms=elapsed))
    shots[1]["keyframes"] = [dict(offset_ms=t, **camera.VIEWS["v1"]) for t in (0, 200)]
    script = dict(manifest="id", title=[], credit="", name="test", license="", title_time=[0, 1],
                  aspect="16:9")
    data = dict(script=script, shots=shots, project="test", edit="mixed", revision=1, size=[320, 180])
    publish(tmp_path / "preview.json", dict(plan=digest(data)))
    output = finish.render(cat, data, tmp_path)["video"]
    assert int(cfg.probe(output)["streams"][0]["nb_frames"]) == 186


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


@pytest.mark.parametrize("rate, timescale, first, start, end", [
    ("30", 90000, 29, 967, 1967),
    ("30000/1001", 90000, 29, 968, 1969),
    ("30000/1001", 600, 28, 935, 1935),  # Coarse MP4 clock
    ("24000/1001", 24000, 28, 1130, 2417),  # Cuts between frames
])
def test_stitched_preview_and_render_agree_at_both_cuts(tmp_path, rate, timescale, first, start, end):
    cfg = Config(ROOT / "settings.example.toml")
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    src, out, sheet = tmp_path / "cuts.mp4", tmp_path / "clip.mp4", tmp_path / "preview.jpg"
    # Only the first and last frames inside the cut are red. Both neighbours are blue.
    cfg.ff("-f", "lavfi", "-i", f"color=blue:s=256x128:r={rate}", "-frames:v", 65,
           "-vf", f"drawbox=c=red:t=fill:enable='eq(n,{first})+eq(n,{first+29})'",
           "-c:v", "libx264", "-video_track_timescale", timescale, "-output_ts_offset", 3, src)
    asset = dict(inventory.inspect(cfg, src), kind="equirect", mapping={"verified": True})
    keys = [dict(t=t / 1000, fov=90) for t in (start, end)]
    offsets = [0, (end - start) // 2, end - start - 1]
    camera.native(cfg, asset, "preview-reframe", sheet, keys, offsets)
    with Image.open(sheet) as image:
        preview = [tile.getpixel((192, 108)) for tile in camera.tiles(image, len(offsets))]
    camera.native(cfg, asset, "reframe-clip", out, keys, size=(160, 90), original=True)
    raw = cfg.ff("-i", out, "-pix_fmt", "rgb24", "-f", "rawvideo", "-")
    rendered = np.frombuffer(raw, np.uint8).reshape(-1, 90, 160, 3)
    assert len(rendered) == 30
    expected = [0, 2, 0]  # red, blue, red
    assert np.argmax(preview, axis=1).tolist() == expected
    assert np.argmax(rendered[[0, 15, -1], 45, 80], axis=1).tolist() == expected
