"""An opt-in X4 original may only publish complete, independently cached video."""
from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

from sisucutai import camera, film, sisu360_adapter as adapter, sisu360_export as export
from sisucutai.core import Catalog, Config, ScoutError


def setup_cut(tmp_path, monkeypatch):
    cfg = tmp_path / "test.toml"
    cfg.write_text('data_root = "data"\nsisu360_bare_x4_export = ["camera"]\n', encoding="utf-8")
    cat = Catalog(Config(cfg))
    asset = dict(path=str(tmp_path / "camera.insv"), kind="x4", sha256="synthetic", start_pts=0,
                 nominal_rate="30000/1001", time_base="1/30000", mapping=dict(verified=True))
    monkeypatch.setattr(film, "inventory_for_plan",
                        lambda *a, **k: {"assets": {"camera": asset, "other": dict(asset, sha256="other")}})
    shot = dict(shot_id="first", asset_id="camera", kind="x4", source_in_ms=1001, source_out_ms=2002,
                timeline_in_ms=0, timeline_out_ms=1001, ease="linear",
                keyframes=[dict(offset_ms=i, yaw=y, pitch=-5, roll=3, fov=110) for i, y in ((0, 68), (1001, 100))])
    data = dict(script={"aspect": "16:9"}, size=[640, 360], project="demo", edit="test", revision=1, shots=[shot])
    info = SimpleNamespace(model="Insta360 X4", mode="standard", layout="insta", lens="bare",
                           proxy=False, tracks=2, num=1, den=30000, motion_step_pts=1001, start_pts=0,
                           primaries="bt709", transfer="bt709", matrix="bt709", range="pc",
                           output_color="Rec.709", calibration_id="a", color="standard")
    native = SimpleNamespace(__version__="0.1.0", pixel_revision=16, inspect=lambda *a, **k: info,
                             ShotSpec=SimpleNamespace, ShotKey=SimpleNamespace, open_shot=lambda *a, **k: None)
    monkeypatch.setattr(adapter, "load", lambda: native)
    return cat, asset, data, native, info


@pytest.mark.parametrize("line", ['sisu360_bare_x4_export = "all"', 'sisu360_bare_x4_export = [""]',
                                  'sisu360_export_backend = "auto"', 'sisu360_export_cq = true',
                                  'sisu360_export_cq = 0', 'sisu360_export_cq = 52',
                                  'sisu360_export_cq = "16"'])
def test_private_export_settings_require_explicit_choices(tmp_path, line):
    path = tmp_path / "settings.toml"
    path.write_text(line, encoding="utf-8")
    with pytest.raises(ScoutError, match="sisu360"):
        Config(path)


def test_native_clip_cache_and_rollback(tmp_path, monkeypatch):
    cat, asset, data, native, info = setup_cut(tmp_path, monkeypatch)
    calls = []
    av = SimpleNamespace(__version__="19.1.0", ffmpeg_version_info="9.1", FFmpegError=OSError)
    monkeypatch.setattr(export, "load_av", lambda: av)
    monkeypatch.setattr(cat.cfg, "render_id", lambda kind: pytest.fail("unexpected legacy renderer"))

    def encode(self, path):
        calls.append(self.spec)
        path.write_bytes(b"complete")

    monkeypatch.setattr(export.X4Clip, "encode", encode)
    original = lambda: film.clips(cat, data, original=True)[0]
    try:
        path = original()
        assert path == original() and path.read_bytes() == b"complete" and len(calls) == 1
        spec = calls[0]
        assert spec.bits == 16 and (spec.width, spec.height) == (640, 360)
        assert spec.duration_frames == 30 and (spec.fps_num, spec.fps_den) == (30000, 1001)
        assert spec.roll_deg[0].value == 3 and spec.virtual_shutter_angle_deg[0].value == 0
        assert [x.value for x in spec.source_time_s] == pytest.approx([1.001, 2.002])
        assert [x.value for x in spec.yaw_deg] == [68, 100]
        facts = cat.get("clip_verification", path.stem)
        assert facts["renderer"] == "sisu360" and facts["encoder"] == "h264_nvenc"
        assert facts["decoder"] == "nvdec" and facts["frames"] == 30
        assert str(tmp_path) not in str(facts)
        path.write_bytes(b"cOmplete")
        assert original().read_bytes() == b"complete" and len(calls) == 2

        paths = {path}
        for change in (lambda: setattr(info, "calibration_id", "b"),
                       lambda: setattr(native, "pixel_revision", 17),
                       lambda: setattr(info, "range", "tv"),
                       lambda: asset.update(sha256="new"),
                       lambda: data["shots"][0]["keyframes"][1].update(yaw=94),
                       lambda: setattr(cat.cfg, "sisu360_export_backend", "cpu")):
            change()
            new = original()
            assert new not in paths
            paths.add(new)
        assert len(calls) == len(paths) + 1
        assert cat.get("clip_verification", new.stem)["encoder"] == "libx264"

        monkeypatch.setattr(cat.cfg, "render_id", lambda _: "legacy")
        monkeypatch.setattr(cat.cfg, "probe", lambda path: dict(streams=[
            dict(codec_type="video", duration="1.001", width=640, height=360)]))

        def legacy(cfg, source, action, out, *a, **kw):
            out.write_bytes(b"legacy")
            return {"encoder": "legacy"}

        monkeypatch.setattr(camera, "native", legacy)
        # An unselected X4 in the same cut still uses the normal camera command.
        shots = data["shots"]
        shots.append(dict(shots[0], shot_id="second", asset_id="other"))
        first, second = film.clips(cat, data, original=True)
        assert first == new and second.read_bytes() == b"legacy"
        shots.pop()
        cat.cfg.sisu360_bare_x4_export = frozenset()
        monkeypatch.setattr(adapter, "load", lambda: pytest.fail("rollback loaded the wheel"))
        assert original().read_bytes() == b"legacy"
        assert path.read_bytes() == b"complete"
    finally:
        cat.db.close()


