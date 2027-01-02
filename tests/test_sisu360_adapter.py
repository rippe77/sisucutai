"""Synthetic inspection only. Native rendering and user settings must stay independent."""
from importlib.util import find_spec
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sisucutai import cli, components, inventory, sisu360_adapter as adapter, vision
from sisucutai.core import Catalog, Codecs, Config, ScoutError


def test_opt_in():
    assert adapter.choose("legacy", None, (), "world") == "legacy"
    assert adapter.choose("sisu360", "0.1.0", ("camera",), "camera") == "sisu360"
    with pytest.raises(ValueError):
        adapter.choose("sisu360", "0.1.0", ("world",), "world")
    with pytest.raises(ValueError):
        adapter.choose("sisu360", "0.1.0", (), "camera")
    with pytest.raises(ValueError):
        adapter.choose("other", "0.1.0", ("camera",), "camera")


@pytest.mark.parametrize("version", [None, "0.1.beta", "0.1.0rc1", "0.2.0", "1.1.0", "invalid"])
def test_version_gate(version):
    with pytest.raises(ValueError):
        adapter.choose("sisu360", version, ("camera",), "camera")


def config(tmp_path, inspector=None):
    path = tmp_path / "test.toml"
    selection = "" if inspector is None else f"native_inspector = '{inspector}'\n"
    path.write_text(selection + "data_root = 'data'\n[vision]\nbackend = 'mock'\n", encoding="utf-8")
    return Config(path)


def test_default_and_explicit_legacy_are_lazy(tmp_path, monkeypatch):
    monkeypatch.setattr(adapter, "import_module", lambda name: pytest.fail("unwanted native import"))
    for mode in (None, "legacy"):
        cfg = config(tmp_path, mode)
        assert cfg.native_inspector == "legacy"
        assert adapter.diagnostics(cfg)["selected"] == "legacy"
    with pytest.raises(ScoutError, match="native_inspector"):
        config(tmp_path, "typo")


@pytest.mark.parametrize("error,code", [
    (ModuleNotFoundError("sensitive path", name="sisu360"), "SISU360_MISSING"),
    (ModuleNotFoundError("sensitive path", name="sisu360._sisu360"), "SISU360_LOAD"),
    (ImportError("sensitive path"), "SISU360_LOAD"),
    (OSError("sensitive path"), "SISU360_LOAD"),
    (None, "SISU360_VERSION"),
])
def test_preflight_faults_are_actionable_and_private(tmp_path, monkeypatch, error, code):
    def resolve(name):
        assert name == "sisu360"
        if error:
            raise error
        return SimpleNamespace(__version__="0.2.0", inspect=lambda path: None)

    cfg = config(tmp_path, "sisu360")
    monkeypatch.setattr(adapter, "import_module", resolve)
    with pytest.raises(ScoutError) as fault:
        adapter.load()
    assert fault.value.code == code and fault.value.hint
    status = adapter.diagnostics(cfg)
    assert not status["available"] and status["error"] == code
    assert status["hint"] and "sensitive" not in json.dumps(status)


def test_doctor_reports_inspection_only(tmp_path, monkeypatch):
    cfg = config(tmp_path, "sisu360")
    cfg.tools = dict.fromkeys(cfg.tools)
    cfg.codecs = Codecs()
    monkeypatch.setattr(components, "report", lambda *args: {})
    monkeypatch.setattr(vision, "usage", lambda *args: {})
    monkeypatch.setattr(adapter, "import_module", lambda name: SimpleNamespace(
        __version__="0.1.0", inspect=lambda *args: pytest.fail("doctor must not open inputs")))
    report = cli.doctor(cfg)
    native = report["native_inspection"]
    assert native["selected"] == "sisu360" and native["available"] and native["version"] == "0.1.0"
    assert native["decoder"] == native["projector"] == "not_started"
    assert native["device_output"] is False and native["fallback"] is None
    assert native["renderer"] == "legacy"
    assert not report["x4_available"] and not report["gopro_max_available"]


