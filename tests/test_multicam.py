"""Private camera identity and optional angle relations on synthetic recordings."""
import sqlite3
import struct

import numpy as np
import pytest

from sisucutai import archive, capture, cli, inventory, sync, upgrade
from sisucutai.core import Catalog, Config, ROOT, ScoutError, fingerprint
from sisucutai.motion import INSTA360


def gopro(serial):
    def box(tag, body):
        return struct.pack(">I4s", 8+len(body), tag)+body

    def gpmf(tag, value, typ=b"c"):
        return struct.pack(">4scBH", tag, typ, 1, len(value))+value+b"\0"*(-len(value) % 4)

    dev = gpmf(b"DVID", b"0001")+gpmf(b"MINF", b"GoPro Max\0")+gpmf(b"CASN", serial+b"\0")
    data = box(b"udta", box(b"GPMF", gpmf(b"DEVC", dev, b"\0")))
    return box(b"mdat", gpmf(b"CASN", b"NotACamera"))+struct.pack(">I4sQ", 1, b"moov", len(data)+16)+data


def x4(serial):
    info = bytes([10, len(serial)])+serial+b"\x12\x02X4"
    index = struct.pack("<BBII", 1, 0, len(info), 0)
    return info+index+struct.pack("<HI32xII", 0, len(index), len(info)+len(index)+78, 1)+INSTA360


@pytest.fixture
def cat(tmp_path):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"work"
    db = Catalog(cfg)
    source = tmp_path/"originals"
    source.mkdir()
    db.put("source", "trip", str(source))
    assets = {}
    for key, start in (("a", "2026-01-03T23:59:58Z"), ("b", "2026-01-04T00:00:04Z")):
        path = source/(key+".mp4")
        path.write_bytes(gopro(b"TEST01234"+key.encode()))
        assets[key] = dict(asset_id=key, sha256=key, path=str(path), quick=fingerprint(path),
                           range=[0, 10000], audio={"channels": 1})
        capture.store(db, key, capture.read(cfg, path, dict(format=dict(tags=dict(creation_time=start)))))
    db.put("manifest", "trip", dict(id="original", assets=assets))
    try:
        yield db
    finally:
        db.db.close()


def run(cat, *options, project="trip"):
    args = cli.parser().parse_args(["multicam", "--project", project, *options])
    return cli.dispatch(cat, args)


def pair(cat, action="list", *options, order=("a", "b")):
    return run(cat, "--action", action, "--pair", *order, *options)["pair"]


def test_private_camera_identity_and_reprobe(cat):
    db = cat.db
    assert len(run(cat)["cameras"]) == 2
    ids = dict(db.execute("SELECT content,detected_id FROM camera_assignments"))
    assert ids["a"] != ids["b"]
    folder = cat.source("trip")
    for name in ("third.mp4", "fourth.insv", "fifth.insv"):
        path = folder/name
        path.write_bytes((x4 if name.endswith("insv") else gopro)(b"TEST01234a"))
        capture.store(cat, name, capture.read(cat.cfg, path, {}))
    detected = dict(db.execute("SELECT content,detected_id FROM camera_assignments"))
    assert detected["third.mp4"] == ids["a"]
    assert ids["a"] != detected["fourth.insv"] == detected["fifth.insv"]
    assert "TEST01234" not in "".join(db.iterdump())
    run(cat, "--action", "assign", "--camera", "helmet", "--asset", "a", "--asset", "b")
    run(cat, "--action", "label", "--camera", "helmet", "--label", "Blue camera")
    assert run(cat)["cameras"][0]["camera_label"] == "Blue camera"
    capture.store(cat, "a", capture.read(None, folder/"a.mp4", {}))
    assert run(cat)["cameras"][0]["recordings"] == 2
    assert not run(cat)["items"]
    with pytest.raises(ScoutError, match="one camera"):
        pair(cat, "confirm", "--at-ms", "1", "2")
    run(cat, "--action", "assign", "--asset", "a", "--clear")
    assert pair(cat, "confirm", "--at-ms", "100", "500")["camera_a"] == ids["a"]


