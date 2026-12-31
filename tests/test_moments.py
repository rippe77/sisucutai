"""Synthetic sensor and sound data. Real recordings are checked separately."""
import json
import struct

import numpy as np
import pytest

from sisucutai import adaptive, archive, audio, camera, cli, moments, motion, published, recap, voices
from sisucutai.core import Catalog, Config, ROOT, ScoutError, publish


def field(number, value):
    def varint(n):
        out = b""
        while n > 127:
            out += bytes([n & 127 | 128])
            n >>= 7
        return out+bytes([n])
    if isinstance(value, bytes):
        return varint(number << 3 | 2)+varint(len(value))+value
    return varint(number << 3)+varint(value)


def insv(path, accel, gyro=None, first=150_000, ranges=(32, 2000), start=7_000_000):
    """Write a small file with the same trailer layout as an X4 recording."""
    n = len(accel)
    gyro = np.zeros((n, 3)) if gyro is None else gyro
    values = np.column_stack([accel/ranges[0], np.degrees(gyro)/ranges[1]])*32768+32768
    rows = np.zeros(n, [("t", "<u8"), ("v", "<u2", (6,))])
    rows["t"], rows["v"] = start+np.arange(n)*1000, values.round()
    info = field(24, start+first)+field(65, field(1, ranges[0])+field(2, ranges[1]))
    parts = {1: info, 3: rows.tobytes()}
    body = b"".join(parts.values())
    table, offset = b"", 0
    for kind, data in parts.items():
        table += struct.pack("<BBII", kind, 0, len(data), offset)
        offset += len(data)
    length = len(body)+len(table)+78
    tail = struct.pack("<HI", 0, len(table))+bytes(32)+struct.pack("<II", length, 3)+motion.INSTA360
    path.write_bytes(b"video data"*50+body+table+tail)
    return dict(kind="x4", path=str(path))


def rest(seconds, seed=0):
    accel = np.random.default_rng(seed).normal(0, .03, (seconds*1000, 3))
    accel[:, 1] += 1
    return accel


def of(kind, events):
    return [e for e in events if e["kind"] == kind]


def test_jump_uses_the_video_clock_and_estimates_air_time(tmp_path):
    accel = rest(12)
    accel[5150:5550] = np.random.default_rng(1).normal(0, .03, (400, 3))
    accel[5550:5650, 1] = 3.5
    accel[8000:8100] = 0  # Too short for a jump.
    events = motion.detect(motion.read(insv(tmp_path/"a.insv", accel)))
    jump, = of("jump", events)
    # The first video frame comes 150 ms after the first sensor sample.
    assert abs(jump["start_ms"]-5000) < 25 and abs(jump["air_s"]-.4) < .04
    assert jump["rise_m"] == pytest.approx(9.80665*jump["air_s"]**2/8, abs=.01)
    assert jump["drop_m"] == pytest.approx(4*jump["rise_m"], abs=.03) and jump["landing_g"] > 3
    assert not of("impact", events) and not of("surge", events)
    assert jump["landing_supported"] and 5400 <= jump["landing_ms"] < 5520
    assert not jump["near_fall"] and jump["low_fraction"] > .9


def soft_impact(tilt, shift=0, axes=(0, 1, 2)):
    """Same compression and spin, with or without a lasting change of posture."""
    t = (np.arange(10000)-shift)/1000
    angle = np.clip((t-4)/.6, 0, 1)*tilt
    up = np.column_stack([np.sin(angle), np.cos(angle), 0*t])
    gyro = np.column_stack([0*t, 0*t, np.gradient(angle)*1000])
    gyro += up*np.where((t >= 4) & (t < 4.6), 7, 0)[:, None]
    load = np.where((t >= 4.05) & (t < 4.55), 3., 1.)
    load[4270+shift:4310+shift] = 4.
    return motion.Samples("mock", np.arange(len(t)), (up*load[:, None])[:, axes], gyro[:, axes])


@pytest.mark.parametrize("shift,axes", [(0, (0, 1, 2)), (227, (2, 0, 1)), (399, (1, 2, 0))])
def test_soft_fall_needs_rotation_posture_and_load(shift, axes):
    fall, = of("impact", motion.detect(soft_impact(np.pi/2, shift, axes)))
    assert fall["shake_g"] < motion.SETTINGS["impact_shake_g"]
    assert fall["fall_candidate"] and fall["compression"] and fall["tilt_deg"] == 90
    assert abs(fall["peak_ms"]-shift-4290) <= 2
    assert not of("impact", motion.detect(soft_impact(0, shift, axes)))
    no_turn = soft_impact(np.pi/2, shift, axes)
    no_turn.gyro[:] = 0
    assert not of("impact", motion.detect(no_turn))


