"""One native camera tool and optional hardware acceleration."""
import pytest

from sisucutai import camera, core


def test_missing_selected_renderer_never_uses_another_build(tmp_path, monkeypatch):
    other = tmp_path / "reframe360.exe"
    other.touch()
    monkeypatch.setattr(core.shutil, "which", lambda name: str(other))
    settings = tmp_path / "settings.toml"
    settings.write_text("[tools]\nreframe360='absent.exe'\nffmpeg='ffmpeg.exe'\n"
                        "reframe360_max='reframe360.exe'\n[render]\nreframe360_video='reframe360.exe'\n")
    cfg = core.Config(settings)
    assert cfg.tools["reframe360"] is None
    assert cfg.renderer == core.Renderer()
    with pytest.raises(core.ScoutError, match="reframe360 unavailable"):
        cfg.native_tool("gopro_max")


@pytest.mark.parametrize("max_support", [False, True])
def test_software_renderer_detects_max_independently(monkeypatch, max_support):
    def help_text(args, timeout):
        assert args[0] == "one" and args[-1] == "--help"
        if args[1:3] == ["shot", "init"] and max_support:
            return b"Insta360 X4 or GoPro MAX"
        return b"options"

    monkeypatch.setattr(core, "run", help_text)
    cfg = core.Config(core.ROOT / "settings.example.toml")
    cfg.tools["reframe360"] = "one"
    cfg.codecs = core.Codecs(True, True)
    assert cfg.native_tool("x4") == "one"
    assert camera.video_options(cfg, original=True) == []
    if max_support:
        assert cfg.native_tool("gopro_max") == "one"
    else:
        with pytest.raises(core.ScoutError) as err:
            cfg.native_tool("gopro_max")
        assert err.value.code == "MAX_UNSUPPORTED"


def test_reference_frames_come_from_the_selected_build(monkeypatch):
    help_text = (b"Camera settings for shooting in fpv. --reference-frame <FRAME>\n"
                 b"  [possible values: world, camera-heading,\n    camera]\n--projection <LENS>")
    monkeypatch.setattr(core, "run", lambda *args: help_text)
    assert core.renderer_support("older").reference_frames == ("world", "camera_heading", "camera")
    help_text = help_text.replace(b"world,", b"world, fpv,")
    assert core.renderer_support("current").reference_frames == core.REFERENCE_FRAMES
    help_text = b"--reference-frame <FRAME>\n--unrelated [possible values: camera, fpv]"
    assert core.renderer_support("legacy").reference_frames == ("world",)


def test_legacy_renderer_has_no_shot_interface(monkeypatch):
    def unsupported(*args):
        raise core.ScoutError("TOOL_ERROR", "Unknown command")

    monkeypatch.setattr(core, "run", unsupported)
    assert core.renderer_support("old") == core.Renderer()


@pytest.mark.parametrize("failure,expected", [
    ("encoder", core.Codecs()), ("decoder", core.Codecs(True, False)), (None, core.Codecs(True, True))
])
def test_real_codec_probe_controls_native_and_direct_flags(tmp_path, monkeypatch, failure, expected):
    probes = []

    def run(args, timeout, *, data=None):
        if args[-1] == "--help":
            return b"--encoder nvenc --decoder nvdec --original"
        stage = "encoder" if "h264_nvenc" in args else "decoder"
        probes.append(stage)
        if stage == failure:
            raise core.ScoutError("TOOL_ERROR", "Driver unavailable")
        if stage == "encoder":
            assert data
            return b"packet"
        assert data == b"packet"
        return bytes(320 * 180 * 3 // 2)

    monkeypatch.setattr(core, "run", run)
    cfg = core.Config(core.ROOT / "settings.example.toml")
    cfg.tools["reframe360"] = "one"
    cfg.tools["ffmpeg"] = cfg.native_ffmpeg = str(tmp_path / "ffmpeg.exe")
    assert cfg.native_codecs == cfg.codecs == expected
    assert ("nvenc" in camera.video_options(cfg, original=False)) == expected.nvenc
    assert ("nvdec" in camera.video_options(cfg, original=True)) == expected.nvdec
    assert ("nvdec" in camera.video_options(cfg, original=False)) == expected.nvdec
    assert cfg.encode_args()[1] == ("h264_nvenc" if expected.nvenc else "libx264")
    assert bool(cfg.decode_args()) == expected.nvdec
    assert probes == (["encoder"] if failure == "encoder" else ["encoder", "decoder"])


@pytest.mark.parametrize("preview,export", [(True, False), (False, True), (True, True)])
def test_preview_and_export_decoders_are_independent(monkeypatch, preview, export):
    def help_text(args, timeout):
        supported = {("shot", "preview"): preview, ("clip", "export"): export}
        return b"--decoder software nvdec" if supported.get(tuple(args[1:3])) else b""

    monkeypatch.setattr(core, "run", help_text)
    monkeypatch.setattr(core, "ffmpeg_codecs", lambda exe: core.Codecs(True, True))
    cfg = core.Config(core.ROOT / "settings.example.toml")
    cfg.tools["reframe360"] = "one"
    for original, enabled in ((False, preview), (True, export)):
        assert camera.video_options(cfg, original) == (["--decoder", "nvdec"] if enabled else [])
        if enabled:
            with pytest.raises(core.ScoutError, match="hardware decoder"):
                camera.verify_codecs(cfg, {}, original)
        else:
            camera.verify_codecs(cfg, {}, original)
