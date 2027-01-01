"""Isolated Sisu360 frame selection. These checks do not qualify any camera."""
from importlib.util import find_spec
import json
import shutil
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from sisucutai import camera, equirect, sisu360_adapter as adapter
from sisucutai.core import ScoutError


def test_shared_instant():
    calls = []

    def seek(pts):
        calls.append(pts)
        return SimpleNamespace(render_views=lambda views: views)

    source = SimpleNamespace(seek_pts=seek)
    module = SimpleNamespace(View=lambda **kwargs: kwargs)
    angles = [dict(t=2, yaw=0, roll=12, ease="linear"), dict(yaw=90, bits=16)]
    images = adapter.views_at(source, module, 123, angles, (640, 360), "stereographic", "world")
    assert calls == [123]
    common = dict(width=640, height=360, projection="stereographic", stabilization="world")
    assert images == [dict(common, yaw=0, roll=12), dict(common, yaw=90)]
    assert angles[0]["roll"] == 12


@pytest.mark.parametrize("version", ["0.1.0", "0.1.0rc1", "0.2.0"])
def test_inspection_is_insufficient_for_rendering(monkeypatch, version):
    module = SimpleNamespace(__version__=version, inspect=lambda *_: pytest.fail("unexpected probe"))
    monkeypatch.setattr(adapter, "import_module", lambda _: module)
    if version == "0.1.0":
        assert adapter.load() is module
    else:
        module.View = module.open = lambda: None
        module.Source = SimpleNamespace(seek_pts=lambda _: None, next=lambda: None)
        module.Frame = SimpleNamespace(render=lambda _: None, render_views=lambda _: [])

    with pytest.raises(ScoutError) as fault:
        adapter.load_renderer()
    assert fault.value.code == "SISU360_VERSION"


def test_reject_incomplete_multi_view_output():
    frame = SimpleNamespace(render_views=lambda views: [object()])
    source = SimpleNamespace(seek_pts=lambda _: frame)
    module = SimpleNamespace(View=lambda **kwargs: kwargs)
    with pytest.raises(ValueError, match="Incomplete"):
        adapter.views_at(source, module, 123, [{}, {}], (13, 7))


def test_only_stitched_roll_is_reversed():
    keys = [dict(t=1, yaw=179, pitch=-5, roll=11, fov=110, ease="linear"),
            dict(t=3, yaw=-179, pitch=5, roll=13, fov=90)]
    middle = equirect.aim(keys, 2)
    assert adapter.from_y_up(middle) == dict(yaw=-180, pitch=0, roll=-12, fov=100)
    assert middle["roll"] == 12
    assert "t" not in adapter.from_y_up(keys[-1])


@pytest.mark.parametrize("pts", [True, 1.0, None, "1", -(2**63), 2**63])
def test_bad_timestamp_before_seek(pts):
    source = SimpleNamespace(seek_pts=lambda _: pytest.fail("unexpected seek"))
    module = SimpleNamespace(View=lambda **kwargs: kwargs)
    with pytest.raises(ValueError):
        next(adapter.frames_at(source, [pts]))
    with pytest.raises(ValueError):
        adapter.views_at(source, module, pts, [{}], (31, 17))


@pytest.mark.parametrize("angles,size", [([], (31, 17)), ([None], (1, 1)), ([{}], (0, 1))])
def test_bad_view_before_seek(angles, size):
    source = SimpleNamespace(seek_pts=lambda _: pytest.fail("unexpected seek"))
    module = SimpleNamespace(View=lambda **kwargs: kwargs)
    with pytest.raises(ValueError):
        adapter.views_at(source, module, 1, angles, size)


def test_sampling_between_frames_does_not_authorize_an_exact_hold():
    module = SimpleNamespace(View=lambda **kwargs: kwargs)
    previous = SimpleNamespace(pts=11, render_views=lambda views: [11])
    source = SimpleNamespace(seek_pts=lambda pts: previous if pts < 14 else None)
    assert adapter.views_at(source, module, 12, [{}], (1, 1)) == [11]
    with pytest.raises(ValueError):
        next(adapter.frames_at(source, [12]))
    with pytest.raises(ValueError):
        adapter.views_at(source, module, 14, [{}], (1, 1))