def test_horizontal_spin_and_strong_hit_are_not_a_fall():
    s = soft_impact(0)
    s.accel[4050:4550] *= 2
    hit, = of("impact", motion.detect(s))
    assert hit["tumble"] and not hit["fall_candidate"] and hit["tilt_deg"] == 0


def test_video_bounds_exclude_pre_roll_and_trailing_sensor_events():
    t = np.arange(-5000, 10000)
    a = np.zeros((len(t), 3))
    a[:, 0] = 1
    a[(t < 0) | (t >= 2300)] = 9
    a[(t > 2090) & (t < 2300)] = 0  # No landing inside the video.
    s = motion.Samples("mock", t, a, np.zeros_like(a))
    events = motion.detect(s, 2300)
    assert not of("impact", events) and not of("jump", events)
    assert all(0 <= e["start_ms"] < e["end_ms"] <= 2300 for e in events)
    assert motion.detect(s, 0) == []


def test_quiet_tilt_correction_limits_drift_and_retains_brief_push():
    t = np.arange(24000)
    a = np.zeros((len(t), 3))
    w = np.zeros_like(a)
    a[:, 1] = 1.
    w[:, 0] = .02  # Constant rate bias on a stationary camera.
    a[16000:17000, 0] = .8
    ts, parts = motion.level(motion.Samples("mock", t, a, w))

    def delta(start, end):
        return np.linalg.norm(parts[(ts >= start) & (ts < end), 1:].sum(axis=0))*.02*motion.G*3.6

    assert delta(2000, 12000) < 2
    assert delta(16000, 17000) == pytest.approx(.8*motion.G*3.6, abs=1.)
    assert delta(19000, 23000) < 1


def test_tumble_is_separate_from_vibration_and_stillness(tmp_path):
    rng = np.random.default_rng(2)
    accel, gyro = rest(30), np.zeros((30000, 3))
    accel[10000:13000] += rng.normal(0, 3, (3000, 3))
    gyro[10000:13000, 0] = 2.5
    events = motion.detect(motion.read(insv(tmp_path/"a.insv", accel, gyro)))
    fall, = of("impact", events)
    assert fall["tumble"] and fall["start_ms"] < 10000 < 12800 < fall["end_ms"]
    spans = of("still", events)
    assert len(spans) == 2 and spans[0]["end_ms"] <= 10000 and spans[1]["start_ms"] >= 12500


@pytest.mark.parametrize("spin", [0, 1.2])
def test_braking_and_sustained_load_survive_a_turning_camera(tmp_path, spin):
    """Rotate the camera while a constant world-space push is applied."""
    n = 24000
    t = np.arange(n)/1000
    angle = spin*t
    world = np.zeros((n, 3))
    world[:, 1] = 1                      # Vertical axis.
    world[12000:13500, 0] = -.8          # 1.5 seconds of braking.
    world[18000:18600, 1] = 2.6          # A compression.
    accel = np.column_stack([np.cos(angle)*world[:, 0]-np.sin(angle)*world[:, 2], world[:, 1],
                             np.sin(angle)*world[:, 0]+np.cos(angle)*world[:, 2]])
    gyro = np.zeros((n, 3))
    gyro[:, 1] = spin
    events = motion.detect(motion.read(insv(tmp_path/"a.insv", accel+rest(24, 3)*[1, 0, 1], gyro)))
    surge, = of("surge", events)
    assert surge["start_ms"] < 12100 and abs(surge["speed_change_kmh"]-.8*9.80665*1.5*3.6) < 6
    load, = of("g_force", events)
    assert abs(load["peak_ms"]-18150) < 300 and load["peak_g"] > 2.3
    assert not of("jump", events)


def test_unknown_trailers_are_reported_or_skipped(tmp_path):
    plain = tmp_path/"plain.insv"
    plain.write_bytes(b"no trailer here"*20)
    assert motion.read(dict(kind="x4", path=str(plain))) is None
    assert motion.read(dict(kind="flat", path=str(plain))) is None
    with pytest.raises(ScoutError, match="Unsupported"):
        motion.read(without_ranges(tmp_path/"old.insv"))


def without_ranges(path):
    asset = insv(path, rest(2))
    data = path.read_bytes()
    # Remove the sensor range field, as on a camera that has not been verified.
    path.write_bytes(data.replace(field(65, field(1, 32)+field(2, 2000)), field(66, field(1, 32)+field(2, 2000))))
    return asset