@pytest.mark.parametrize("change", [dict(model="Insta360 X6"), dict(proxy=True), dict(tracks=1),
                                     dict(color="I_Log"), dict(motion_step_pts=1200), dict(start_pts=3),
                                     dict(mode="hdr"), dict(output_color="unknown"), dict(lens="guard")])
def test_unqualified_original_never_publishes(tmp_path, monkeypatch, change):
    cat, asset, data, native, info = setup_cut(tmp_path, monkeypatch)
    monkeypatch.setattr(export, "load_av", lambda: None)
    vars(info).update(change)
    try:
        with pytest.raises(ScoutError) as err:
            film.clips(cat, data, original=True)
        assert err.value.code == "SISU360_EXPORT_INPUT"
        assert not list(tmp_path.rglob("*.mp4"))
    finally:
        cat.db.close()


@pytest.mark.parametrize("failure", [KeyboardInterrupt, RuntimeError])
def test_interrupted_frame_keeps_staging_private(tmp_path, monkeypatch, failure):
    cat, asset, data, native, info = setup_cut(tmp_path, monkeypatch)
    av = SimpleNamespace(__version__="19.1.0", ffmpeg_version_info="9.1", FFmpegError=OSError)
    monkeypatch.setattr(export, "load_av", lambda: av)

    def fail(self, path):
        path.write_bytes(b"partial")
        raise failure("private")

    monkeypatch.setattr(export.X4Clip, "encode", fail)
    try:
        with pytest.raises(KeyboardInterrupt if failure is KeyboardInterrupt else ScoutError):
            film.clips(cat, data, original=True)
        assert not list(tmp_path.rglob("*.mp4")) and not list(film.cache(cat.cfg).iterdir())
    finally:
        cat.db.close()


@pytest.mark.parametrize("rate", [Fraction(24), Fraction(30000, 1001)])
def test_cpu_writer_preserves_the_clock_and_tags(tmp_path, rate):
    pytest.importorskip("av", minversion="19.1")
    av = export.load_av()
    count = 17
    movie = tmp_path / "control.mp4"
    out = np.empty((180, 320, 3), np.uint16)
    visited = []

    def frame(i):
        visited.append(i)
        out.fill(i * 3400)
        return out

    export.write_video(av, movie, rate, count, (320, 180), frame, hardware=False)
    export.verify_video(av, movie, rate, count, (320, 180))
    assert visited == list(range(count))
    with av.open(str(movie)) as content:
        images = list(content.decode(video=0))
        assert [f.pts * f.time_base for f in images] == [i / rate for i in range(count)]
        assert all(abs(f.to_ndarray(format="bgr24").mean() - i * 3400 / 257) < 4
                   for i, f in enumerate(images))
    for wrong in [(rate, count-1, (320, 180)), (rate, count, (180, 320)),
                  (Fraction(30), count, (320, 180))]:
        with pytest.raises(ValueError):
            export.verify_video(av, movie, *wrong)


@pytest.mark.parametrize("library", [None, ("19.0.0", "9.1"), ("19.1.0", "9.0")])
def test_export_requires_matching_av_only_when_selected(tmp_path, monkeypatch, library):
    cat, _, data, _, _ = setup_cut(tmp_path, monkeypatch)

    def bind(name):
        assert name == "av"
        if library is None:
            raise OSError("private")
        return SimpleNamespace(__version__=library[0], ffmpeg_version_info=library[1])

    monkeypatch.setattr(export, "import_module", bind)
    try:
        with pytest.raises(ScoutError) as err:
            film.clips(cat, data, original=True)
        assert err.value.code == "SISU360_EXPORT_AV" and "private" not in str(err.value)
        assert not list(tmp_path.rglob("*.mp4"))
    finally:
        cat.db.close()


