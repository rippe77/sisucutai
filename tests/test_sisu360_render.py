"""Isolated Sisu360 frame selection. These checks do not qualify any camera."""
from importlib.util import find_spec
import json
import shutil
import subprocess
from types import SimpleNamespace

import numpy as np
import pytest

from PIL import Image

from sisucutai import camera, cutcheck, equirect, film, scout, sisu360_adapter as adapter
from sisucutai.core import ScoutError


def test_x4_analysis_uses_one_exact_seek_for_all_four_views(monkeypatch):
    calls = []
    info = SimpleNamespace(model="Insta360 X4", layout="insta", mode="standard", lens="bare",
                           proxy=True, tracks=1, start_pts=0, num=1, den=24000, motion_frames=12,
                           motion_step_pts=1000, matrix="unknown", transfer="unknown",
                           primaries="unknown", range="unknown", calibration_id="synthetic", height=1920)

    class Capture:
        info = SimpleNamespace(backend="cuda")

        def __init__(self, path, **options):
            calls.append(("open", path.name, options["backend"], options["seam_history"]))

        def __enter__(self):
            return self

        def __exit__(self, *_):
            calls.append(("close",))

        def seek_pts(self, pts):
            calls.append(("seek", pts))
            self.pts = pts
            return True

        def render_views(self, views, *, fine):
            calls.append(("draw", len(views), fine))
            w, h = views[0]["width"], views[0]["height"]
            return [np.full((h, w, 3), (10, 41, 170), np.uint8) for _ in views]

    native = SimpleNamespace(__version__="0.1.0", pixel_revision=14, inspect=lambda *_a, **_kw: info,
                             View=lambda **kwargs: kwargs, VideoCapture=Capture,
                             reframe_divisor=lambda _height, _views: 1)
    monkeypatch.setattr(adapter, "load_analysis", lambda: native)
    asset = dict(kind="x4", path="test.insv", start_pts=0, time_base="1/24000", sha256="original",
                 mapping={"verified": True},
                 proxy=dict(path="test.lrv", start_pts=0, time_base="1/24000", sha256="proxy"))
    capture = adapter.X4Capture(asset)
    sheets = list(camera.capture_analysis(capture, [(12, 1000), (54, 2000)]))
    assert calls == [("open", "test.insv", "cuda", "selected"),
                     ("seek", 1000), ("draw", 4, True), ("seek", 2000), ("draw", 4, True), ("close",)]
    assert [sheet.size for sheet in sheets] == [(768, 480)] * 2
    assert sheets[0].getpixel((25, 30)) == (170, 41, 10)

    asset["proxy"]["time_base"] = "1/30000"
    with pytest.raises(ScoutError) as fault:
        adapter.X4Capture(asset)
    assert fault.value.code == "SISU360_ANALYSIS_INPUT"


def test_x4_analysis_cache_replays_a_stable_batch_and_allows_rollback(monkeypatch):
    class Catalogue:
        cfg = SimpleNamespace(sisu360_bare_x4_analysis=frozenset({"A"}))
        records = {}

        def get(self, category, key, default=None):
            return self.records.get((category, key), default)

        def put(self, category, key, value):
            self.records[category, key] = value

        def error(self, *args):
            pytest.fail(str(args))

    class MockVision:
        key = backend = model_id = "mock"
        live = True
        retries = calls = 0

        def inference_key(self, views):
            return tuple(views)

        def observe(self, _key, image, _views, _time):
            self.calls += 1
            return {}, image.size

    catalogue = Catalogue()
    asset = dict(kind="x4", range=[0, 6000], sha256="original", proxy=dict(sha256="proxy"))
    inventory = dict(id="synthetic", assets={"A": asset})
    rendered = []
    frames = [[1000, 20], [3000, 60], [5000, 100]]
    samples = [tuple(frame) for frame in frames]
    monkeypatch.setattr(scout, "measures", lambda *_: [])
    monkeypatch.setattr(camera, "presentation", lambda *_: frames)
    monkeypatch.setattr(adapter, "load_analysis", lambda: SimpleNamespace(__version__="0.1.0", pixel_revision=14))
    monkeypatch.setattr(adapter, "X4Capture", lambda _: SimpleNamespace(identity=("synthetic",)))

    def images(renderer, samples):
        rendered.append((renderer, list(samples)))
        return [Image.new("RGB", (768, 480)) for _ in samples]

    monkeypatch.setattr(camera, "capture_analysis", lambda _, samples: images("sisu360", samples))
    monkeypatch.setattr(camera, "extract", lambda _cfg, _asset, samples: images("legacy", samples))

    first = scout.analyze(catalogue, "test", inv=inventory, vision=MockVision())
    active_key = scout.active_sample_index_key(catalogue, "test", inventory, MockVision())
    active_index = catalogue.get("samples", active_key)
    del catalogue.records["observations", next(iter(active_index))]
    second = scout.analyze(catalogue, "test", inv=inventory, vision=MockVision())
    assert (first["vision_calls"], second["vision_calls"], second["cache_hits"]) == (3, 1, 2)
    assert rendered == [("sisu360", samples), ("sisu360", samples)]

    catalogue.put("roots", "test", ["library"])
    assert not scout.analysis_assets(catalogue, "test", inventory)
    catalogue.records.pop(("roots", "test"))
    catalogue.cfg.sisu360_bare_x4_analysis = frozenset()
    legacy_key = scout.active_sample_index_key(catalogue, "test", inventory, MockVision())
    assert legacy_key == scout.sample_index_key("test", inventory, MockVision())
    assert active_key != legacy_key
    scout.analyze(catalogue, "test", inv=inventory, vision=MockVision())
    assert rendered[-1] == ("legacy", samples)
    assert set(active_index).isdisjoint(catalogue.get("samples", legacy_key))