def sound(seconds=20, seed=4):
    rng = np.random.default_rng(seed)
    noise = np.cumsum(rng.normal(0, .004, seconds*audio.RATE))
    noise -= np.convolve(noise, np.ones(800)/800, "same")
    return (noise+rng.normal(0, .002, len(noise))).astype(np.float32)


def tone(samples, start, seconds, pitch, gain):
    n = round(seconds*audio.RATE)
    t = np.arange(n)/audio.RATE
    wave = sum(np.sin(2*np.pi*pitch*k*t)/k for k in range(1, 6))
    samples[round(start*audio.RATE):][:n] += (gain*wave*np.hanning(n)**.3).astype(np.float32)


def test_shout_found_and_low_speech_not_mistaken_for_an_overtone():
    samples = sound()
    tone(samples, 5, .8, 440, .2)
    tone(samples, 12, .8, 140, .2)
    shout, = voices.detect(voices.measure(samples), 0)
    assert abs(shout["start_ms"]-5000) < 150 and abs(shout["end_ms"]-5800) < 150
    assert abs(shout["pitch_hz"]-440) < 12 and shout["evidence"] == ["pitch"]
    assert voices.detect(voices.measure(sound(seed=5)), 0) == []
    assert voices.detect(voices.measure(np.zeros(100, np.float32)), 0) == []


def test_sound_model_adds_laughter_and_supports_a_shout():
    scores = np.zeros((20, 521), np.float32)
    scores[2, 9] = .4
    scores[10:12, 13] = .3, .5
    labels = voices.classify(scores, 60000)
    assert [(e["kind"], e["start_ms"], e["end_ms"]) for e in labels] == [
        ("laughter", 64800, 66240), ("shout", 60960, 61920)]
    known = dict(kind="shout", start_ms=61000, end_ms=61500, score=1., evidence=["pitch"])
    joined = voices.combine([known], labels)
    assert len(joined) == 2 and joined[0]["evidence"] == ["pitch", "sound_model"] and joined[0]["score"] > 1
    assert joined[1]["model_score"] == .5


def test_speech_windows_demote_only_unconfirmed_pitch_hits():
    def shout(t):
        return dict(kind="shout", start_ms=t, end_ms=t+400, score=4., evidence=["pitch"])
    events = [shout(t) for t in (0, 1960, 3000)]
    joined = voices.combine(events, [dict(kind="shout", start_ms=3000, end_ms=3900, model_score=.3)],
                            speech=[200, 1000, 3000])
    assert joined[0]["speech_overlap"] and not any(e.get("speech_overlap") for e in joined[1:])
    assert sorted(joined, key=moments.priority) == joined[::-1]
    assert "speech_overlap" not in voices.combine([shout(0)], [])[0]


