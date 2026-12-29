"""Offline catalogue upgrade, cross-project queries and a mixed film on synthetic originals."""
import sqlite3
import struct
from pathlib import Path

from PIL import Image
import pytest

from sisucutai import archive, audio, capture, cli, film, finish, library, moments, upgrade
from sisucutai.core import Catalog, Config, ROOT, ScoutError, fingerprint


@pytest.fixture
def catalog(tmp_path):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"work"
    cfg.vision.update(backend="mock")
    cat = Catalog(cfg)
    try:
        for i, p in enumerate(("a", "b")):
            directory = tmp_path/p
            directory.mkdir()
            path = directory/"demo.mp4"
            path.write_bytes(bytes([i]))
            a = dict(asset_id="flat-"+p, path=str(path), quick=fingerprint(path), kind="flat",
                     range=[0, 3000], sha256=p, duration_ms=3000, creation_time=None, audio=None)
            cat.put("source", p, str(directory))
            cat.put("roots", p, [str(directory)])
            cat.put("manifest", p, dict(id=p, assets={a["asset_id"]: a}))
        yield cat
    finally:
        cat.db.close()


def old_schema(cat):
    cat.db.execute("DROP TABLE recording_metadata")
    for table in ("camera_clocks", "multicam_pairs", "camera_assignments", "camera_units"):
        cat.db.execute(f"DROP TABLE {table}")
    cat.db.execute("DELETE FROM schema_versions WHERE version>=3")


def test_upgrade_backup_retry_and_local_fields(catalog, monkeypatch):
    cat = catalog
    old_schema(cat)
    path = Path(cat.get("manifest", "b")["assets"]["flat-b"]["path"])
    moved = path.rename(path.with_suffix(".offline"))
    tags = {"creation_time": "2022-01-02T03:04:05Z", "com.apple.quicktime.creationdate": "2022-01-02T05:04:05+0200",
            "com.apple.quicktime.location.ISO6709": "+12.125-045.500+11.5/", "model": "Test"}
    monkeypatch.setattr(cat.cfg, "probe", lambda path: {"format": {"tags": tags}})
    first = upgrade.upgrade(cat.cfg)
    assert first["previous"] == 2 and first["pending"] == ["flat-b"] and first["updated"] == 1
    old = sqlite3.connect(first["backup_path"])
    assert old.execute("SELECT max(version) FROM schema_versions").fetchone() == (2,)
    old.close()
    moved.rename(path)
    assert upgrade.upgrade(cat.cfg)["updated"] == 1
    assert upgrade.upgrade(cat.cfg)["unchanged"] == 2
    rows = archive.query(cat.cfg, "SELECT * FROM archive_recordings")["items"]
    assert len(rows) == 2
    for row in rows:
        assert row["creation_time"] == "2022-01-02T03:04:05+00:00"
        assert row["camera_time"] == "2022-01-02T05:04:05+02:00"
        assert (row["latitude"], row["longitude"], row["altitude_m"]) == (12.125, -45.5, 11.5)
        assert row["camera_model"] == "Test" and "path" not in row
    assert cat.get("manifest", "a")["id"] == "a"


def test_upgrade_rolls_back_schema_and_data(catalog, monkeypatch):
    old_schema(catalog)

    def fail(cat, content, path):
        capture.store(cat, content, [None]*9)
        raise RuntimeError("interrupted")

    monkeypatch.setattr(capture, "refresh", fail)
    with pytest.raises(RuntimeError, match="interrupted"):
        upgrade.upgrade(catalog.cfg)
    assert catalog.db.execute("SELECT max(version) FROM schema_versions").fetchone() == (2,)
    assert not catalog.db.execute("SELECT name FROM sqlite_master WHERE name='recording_metadata'").fetchall()
    with catalog.exclusive(), pytest.raises(ScoutError, match="already running"):
        upgrade.upgrade(catalog.cfg)


def test_import_keeps_location_out_of_reports_and_works_offline(catalog, monkeypatch):
    cat = catalog
    info = dict(format=dict(duration="3", tags={"location": "+12.123-023.321/",
                                                "creation_time": "2023-02-01T04:05:06Z"}),
                streams=[dict(index=0, codec_type="video", width=640, height=480,
                              avg_frame_rate="30/1", r_frame_rate="30/1", time_base="1/30000")])
    monkeypatch.setattr(cat.cfg, "probe", lambda path: info)
    summary = library.index(cat, "a", verify=True)
    assert "12.123" not in str(summary) and "12.123" not in str(cat.get("manifest", "a"))
    monkeypatch.setattr(cat.cfg, "probe", lambda path: pytest.fail("Query must not open video"))
    result = archive.query(cat.cfg, "SELECT latitude,longitude FROM archive_recordings WHERE project='a'")
    assert result["items"] == [dict(latitude=12.123, longitude=-23.321)]


