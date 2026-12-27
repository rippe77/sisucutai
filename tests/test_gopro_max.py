import struct

import cv2
import numpy as np
import pytest

from sisucutai import camera, film, gopro_max, inventory, library, recap
from sisucutai.core import Catalog, Config, ROOT, ScoutError


def video(index, count):
    return dict(index=index, codec_type="video", codec_name="hevc", width=4096, height=1344,
                time_base="1/90000", start_pts=0, duration_ts=count * 3003, nb_frames=str(count),
                duration=str(count * 1001 / 30000), avg_frame_rate="30000/1001",
                r_frame_rate="30000/1001", tags={"handler_name": "\x0bGoPro H.265"})


def test_card_import_reuse_and_optional_lrv(tmp_path, monkeypatch):
    cfg = Config(ROOT / "settings.example.toml")
    cfg.root = tmp_path / "data"
    cfg.vision.update(backend="mock")
    cfg.tools["reframe360"] = None
    streams = [video(0, 1522), dict(index=1, codec_type="audio", channels=2), video(5, 1521)]
    monkeypatch.setattr(cfg, "probe", lambda path: {"streams": streams, "format": {}})
    root = tmp_path / "card"
    root.mkdir()
    (root / "GS010001.360").write_bytes(b"fixture")
    preview = root / "gs010001.LRV"
    preview.write_bytes(b"preview")
    cat = Catalog(cfg)
    try:
        result = library.index(cat, "card", [root])
        assert result["asset_count"] == 1 and not result["unresolved"]
        inv = cat.inventory("card")
        asset, = inv["assets"].values()
        assert asset["kind"] == "gopro_max" and asset["second_video_index"] == 5
        assert asset["range"] == [0, 50751] and asset["audio"]["channels"] == 2
        assert gopro_max.frame_number(asset, 50.750) == 1520
        assert camera.view_map(asset) == camera.VIEWS
        observation = recap.shape(asset["kind"], 1)["properties"]["items"]["items"]
        assert observation["properties"]["view"]["enum"] == list(camera.VIEWS)
        cut = [1, 49.75, 1.001, "keys", [[0, 170, -10, 100], [1.001, -170, -12, 100]], "Pan."]
        shot, = film.compile_shots(inv, dict(manifest=inv["id"], cuts=[cut]))
        assert shot["source_out_ms"] == 50751
        preview.unlink()
        assert library.index(cat, "card")["reused_files"] == 1
        assert cat.inventory("card")["id"] == inv["id"]
        inventory.register(cat, "pilot", root)
        assert inventory.scan(cat, "pilot")["kinds"] == ["gopro_max"]
        with pytest.raises(ScoutError):
            inventory.scan(cat, "pilot", {"GS010001.360": {"kind": "flat"}})
    finally:
        cat.db.close()


@pytest.mark.parametrize("change", [
    {"start_pts": 3003}, {"avg_frame_rate": "30/1"}, {"height": 1024}, {"nb_frames": "1510"},
    {"codec_name": "h264"}, {"color_transfer": "smpte2084"}, {"tags": {}},
])
def test_reject_incompatible_rows(change):
    with pytest.raises(ScoutError):
        gopro_max.describe([video(0, 1522), dict(video(5, 1521), **change)], [])


def test_cube_face_centres_and_rotations():
    rays = np.array([[[0, 0, 1], [1, 0, 0], [0, 0, -1], [-1, 0, 0], [0, 1, 0], [0, -1, 0]],
                     [[.5, 0, 1], [1, 0, .5], [.5, 0, -1], [-1, 0, .5], [.5, 1, 0], [.5, -1, 0]]],
                    dtype=np.float32)
    x, y = cv2.convertMaps(*gopro_max.projection_map(rays), cv2.CV_32FC1)
    np.testing.assert_allclose(x[0] + .5, [1984, 3312, 1984, 656, 3312, 656])
    np.testing.assert_allclose(y[0] + .5, [672, 672, 2016, 672, 2016, 2016])
    assert x[1, 0] > x[0, 0] and x[1, 1] < x[0, 1] and x[1, 3] > x[0, 3]
    assert all(y[1, i] < y[0, i] for i in (2, 4, 5))


def test_overlap_blends_both_rows():
    frame = np.zeros((2688, 4096, 3), np.uint8)
    frame[:, 688:3408] = 100
    frame[:, 3408:] = 200
    packed = gopro_max.unpack(frame)
    assert packed.shape == (2688, 3968, 3)
    for row in (0, 1344):
        for start, base in ((624, 0), (3280, 100)):
            ramp = packed[row, start:start+64, 0]
            assert ramp[0] == base and ramp[-1] == base + 100
            assert np.all(np.diff(ramp.astype(int)) > 0)


def test_gravity_parsing_level_and_missing_data():
    vector = struct.pack(">4scBHhhh", b"GRAV", b"s", 6, 1, 0, 4, 3) + b"\0\0"
    stream = struct.pack(">4scBH", b"STRM", b"\0", 1, len(vector)) + vector
    device = struct.pack(">4scBH", b"DEVC", b"\0", 1, len(stream)) + stream
    samples, = gopro_max.gravity_samples(device)
    level, = gopro_max.level_matrices(samples)
    np.testing.assert_allclose(level[:, 1], [0, .8, -.6], atol=1e-6)
    np.testing.assert_allclose(level.T @ level, np.eye(3), atol=1e-6)
    assert not list(gopro_max.gravity_samples(device[:-1]))
    assert gopro_max.level_matrices(np.zeros((1, 3))) is None