@pytest.mark.parametrize("following", [None, 18, 19, 21])
def test_missing_or_unordered_picture(following):
    source = SimpleNamespace(seek_pts=lambda _: SimpleNamespace(pts=19),
                             next=lambda: None if following is None else SimpleNamespace(pts=following))
    with pytest.raises(ValueError):
        list(adapter.frames_at(source, [19, 20]))


def test_variable_spacing_cuts_skips_and_reverse():
    seeks, advances = [], []
    ticks = iter(())

    def decode():
        pts = next(ticks)
        advances.append(pts)
        return SimpleNamespace(pts=pts)

    def seek(start):
        nonlocal ticks
        seeks.append(start)
        ticks = iter(t for t in (-5, 0, 11, 14, 18, 950, 951) if t >= start)
        return decode()

    source = SimpleNamespace(seek_pts=seek, next=decode)
    for cut in ([], [-5, -5, 11, 18, 11], [950, 951]):
        assert [f.pts for f in adapter.frames_at(source, iter(cut))] == cut
    assert seeks == [-5, 11, 950] and advances == [-5, 0, 11, 14, 18, 11, 950, 951]


@pytest.fixture
def chart(tmp_path):
    if find_spec("sisu360") is None:
        pytest.skip("Optional Sisu360 wheel")
    path = tmp_path / "synthetic.y4m"
    levels = np.take(np.array([45, 90, 135, 180], np.uint8), ((np.arange(360) + 225) // 90) % 4)
    with path.open("wb") as file:
        file.write(b"YUV4MPEG2 W360 H180 F25:1 Ip A1:1 C420jpeg\n")
        for i in range(5):
            file.write(b"FRAME\n" + (levels + i).tobytes() * 180 + bytes([128]) * (360 * 90))
    return adapter.load_renderer(), path


@pytest.mark.parametrize("projection", camera.FOV_LIMITS)
def test_four_scout_views_share_one_decode(chart, projection):
    native, path = chart
    with native.open(path, layout="equirect", backend="cpu") as source:
        images = adapter.views_at(source, native, 0, camera.VIEWS.values(), (31, 17),
                                  projection, "camera")
        assert source.decoded == 1 and source.next().pts == 1
    for image, level in zip(images, (45, 90, 135, 180), strict=True):
        assert image.shape == (17, 31, 3) and image.dtype == np.uint8
        assert image[8, 15, 0] == pytest.approx((level - 16) * 255 / 219, abs=1)


def test_b_frames_and_holds(chart):
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        pytest.skip("Reordered video fixture needs FFmpeg tools")
    native, path = chart
    clip = path.with_suffix(".mp4")
    subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-stream_loop", "5", "-i", str(path),
                    "-vf", "setpts=PTS+11", "-bf", "2", "-g", "60", "-c:v", "mpeg4",
                    "-threads", "1", "-sc_threshold", "1000000000", "-video_track_timescale", "25",
                    str(clip)], check=True, timeout=30)
    info = json.loads(subprocess.check_output([
        "ffprobe", "-v", "error", "-show_entries", "frame=pts,pict_type", "-of", "json", str(clip),
    ], timeout=30))
    assert any(frame["pict_type"] == "B" for frame in info["frames"])
    stamps = [frame["pts"] for frame in info["frames"]]
    assert stamps == list(range(11, 41))
    requests = [pts for pts in stamps for _ in range(2)]
    with native.open(clip, layout="equirect", backend="cpu") as source:
        prior = None
        count = 0
        for frame in adapter.frames_at(source, requests):
            assert frame.pts == requests[count]
            if count % 2:
                assert prior is frame
            prior = frame
            frame.render(native.View(13, 7, yaw=count, projection="stereographic"))
            assert source.decoded == count // 2 + 1
            count += 1
        assert count == 60 and source.decoded == 30 and source.next() is None
    assert prior.render(native.View(13, 7)).shape == (7, 13, 3)