@pytest.mark.parametrize("data", [gopro(b""), gopro(b"0000000000"), b"\0\0\0\x01moov", b"CASNfakeSerial"])
def test_missing_identity_is_not_inferred_from_model_or_stream(tmp_path, data):
    path = tmp_path/"demo.mp4"
    path.write_bytes(data)
    assert capture.read(None, path, dict(format=dict(tags=dict(model="Same model"))))[-1] is None


def test_clock_intersection_and_day_override(cat):
    original = cat.get("manifest", "trip")
    item = pair(cat)
    assert (item["lag_ms"], item["overlap_ms"], item["a_start_ms"], item["b_end_ms"]) == (-6000, 4000, 6000, 4000)
    assert item["status"] == "candidate" and item["method"] == "clock"
    assert pair(cat, "confirm")["method"] == "clock"
    clock = ("--action", "clock", "--camera", item["camera_b"])
    run(cat, *clock, "--offset-ms", "4000")
    assert pair(cat)["overlap_ms"] == 0 and pair(cat)["a_start_ms"] is None
    assert pair(cat, "reset") is None
    run(cat, *clock, "--offset-ms", "-4000", "--day", "2026-01-04")
    assert pair(cat)["lag_ms"] == -2000
    run(cat, *clock, "--clear", "--day", "2026-01-04")
    assert pair(cat) is None
    run(cat, *clock, "--clear")
    assert pair(cat) == item
    assert cat.get("manifest", "trip") == original
    assert cat.db.execute("SELECT count(*) FROM multicam_pairs").fetchone() == (0,)


def test_wrong_clocks_and_manual_decisions(cat):
    cat.db.execute("UPDATE recording_metadata SET creation_time='2024-01-01T10:00:00+00:00' WHERE content='a'")
    assert pair(cat) is None
    with pytest.raises(ScoutError, match="shared interval"):
        pair(cat, "confirm")
    with pytest.raises(ScoutError, match="anchors"):
        pair(cat, "confirm", "--at-ms", "1", "10000")
    item = pair(cat, "confirm", "--at-ms", "1500", "3100", order=("b", "a"))
    assert item["lag_ms"] == 1600 and item["method"] == "manual" and item["overlap_ms"] == 8400
    rev = pair(cat)
    assert rev["lag_ms"] == -1600 and rev["a_start_ms"] == 1600 and rev["b_end_ms"] == 8400
    run(cat, "--action", "clock", "--camera", rev["camera_b"], "--offset-ms", str(rev["suggested_offset_b_ms"]))
    assert pair(cat)["clock_lag_ms"] == -1600
    assert pair(cat)["suggested_offset_b_ms"] == rev["suggested_offset_b_ms"]
    pair(cat, "reject", order=("b", "a"))
    assert not run(cat)["items"] and pair(cat)["status"] == "rejected"
    with pytest.raises(ScoutError, match="Reset"):
        pair(cat, "sync")
    assert pair(cat, "reset")["status"] == "candidate"


def test_project_scope_unknown_units_duplicate_and_naive_time(cat):
    db = cat.db
    db.execute("DELETE FROM camera_assignments")
    db.execute("UPDATE recording_metadata SET creation_time='2026-01-04T00:00:04' WHERE content='b'")
    assert pair(cat) is None
    db.execute("UPDATE recording_metadata SET creation_time='2026-01-04T00:00:00' WHERE content='a'")
    assert pair(cat)["lag_ms"] == -4000
    cat.put("source", "other", str(cat.source("trip")))
    manifest = cat.get("manifest", "trip")
    manifest["assets"]["a"]["range"] = [5500, 6800]
    manifest["assets"]["b"]["range"] = [2000, 9000]
    cat.put("manifest", "other", manifest)
    pair(cat, "reject")
    assert run(cat, project="other")["items"][0]["overlap_ms"] == 800
    run(cat, "--action", "assign", "--asset", "a", "--camera", "rear")
    assert run(cat, project="other")["items"][0]["camera_a"] == "rear"
    run(cat, "--action", "clock", "--camera", "rear", "--offset-ms", "99999")
    assert run(cat, project="other")["items"][0]["overlap_ms"] == 800
    manifest["assets"]["b"]["sha256"] = "a"
    cat.put("manifest", "other", manifest)
    assert not run(cat, project="other")["items"]


