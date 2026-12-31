"""Known velocities and camera motion, independent of GPS and real footage."""
import cv2
import numpy as np
import pytest

from sisucutai import ground, moments, motion, speed


def ride(seconds, spin=0):
    t = np.arange(seconds*1000)
    a = np.zeros((len(t), 3))
    a[:, 1] = 1
    w = np.zeros_like(a)
    w[:, 1] = spin
    return motion.Samples("mock", t, a, w)


def test_push_coast_brake_and_restart():
    s = ride(19)
    s.accel[3000:5000, 0] = .25
    s.accel[9000:11000, 0] = -.25
    s.accel[15000:16000, 2] = .5
    _, trace = motion.analyze(s)
    assert len(trace) == 95 and trace[0]["t_ms"] == 100
    assert trace[0]["status"] == trace[65]["status"] == "stop"
    for i in [27, 38, 42, 84]:
        assert trace[i]["imu_kmh"] == pytest.approx(.5*motion.G*3.6, abs=.2)
    assert trace[20]["imu_kmh"] == pytest.approx(1.1*.25*motion.G*3.6, abs=.2)


@pytest.mark.parametrize("offset", [-1., 1.])
def test_constant_gyro_offset_does_not_accelerate_a_straight_glide(offset):
    s = ride(42)
    s.gyro[:, 2] = np.radians(offset)
    s.accel[6000:8000, 0] = .25
    s.accel[34000:36000, 0] = -.25
    # Movement vetoes a false stop, without supplying any metric speed.
    _, rows = motion.analyze(s, optical={i: 2. for i in range(30, 180)})
    glide = rows[40:170]
    assert {r["status"] for r in glide} == {"short", "drift", "carried"}
    assert max(abs(r["imu_kmh"]-.5*motion.G*3.6) for r in glide) < .3
    assert rows[179]["imu_kmh"] < 1 and rows[-1]["status"] == "stop"


def test_growing_acceleration_outside_stops_is_not_gyro_bias():
    s = ride(17)
    s.accel[6000:, 0] = np.linspace(0, .35, 11000)
    _, rows = motion.analyze(s, optical={i: 2. for i in range(30, 85)})
    # A linear ramp has half the final acceleration on average.
    assert rows[55]["imu_kmh"] == pytest.approx(.5*.35/11*5.1**2*motion.G*3.6, abs=.2)


@pytest.mark.parametrize("backward", [False, True])
def test_weak_fit_is_continuous_across_integration_limit(monkeypatch, backward):
    # Stop-relative integration and a poorly constrained local fit disagree.
    # A brief loss of heading evidence must not switch back to the full integral.
    n = 75
    age = np.arange(1, n+1)*speed.STEP/1000
    if backward:
        age = age[::-1]
    status = np.where(age <= 6, "short", np.where(age <= 12, "drift", "unknown")).astype(object)
    v = np.where(age <= 12, 72., np.nan)
    accel = np.zeros((n, 3))
    accel[:, 1] = 1.
    accel[:, 0] = (age == 10)
    monkeypatch.setattr(speed, "_fit", lambda a, axes, k, swing=None: (np.nan if a[k, 0] else 12., 17., 0.))
    err, _ = speed._extend(accel, np.zeros((n, 3, 3)), np.zeros(n, bool), status, v, age)
    assert np.all(v[age <= 6] == 72.)
    assert np.allclose(v[age >= 12], 12.)
    assert max(abs(np.diff(v))) < 3.
    assert err[age == 9].item() > 17.  # Report disagreement during the handoff.
    assert np.allclose(err[age >= 12], 17.)


def test_fit_change_respects_a_measured_braking_impulse():
    def fitted(load):
        a = np.array([[load, 1., 0.], [load, 1., 0.]])
        values = np.full(2, np.nan)
        speed._blend(a, np.full(2, "unknown", object), np.zeros(2), values, np.zeros(2),
                     np.array([30., 18.]), np.full(2, 8.))
        return values[0]-values[1]
    assert fitted(0) < 12.
    assert fitted(-2.) == 12.