def test_film_preview_samples_the_selected_shot_in_process(tmp_path, monkeypatch):
    cat = SimpleNamespace(cfg=SimpleNamespace(sisu360_bare_x4_preview={"camera"}))
    shot = dict(shot_id="s01", kind="x4", asset_id="camera", number=1, source_in_ms=3000,
                reference_frame="world", ease="smooth", keyframes=[
                    dict(offset_ms=0, yaw=170, pitch=0, roll=0, fov=100),
                    dict(offset_ms=1000, yaw=-160, pitch=-5, roll=0, fov=120),
                ])
    data = dict(shots=[shot], script={"aspect": "16:9"})
    asset = dict(proxy=dict(path="test.lrv", nominal_rate="24/1"))
    monkeypatch.setattr(film, "inventory_for_plan", lambda *_a, **_kw: {"assets": {"camera": asset}})
    monkeypatch.setattr(film, "clips", lambda *_: pytest.fail("unexpected intermediate preview clip"))
    monkeypatch.setattr(cutcheck, "summary", lambda *_: {})
    decoded = []

    def render(index):
        decoded.append(index)
        return np.full((540, 960, 3), (10, 41, 170), np.uint8)

    def open_shot(path, spec, backend, lens, proxy, *, preview):
        assert (path, backend, lens, proxy, preview) == ("test.insv", "cuda", "bare", "test.lrv", True)
        assert spec.bits == 8 and spec.duration_frames == 24 and (spec.fps_num, spec.fps_den) == (24, 1)
        assert list(spec.source_time_s) == [dict(frame=0, value=3.0, ease="linear"),
                                           dict(frame=24, value=4.0, ease="linear")]
        assert [key["value"] for key in spec.yaw_deg] == [170, -160]

        def render_into(index, out):
            assert out.flags.owndata and out.flags.c_contiguous
            out[:] = render(index)

        return SimpleNamespace(frame_count=24, info=SimpleNamespace(proxy=True, backend="cuda"),
                               render=render, render_into=render_into)

    capture = object.__new__(adapter.X4Capture)
    capture.native = SimpleNamespace(ShotSpec=SimpleNamespace, ShotKey=lambda **kwargs: kwargs, open_shot=open_shot)
    capture.original, capture.options = "test.insv", {"proxy": "test.lrv"}
    monkeypatch.setattr(adapter, "X4Capture", lambda _: capture)
    output = film.preview(cat, data, tmp_path)
    assert decoded == [0, 6, 12, 17, 23]
    assert output["previews"]
    assert "sisu360_preview_cache_hits" not in output
    assert not list(tmp_path.rglob("*.bgr"))
    sheet = (tmp_path / output["previews"][0]).read_bytes()
    cat.cfg.root = tmp_path
    cat.cfg.sisu360_preview_cache = True
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=2**31))
    capture.identity = ("synthetic", 16)
    indices = [0, 6, 12, 17, 23]
    decoded.clear()
    fresh = film.preview(cat, data, tmp_path)
    assert fresh["sisu360_preview_cache_hits"] == [] and decoded == indices
    entry, = tmp_path.rglob("*.bgr")
    assert entry.stat().st_size == 32 + len(indices)*960*540*3
    decoded.clear()
    hit = film.preview(cat, data, tmp_path)
    assert hit["sisu360_preview_cache_hits"] == ["s01"] and not decoded
    assert (tmp_path / hit["previews"][0]).read_bytes() == sheet

    # A full-length damaged entry must never reach the user.
    with entry.open("r+b") as stream:
        stream.seek(33)
        stream.write(b"\xff")
    assert not film.preview(cat, data, tmp_path)["sisu360_preview_cache_hits"]
    assert decoded == indices
    decoded.clear()
    capture.identity = ("synthetic", 17)
    assert not film.preview(cat, data, tmp_path)["sisu360_preview_cache_hits"]
    assert decoded == indices
    decoded.clear()
    shot["keyframes"][0]["pitch"] = 10
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=100))
    assert not film.preview(cat, data, tmp_path)["sisu360_preview_cache_hits"]
    assert decoded == indices and len(list(tmp_path.rglob("*.bgr"))) == 2

    assert film.use_sisu360_preview(shot, {"camera"})
    for changed in (dict(speed_curve=[]), dict(zoom_keys=[]), dict(lens_profile="guard"),
                    dict(reference_frame="camera_heading"), dict(projection="panini")):
        assert not film.use_sisu360_preview(dict(shot, **changed), {"camera"})