@pytest.fixture
def card(tmp_path, monkeypatch):
    cfg = config(tmp_path, "sisu360")
    cfg.tools["reframe360"] = None
    monkeypatch.setattr(cfg, "native_tool", lambda *args: pytest.fail("unexpected legacy tool"))
    root = tmp_path / "card"
    root.mkdir()
    original = root / "VID_20260101_120000_00_001.insv"
    proxy = root / "LRV_20260101_120000_01_001.lrv"
    original.write_bytes(b"synthetic-original")
    proxy.write_bytes(b"synthetic-companion")

    def probe(path):
        video = dict(codec_type="video", index=0, width=3840, height=3840, r_frame_rate="30000/1001",
                     time_base="1/90000", duration="10.01", nb_frames="300")
        if path.suffix == ".360":
            video.update(width=4096, height=1344, start_pts=0)
            streams = [video, dict(video, index=1), dict(codec_type="data", index=2, codec_tag_string="gpmd")]
        elif path == original:
            streams = [video, dict(video, index=1)]
        else:
            streams = [dict(video, width=1664 if path == proxy else 1280, height=832 if path == proxy else 720)]
        return dict(format={"duration": "10.01"}, streams=streams)

    monkeypatch.setattr(cfg, "probe", probe)
    monkeypatch.setattr(inventory, "align", lambda cfg, a: {"verified": True, "method": "test"})
    cat = Catalog(cfg)
    try:
        yield cat, original, proxy
    finally:
        cat.db.close()


def simulated_pair(monkeypatch, changes=None):
    calls = []

    def inspect(path, *, proxy=None):
        calls.append((Path(path), Path(proxy) if proxy else None))
        fields = dict(model="Insta360 X4", layout="insta", proxy=bool(proxy), tracks=1 if proxy else 2,
                      mode="standard", capabilities=["camera"], num=1, den=90000, start_pts=0,
                      calibration_id="synthetic", lens="bare")
        if proxy and changes:
            fields.update(changes)
        return SimpleNamespace(**fields)

    monkeypatch.setattr(adapter, "import_module", lambda name: SimpleNamespace(__version__="0.1.0", inspect=inspect))
    return calls


def scan(card):
    cat, original, _ = card
    return inventory.scan(cat, "p", roots=[original.parent])


def test_inspection_preserves_identity_and_alignment(card, monkeypatch):
    cat, original, proxy = card
    calls = simulated_pair(monkeypatch)
    inv = scan(card)
    asset, = inv["assets"].values()
    key = "x4-" + inventory.file_hash(original)[:20]
    assert asset["asset_id"] == key and asset["camera_model"] == "Insta360 X4"
    assert asset["mapping"] == {"verified": True, "method": "test"}
    assert calls == [(original, None), (original, proxy)]
    assert inventory.import_questions(inv["assets"], {})["x4_lens_question"]["asset_ids"] == [key]
    assert "synthetic" not in json.dumps(inv["summary"]) and str(original.parent) not in json.dumps(inv["summary"])
    monkeypatch.setattr(inventory, "align", lambda *args: pytest.fail("lost cached alignment"))
    assert scan(card)["id"] == inv["id"]
    cat.cfg.native_inspector = "legacy"
    monkeypatch.setattr(cat.cfg, "native_tool", lambda kind: "legacy")
    monkeypatch.setattr(adapter, "import_module", lambda name: pytest.fail("unwanted native import"))
    assert scan(card)["id"] == inv["id"]


@pytest.mark.parametrize("changes", [
    {"model": "Insta360 X5"}, {"capabilities": []}, {"capabilities": ["world"]},
    {"calibration_id": "different"}, {"start_pts": 1}, {"proxy": False}, {"layout": "equirect"},
])
def test_unqualified_pair_cannot_bypass_alignment(card, monkeypatch, changes):
    simulated_pair(monkeypatch, changes)
    inv = scan(card)
    assert not inv["assets"] and "Sisu360" in inv["summary"]["unresolved"][0]["reason"]