def test_x4_camera_clock_and_first_valid_gps(tmp_path):
    from sisucutai.motion import INSTA360
    path = tmp_path/"VID_20251105_095908_00_001.insv"

    def record(fix):
        return struct.pack("<QHcdcdcddd", 12, 0, fix, 11., b"S", 44., b"W", 2., 0., 80.)

    data = record(b"V")+record(b"A")
    table = struct.pack("<BBII", 7, 0, len(data), 0)
    tail = struct.pack("<HI32xII", 0, len(table), len(data)+len(table)+78, 1)+INSTA360
    path.write_bytes(data+table+tail)
    values = capture.read(None, path, {})
    assert values[1:3] == ("2025-11-05T09:59:08", "X4 filename")
    assert values[4:8] == (-11., -44., 80., "Insta360 GPS")
    assert values[8] is None
    assert capture.iso6709("+00.000+000.000/") is None
    assert capture.iso6709("+91.000-014.000/") is None


@pytest.mark.parametrize("kind", [b"GPS5", b"GPS9"])
def test_gopro_scaled_fix(kind):
    def field(name, data, size=1, typ=b"\0"):
        return struct.pack(">4scBH", name, typ, size, len(data)//size)+data

    def packet(fix):
        scale = field(b"SCAL", struct.pack(">iii", 100, 100, 10), 4, b"l")
        point = struct.pack(">5i", 1234, -4321, 150, 0, 0)
        if kind == b"GPS9":
            point += struct.pack(">4i", 1, 1, 1, fix)
        else:
            scale += field(b"GPSF", struct.pack(">I", fix), 4, b"L")
        return field(b"DEVC", field(b"STRM", scale+field(kind, point, len(point), b"l")))

    assert capture.gopro(packet(0)) is None
    assert capture.gopro(packet(0)+packet(3)) == (12.34, -43.21, 15., "GoPro GPS")


def test_archive_reuses_content_and_current_ranges(catalog):
    cat = catalog
    inv = cat.get("manifest", "a")
    a = inv["assets"]["flat-a"]
    cat.put("manifest", "b", inv)
    for t in (100, 200):
        moments.save(cat, a, "motion", "test", [
            dict(start_ms=t, end_ms=t+200, kind="jump", score=1., air_s=.2),
            dict(start_ms=3500, end_ms=4000, kind="impact", score=2.)])
    cat.put("audio_result", audio.index_key(a), dict(speech=[dict(start_ms=200, end_ms=350, text="hello")]))
    cat.put("published", "b", [dict(name="Test", edit="other", revision=2, shots=[
        dict(asset_id="flat-a", sha256="a", start_ms=100, end_ms=210, shot_id="s01")])])
    cat.put("feedback", "a", [dict(id=1, action="prefer", asset_id=None, start_ms=None, end_ms=None,
                                   tag="sky", note="Blue", edit=None, revision=None, shot=None)])
    def rows(sql):
        return archive.query(cat.cfg, sql)["items"]
    assert rows("SELECT count(*) n FROM archive_sources") == [{"n": 2}]
    assert rows("SELECT count(*) n FROM archive_recordings") == [{"n": 1}]
    assert rows("SELECT project FROM archive_sources WHERE project='b'") == [{"project": "b"}]
    assert rows("SELECT start_ms,published FROM archive_moments") == [dict(start_ms=200, published=1)]
    assert rows("SELECT text,published FROM archive_speech") == [dict(text="hello", published=1)]
    assert rows("SELECT note FROM archive_feedback") == [{"note": "Blue"}]
    assert rows("SELECT count(*) n FROM archive_observations") == [{"n": 0}]
    assert archive.query(cat.cfg, "SELECT * FROM archive_projects", limit=1)["truncated"]
    assert rows("WITH c AS (SELECT * FROM moments) SELECT count(*) n FROM c") == [{"n": 4}]


@pytest.mark.parametrize("sql", [
    "DELETE FROM records", "UPDATE records SET body='x'", "DROP TABLE moments", "VACUUM",
    "SELECT 1; SELECT 2", "ATTACH ':memory:' AS test", "PRAGMA query_only=OFF",
    "CREATE TEMP TABLE copies AS SELECT * FROM records", "SELECT load_extension('absent')",
    "SELECT 1 AS x, 2 AS x", "SELECT x'FF'",
])
def test_query_cannot_modify_catalogue(catalog, sql):
    with pytest.raises(ScoutError):
        archive.query(catalog.cfg, sql)
    assert catalog.get("manifest", "a")["id"] == "a"


def sources():
    return dict(aspect="16:9", sources=[dict(project=p, asset_id="flat-"+p) for p in ("b", "a")],
                cuts=[[1, 0, 1.5, "flat", [], "first"], [2, .5, 1.5, "flat", [], "last"]])


def test_mixed_plan_uses_stable_ids_and_own_feedback(catalog):
    cat = catalog
    script = sources()
    _, plan = film.plan(cat, "year", script, "movie", 1)
    assert [s["source_project"] for s in plan["shots"]] == ["b", "a"]
    assert library.projects(cat)["projects"][-1] == dict(mode="library", project="year", roots=0, recordings=0)
    def run(*args):
        return cli.dispatch(cat, cli.parser().parse_args([*args, "--project", "year", "--edit", "movie", "--revision", "1"]))
    run("feedback", "--at", "0:02", "--action", "reject")
    assert not cat.get("feedback", "a")
    with pytest.raises(ScoutError, match="rejected"):
        film.plan(cat, "year", script, "movie", 2)
    run("published")
    assert archive.query(cat.cfg, "SELECT source_project,sha256 FROM archive_published ORDER BY shot_id")["items"] == [
        dict(source_project=p, sha256=p) for p in ("b", "a")]
    inv = cat.get("manifest", "b")
    inv["id"] = "more-recordings"
    cat.put("manifest", "b", inv)
    assert film.inventory_for_plan(cat, plan)["assets"]["flat-b"]["sha256"] == "b"
    inv["assets"]["flat-b"]["sha256"] = "changed"
    cat.put("manifest", "b", inv)
    with pytest.raises(ScoutError, match="changed"):
        film.inventory_for_plan(cat, plan)


def test_mixed_film_rejects_bad_sources_and_honours_exclusions(catalog):
    script = sources()
    with pytest.raises(ScoutError, match="only once"):
        film.plan(catalog, "year", dict(script, sources=script["sources"]*2), "bad", 1)
    with pytest.raises(ScoutError, match="missing"):
        film.plan(catalog, "year", dict(script, sources=[dict(project="a", asset_id="flat-b")]), "bad", 1)
    cli.dispatch(catalog, cli.parser().parse_args(["feedback", "--project", "b", "--asset", "flat-b",
                 "--start-ms", "0", "--end-ms", "200", "--action", "reject"]))
    with pytest.raises(ScoutError, match="rejected"):
        film.plan(catalog, "year", script, "bad", 1)


def test_mixed_film_end_to_end(catalog, monkeypatch):
    cat, cfg = catalog, catalog.cfg
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    for p in ("a", "b"):
        path = Path(cat.get("manifest", p)["assets"]["flat-"+p]["path"])
        cfg.ff("-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration=3,hue=h={90 if p=='a' else 0}",
               "-c:v", "libx264", "-y", path)
        library.index(cat, p, verify=True)
    cfg.ff("-f", "lavfi", "-i", "sine=frequency=440:duration=4", cfg.root/"test.wav")
    script = dict(sources(), title="Demo", title_time=[0, 1], credit="Tone", credit_time=[2, 2.9],
                  name="Demo", license="Test", music="test.wav", cues=[[0, 0, 3, 0, .1]],
                  music_db=[[0, -9]], natural_db=[[0, -6]])
    for ref in script["sources"]:
        ref["asset_id"] = next(iter(cat.get("manifest", ref["project"])["assets"]))
    monkeypatch.setitem(film.SIZES, "16:9", (640, 360))
    monkeypatch.setattr(finish, "lettering", lambda size, path, *args: Image.new("RGBA", size).save(path))
    folder, plan = film.plan(cat, "year", script, "test", 1)
    assert film.preview(cat, plan, folder)["checks"]["seconds"] == 3
    finish.render(cat, plan, folder)
    finish.qa(cat, plan, folder)
    assert (folder/"qa.json").is_file()
