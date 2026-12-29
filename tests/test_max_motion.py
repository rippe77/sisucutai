"""Synthetic MAX sensor packets. No camera footage or external tools required."""
import struct
from types import SimpleNamespace

import numpy as np
import pytest

from sisucutai import audio, moments, motion
from sisucutai.core import Catalog, Config, ROOT, ScoutError, fingerprint


ORIGIN = 4_500_000_000  # Microseconds, including a non-zero chapter offset.
MATRIX = np.array([[0, -1, 0], [1, 0, 0], [0, 0, 1]], dtype=">f4")


def field(key, payload, kind=b"\0", size=1):
    header = struct.pack(">4scBH", key, kind, size, len(payload) // size)
    return header + payload + bytes(-len(payload) % 4)


def track(accel, gyro, *, shift=0, gap=0, matrix=MATRIX, accel_offset=0):
    def stream(stamp, body):
        return field(b"STRM", field(b"STMP", struct.pack(">Q", stamp), b"J", 8) + body)

    raw = bytearray()
    for i in range(len(accel) // 200):
        first = ORIGIN + i * 1_000_000
        device = field(b"DVNM", b"MAX", b"c")
        device += stream(first, field(b"CORI", struct.pack(">4h", 32767, 0, 0, 0) * 25, b"s", 8))
        for key, data, hz, unit in [(b"ACCL", accel, 200, b"m/s\xb2"), (b"GYRO", gyro, 800, b"rad/s")]:
            scale = 400 if i % 2 else 500
            samples = (data[i*hz:(i+1)*hz] * scale).round().astype(">i2")
            count = 100 + (i+1) * hz + (gap if i else 0)
            body = field(b"TSMP", struct.pack(">I", count), b"L", 4)
            body += field(b"SCAL", struct.pack(">h", scale), b"s", 2)
            body += field(b"SIUN", unit, b"c", len(unit))
            body += field(b"MTRX", matrix.tobytes(), b"f", 36)
            body += field(key, samples.tobytes(), b"s", 6)
            device += stream(first + shift + (accel_offset if key == b"ACCL" else 0), body)
        raw += field(b"DEVC", device)
    return bytes(raw)


def signals(seconds=4):
    accel = np.zeros((seconds * 200, 3))
    accel[:, 1] = motion.G
    return accel, np.zeros((seconds * 800, 3))


def asset(seconds=4):
    return dict(kind="gopro_max", path="original.360", gravity_track=3, nominal_rate="25/1",
                paired_frames=seconds*25, duration_ms=seconds*1000)


def test_axis_scale_timing_and_unpaired_tail():
    accel, gyro = signals()
    accel[202] = np.array([1., 2., 3.]) * motion.G
    gyro[808] = [1., -2., 3.]
    raw = track(accel, gyro)
    a = dict(asset(), paired_frames=99, duration_ms=3960, max_unoriented_tail_frames=1)
    s = motion.read(a, SimpleNamespace(ff=lambda *args: raw))
    assert np.array_equal(s.t, np.arange(3960))
    # 1.010 s on the sensor clock is 1.000 s on the picture clock.
    np.testing.assert_allclose(s.accel[1000], [-1, 2, -3], atol=.001)
    np.testing.assert_allclose(s.accel[1001], [-.8, 1.8, -2.4], atol=.001)
    np.testing.assert_allclose(s.gyro[1000], [-1, -2, -3], atol=.001)
    np.testing.assert_allclose(s.accel[2000], [0, 1, 0], atol=.001)


def test_max_uses_existing_jump_impact_and_force_detectors():
    accel, gyro = signals(18)
    accel[1002:1082] = 0
    accel[1082:1102, 1] = 3.5 * motion.G
    gyro[4008:4328, 0] = np.pi
    accel[1400:1600, 0] = motion.G
    accel[2000:2600, 1] = 3.2 * motion.G
    gyro[8000:10400, 1] = 2.5
    raw = track(accel, gyro)
    events = motion.detect(motion.read(asset(18), SimpleNamespace(ff=lambda *args: raw)))
    assert {e["kind"] for e in events} == {"jump", "impact", "surge", "g_force", "action", "still"}
    jump, = [e for e in events if e["kind"] == "jump"]
    assert abs(jump["start_ms"] - 5000) < 10 and abs(jump["air_s"] - .4) < .03
    assert jump["landing_g"] == 3.5 and abs(jump["turn_deg"] - 72) < 5
    hit, = [e for e in events if e["kind"] == "impact"]
    assert hit["tumble"] and hit["peak_g"] == 3.2


def test_independent_sensor_clocks_and_single_packet():
    accel, gyro = signals(1)
    accel[100, 1] = 2 * motion.G
    gyro[400, 2] = 2
    raw = track(accel, gyro, accel_offset=15_000)
    s = motion.read(asset(1), SimpleNamespace(ff=lambda *args: raw))
    assert s.t[0] == 5
    assert s.t[np.argmax(s.accel[:, 1])] == 505
    assert s.t[np.argmin(s.gyro[:, 2])] == 490


@pytest.mark.parametrize("damage", ["truncated", "missing", "scale", "matrix", "offset", "rate", "gap", "end"])
def test_invalid_packets_fail_without_fabricating_events(damage):
    options = dict(matrix=np.zeros_like(MATRIX)) if damage == "matrix" else {}
    if damage == "gap":
        options["gap"] = 1
    if damage == "offset":
        options["shift"] = 90_000
    raw = track(*signals(3 if damage == "end" else 4), **options)
    if damage == "truncated":
        raw = raw[:-1]
    if damage == "missing":
        raw = raw.replace(b"GYRO", b"NONE")
    if damage == "scale":
        raw = raw.replace(b"SCAL", b"NONE", 1)
    if damage == "rate":
        raw = raw.replace(struct.pack(">Q", ORIGIN + 1_000_000), struct.pack(">Q", ORIGIN + 10_000))
    with pytest.raises(ScoutError):
        motion.read(asset(), SimpleNamespace(ff=lambda *args: raw))


def test_max_backfill_retry_and_reuse_across_projects(tmp_path, monkeypatch):
    cfg = Config(ROOT / "settings.example.toml")
    cfg.root = tmp_path / "work"
    path = tmp_path / "original.360"
    path.write_bytes(b"synthetic")
    a = dict(asset(), path=str(path), max_lrv=dict(path="preview.LRV"), quick=fingerprint(path),
             asset_id="gopro_max-a", sha256="content", range=[0, 4000], creation_time=None)
    calls = []
    raw = b""

    def ff(*args):
        calls.append(args)
        assert args[:6] == ("-i", str(path), "-map", "0:3", "-c", "copy")
        return raw

    monkeypatch.setattr(cfg, "ff", ff)
    monkeypatch.setattr(audio, "status", lambda cfg: {"yamnet": False})
    cat = Catalog(cfg)
    try:
        for project in ("p", "q"):
            cat.put("source", project, str(tmp_path))
            cat.put("manifest", project, dict(id="M", assets={a["asset_id"]: a}))
        assert moments.search(cat, "p")["recordings_pending"] == 1
        failed = moments.update(cat, "p")
        assert failed["failed"][0]["part"] == "motion" and not moments.latest(cat, a, "motion")
        accel, gyro = signals()
        accel[202:282] = 0
        raw = track(accel, gyro)
        done = moments.update(cat, "p", a["asset_id"])
        assert done["computed"] == {"motion": 1} and done["without_motion_reader"] == 0
        assert not done["failed"] and not moments.update(cat, "q")["computed"] and len(calls) == 2
        result = moments.search(cat, "q", ["jump"])
        jump, = result["items"]
        assert not result["recordings_pending"] and jump["source"]["input"] == "GoPro MAX motion sensor"
        assert abs(jump["start_ms"] - 1000) < 10
    finally:
        cat.db.close()
