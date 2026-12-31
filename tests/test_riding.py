"""Motion context controls on synthetic signals with known geometry."""
import numpy as np
import pytest

from sisucutai import ground, moments, motion, riding, speed


def tail():
    rows = [dict(t_ms=100+200*i, imu_kmh=30., imu_error_kmh=20., status="model") for i in range(68)]
    for row in rows[:16]:
        row.update(flow_per_s=10., flow_supported=True)
    return rows


def test_forecast_decays_and_is_independent_of_reference():
    rows = tail()
    speed.compare(rows, [(5500, 100.)], 1.)
    assert rows[27]["gps_free_kmh"] == rows[23]["gps_free_kmh"] and rows[27]["gps_kmh"] == 100
    assert rows[27]["forecast_error_kmh"] < rows[35]["forecast_error_kmh"]
    assert rows[27]["gps_free_source"] == "predicted"
    assert 30 < rows[47]["gps_free_kmh"] < 36
    assert rows[-1]["gps_free_source"] == "imu"
    speed.compare(rows, [], 1.)
    assert rows[27]["speed_kmh"] == rows[23]["gps_free_kmh"]
    speed.compare(rows, [])
    assert rows[27]["speed_kmh"] == 30 and "forecast_ms" not in rows[27]


@pytest.mark.parametrize("change", [dict(disrupted=True), dict(phase="braking"), dict(pole_swing=True),
                                    dict(imu_error_kmh=3.), dict(t_ms=4321), dict(delta_1s_kmh=-10.)])
def test_prediction_cannot_cross_discontinuity(change):
    rows = tail()
    rows[28].update(change)
    speed.compare(rows, [], 1.)
    assert "forecast_ms" in rows[27]
    assert all("forecast_ms" not in r for r in rows[28:])


def test_arc_geometry_and_series():
    t = np.arange(45000)
    gyro = np.zeros((len(t), 3))
    accel = gyro.copy()
    gyro[:, 2] = .45*np.sin(t/1200)
    accel[:, 2] = 1
    accel[:, 1] = gyro[:, 2]*8/speed.G
    events, rows = motion.analyze(motion.Samples("mock", t, accel, gyro))
    arcs = [e for e in events if e["kind"] == "turn"]
    chain, = [e for e in events if e["kind"] == "turn_series"]
    assert chain["turn_count"] == 12
    assert all(e["radius_m"] == pytest.approx(27., abs=4) and .2 < e["lateral_g"] < .3 for e in arcs)
    assert all(e["duration_ms"] == e["end_ms"]-e["start_ms"] for e in arcs)
    assert "turning" in {r["phase"] for r in rows}
    assert moments.requested("turn series and spray") == ["spray", "turn_series"]
    rows[17]["disrupted"] = True
    assert not riding._sequences(rows, arcs[:3])


def test_phase_priority_and_trim():
    rows = tail()
    rows[0].update(status="stop", imu_kmh=0)
    rows[1]["imu_kmh"] = 4
    riding._phases(rows, [dict(kind="impact", peak_ms=710, fall_candidate=True, fall_ms=1810),
                          dict(kind="jump", start_ms=800, end_ms=1200, jump_supported=False)])
    assert [r["phase"] for r in rows[:5]] == ["stationary", "starting", "riding", "impact", "riding"]
    assert rows[9]["phase"] == "possible_fall"
    assert riding.intervals(rows[4:8], 850, 1550) == [dict(start_ms=850, end_ms=1550, phase="riding")]


def test_visual_spray_needs_recovery_and_motion():
    surface = {i: [(160., 35.)] for i in range(30)}
    surface[12] = surface[13] = [(194., 12.)]
    surface[28] = [(205., 9.)]
    optical = {12: 3.}
    ground._whiteouts(surface, optical)
    assert optical[12]["flow_per_s"] == 3. and "flow_per_s" not in optical[13] and 28 not in optical
    t = np.arange(6000)
    s = motion.Samples("mock", t, np.tile([0., 0., 1.], (len(t), 1)), np.zeros((len(t), 3)))
    events, rows = motion.analyze(s, optical=optical)
    assert not any(e["kind"] == "spray" for e in events)
    for r in rows[12:14]:
        r.update(status="model", horizontal_g=.35)
    spray, = riding._spray(rows, [])
    assert spray["start_ms"] == 2400 and spray["end_ms"] == 2800


@pytest.mark.parametrize("arm,hint", [([0, 0, .6], "backpack"), ([.65, 0, 0], "selfie"),
                                     ([.35, 0, 0], "helmet"), ([0, .12, 0], "chest")])
def test_provisional_mount_and_explicit_override(arm, hint):
    t = np.arange(16000)
    gyro = .5*np.sin(t[:, None]*np.array([.02, .014, .011]))
    acc = np.cross(np.gradient(gyro, .001, axis=0), arm)/speed.G+[0., 0., 1.]
    s = motion.Samples("mock", t, acc, gyro)
    assert riding.mount_estimate(s)["hint"] == hint
    assert "mount_estimate" not in motion.analyze(s, mount="helmet")[1][0]
    assert riding.mount_estimate(motion.Samples("mock", t, acc, gyro*0)) is None


def test_calibration_excludes_aliases_and_wrong_mounts():
    assets = {k: dict(kind="x4", sha256=v) for k, v in zip("abcde", "11223")}
    recordings = [dict(asset_id=k, mount="helmet" if k != "e" else "selfie",
                       gps_scale_check=dict(median_m=h, p10_m=h-.1, p90_m=h+.1))
                  for k, h in zip(assets, [2., 2., 1.2, 1.2, 1.5])]
    assert speed._training_scale(recordings[0], recordings, assets) == (1, 1.2)
    assert speed._training_scale(recordings[-1], recordings, assets) is None
    rows = tail()[:16]
    speed.compare(rows, [(r["t_ms"], 43.2) for r in rows], 1.)
    groups = speed._validate_scale(rows, 1.2)
    assert groups["30_plus"] == dict(samples=16, baseline_mae_kmh=7.2, calibrated_mae_kmh=0.)
    assert rows[0]["gps_free_kmh"] == 36