def test_pair_and_clock_stay_mandatory(card, monkeypatch):
    _, _, proxy = card
    simulated_pair(monkeypatch)
    monkeypatch.setattr(inventory, "align", lambda *args: {"verified": False})
    assert "Unverified proxy clock" in scan(card)["summary"]["unresolved"][0]["reason"]
    proxy.unlink()
    assert "Missing or ambiguous" in scan(card)["summary"]["unresolved"][0]["reason"]


@pytest.mark.parametrize(("revision", "proxy_rate", "proxy_width", "valid"), [
    (14, "24/1", 1664, True),
    (13, "24/1", 1664, False),
    (14, "24000/1001", 1664, False),
    (14, "24/1", 1920, False),
])
def test_x4_24_pair_inspection_is_metadata_only(revision, proxy_rate, proxy_width, valid):
    def inspect(_path, *, proxy=None):
        return SimpleNamespace(model="Insta360 X4", layout="insta", mode="standard", lens="bare",
                               capabilities=[], num=1, den=24000, start_pts=0,
                               calibration_id="synthetic", proxy=bool(proxy), tracks=1 if proxy else 2,
                               width=proxy_width if proxy else 3840, height=832 if proxy else 3840)

    native = SimpleNamespace(__version__="0.1.0", pixel_revision=revision, inspect=inspect)
    original = dict(path="mock.insv", start_pts=0, time_base="1/24000", nominal_rate="24/1", frame_rate="24/1")
    proxy = dict(original, path="mock.lrv", nominal_rate=proxy_rate, frame_rate=proxy_rate)
    if valid:
        assert adapter.inspect_pair(native, original, proxy) == "Insta360 X4"
    else:
        with pytest.raises(ScoutError) as fault:
            adapter.inspect_pair(native, original, proxy)
        assert fault.value.code == "SISU360_PROFILE"


def test_missing_wheel_blocks_only_native_inputs(card, monkeypatch):
    _, original, proxy = card

    def missing(name):
        raise ModuleNotFoundError(name=name)

    monkeypatch.setattr(adapter, "import_module", missing)
    with pytest.raises(ScoutError, match="Sisu360"):
        scan(card)
    original.unlink()
    proxy.unlink()
    (original.parent / "flat.mp4").write_bytes(b"ordinary video")
    assert scan(card)["summary"]["kinds"] == ["flat"]


def test_max_does_not_reuse_legacy_probe_or_guess_oriented_tail(card, monkeypatch):
    cat, original, proxy = card
    original.unlink()
    proxy.unlink()
    path = original.with_suffix(".360")
    path.write_bytes(b"synthetic-max")
    calls = []

    def inspect(path, *, motion):
        assert motion is True
        calls.append(path)
        return SimpleNamespace(model="GoPro MAX", layout="max_eac", tracks=2, capabilities=[])

    monkeypatch.setattr(adapter, "import_module", lambda name: SimpleNamespace(__version__="0.1.0", inspect=inspect))
    cat.put("stream_v3", inventory.file_hash(path), {"spherical": True})
    inv = scan(card)
    assert not inv["assets"] and calls == [path]
    assert "GoPro MAX" in inv["summary"]["unresolved"][0]["reason"]


def test_installed_wheel_or_absent_package(card):
    if find_spec("sisu360") is None:
        with pytest.raises(ScoutError) as exc:
            scan(card)
        assert exc.value.code == "SISU360_MISSING"
    else:
        status = adapter.diagnostics(card[0].cfg)
        assert status["available"] and status["version"].startswith("0.1.")
        inv = scan(card)
        assert not inv["assets"] and "Sisu360" in inv["summary"]["unresolved"][0]["reason"]
        assert str(card[1]) not in json.dumps(inv["summary"])



def test_rejected_opt_in_never_replaces_prior_manifest(card, monkeypatch):
    cat, _, _ = card
    simulated_pair(monkeypatch)
    first = scan(card)
    cat.put("manifest", "p", first)
    simulated_pair(monkeypatch, {"calibration_id": "different"})
    with pytest.raises(ScoutError, match="Previous inventory"):
        scan(card)
    assert cat.get("manifest", "p")["id"] == first["id"]