def test_read_only_views_offline(cat):
    pair(cat, "confirm", "--at-ms", "300", "600")
    (cat.source("trip")/"a.mp4").rename(cat.source("trip")/"away.mp4")
    assert archive.query(cat.cfg, "SELECT lag_ms,score,status FROM archive_multicam")["items"] == [
        dict(lag_ms=300, score=None, status="confirmed")]
    assert len(archive.query(cat.cfg, "SELECT * FROM archive_camera_clips")["items"]) == 2
    pair(cat, "reset")
    with pytest.raises(ScoutError, match="offline"):
        pair(cat, "sync")
    assert pair(cat)["method"] == "clock"


def test_upgrade_v3_reuses_projects_and_retries(cat, monkeypatch):
    for table in ("camera_clocks", "multicam_pairs", "camera_assignments", "camera_units"):
        cat.db.execute(f"DROP TABLE {table}")
    cat.db.execute("DELETE FROM schema_versions WHERE version>=4")
    cat.db.execute("UPDATE recording_metadata SET version=1")
    assert len(archive.query(cat.cfg, "SELECT * FROM archive_sources")["items"]) == 2
    monkeypatch.setattr(cat.cfg, "probe", lambda path: pytest.fail("No full re-probe needed"))
    original = cat.get("manifest", "trip")
    upgraded = upgrade.upgrade(cat.cfg)
    assert upgraded["previous"] == 3 and upgraded["version"] == 5 and upgraded["updated"] == 2
    backup = sqlite3.connect(upgraded["backup_path"])
    assert backup.execute("SELECT max(version) FROM schema_versions").fetchone() == (3,)
    backup.close()
    assert len(run(cat)["cameras"]) == 2
    assert pair(cat)["clock_lag_ms"] == -6000
    assert upgrade.upgrade(cat.cfg)["unchanged"] == 2
    assert cat.get("manifest", "trip") == original


def test_audio_silence_repetition_drift_and_noise():
    rng = np.random.default_rng(42)
    noise = rng.normal(0, 2000, 96000)
    shared = noise[32003:]*.8+rng.normal(0, 400, 63997)
    assert sync.correlate(noise[:72000], shared)[0] == -4000
    assert sync.correlate(shared, noise[:72000])[0] == 4000
    assert sync.correlate(noise, rng.normal(0, 2000, 96000)) is None
    assert sync.correlate(noise, np.zeros(48000)) is None
    assert sync.correlate(noise, noise[:16000]) is None
    tone = np.sin(np.arange(64000)*.3)*5000
    assert sync.correlate(tone, tone) is None
    shifted = np.r_[noise[:48000], noise[48160:]]
    assert sync.correlate(noise, shifted) is None