def test_spinning_camera_during_constant_world_acceleration_and_long_coast():
    s = ride(22)
    s.gyro[3000:, 1] = 1.4
    angle = (s.t[3000:5000]-3000)*.0014
    s.accel[3000:5000, 0] = .45*np.cos(angle)
    s.accel[3000:5000, 2] = .45*np.sin(angle)
    _, trace = motion.analyze(s)
    assert trace[31]["imu_kmh"] == pytest.approx(.9*motion.G*3.6, abs=.2)
    assert trace[53]["status"] == "drift"
    assert trace[90]["status"] == "carried"
    assert trace[90]["imu_kmh"] == pytest.approx(.9*motion.G*3.6, abs=.2)
    assert trace[90]["imu_error_kmh"] > trace[60]["imu_error_kmh"] > trace[31]["imu_error_kmh"]
    assert trace[20]["delta_1s_kmh"] > 15 and trace[90]["delta_3s_kmh"] == 0


def test_moving_start_glide_and_shock_do_not_supply_zero():
    s = ride(15, .55)
    _, trace = motion.analyze(s)
    assert all(r["imu_kmh"] is None for r in trace)
    s.gyro[:] = 0
    _, trace = motion.analyze(s, optical={i: 2 for i in range(75)})
    assert all(r["status"] == "unknown" for r in trace)
    s.gyro[3000:, 1] = .55
    s.gyro[4000:4200, 1] = 9
    _, trace = motion.analyze(s)
    assert trace[5]["status"] == "stop"
    assert all(r["imu_kmh"] is None for r in trace[20:])


def test_reconstruct_lead_in_from_later_stop_and_clip_to_video():
    s = ride(17, .5)
    s.gyro[11000:] = 0
    s.accel[11000:13000, 2] = -.5
    _, trace = motion.analyze(s, 15900)
    assert trace[-1]["t_ms"] == 15700 and trace[0]["status"] == "carried"
    assert trace[0]["imu_kmh"] == pytest.approx(motion.G*3.6, abs=.2)
    assert trace[52]["imu_kmh"] == pytest.approx(motion.G*3.6, abs=.2)
    assert trace[-1]["status"] == "stop"
    assert motion.analyze(s, 15)[1] == []


@pytest.mark.parametrize("direction", [-1, 1])
def test_long_run_without_a_stop_and_camera_only_control(direction):
    s = ride(45)
    rate = .45*direction*np.sin(s.t/1200)
    s.gyro[:, 2] = rate
    s.accel[:, 2] = 1
    s.accel[:, 1] = rate*8/motion.G  # A constant 8 m/s with alternating bends.
    events, rows = motion.analyze(s)
    assert len(rows) == 225 and all(r["status"] == "model" for r in rows)
    assert max(abs(p["imu_kmh"]-28.8) for p in rows) < 1.5
    turns = [e for e in events if e["kind"] == "turn"]
    assert len(turns) == 12 and turns[0]["direction"] == ("left" if direction > 0 else "right")
    assert all(a["direction"] != b["direction"] for a, b in zip(turns, turns[1:]))
    assert abs(rows[120]["delta_3s_kmh"]) < 1
    assert moments.requested("turns") == ["turn"]
    s.accel[:, 1] = 0  # Pan from a fixed point.
    assert not any(e["kind"] == "turn" for e in motion.detect(s))