def test_radius_from_yaw_and_acceleration_with_uncertain_trace():
    t = np.arange(45000)
    gyro = np.zeros((len(t), 3))
    accel = gyro.copy()
    gyro[:, 2] = .45*np.sin(t/1200)
    accel[:, 2] = 1
    accel[:, 1] = gyro[:, 2]*8/speed.G
    samples = motion.Samples("mock", t, accel, gyro)
    _, rows = motion.analyze(samples)
    for r in rows:
        r.update(imu_error_kmh=40., imu_kmh=12.)
    events = speed.turns(rows)
    riding.describe(samples, rows, events, speed._world(samples), motion.level(samples), "helmet")
    fitted = [e for e in events if e.get("radius_source") == "yaw_accel"]
    assert len(fitted) >= 10 and {e["direction"] for e in fitted} == {"left", "right"}
    assert all(20 < e["radius_m"] < 35 and abs(e["arc_kmh"]-28.8) < 3 for e in fitted)
    assert all(r["imu_kmh"] == 12. for r in rows)
    # Panning and steady yaw with no change in rate lack evidence.
    assert riding._curve_fit(np.full(20, 4.), np.zeros((20, 2)), 3, 14) is None
    assert riding._curve_fit(np.full(20, 4.), np.ones((20, 2)), 3, 14) is None


def test_bright_snow_requires_consecutive_faint_veil_bins():
    surface = {i: [(175., 13.)] for i in range(25)}
    surface[12] = [(183., 5.)]
    result = {}
    ground._whiteouts(surface, result)
    assert not result
    surface[13] = [(182., 6.)]
    ground._whiteouts(surface, result)
    assert set(result) == {12, 13}
    assert all("flow_per_s" not in v for v in result.values())


def test_long_gap_requires_steady_direct_anchors():
    rows = tail()[:45]
    for i, row in enumerate(rows):
        if 10 <= i < 35:
            row.pop("flow_per_s", None)
            row.pop("flow_supported", None)
        else:
            row.update(flow_per_s=10., flow_supported=True)
    speed.compare(rows, [], 1.)
    assert rows[22]["gps_free_source"] == "rts" and 34 < rows[22]["speed_kmh"] <= 36
    for change in (dict(flow_per_s=20.), dict(pole_swing=True), dict(height_uncertain=True),
                   dict(t_ms=1234), dict(disrupted=True)):
        copy = [r.copy() for r in rows]
        copy[5].update(change)
        speed.compare(copy, [], 1.)
        assert "rts_error_kmh" not in copy[22]
    rows[23]["phase"] = "braking"
    speed.compare(rows, [], 1.)
    assert "rts_error_kmh" not in rows[22]


def test_nearly_vertical_pole_with_large_pose_changes():
    t = np.arange(24000)
    gyro = .65*np.sin(t[:, None]*np.array([.02, .014, .011]))
    acc = np.cross(np.gradient(gyro, .001, axis=0), [0., 0., .6])/speed.G
    # A long upright mount is plausible when the attitude stays fixed.
    assert riding.mount_estimate(motion.Samples("mock", t, acc+[0., 0., 1.], gyro))["hint"] == "backpack"
    # Sustained changes in the gravity direction suggest a moving pole.
    angle = .85+1.25*np.sin(t*np.pi/4000)
    gravity = np.stack((np.sin(angle), np.zeros_like(angle), np.cos(angle)), axis=1)
    estimate = riding.mount_estimate(motion.Samples("mock", t, acc+gravity, gyro))
    assert estimate["pose_spread_deg"] > 45 and estimate["hint"] == "selfie"


def test_partial_spray_needs_detail_loss_and_motion_and_keeps_flow():
    surface = {i: [(160., 45., 6.)] for i in range(30)}
    surface[12] = surface[13] = [(168., 34., 4.)]
    optical = {12: dict(flow_per_s=4., clearance_rate=.1)}
    ground._whiteouts(surface, optical)
    assert set(optical) == {12, 13}
    assert optical[12]["flow_per_s"] == 4. and optical[12]["clearance_rate"] == .1
    assert optical[12]["partial_contrast_drop"] == .244 and "contrast_drop" not in optical[12]
    t = np.arange(6000)
    s = motion.Samples("mock", t, np.tile([0., 0., 1.], (len(t), 1)), np.zeros((len(t), 3)))
    events, rows = motion.analyze(s, optical=optical)
    assert not any(e["kind"] == "spray" for e in events)
    for r in rows[12:14]:
        r.update(status="model", horizontal_g=.35)
    spray, = riding._spray(rows, [])
    assert spray["partial"] and spray["score"] == .244 and spray["brightness_gain"] == 8.
    rows[13].update(contrast_drop=.53, brightness_gain=14.)
    del rows[13]["partial_contrast_drop"]
    spray, = riding._spray(rows, [])
    assert "partial" not in spray and spray["score"] == .53


@pytest.mark.parametrize("start,end,light,texture", [(12, 13, 168., 4.), (12, 14, 168., 6.),
                                                     (12, 14, 161., 4.), (12, 30, 168., 4.)])
def test_partial_spray_rejects_glimpses_preserved_edges_dim_or_no_recovery(start, end, light, texture):
    surface = {i: [(160., 45., 6.)] for i in range(30)}
    for i in range(start, end):
        surface[i] = [(light, 34., texture)]
    result = {}
    ground._whiteouts(surface, result)
    assert not result