def test_review_cache_updates_sync_selection_and_labels(tmp_path, monkeypatch):
    cfg = SimpleNamespace(root=tmp_path, sisu360_bare_x4_preview={"camera"}, sisu360_preview_cache=True)
    shot = dict(shot_id="s02", kind="x4", asset_id="camera", number=1, source_in_ms=3000,
                timeline_in_ms=4000, sync_event=dict(timeline_ms=4250, target="beat"),
                ease="smooth", keyframes=[
                    dict(offset_ms=0, yaw=170, pitch=0, roll=0, fov=100),
                    dict(offset_ms=1000, yaw=-160, pitch=-5, roll=0, fov=120),
                ])
    data = dict(shots=[shot], script={"aspect": "16:9"})
    decoded, labels = [], []

    def render_into(index, out):
        decoded.append(index)
        out.fill(index)

    def sheet(images, captions, *args):
        labels[:] = captions
        assert [image.getpixel((0, 0))[0] for image in images] == decoded
        return []

    asset = dict(proxy=dict(path="test.lrv", nominal_rate="24/1"))
    capture = SimpleNamespace(identity=("test",), open_preview=lambda _:
                              (SimpleNamespace(render_into=render_into), 24))
    monkeypatch.setattr(adapter, "X4Capture", lambda _: capture)
    monkeypatch.setattr(film, "inventory_for_plan", lambda *_a, **_kw: {"assets": {"camera": asset}})
    monkeypatch.setattr(film, "sheet", sheet)
    monkeypatch.setattr(cutcheck, "summary", lambda *_: {})
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=2**31))

    def hits():
        return film.preview(SimpleNamespace(cfg=cfg), data, tmp_path)["sisu360_preview_cache_hits"]

    assert hits() == [] and decoded == [0, 5, 6, 7, 12, 17, 23]
    assert labels[2] == "s02 #1 +0.25s  beat"
    shot["sync_event"]["target"] = "downbeat"
    assert hits() == ["s02"] and labels[2] == "s02 #1 +0.25s  downbeat"
    decoded.clear()
    shot["sync_event"]["timeline_ms"] = 4000
    assert hits() == [] and decoded == [0, 1, 6, 12, 17, 23]
    assert labels[0] == "s02 #1 +0.00s  downbeat"
    assert hits() == ["s02"]


def test_review_cache_portrait_and_unavailable_storage(tmp_path, monkeypatch):
    cfg = SimpleNamespace(root=tmp_path)
    rendered = []

    def render_into(index, target):
        assert target.shape == (960, 540, 3) and target.flags.owndata
        target.fill(index)
        rendered.append(index)

    capture = SimpleNamespace(identity=("test",), open_preview=lambda _:
                              (SimpleNamespace(render_into=render_into), 24))
    definition = dict(width=1080, height=1920)

    def retrieve(indices):
        pixels, hit = film.cached_preview_frames(cfg, capture, definition, indices)
        assert [int(frame[0, 0, 0]) for frame in pixels] == indices
        return hit

    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=2**31))
    assert not retrieve([1, 5]) and retrieve([1, 5])
    assert not retrieve([1, 6])
    assert rendered == [1, 5, 1, 6]

    def unavailable(*a, **kw):
        raise OSError("unavailable cache storage")

    monkeypatch.setattr(film, "TemporaryDirectory", unavailable)
    assert not retrieve([1, 7]) and not retrieve([1, 7])
    assert retrieve([1, 5])
    assert len(list(tmp_path.rglob("*.bgr"))) == 2


def test_invalid_review_cache_setting(tmp_path):
    from sisucutai.core import Config

    settings = tmp_path / "test.toml"
    settings.write_text('sisu360_preview_cache = "false"', encoding="utf-8")
    with pytest.raises(ScoutError, match="sisu360_preview_cache"):
        Config(settings)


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