@pytest.mark.parametrize("landing, supported", [(1., False), (3., True)])
def test_unloading_during_a_turn_only_masks_heading_for_a_supported_jump(landing, supported):
    s = ride(20)
    s.gyro[:, 2] = .45*np.sin(s.t/1200)
    s.accel[:, 2] = 1.
    s.accel[:, 1] = s.gyro[:, 2]*8/motion.G
    s.accel[9350:9650] *= .2
    s.accel[9650:9850, 2] = landing
    events, rows = motion.analyze(s)
    jump, = [e for e in events if e["kind"] == "jump"]
    assert jump["jump_supported"] is supported
    peak = rows[47]
    assert peak["t_ms"] == 9500 and peak["disrupted"]
    if supported:
        assert "heading_change_deg" not in peak
        assert peak["phase"] == "jump"
        assert not peak.get("heading_restored")
        assert not any(e["kind"] == "turn_series" and e["start_ms"] < 9500 < e["end_ms"]
                       for e in events)
    else:
        # A hole in the middle of this fit used to split one turn into two.
        turns = [e for e in events if e["kind"] == "turn" and 8000 < e["peak_ms"] < 11000]
        assert [(e["peak_ms"], e["direction"]) for e in turns] == [(9500, "left")]
        assert peak["phase"] == "turning"
        assert peak["heading_change_deg"] > 15
        assert peak["heading_restored"]
        assert turns[0]["arc_deg"] == pytest.approx(60, abs=4)
        assert "radius_m" not in turns[0]
        chain, = [e for e in events if e["kind"] == "turn_series"]
        assert chain["turn_count"] == 5


def test_overlapping_impact_or_supported_flight_keeps_heading_masked():
    rows = [dict(t_ms=100+200*i, disrupted=True) for i in range(10)]
    weak = dict(start_ms=200, end_ms=1600, landing_ms=1700, jump_supported=False)
    flight = dict(start_ms=400, end_ms=600, landing_ms=700, jump_supported=True)
    hit = dict(start_ms=1600, end_ms=1800)
    speed.resolve_headings(rows, {i: 20. for i in [8, 1, 5, 6, 4]}, [weak, flight], [hit])
    assert [r["t_ms"] for r in rows if "heading_change_deg" in r] == [1100, 1300]
    assert all(r["disrupted"] for r in rows)
    assert [r["t_ms"] for r in rows if r.get("heading_restored")] == [1100, 1300]


def test_recovery_and_speed_influence_jump_classification():
    s = ride(12, .5)
    s.accel[5000:5400] = 0
    s.accel[5400:5600, 1] = 3
    def jump(after):
        events, _ = motion.analyze(s, optical={i: 3 if i < 26 else after for i in range(60)})
        return next(e for e in events if e["kind"] == "jump")
    carried = jump(3)
    slowed = jump(.3)
    assert carried["jump_supported"] and carried["recovery_supported"]
    assert carried["speed_trend"] == "carried" and slowed["speed_trend"] == "slowed"
    assert not slowed["jump_supported"] and moments.priority(carried) < moments.priority(slowed)
    s.accel[5400:5600, 1] = 1
    s.accel[5400:5440, 1] = 2.
    weak = jump(3)
    assert weak["landing_supported"] and not weak["recovery_supported"] and not weak["jump_supported"]


def test_speed_loss_supports_borderline_fall_but_a_turn_alone_does_not():
    t = np.arange(0, 8000, 20)
    parts = np.zeros((len(t), 3))
    parts[180:220, 1] = 1
    def impact(after, tilt, candidate):
        rows = [dict(t_ms=i, imu_kmh=24 if i < 4000 else after, status="short") for i in range(100, 8000, 200)]
        hit = dict(peak_ms=4000, compression=True, tumble=True, tilt_deg=tilt,
                   fall_candidate=candidate, settled=False)
        motion._classify((t, parts), [], [hit], rows)
        return hit
    brake = impact(4, 50, False)
    turn = impact(24, 65, True)
    assert brake["speed_delta_kmh"] == -20 and brake["fall_candidate"]
    assert brake["fall_support"] == "strong" and "fall_support" not in turn
    assert turn["horizontal_dv_kmh"] > 20 and turn["speed_delta_kmh"] == 0 and not turn["fall_candidate"]
    assert impact(24, 100, True)["fall_candidate"]