@pytest.fixture
def library(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"data"
    cat = Catalog(cfg)
    accel = rest(12)
    accel[5150:5550] = 0
    a = dict(insv(tmp_path/"a.insv", accel), asset_id="x4-a", sha256="A", range=[0, 11000], duration_ms=11000,
             creation_time="1", audio=dict(codec="aac"), mapping=dict(verified=True))
    b = dict(kind="flat", path="offline.mp4", asset_id="flat-b", sha256="B", range=[0, 9000], duration_ms=9000,
             creation_time="2", audio=dict(codec="aac"), mapping=None)
    for p in ("p", "q"):
        cat.put("source", p, str(tmp_path))
        cat.put("roots", p, [str(tmp_path)])
        cat.put("manifest", p, dict(id="M", assets={"x4-a": a, "flat-b": b}))

    def check(project, assets):
        for item in assets:
            if item["kind"] == "flat":
                raise ScoutError("INVALID_INPUT", "Source changed or offline.")
    monkeypatch.setattr(cat, "check_media", check)
    monkeypatch.setattr(audio, "status", lambda cfg: dict(whisper=False, yamnet=False))
    samples = sound(11)
    tone(samples, 7, .8, 440, .2)
    monkeypatch.setattr(audio, "decode", lambda cfg, a, lo, hi: samples[lo*16:hi*16])
    try:
        yield cat, a
    finally:
        cat.db.close()


def test_results_keep_their_origin_and_are_shared_between_projects(library, monkeypatch):
    cat, a = library
    first = moments.update(cat, "p")
    assert first["computed"] == dict(motion=1, sound=1) and first["without_motion_reader"] == 1
    assert [f["asset_id"] for f in first["failed"]] == ["flat-b"]
    assert moments.update(cat, "q")["computed"] == {}
    listed = moments.search(cat, "q", ["jump", "shout"])
    assert {e["kind"]: e["source"]["input"] for e in listed["items"]} == {
        "jump": "insta360 motion sensor", "shout": "camera sound"}
    assert listed["items"][0]["number"] == 1 and listed["recordings_pending"] == 1
    run = cat.db.execute("SELECT content, detector, version, input, model, settings, start_ms, end_ms, computed "
                         "FROM detections WHERE detector='motion'").fetchone()
    assert run[:5] == ("A", "motion", motion.VERSION, "insta360 motion sensor", "")
    assert json.loads(run[5]) == motion.SETTINGS and run[6:8] == (0, 11000) and run[8] > 0
    assert cat.db.execute("SELECT count(*) FROM moments m LEFT JOIN detections d ON d.id=m.detection "
                          "WHERE d.id IS NULL").fetchone() == (0,)
    # A changed threshold adds a new run. The earlier one stays as history.
    monkeypatch.setitem(motion.SETTINGS, "min_air_ms", 600)
    assert moments.search(cat, "p")["recordings_pending"] == 2
    assert moments.update(cat, "p", "x4-a")["computed"] == dict(motion=1)
    assert not moments.search(cat, "p", ["jump"])["items"]
    assert cat.db.execute("SELECT count(*) FROM detections WHERE detector='motion'").fetchone() == (2,)


def test_speed_batch_checks_ids_reuses_measurements_and_isolates_errors(library, monkeypatch):
    from sisucutai import ground, speed
    cat, a = library
    inv = cat.get("manifest", "p")
    inv["assets"]["x4-b"] = dict(a, asset_id="x4-b", sha256="C")
    inv["assets"]["x4-c"] = dict(a, asset_id="x4-c", sha256="D")
    cat.put("manifest", "p", inv)
    seen = []

    def scan_many(cfg, assets):
        for item in assets:
            aid = item["asset_id"]
            seen.append(aid)
            if aid == "x4-b":
                yield item, None, ScoutError("TOOL_ERROR", "Broken proxy")
            else:
                yield item, {i: 2 for i in range(55)}, None

    monkeypatch.setattr(ground, "scan_many", scan_many)
    with pytest.raises(ScoutError):
        speed.batch(cat, "p", ["x4-a", "missing"], visual=True)
    assert not seen
    args = cli.parser().parse_args(["speed", "--project", "p", "--asset", "x4-a", "--visual",
        "--asset", "flat-b", "--asset", "x4-b", "--asset", "x4-a", "--asset", "x4-c"])
    result = cli.dispatch(cat, args)
    assert seen == ["x4-a", "x4-b", "x4-c"]
    assert [r["asset_id"] for r in result["failed"]] == ["flat-b", "x4-b"]
    assert [r["asset_id"] for r in result["recordings"]] == ["x4-a", "x4-c"]
    assert all(r["samples"] == 55 and "items" not in r for r in result["recordings"])
    assert speed.batch(cat, "p", ["x4-a", "x4-c"], visual=True)["recordings"] == result["recordings"]
    assert seen == ["x4-a", "x4-b", "x4-c"]


def test_speed_history_visual_refinement_and_range(library, monkeypatch):
    from sisucutai import ground, speed
    cat, a = library
    moments.update(cat, "p", "x4-a")
    first = speed.report(cat, "p", "x4-a")
    assert len(first["items"]) == 55 and first["gps_comparison"] == {}
    seen = []
    def scan(cfg, media):
        seen.append(media["asset_id"])
        return {i: 2 for i in range(55)}
    monkeypatch.setattr(ground, "scan", scan)
    args = cli.parser().parse_args(["speed", "--project", "p", "--asset", "x4-a", "--visual", "--height-m", "2"])
    result = cli.dispatch(cat, args)
    assert result["run"] != first["run"] and result["items"][0]["speed_kmh"] == 14.4
    assert result["items"][0]["source"] == "visual"
    assert cat.get("speed", str(first["run"]))[0]["status"] == "stop"
    assert moments.update(cat, "q", "x4-a")["computed"] == {}
    second = speed.report(cat, "q", "x4-a", visual=True)
    assert seen == ["x4-a"] and second["items"][0]["speed_kmh"] is None
    monkeypatch.setattr(motion, "VERSION", "later")
    assert moments.update(cat, "p", "x4-a")["computed"] == {"motion": 1}
    revised = speed.report(cat, "p", "x4-a", visual=True)
    assert len(seen) == 1 and revised["run"] != second["run"]
    assert revised["items"] == second["items"]
    inv = cat.get("manifest", "q")
    inv["assets"]["x4-a"]["range"] = [1000, 2000]
    cat.put("manifest", "q", inv)
    assert len(speed.report(cat, "q", "x4-a")["items"]) == 5
    rows = archive.query(cat.cfg, "SELECT run_id, flow_per_s, flow_supported, count(*) n FROM archive_speed "
                                "WHERE project='q' GROUP BY run_id, flow_per_s, flow_supported")["items"]
    assert rows == [dict(run_id=revised["run"], flow_per_s=2., flow_supported=1, n=5)]
    with pytest.raises(ScoutError):
        speed.report(cat, "p", "x4-a", height=-1.)


def test_fused_speed_uses_the_same_recording_context_in_a_trim(library):
    from sisucutai import speed
    cat, a = library
    trace = [dict(t_ms=t, status="model", imu_kmh=24., imu_error_kmh=10.)
             for t in range(100, 11000, 200)]
    for i in (0, 1, 2, 3, 5, 6, 7, 8):
        trace[i].update(flow_per_s=5., flow_supported=False)
    moments.save(cat, a, "motion", "synthetic motion and ground flow", [], model="ground", series=trace)
    inv = cat.get("manifest", "q")
    inv["assets"]["x4-a"]["range"] = [800, 1000]
    cat.put("manifest", "q", inv)
    full = speed.report(cat, "p", "x4-a", height=1.6)
    trim = speed.report(cat, "q", "x4-a", height=1.6)
    assert trim["items"] == [full["items"][4]]
    assert trim["items"][0]["gps_free_source"] == "fused"
    assert 24 < trim["items"][0]["gps_free_kmh"] < 28.8
    assert "visual_kmh" not in trim["items"][0]
    assert trim["status_counts"] == {"model": 1}
    assert cat.get("speed", str(trim["run"])) == trace


def test_fall_search_cues_and_nearby_voice_use_the_same_peak(library):
    cat, a = library
    hit, = of("impact", motion.detect(soft_impact(np.pi/2)))
    other = dict(kind="impact", start_ms=100, end_ms=2200, score=5., fall_candidate=False)
    moments.save(cat, a, "motion", "sensor", [hit, other])
    assert "nearby_voice" not in moments.search(cat, "p", ["fall"])["items"][0]
    moments.save(cat, a, "voices", "sound", [
        dict(kind="laughter", start_ms=6500, end_ms=7400, evidence=["sound_model"], score=1.),
        dict(kind="shout", start_ms=8000, end_ms=8500, evidence=["sound_model"], score=1.)])
    args = cli.parser().parse_args(["moments", "--project", "p", "--kind", "fall"])
    result = cli.dispatch(cat, args)
    assert result["counts"] == {"impact": 1} and result["items"][0]["nearby_voice"] == ["laughter"]
    assert moments.requested("crash falls") == ["fall"]
    assert len(moments.search(cat, "p", ["impact", "fall"])["items"]) == 2
    assert hit["peak_ms"] in moments.cues(cat, a, limit=3)
    rows = archive.query(cat.cfg, "SELECT peak_ms FROM archive_moments WHERE fall_candidate=1")["items"]
    assert rows == [dict(peak_ms=hit["peak_ms"])]


def test_jump_ranking_keeps_inconclusive_events():
    good = dict(kind="jump", score=1.1, landing_supported=True)
    weak = dict(good, score=1.9, landing_supported=False)
    crash = dict(good, score=2.3, near_fall=True)
    assert sorted([weak, crash, good], key=moments.priority) == [good, crash, weak]


def test_broken_sound_model_keeps_pitch_and_retries_only_the_upgrade(library, monkeypatch):
    cat, a = library
    monkeypatch.setattr(audio, "status", lambda cfg: dict(yamnet=True))

    def broken(cfg):
        raise RuntimeError("Cannot load model")

    monkeypatch.setattr(moments, "sound_model", broken)
    result = moments.update(cat, "p", "x4-a")
    assert result["failed"] == [dict(asset_id="x4-a", part="sound_model", reason="RuntimeError")]
    assert not result["sound_model"] and result["counts"]["shout"] and result["counts"]["jump"]
    assert moments.search(cat, "p", asset="x4-a")["recordings_pending"] == 1
    assert moments.update(cat, "p", "x4-a")["computed"] == {}
    monkeypatch.setattr(moments, "sound_model", lambda cfg: (object(), "fixed"))
    monkeypatch.setattr(voices, "analyze", lambda cfg, a, model, with_levels: ([], None))
    assert moments.update(cat, "p", "x4-a")["computed"] == dict(sound=1)
    assert moments.latest(cat, a, "voices")["model"] == "fixed"
    assert not moments.search(cat, "p", asset="x4-a")["recordings_pending"]


def test_shout_evidence_affects_ranking_and_distinct_cues_without_losing_hits(library):
    cat, a = library
    moments.save(cat, a, "voices", "camera sound", [
        dict(kind="shout", start_ms=1000, end_ms=1500, score=7, evidence=["pitch"]),
        dict(kind="shout", start_ms=3000, end_ms=4000, score=2, evidence=["pitch", "sound_model"]),
        dict(kind="laughter", start_ms=2800, end_ms=3700, score=3, evidence=["sound_model"]),
    ], "test")
    moments.save(cat, a, "motion", "sensor", [dict(kind="jump", start_ms=7000, end_ms=7300, score=1.5)])
    shouts = moments.search(cat, "p", ["shout"])["items"]
    assert [s["start_ms"] for s in shouts] == [3000, 1000]
    assert moments.search(cat, "p", ["laughter"])["counts"] == {"laughter": 1}
    assert moments.cues(cat, a) == [3500, 7150]


def test_sensor_problem_does_not_stop_the_import(library, monkeypatch):
    cat, a = library
    monkeypatch.setattr(motion, "READERS", {"x4": lambda asset, cfg: 1/0})
    result = moments.update(cat, "p", "x4-a")
    assert result["computed"] == dict(sound=1)
    assert result["failed"] == [dict(asset_id="x4-a", part="motion", reason="ZeroDivisionError")]


def test_new_analysis_visits_moments_but_finished_recordings_keep_their_samples(library):
    cat, a = library
    moments.update(cat, "p", "x4-a")
    cues = moments.cues(cat, a)
    assert len(cues) == 2 and abs(cues[0]-5200) < 50
    rows = [dict(t=t, db=None, motion=0, burst=0) for t in range(0, 11000, 200)]
    plain, guided = adaptive.coarse(rows, 0, 11000, []), adaptive.coarse(rows, 0, 11000, [], cues)
    assert set(plain) < set(guided) and set(guided)-set(plain) <= set(cues)


def options(*args):
    return cli.parser().parse_args(["--json", *args])


def test_published_ranges_are_information_only(library, monkeypatch):
    cat, a = library
    shot = dict(shot_id="s01", asset_id="x4-a", source_in_ms=1000, source_out_ms=3000)
    publish(cat.edit_dir("p", "first")/"v002"/"plan.json", dict(script=dict(name="First film"), shots=[shot]))
    run = lambda *args: cli.dispatch(cat, options("published", "--project", "p", *args))
    marked = run("--edit", "first", "--revision", "2", "--date", "2026-01-31")
    assert marked["name"] == "First film" and marked["seconds"] == 2 and len(marked["plan"]) == 64
    run("--edit", "first", "--revision", "2", "--name", "Renamed")
    assert [r["name"] for r in run()["items"]] == ["Renamed"]
    assets = cat.get("manifest", "q")["assets"]
    new = [dict(shot, source_in_ms=2500, source_out_ms=4500), dict(shot, shot_id="s02", source_in_ms=6000,
                                                                 source_out_ms=8000)]
    report = published.reuse(cat, assets, new, "second")
    assert report == dict(shots=[dict(shot_id="s01", seconds=.5, published_in=["Renamed"])], new_share=.875)
    assert published.reuse(cat, assets, new, "first")["new_share"] == 1
    assert run("--edit", "first", "--revision", "2", "--remove") and run()["items"] == []
    with pytest.raises(ScoutError):
        run("--edit", "first", "--revision", "2", "--remove")


def test_recap_search_adds_sensor_moments(library, monkeypatch):
    cat, a = library
    moments.update(cat, "p", "x4-a")
    monkeypatch.setattr(recap, "report", lambda *args, **kw: dict(videos=[]))
    monkeypatch.setattr(recap, "search", lambda *args: dict(items=[]))
    found = cli.dispatch(cat, options("recap", "--project", "p", "--query", "jump"))
    assert [e["kind"] for e in found["moments"]] == ["jump"]
    assert "moments" not in cli.dispatch(cat, options("recap", "--project", "p", "--query", "ridge"))


def test_quiet_roll_needs_braking_and_is_separate_from_an_earlier_impact():
    s = soft_impact(np.pi/2)
    s.accel[:] /= np.linalg.norm(s.accel, axis=1)[:, None]
    flow = {i: 4. if i < 21 else 0. for i in range(50)}
    fall, = of("impact", motion.analyze(s, optical=flow)[0])
    assert fall["soft_fall"] and fall["fall_candidate"] and fall["stopped_after"]
    assert 3500 <= fall["fall_ms"] <= 5000 and fall["quiet_after_ms"] > fall["fall_ms"]
    assert not of("impact", motion.analyze(s, optical=dict.fromkeys(flow, 4.))[0])
    assert not of("impact", motion.analyze(s, optical=dict.fromkeys(flow, 0.))[0])
    s.accel[1200:1300, 1] = 10
    hit, = of("impact", motion.analyze(s, optical=flow)[0])
    assert hit["peak_ms"] < 1400 and hit["fall_ms"] > 3500 and hit["fall_candidate"]
    assert hit["end_ms"] > hit["fall_ms"] and not hit.get("soft_fall")


def test_motion_mount_is_saved_by_content_and_can_be_reset(library):
    cat, a = library
    moments.update(cat, "p", "x4-a")
    assert moments.update(cat, "p", "x4-a", mount="selfie")["computed"] == {"motion": 1}
    assert moments.motion_mount(moments.latest(cat, a, "motion")) == "selfie"
    assert moments.update(cat, "q", "x4-a")["computed"] == {}
    assert moments.update(cat, "p", "x4-a", mount="unknown")["computed"] == {"motion": 1}
    assert moments.motion_mount(moments.latest(cat, a, "motion")) == "unknown"


def test_delay_retains_reactions_to_each_hit_and_reads_sound_trace(library):
    cat, a = library
    event = dict(kind="impact", start_ms=1000, end_ms=5900, peak_ms=1700, fall_ms=4900, score=1.)
    moments.save(cat, a, "motion", "synthetic", [event])
    reactions = [dict(kind=kind, start_ms=t, end_ms=t+300, score=1., evidence=["sound_model"])
                 for kind, t in (("laughter", 1900), ("shout", 6100))]
    trace = dict(start_ms=20, levels=[-30]*275, tonal=[False]*275, hiss=[], rumble=[])
    trace["levels"][42] = -12
    moments.save(cat, a, "voices", "synthetic", reactions, series=trace)
    hit, = of("impact", moments.events(cat, a))
    assert hit["nearby_voice"] == ["laughter", "shout"] and hit["contact_audio"]
    assert hit["contact_rise_db"] == 18
    assert archive.query(cat.cfg, "SELECT fall_ms FROM archive_moments WHERE kind='impact'")["items"] == [
        dict(fall_ms=4900)]


def test_ground_refresh_retains_geometry_across_mount_change(library, monkeypatch):
    from sisucutai import ground, speed
    cat, a = library
    calls = []
    def scan(cfg, media):
        calls.append(media["asset_id"])
        return {i: dict(flow_per_s=2., clearance_rate=.02, apparent_slope_deg=8.) for i in range(55)}
    monkeypatch.setattr(ground, "scan", scan)
    first = speed.report(cat, "p", "x4-a", visual=True)
    args = cli.parser().parse_args(["speed", "--project", "p", "--asset", "x4-a", "--refresh-ground"])
    assert cli.dispatch(cat, args)["run"] != first["run"]
    moments.update(cat, "p", "x4-a", mount="selfie")
    again = speed.report(cat, "p", "x4-a", visual=True)
    assert again["items"][3]["clearance_rate"] == .02 and again["mount"] == "selfie"
    assert len(calls) == 2


def test_measured_height_curve_is_read_only_on_the_source_clock(library):
    cat, a = library
    trace = [dict(t_ms=t, status="model", imu_kmh=18., flow_per_s=4., flow_supported=True, height_ratio=1.3)
             for t in range(100, 11000, 200)]
    moments.save(cat, a, "motion", "synthetic", [], model="ground", series=trace)
    def report(*options):
        return cli.dispatch(cat, cli.parser().parse_args(["speed", "--project", "p", "--asset", "x4-a", *options]))
    out = report("--height-at", "1.1", "1", "--height-at", "5.1", "2")
    assert [out["items"][i]["height_m"] for i in (0, 15, 54)] == [1., 1.5, 2.]
    assert out["items"][15]["visual_kmh"] == 21.6
    assert cat.get("speed", str(out["run"])) == trace
    for args in (["--height-at", "9", "2"], ["--height-at", "5", "2", "--height-at", "1", "2"],
                 ["--height-at", "1", "1", "--height-at", "12", "2"], ["--asset", "flat-b", "--height-at", "1", "1"]):
        with pytest.raises(ScoutError):
            report(*args)


def test_stop_turn_filter_returns_the_subset_without_duplicating_moments(library):
    cat, a = library
    turn = dict(kind="braking_turn", start_ms=3300, end_ms=5300, score=2., local_dv_kmh=17.,
                rapid_braking=True, stopped_after=False, speed_delta_kmh=-14.)
    stop = dict(turn, start_ms=6500, end_ms=8500, stopped_after=True, stop_ms=9100)
    moments.save(cat, a, "motion", "synthetic", [turn, stop])
    args = cli.parser().parse_args(["moments", "--project", "p", "--kind", "stop_turn"])
    result = cli.dispatch(cat, args)
    assert result["counts"] == {"braking_turn": 1} and result["items"][0]["stop_ms"] == 9100
    assert len(moments.search(cat, "p", ["braking_turn", "stop_turn"])["items"]) == 2
    assert archive.query(cat.cfg, "SELECT stop_ms, local_dv_kmh FROM archive_moments "
                                  "WHERE kind='braking_turn' AND stopped_after AND rapid_braking")["items"] == [
        dict(stop_ms=9100, local_dv_kmh=17.)]


def test_speed_validation_never_trains_on_target_or_writes_results(library, monkeypatch):
    from sisucutai import speed
    cat, a = library
    inv = cat.get("manifest", "p")
    inv["assets"]["x4-b"] = dict(a, asset_id="x4-b", sha256="C")
    cat.put("manifest", "p", inv)
    for aid in ("x4-a", "x4-b"):
        rows = [dict(t_ms=100+200*i, status="model", phase="turning", imu_kmh=32., imu_error_kmh=18.,
                     flow_per_s=10., flow_supported=True) for i in range(50)]
        moments.save(cat, inv["assets"][aid], "motion", "test", [], series=rows, mount="helmet")
    monkeypatch.setattr(archive, "install_views", lambda db: None)
    cat.db.execute("CREATE TEMP TABLE archive_gps(project,asset_id,t_ms,speed_kmh,dop)")
    cat.db.executemany("INSERT INTO archive_gps VALUES('p',?,?,?,1)",
                       [(aid, row["t_ms"], v) for aid, v in (("x4-a", 36.), ("x4-b", 43.2)) for row in rows])
    args = cli.parser().parse_args(["speed", "--project", "p", "--asset", "x4-a", "--asset", "x4-b",
                                    "--height-m", "1.5", "--calibrate"])
    a_check, b_check = [x["gps_calibration"] for x in cli.dispatch(cat, args)["recordings"]]
    assert a_check["effective_height_m"] == 1.2 and b_check["effective_height_m"] == 1.
    assert a_check["groups"]["phase_turning"]["calibrated_mae_kmh"] == 7.2
    assert speed.report(cat, "p", "x4-a", height=1.5)["items"][0]["gps_free_kmh"] == 54.
    with pytest.raises(ScoutError):
        speed.batch(cat, "p", ["x4-a", "x4-a"], height=1., calibrate=True)


def test_turn_series_and_spray_search_with_phase_context(library):
    cat, a = library
    events = [dict(kind="turn_series", start_ms=800, end_ms=8000, score=4., turn_count=3, spray_count=1),
              dict(kind="spray", start_ms=2900, end_ms=3100, score=.6, brightness_gain=25.)]
    rows = [dict(t_ms=3000, status="model", phase="turning", imu_kmh=18., contrast_drop=.6)]
    moments.save(cat, a, "motion", "synthetic", events, model="ground", series=rows)
    args = cli.parser().parse_args(["moments", "--project", "p", "--kind", "turn_series", "--kind", "spray"])
    assert cli.dispatch(cat, args)["counts"] == {"turn_series": 1, "spray": 1}
    query = ("SELECT turn_count, spray_count, phase FROM archive_moments m "
             "JOIN archive_speed s USING (project,asset_id,run_id) WHERE m.kind='turn_series' "
             "AND s.t_ms BETWEEN m.start_ms AND m.end_ms AND s.contrast_drop > .4")
    assert archive.query(cat.cfg, query)["items"] == [dict(turn_count=3, spray_count=1, phase="turning")]