def max_evidence(**changes):
    info = dict(model="GoPro MAX", layout="max_eac", tracks=2, proxy=False, imu=True,
                start_pts=0, motion_frames=299, motion_step_pts=3003, num=1, den=90000)
    info.update(changes)
    return SimpleNamespace(**info)


@pytest.mark.parametrize("tail", [0, 1])
def test_max_inventory_on_exact_clock(card, monkeypatch, tail):
    cat, original, proxy = card
    original.unlink()
    proxy.unlink()
    path = original.with_suffix(".360")
    path.write_bytes(b"synthetic-max")
    calls = []

    def inspect(source, *, motion):
        calls.append((source, motion))
        return max_evidence(motion_frames=300 - tail)

    native = SimpleNamespace(__version__="0.1.0", inspect=inspect)
    monkeypatch.setattr(adapter, "import_module", lambda name: native)
    result = scan(card)
    assert calls == [(path, True)]
    assert not result["summary"]["unresolved"]
    asset, = result["assets"].values()
    assert asset["asset_id"] == "gopro_max-" + inventory.file_hash(path)[:20]
    assert "_capture" not in asset
    assert asset["paired_frames"] == 300 - tail
    assert asset.get("max_unoriented_tail_frames", 0) == tail
    assert asset["duration_ms"] == (9977 if tail else 10010)
    assert asset["gravity_track"] == 2 and asset["second_video_index"] == 1
    assert asset["spherical"] and not asset["equirect"]
    assert asset["mapping"] == {"verified": True, "projection": "gopro_eac"}


@pytest.mark.parametrize("changes", [
    {"imu": False}, {"tracks": 1}, {"proxy": True}, {"model": "MAX2"}, {"layout": "insta"},
    {"motion_frames": 298}, {"motion_frames": 301}, {"motion_frames": 0}, {"motion_frames": 299.0},
    {"motion_step_pts": 3000}, {"den": 0}, {"start_pts": 1}, {"num": True},
])
def test_reject_max_evidence_before_inventory_update(card, monkeypatch, changes):
    cat, original, _ = card
    video = original.with_suffix(".360")
    streams = cat.cfg.probe(video)["streams"]
    native = SimpleNamespace(__version__="0.1.0", inspect=lambda path, **opts: max_evidence(**changes))
    monkeypatch.setattr(adapter, "import_module", lambda name: native)
    media = {"nominal_rate": "30000/1001"}
    with pytest.raises(ScoutError, match="GoPro MAX"):
        inventory.inspect_max(cat.cfg, video, media, streams, streams[:2])
    assert media == {"nominal_rate": "30000/1001"}


@pytest.mark.parametrize("clock", [{"start_pts": 1}, {"time_base": "1/45000"}, {"nb_frames": "297"},
                                    {"nb_frames": "unknown"}, {"nb_frames": 300.5}, {"start_pts": False}])
def test_max_cross_checks_both_strips(card, monkeypatch, clock):
    cat, original, _ = card
    path = original.with_suffix(".360")
    streams = cat.cfg.probe(path)["streams"]
    streams[1].update(clock)
    native = SimpleNamespace(__version__="0.1.0", inspect=lambda path, **opts: max_evidence())
    monkeypatch.setattr(adapter, "import_module", lambda name: native)
    with pytest.raises(ScoutError, match="GoPro MAX"):
        inventory.inspect_max(cat.cfg, path, {"nominal_rate": "30000/1001"}, streams, streams[:2])


@pytest.mark.parametrize("failure,code", [
    (TypeError("private path"), "SISU360_VERSION"),
    (ValueError("private path"), "SISU360_INPUT"),
])
def test_max_probe_failure_is_private(card, monkeypatch, failure, code):
    cat, original, _ = card
    path = original.with_suffix(".360")

    path.write_bytes(b"synthetic-max")

    def fail(*args, **kwargs):
        raise failure

    native = SimpleNamespace(__version__="0.1.0", inspect=fail)
    monkeypatch.setattr(adapter, "import_module", lambda name: native)
    with pytest.raises(ScoutError) as fault:
        inventory.inspect(cat.cfg, path)
    assert fault.value.code == code
    assert "private" not in str(fault.value) + fault.value.hint