def test_reference_does_not_fill_sensor_gaps_or_cross_bins():
    rows = [dict(t_ms=t, imu_kmh=v, status=s) for t, v, s in
            [(5100, 10., "short"), (5300, None, "unknown"), (5500, None, "unknown")]]
    rows[0]["flow_per_s"] = 2.
    summary = speed.compare(rows, [(4999, 99.), (5000, 11.), (5199, 13.), (5400, 4.)], 1.5)
    assert summary["short"] == dict(samples=1, mae_kmh=2.)
    assert summary["visual"] == dict(samples=1, mae_kmh=1.2)
    assert rows[0]["imu_kmh"] == 10 and rows[0]["gps_kmh"] == 12
    assert rows[1]["speed_kmh"] is None and rows[2]["speed_kmh"] == 4
    assert rows[2]["imu_kmh"] is None


def test_ground_flow_requires_distributed_texture():
    a = np.zeros((ground.SIZE, ground.SIZE), np.uint8)
    assert ground.displacement(a, a) is None
    rng = np.random.default_rng(42)
    a[:100, :100] = rng.integers(0, 256, (100, 100), np.uint8)
    assert ground.displacement(a, a) is None
    a = cv2.GaussianBlur(rng.integers(0, 256, a.shape, np.uint8), (5, 5), 1)
    assert ground.displacement(a, a) == pytest.approx(0, abs=.01)
    assert ground.displacement(a, np.roll(a, (3, 4), axis=(0, 1))) == pytest.approx(5, abs=.15)
    moving = np.roll(a, 38, axis=0)
    moving[200:] = a[200:]  # More than half the frame is a stationary foreground.
    assert ground.displacement(a, moving) == pytest.approx(38, abs=.2)
    assert ground._scene_motion([np.zeros((300, 300), np.uint8)]*12) is None


def test_short_ground_matches_do_not_replace_speed_or_bridge_gaps():
    s = ride(10)
    # Two brief bursts on either side of missing texture, then sustained flow.
    optical = {i: 4. for i in [*range(5, 11), *range(12, 18), *range(25, 33)]}
    _, rows = motion.analyze(s, optical=optical)
    # A range query can begin or end inside an otherwise supported run.
    summary = speed.compare(rows[:26], [(1100, 0.)], 1.5)
    assert rows[5]["source"] == "gps" and rows[5]["speed_kmh"] == 0.
    assert rows[6]["visual_kmh"] == pytest.approx(21.6)
    assert rows[6]["flow_supported"] is False and rows[12]["flow_supported"] is False
    assert rows[6]["source"] == "imu" and rows[6]["speed_kmh"] == rows[6]["imu_kmh"]
    assert rows[25]["flow_supported"] is True and rows[25]["source"] == "smoothed"
    assert rows[25]["unsmoothed_kmh"] == rows[25]["visual_kmh"] == 21.6
    assert rows[25]["speed_kmh"] > rows[25]["imu_kmh"]
    assert summary["visual"] == dict(samples=1, mae_kmh=21.6)


def test_isolated_flow_cannot_supply_absolute_speed_during_a_spin():
    _, rows = motion.analyze(ride(5, .55), optical={5: 3., 6: 3.})
    speed.compare(rows, [], 2.)
    assert rows[5]["visual_kmh"] == 21.6 and rows[5]["flow_per_s"] == 3.
    assert rows[5]["speed_kmh"] is None and rows[5]["source"] is None


def _broken_glide():
    rows = [dict(t_ms=100+200*i, imu_kmh=30., imu_error_kmh=15., status="model")
            for i in range(9)]
    # Eight matches split by a loss of ground texture.
    for i, row in enumerate(rows):
        if i != 4:
            row.update(flow_per_s=10., flow_supported=False)
    return rows


