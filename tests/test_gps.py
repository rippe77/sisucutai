"""GPS clocks, privacy, mixed imports and read-only route queries on synthetic data."""
import json
import sqlite3
import struct

import pytest

from sisucutai import archive, capture, cli, gps, inventory, library, upgrade
from sisucutai.core import Catalog, Config, Renderer, ROOT, ScoutError, fingerprint


def field(key, value, kind=b"\0", size=1):
    return struct.pack(">4scBH", key, kind, size, len(value)//size) + value + bytes(-len(value) % 4)


def stream(us, data):
    return field(b"STRM", field(b"STMP", struct.pack(">Q", us), b"J", 8) + data)


def native(*packets):
    return field(b"DEVC", stream(1000000, field(b"CORI", bytes(8), b"s", 8)) + b"".join(packets))


def gps5(us, fix=3, count=2):
    return stream(us, field(b"GPSF", struct.pack(">I", fix), b"L", 4)
                  + field(b"GPSU", b"260101120000.000", b"U", 16)
                  + field(b"GPSP", struct.pack(">H", 161), b"S", 2)
                  + field(b"SCAL", struct.pack(">5i", 100, 100, 10, 1000, 100), b"l", 4)
                  + field(b"GPS5", struct.pack(">5i", 1245, -2234, 321, 10000, 1100)*count, b"l", 20))


def test_native_uses_cori_and_not_wall_clock_or_motion_lag():
    raw = native(gps5(950000), gps5(1050000, 0), gps5(1150000, 2), gps5(1250000))
    points, skipped = gps.native(raw, 300)
    assert [p[0] for p in points] == [0, 150, 200, 250]
    assert skipped == 4 and points[0][2] != points[1][2]
    assert points[0][3:] == (1767268800050, 12.45, -22.34, 32.1, 10, 11, 3, 1.61)
    assert points[1][6:11] == (None, 10, None, 2, 1.61)
    assert gps.native(native(), 300) == ([], 0)
    with pytest.raises(ScoutError):
        gps.native(raw[:-1], 300)


def test_gps9_individual_times_and_fixes():
    values = b"".join(struct.pack(">9i", 4500, 2300, 150, 50, 55, 1, 1500+i*100, 250, fix)
                       for i, fix in enumerate([3, 0, 2]))
    packet = field(b"SCAL", struct.pack(">9i", 100, 100, 10, 10, 10, 1, 1000, 100, 1), b"l", 4)
    points, skipped = gps.native(native(stream(1000000, packet + field(b"GPS9", values, b"l", 36))), 300)
    assert skipped == 1
    assert points[0][3:] == (946771201500, 45, 23, 15, 5, 5.5, 3, 2.5)
    assert points[1][0] == 200 and points[1][3] == 946771201700 and points[1][6] is None


def route(lon=1, zone="Z"):
    samples = "".join(f'<trkpt lat="12.345678" lon="{lon + i*.0001}"><ele>{100-i}</ele>'
                      f'<time>2026-01-01T12:00:0{i}{zone}</time></trkpt>' for i in range(6))
    return f'<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg>{samples}</trkseg></trk></gpx>'.encode()


def test_gpx_preserves_segments_gaps_and_time_zones():
    points, skipped = gps.gpx(route(zone="+02:00"))
    assert skipped == 0 and points[0][0] == 1767261600000
    assert points[0][7] is None and 10 < points[1][7] < 12
    xml = route().replace(b"<ele>99</ele>", b"<fix>none</fix>").replace(
        b"12:00:04", b"12:03:04").replace(b"12:00:05", b"12:03:05")
    xml = xml.replace(b'</trkpt><trkpt', b'</trkpt></trkseg><trkseg><trkpt', 1)
    points, skipped = gps.gpx(xml)
    assert skipped == 1 and len(points) == 5
    assert points[1][7] is None and points[3][7] is None and points[4][7] > 0
    with pytest.raises(ScoutError):
        gps.gpx(route(zone=""))
    with pytest.raises(ScoutError):
        gps.gpx(b"<!DOCTYPE gpx>" + route())


@pytest.fixture
def mixed(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"work"
    cfg.vision.update(backend="mock")
    cfg.renderer = Renderer(shots=True, gopro_max=True)
    cfg.tools["reframe360"] = "mock"
    monkeypatch.setattr(cfg, "renderer_id", lambda kind: "mock")
    cat = Catalog(cfg)
    root = tmp_path/"camera"
    folder = root/"day"/"card"
    folder.mkdir(parents=True)
    for name in ("a.mp4", "b.mov", "GS000001.360", "GS000001.LRV", "VID_20260101_120000_00_001.insv",
                 "LRV_20260101_120000_01_001.lrv"):
        (folder/name).write_bytes(name.encode()*30)

    def inspect(cfg, path):
        time = "2026-01-01T12:00:01Z"
        return dict(path=str(path), quick=fingerprint(path), duration_ms=3000, nominal_rate="25/1",
                    frame_rate="25/1", start_s=0, video_index=0, audio=None, width=20, height=10,
                    stereo=False, layout=[[20, 10]], rotation=0, sar="1:1", spherical=False,
                    creation_time=time, gravity_track=3, paired_frames=75,
                    colour=dict(color_transfer=None, color_primaries=None, color_space=None),
                    _capture=(capture.timestamp(time), None, None, None, None, None, None, None, None))

    monkeypatch.setattr(inventory, "inspect", inspect)
    monkeypatch.setattr(inventory, "align", lambda cfg, a: {"verified": True})
    monkeypatch.setattr("sisucutai.moments.update", lambda *args, **kwargs: {})
    monkeypatch.setattr(cfg, "ff", lambda *args: native(gps5(1000000)))
    try:
        yield cat, root
    finally:
        cat.db.close()


def query(cat, where=""):
    return archive.query(cat.cfg, "SELECT * FROM archive_gps " + where + " ORDER BY asset_id,t_ms")["items"]


def test_mixed_recursive_import_native_priority_cache_and_privacy(mixed):
    cat, root = mixed
    gpx = root/"day"/"trip.GPX"
    gpx.write_bytes(route())
    (root/"duplicate.gpx").write_bytes(route())
    first = library.index(cat, "trip", [root])
    assert first["asset_count"] == 4 and not first["unresolved"]
    assert first["gps"]["gpx_files"] == 1 and not first["gps"]["failed"]
    assert {r.get("gpx_clock") for r in first["gps"]["recordings"].values()} == {None, "assumed_utc"}
    inv = cat.get("manifest", "trip")
    assert {a["kind"] for a in inv["assets"].values()} == {"x4", "gopro_max", "flat"}
    assert "12.345678" not in json.dumps(first) and "trip.GPX" not in json.dumps(first)
    rows = query(cat)
    assert len(rows) == 11
    assert [r["t_ms"] for r in rows if r["source"] == "gopro_max"] == [0, 56]
    assert {r["t_ms"] for r in rows if r["source"] == "gpx"} == {0, 1000, 2000}
    assert next(r for r in rows if r["source"] == "gopro_max")["speed_kmh"] == 36
    assert library.index(cat, "trip")["gps"]["reused"] == 2
    gpx.write_bytes(route(lon=2))
    result = library.index(cat, "trip")
    assert sum(r.get("issue") == "ambiguous" for r in result["gps"]["recordings"].values()) == 3
    assert len(query(cat)) == 2
    gpx.unlink()
    (root/"duplicate.gpx").unlink()
    library.index(cat, "trip")
    assert len(query(cat)) == 2 and cat.get("manifest", "trip")["id"] == inv["id"]


def test_external_root_timing_corrections_and_project_isolation(mixed, tmp_path):
    cat, root = mixed
    other = tmp_path/"watch"
    other.mkdir()
    (other/"watch.gpx").write_bytes(route())
    (other/"bad.gpx").write_bytes(b"<gpx>")
    r = library.index(cat, "trip", [root, other])
    assert len(r["gps"]["failed"]) == 1 and r["asset_count"] == 4
    library.index(cat, "other", [root])
    assert not query(cat, "WHERE project='other' AND source='gpx'")
    cat.db.execute("UPDATE recording_metadata SET creation_time='2026-01-01T05:00:01'")
    assert "needs_utc_offset" in {r.get("issue") for r in gps.coverage(cat, "trip").values()}
    args = cli.parser().parse_args(["index", "--project", "trip", "--gpx-utc-offset=-07:00"])
    library.index(cat, "trip", gpx_offset=args.gpx_utc_offset)
    assert len(query(cat, "WHERE source='gpx'")) == 9
    cat.db.execute("UPDATE recording_metadata SET creation_time='2026-01-01T05:00:01+00:00'")
    library.index(cat, "trip")
    assert len(query(cat, "WHERE source='gpx'")) == 9
    library.index(cat, "trip", gpx_offset="auto")
    assert not query(cat, "WHERE source='gpx'")
    with pytest.raises(ScoutError):
        library.index(cat, "trip", gpx_offset="+18:30")


def test_single_gpx_file_japan_offset_and_partial_match(mixed, tmp_path):
    cat, root = mixed
    track = tmp_path/"ski.gpx"
    track.write_bytes(route())
    (tmp_path/"ignore.gpx").write_bytes(route(2))
    library.index(cat, "trip", [root])
    cat.db.execute("UPDATE recording_metadata SET creation_time='2026-01-01T21:00:04+00:00'")
    args = cli.parser().parse_args(["index", "--project", "trip", "--source", str(track),
                                   "--gpx-utc-offset", "+09:00"])
    result = cli.dispatch(cat, args)
    assert result["gps"]["gpx_files"] == 1
    assert {r.get("gpx_clock") for r in result["gps"]["recordings"].values()} == {None, "project_offset"}
    assert {r["t_ms"] for r in query(cat, "WHERE source='gpx'")} == {0, 1000}
    assert library.index(cat, "trip")["gps"]["gpx_files"] == 1
    # Explicitly zoned camera dates take precedence over a project-wide fallback.
    cat.db.execute("UPDATE recording_metadata SET camera_time='2026-01-01T14:00:03+02:00'")
    assert {r.get("gpx_clock") for r in gps.coverage(cat, "trip").values()} == {None, "zoned"}
    assert {r["t_ms"] for r in query(cat, "WHERE source='gpx'")} == {0, 1000, 2000}
    library.index(cat, "trip", [root], replace=True)
    assert not query(cat, "WHERE source='gpx'")


def test_missing_native_fix_uses_gpx_and_follows_clock_adjustments(mixed, monkeypatch):
    cat, root = mixed
    monkeypatch.setattr(cat.cfg, "ff", lambda *args: native(gps5(1000000, fix=0)))
    first = library.index(cat, "trip", [root])
    assert list(first["gps"]["recordings"].values()) == [{"issue": "no_usable_fix"}]
    (root/"ski.gpx").write_bytes(route())
    library.index(cat, "trip")
    rows = query(cat, "WHERE asset_id LIKE 'gopro_max-%'")
    assert len(rows) == 3 and rows[0]["source"] == "gpx"
    cat.db.execute("INSERT INTO camera_units(camera_id,source) VALUES('cam1','manual')")
    cat.db.execute("INSERT INTO camera_assignments(content,manual_id) VALUES(?,'cam1')", (rows[0]["sha256"],))
    cat.db.execute("INSERT INTO camera_clocks VALUES('trip','cam1','',3500)")
    assert [r["t_ms"] for r in query(cat, "WHERE asset_id LIKE 'gopro_max-%'")] == [500]


def test_pilot_gpx_is_not_a_recording_and_only_returns_requested_range(mixed):
    cat, root = mixed
    (root/"day"/"card"/"b.mov").unlink()
    (root/"track.gpx").write_bytes(route())
    inventory.register(cat, "pilot", root)
    summary = inventory.scan(cat, "pilot", {"day/card/a.mp4": {"range": [1000, 2000]}})
    assert summary["asset_count"] == 3
    assert [r["t_ms"] for r in query(cat, "WHERE asset_id LIKE 'flat-%'")] == [1000]


def test_upgrade_v4_adds_tracks_without_reading_media(mixed):
    cat, _ = mixed
    cat.db.executescript("DROP TABLE gps_points; DROP TABLE gps_files; DELETE FROM schema_versions WHERE version=5;")
    report = upgrade.upgrade(cat.cfg)
    assert report["previous"] == 4 and report["version"] == 5
    old = sqlite3.connect(report["backup_path"])
    assert old.execute("SELECT max(version) FROM schema_versions").fetchone() == (4,)
    old.close()
    assert query(cat) == []