def test_cpu_export_retries_after_interrupted_draw(tmp_path, monkeypatch):
    pytest.importorskip("av", minversion="19.1")
    cat, _, data, native, info = setup_cut(tmp_path, monkeypatch)
    cat.cfg.sisu360_export_backend = "cpu"
    calls = []

    def open_shot(path, spec, *, backend, lens, prefetch):
        assert (backend, lens, prefetch) == ("cpu", "bare", True)
        info.backend = backend

        def draw(index, out):
            calls.append(index)
            if len(calls) == 3:
                raise KeyboardInterrupt
            out.fill(index * 2100)

        return SimpleNamespace(info=info, frame_count=spec.duration_frames, render_into=draw)

    monkeypatch.setattr(native, "open_shot", open_shot)
    try:
        with pytest.raises(KeyboardInterrupt):
            film.clips(cat, data, original=True)
        assert not list(film.cache(cat.cfg).iterdir())
        path, = film.clips(cat, data, original=True)
        assert path.stat().st_size and calls == [0, 1, 2, *range(30)]
        assert cat.get("clip_verification", path.stem)["frames"] == 30
    finally:
        cat.db.close()



def test_nv12_export_requires_the_optional_binding(tmp_path, monkeypatch):
    cat, _, data, _, _ = setup_cut(tmp_path, monkeypatch)
    cat.cfg.sisu360_export_backend = "cuda_nv12"
    monkeypatch.setattr(export, "load_av", lambda: pytest.fail("the binding check must run first"))
    try:
        with pytest.raises(ScoutError) as err:
            film.clips(cat, data, original=True)
        assert err.value.code == "SISU360_EXPORT_NV12"
        assert not list(tmp_path.rglob("*.mp4"))
    finally:
        cat.db.close()


def test_nv12_export_uses_device_delivery_and_a_separate_cache(tmp_path, monkeypatch):
    cat, _, data, native, info = setup_cut(tmp_path, monkeypatch)
    seen = []
    context = object()
    planes = object()
    video = object()

    def create_context(**kwargs):
        assert kwargs == dict(device_id=0, primary_ctx=False, current_ctx=True)
        return context

    def import_surface(pair, **kwargs):
        assert pair is planes and kwargs == dict(format="nv12", cuda_context=context)
        return video

    av = SimpleNamespace(
        __version__="19.1.0", ffmpeg_version_info="9.1", FFmpegError=OSError,
        VideoFrame=SimpleNamespace(from_dlpack=import_surface),
        video=SimpleNamespace(frame=SimpleNamespace(CudaContext=create_context)),
    )
    monkeypatch.setattr(export, "load_av", lambda: av)

    def decode(path, spec, *, backend, lens, prefetch):
        assert (backend, lens, prefetch) == ("cuda", "bare", True)
        info.backend = backend

        def draw_device(index, *, consume):
            seen.append(index)
            return consume(planes)

        return SimpleNamespace(info=info, frame_count=spec.duration_frames,
                               render_into=lambda index, out: out.fill(0),
                               render_nv12_dlpack=draw_device)

    def write(av, path, rate, count, size, render, *, hardware, device, cq):
        assert hardware and rate == Fraction(30000, 1001) and cq == 16
        if device:
            for index in range(count):
                assert render(index) is video
        else:
            assert render(0).dtype == np.uint16
        path.write_bytes(b"complete")

    monkeypatch.setattr(native, "Shot", SimpleNamespace(render_nv12_dlpack=lambda: None), raising=False)
    monkeypatch.setattr(native, "open_shot", decode)
    monkeypatch.setattr(export, "write_video", write)
    monkeypatch.setattr(export, "verify_video", lambda *args: None)
    try:
        host, = film.clips(cat, data, original=True)
        cat.cfg.sisu360_export_backend = "cuda_nv12"
        direct, = film.clips(cat, data, original=True)
        assert direct != host and seen == list(range(30))
        assert film.clips(cat, data, original=True) == [direct]
        assert seen == list(range(30))
        facts = cat.get("clip_verification", direct.stem)
        assert (facts["decoder"], facts["input_delivery"], facts["encoder"]) == ("nvdec", "cuda_nv12", "h264_nvenc")
        assert facts["cq"] == 16
    finally:
        cat.db.close()


def test_nvenc_target_quality_changes_only_the_nvenc_clip_cache(tmp_path, monkeypatch):
    cat, _, data, _, _ = setup_cut(tmp_path, monkeypatch)
    av = SimpleNamespace(__version__="19.1.0", ffmpeg_version_info="9.1", FFmpegError=OSError)
    monkeypatch.setattr(export, "load_av", lambda: av)
    seen = []

    def encode(self, path):
        seen.append(self.cq)
        path.write_bytes(b"encoded")

    monkeypatch.setattr(export.X4Clip, "encode", encode)
    try:
        default, = film.clips(cat, data, original=True)
        assert cat.get("clip_verification", default.stem)["cq"] == 16
        cat.cfg.sisu360_export_cq = 18
        control, = film.clips(cat, data, original=True)
        assert control != default and cat.get("clip_verification", control.stem)["cq"] == 18
        assert film.clips(cat, data, original=True) == [control]
        cat.cfg.sisu360_export_backend = "cpu"
        software, = film.clips(cat, data, original=True)
        cat.cfg.sisu360_export_cq = 16
        assert film.clips(cat, data, original=True) == [software]
        assert seen == [16, 18, None]
    finally:
        cat.db.close()