def test_fusion_uses_recording_context_without_inventing_flow_or_reading_gps():
    rows = _broken_glide()
    speed.compare(rows, [], 1.)
    for row in rows:
        assert row["source"] == "fused" and row["speed_kmh"] == 34.9
        assert row["imu_kmh"] == 30.
    assert "visual_kmh" not in rows[4] and "flow_per_s" not in rows[4]
    assert rows[-1]["visual_kmh"] == 36. and not rows[-1]["flow_supported"]
    trimmed = _broken_glide()
    summary = speed.compare(trimmed, [(100, 2.), (1700, 44.)], 1., span=(1600, 1800))
    assert summary["gps_free"] == dict(samples=1, mae_kmh=9.1)
    assert trimmed[-1]["source"] == "gps" and trimmed[-1]["gps_free_source"] == "fused"
    assert trimmed[-1]["gps_free_kmh"] == rows[-1]["gps_free_kmh"]
    speed.compare(trimmed, [], 2.)
    assert trimmed[-1]["visual_kmh"] == 72. and trimmed[-1]["source"] == "imu"
    speed.compare(trimmed, [])
    assert "visual_kmh" not in trimmed[-1] and trimmed[-1]["speed_kmh"] == 30.


@pytest.mark.parametrize("change", [
    dict(imu_kmh=.1, imu_error_kmh=40.),  # Handling a pole at rest.
    dict(status="short"), dict(imu_error_kmh=7.), dict(imu_error_kmh=None),
    dict(flow_per_s=20.), dict(flow_per_s=1.),
])
def test_fusion_protects_slow_motion_reliable_speeds_and_conflicting_measurements(change):
    rows = _broken_glide()
    rows[-1].update(change)
    speed.compare(rows, [], 1.)
    assert rows[-1]["source"] == "imu" and rows[-1]["speed_kmh"] == rows[-1]["imu_kmh"]


@pytest.mark.parametrize("boundary", [
    dict(status="stop", imu_kmh=0.), dict(status="unknown", imu_kmh=None),
    dict(flow_per_s=2., flow_supported=False),
])
def test_fusion_cannot_borrow_across_a_stop_shock_or_conflicting_flow(boundary):
    rows = _broken_glide()
    rows[4].update(boundary)
    speed.compare(rows, [], 1.)
    assert all(r["source"] != "fused" for r in rows)


def test_discontinuous_clock_preserves_gps_alignment_and_breaks_flow_support():
    rows = _broken_glide()
    del rows[4]
    speed.compare(rows, [(1500, 1.), (1700, 33.)], 1.)
    assert rows[-1]["gps_kmh"] == 33. and rows[-1]["gps_free_source"] == "imu"


def test_fusion_requires_recent_and_consistent_evidence():
    rows = _broken_glide()
    speed.compare(rows[:-1], [], 1.)
    assert rows[0]["source"] == "imu"  # Only seven observations.
    rows[1]["flow_per_s"] = 6.
    speed.compare(rows, [], 1.)
    assert rows[0]["source"] == "imu"  # One of the eight disagrees with the median.
    rows = _broken_glide()
    rows.extend(dict(t_ms=100+200*i, imu_kmh=30., imu_error_kmh=15., status="carried")
                for i in range(9, 18))
    for row in rows[:9]:
        row.update(flow_per_s=10., flow_supported=True)
    speed.compare(rows, [], 1.)
    assert rows[16]["source"] == "fused" and rows[17]["source"] == "imu"


def test_slow_travel_can_use_continuous_flow_but_not_intermittent_fusion():
    rows = _broken_glide()
    for row in rows:
        row.update(imu_kmh=9., imu_error_kmh=7.)
        if "flow_per_s" in row:
            row["flow_per_s"] = 2.
    speed.compare(rows, [], 1.5)
    assert all(r["source"] == "imu" for r in rows)
    for row in rows:
        row.update(flow_per_s=1., flow_supported=True)
    speed.compare(rows, [], 1.5)
    assert all(r["source"] == "visual" and r["speed_kmh"] == 5.4 for r in rows)