def test_audio_pilot_ranges_and_explicit_confirmation(cat, monkeypatch):
    manifest = cat.get("manifest", "trip")
    manifest["assets"]["a"]["range"] = [2000, 9000]
    manifest["assets"]["b"]["range"] = [1000, 9500]
    cat.put("manifest", "trip", manifest)
    data = np.random.default_rng(1).normal(0, 1200, 100000)

    def pcm(cfg, asset, lo, hi):
        pos = 16000 if asset["asset_id"] == "b" else 0
        return data[pos+lo*8:pos+hi*8]

    monkeypatch.setattr(inventory, "pcm", pcm)
    item = pair(cat, "sync", order=("b", "a"))
    assert item["status"] == "proposed" and item["method"] == "audio" and item["lag_ms"] == 2000
    assert item["overlap_ms"] == 6000 and item["score"] > .99
    monkeypatch.setattr(inventory, "pcm", lambda *args: np.zeros(48000))
    assert pair(cat, "sync", order=("b", "a")) == item
    assert pair(cat, "confirm")["lag_ms"] == -2000
    assert pair(cat)["status"] == "confirmed" and pair(cat)["method"] == "audio"
    assert not run(cat)["clocks"]


def test_audio_end_to_end_with_wrong_camera_clocks(cat):
    cfg, folder = cat.cfg, cat.source("trip")
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    for name, skip, day in (("a", 0, "01"), ("b", 2.123, "05")):
        cfg.ff("-f", "lavfi", "-i", "testsrc2=size=128x72:rate=25:duration=8",
               "-f", "lavfi", "-i", "anoisesrc=seed=11:sample_rate=48000:duration=12",
               "-af", f"atrim=start={skip}:duration=8,asetpts=PTS-STARTPTS",
               "-metadata", f"creation_time=2025-03-{day}T08:01:02Z",
               "-c:v", "libx264", "-c:a", "aac", "-y", folder/(name+".mp4"))
    manifest = inventory.scan(cat, "trip", roots=[folder])
    cat.put("manifest", "trip", manifest)
    ids = sorted(manifest["assets"], key=lambda k: manifest["assets"][k]["path"])
    assert not run(cat)["items"]
    aligned = pair(cat, "sync", order=ids)
    assert aligned["method"] == "audio" and aligned["status"] == "proposed"
    assert abs(aligned["lag_ms"]+2123) <= 1
    assert abs(aligned["overlap_ms"]-5877) <= 1
    assert pair(cat, "confirm", order=ids)["status"] == "confirmed"


def test_missing_sound_and_ambiguous_decisions(cat):
    manifest = cat.get("manifest", "trip")
    manifest["assets"]["b"]["audio"] = None
    cat.put("manifest", "trip", manifest)
    with pytest.raises(ScoutError, match="audio"):
        pair(cat, "sync")
    with pytest.raises(ScoutError, match="Unexpected"):
        pair(cat, "reject", "--at-ms", "1", "3")
    with pytest.raises(ScoutError, match="different recordings"):
        pair(cat, "confirm", order=("a", "a"))
    with pytest.raises(ScoutError, match="Unknown recording"):
        run(cat, "--action", "assign", "--asset", "a", "--asset", "missing", "--camera", "unknown")
    assert len(run(cat)["cameras"]) == 2


def test_local_camera_date_and_subsecond_clock(cat):
    cat.db.execute("UPDATE recording_metadata SET camera_time='2026-01-04T01:59:58.125+02:00' WHERE content='a'")
    item = pair(cat)
    assert item["lag_ms"] == -5875
    run(cat, "--action", "clock", "--camera", item["camera_a"], "--day", "2026-01-04", "--offset-ms", "875")
    assert pair(cat)["lag_ms"] == -5000
    assert pair(cat)["overlap_ms"] == 5000


def test_long_audio_search_is_bounded_and_stays_on_source_clocks(monkeypatch):
    windows = []

    def pcm(cfg, asset, lo, hi):
        windows.append((lo, hi))
        return np.random.default_rng(42).normal(0, 1000, 48000)

    a = dict(range=[2000, 500000], audio=True)
    b = dict(range=[1000, 890000], audio=True)
    monkeypatch.setattr(inventory, "pcm", pcm)
    with pytest.raises(ScoutError, match="approximate"):
        sync.measure(None, a, b)
    assert sync.measure(None, a, b, (10000, 620000)) == (468000, 1.)
    assert windows == [(2000, 302000), (470000, 770000)]