@pytest.mark.parametrize("status,imu", [("model", 12.), ("unknown", None), ("carried", 5.)])
def test_sustained_flow_estimate_is_independent_of_reference(status, imu):
    row = dict(t_ms=100, imu_kmh=imu, status=status, flow_per_s=2.5, flow_supported=True)
    with_gps, without = row.copy(), row.copy()
    summary = speed.compare([with_gps], [(100, 40.)], 2.)
    speed.compare([without], [], 2.)
    for r in (with_gps, without):
        assert r["gps_free_kmh"] == 18. and r["gps_free_source"] == "visual"
        assert r["imu_kmh"] == imu and r["visual_kmh"] == 18.
    assert summary["gps_free"] == dict(samples=1, mae_kmh=22.)
    assert with_gps["speed_kmh"] == 40. and with_gps["source"] == "gps"
    assert without["speed_kmh"] == 18. and without["source"] == "visual"
    speed.compare([with_gps], [])
    assert "gps_kmh" not in with_gps and "visual_kmh" not in with_gps
    assert with_gps["speed_kmh"] == with_gps["gps_free_kmh"] == imu


def test_impact_after_a_stop_remains_searchable_with_weaker_fall_support():
    t = np.arange(0, 8000, 20)
    rows = [dict(t_ms=i, status="stop", imu_kmh=0.) for i in range(100, 8000, 200)]
    def impact():
        hit = dict(start_ms=3000, peak_ms=4000, compression=True, tumble=True, tilt_deg=120,
                   fall_candidate=True, settled=False)
        motion._classify((t, np.ones((len(t), 3))), [], [hit], rows)
        return hit
    hit = impact()
    assert hit["fall_candidate"] and hit["stopped_before"] and hit["fall_support"] == "weak"
    rows[10].update(status="unknown", imu_kmh=None)
    assert impact()["fall_support"] == "possible"


def test_peripheral_motion_is_relative_and_requires_a_visible_approach():
    def check(before, after):
        hit = dict(peak_ms=4000, compression=True, tumble=True, tilt_deg=68, fall_candidate=True, settled=False)
        t = np.arange(0, 8000, 20)
        motion._classify((t, np.ones((len(t), 3))), [], [hit], [], lambda e: (before, after))
        return hit
    stopped = check(5, .5)
    assert stopped["fall_support"] == "strong" and "speed_delta_kmh" not in stopped
    assert not check(5, 5)["fall_candidate"]
    assert check(.2, .5)["speed_trend"] == "unknown"


def test_pole_swing_is_not_ground_travel_or_a_brief_stop():
    s = ride(9, 1.2)
    s.gyro[4000:6200] = 0
    flow = dict.fromkeys(range(18), 4.)
    _, ordinary = motion.analyze(s, optical=flow)
    _, pole = motion.analyze(s, optical=flow, mount="selfie")
    assert ordinary[25]["status"] == "stop" and pole[25]["status"] != "stop"
    speed.compare(pole, [], 1.5)
    assert pole[4]["visual_kmh"] == 21.6 and pole[4]["source"] != "visual"
    assert pole[4]["pole_swing"] and not pole[4]["flow_supported"]


def test_visual_spikes_and_model_handoffs_keep_raw_evidence():
    rows = [dict(t_ms=100+200*i, status="short", imu_kmh=12., flow_per_s=10., flow_supported=0<i<12)
            for i in range(13)]
    rows[6]["flow_per_s"] = 20.
    speed.compare(rows, [(1300, 50.)], 1.)
    assert rows[6]["visual_kmh"] == rows[6]["unsmoothed_kmh"] == 72.
    assert rows[6]["gps_free_source"] == "smoothed" and rows[6]["speed_kmh"] == 50.
    assert max(abs(np.diff([r["gps_free_kmh"] for r in rows]))) <= 5.
    speed.compare(rows, [])
    assert all("unsmoothed_kmh" not in r and r["speed_kmh"] == 12. for r in rows)
