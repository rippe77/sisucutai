"""Cross-sensor regression controls, with no external media or GPS service."""
import json

import numpy as np
import pytest

from sisucutai import ground, motion, speed, voices


def bracket():
    rows = [dict(t_ms=100+200*i, imu_kmh=32., imu_error_kmh=16., status="model")
            for i in range(40)]
    for i, r in enumerate(rows):
        if i < 10 or i >= 30:
            r.update(flow_per_s=10. if i < 10 else 11., flow_supported=True)
    return rows


def test_two_sided_gap_uses_future_anchor_and_never_uses_gps():
    rows = bracket()
    speed.compare(rows, [(3100, 62.)], 1.)
    mid = rows[15]
    assert mid["gps_free_source"] == "rts" and 36 < mid["gps_free_kmh"] < 39.6
    assert mid["speed_kmh"] == 62 and mid["imu_kmh"] == 32
    assert mid["before_rts_kmh"] == speed._gps_free(rows, 15, 1.)[0] and mid["rts_error_kmh"] > 0
    trimmed = bracket()
    speed.compare(trimmed, [], 1., span=(3000, 3200))
    assert trimmed[15]["speed_kmh"] == mid["gps_free_kmh"]
    json.dumps(rows, allow_nan=False)
    speed.compare(rows, [])
    assert "before_rts_kmh" not in mid and "rts_error_kmh" not in mid


@pytest.mark.parametrize("change", [dict(disrupted=True), dict(status="stop", imu_kmh=0.),
    dict(pole_swing=True), dict(heading_change_deg=60), dict(height_uncertain=True),
    dict(imu_error_kmh=2.), dict(flow_per_s=.05), dict(t_ms=3050)])
def test_two_sided_gap_respects_discontinuities(change):
    rows = bracket()
    rows[15].update(change)
    speed.compare(rows, [], 1.)
    assert all("before_rts_kmh" not in r for r in rows)


def test_scale_diagnostic_does_not_change_nominal_height():
    rows = [dict(t_ms=i*200+100, imu_kmh=14., status="model", flow_supported=True, flow_per_s=4.)
            for i in range(32)]
    speed.compare(rows, [(r["t_ms"], 28.8) for r in rows], 1.)
    assert speed._scale_check(rows)["median_m"] == 2.
    assert speed._scale_check(rows[:10]) is None
    assert rows[10]["gps_free_kmh"] == 14.4


def test_ground_plane_translation_zoom_rotation_and_slope():
    xy = np.array([(x, y) for x in range(-90, 91, 30) for y in range(-90, 91, 30)])
    def fit(matrix):
        shifts = xy@np.array(matrix).T+[8, 0]
        return ground._geometry(np.column_stack([xy[:, ::-1]+112, shifts]))
    rate, angle = fit([[.01, 0], [0, .01]])
    assert rate == pytest.approx(-np.log(1.01)) and angle < .01
    assert fit([[.01, .04], [0, .01]])[1] > 10
    assert fit([[.01, 0], [.05, .01]]) is None
    assert fit([[.12, 0], [0, .12]]) is None


def test_camera_height_correction_is_bounded_and_reset_on_missing_texture():
    r = [dict(status="model", t_ms=i*200, flow_per_s=4., flow_supported=True,
              imu_kmh=22., clearance_rate=v) for i, v in enumerate([0]*6+[.35]*2+[-.35]*2+[0]*6)]
    r[12]["disrupted"] = True
    r[8]["flow_per_s"] = 3.75
    speed._clearance(r)
    assert "height_ratio" not in r[7]
    assert 1.05 < r[8]["height_ratio"] < 1.2
    assert "height_ratio" not in r[12] and "height_ratio" not in r[14]
    speed.compare(r, [], 1.6)
    assert r[8]["height_m"] > 1.6 and r[8]["visual_kmh"] > r[1]["visual_kmh"]
    speed.compare(r, [])
    assert "height_m" not in r[8]


def test_short_lift_requires_agreement_with_visual_speed():
    accel = np.zeros((9, 3))
    accel[:, 2] = 1.
    accel[3:6, 2] = .9
    for v in (3.4, 4.6):
        rows = [dict(status="short", flow_supported=True, flow_per_s=4.) for _ in range(9)]
        rows[4]["flow_per_s"] = v
        speed._heave(rows, accel)
        mid = rows[4]
        assert mid["heave_m"] > .1
        if v < 4:
            assert mid["lift_supported"] and 1.5 < speed._height(mid, 1.5) <= 1.95
        else:
            assert mid["height_uncertain"] and speed._height(mid, 1.5) == 1.5


def test_down_pose_return_and_resumption_do_not_cross_the_next_impact():
    t = np.arange(24000)
    accel = np.zeros((len(t), 3))
    accel[:, 2] = 1
    accel[4000:18000] = (1, 0, 0)
    s = motion.Samples("mock", t, accel, np.zeros_like(accel))
    series = [dict(t_ms=i, flow_supported=True, flow_per_s=3. if i > 20000 else 0.)
              for i in range(100, 24000, 200)]
    def test(pole=False, extra=()):
        h = dict(fall_candidate=True, peak_ms=4000)
        motion._recovery(s, series, [h, *extra], pole)
        return h
    h = test()
    assert h["down_pose_ms"] == 4100 and h["pose_return_ms"] == 18100
    assert h["travel_after_ms"] == 20100
    assert "down_pose_ms" not in test(True)
    assert "pose_return_ms" not in test(extra=[dict(fall_candidate=False, peak_ms=8000)])


def test_contact_requires_non_tonal_audio_on_the_same_clock():
    samples = np.random.default_rng(42).normal(0, .01, 4*voices.RATE)
    samples[voices.RATE:voices.RATE*3//2] *= .1
    samples[voices.RATE*3//2:voices.RATE*3//2+1000] *= 10
    trace = voices.envelope(voices.measure(samples, bands=True), 5000)
    jump = dict(kind="jump", start_ms=6000, end_ms=6500, landing_ms=6500)
    e = dict(jump)
    voices.contact(e, trace, 5000, 9000)
    assert e["contact_audio"] and e["air_quieter_db"] > 10 and "hiss_drop_db" in e
    voices.contact(jump, trace, 6400, 9000)
    assert "contact_audio" not in jump
    trace["tonal"] = [True]*len(trace["tonal"])
    voices.contact(jump, trace, 5000, 9000)
    assert "contact_audio" not in jump


def test_wider_jump_context_requires_clear_travel_and_no_other_event():
    rows = [dict(t_ms=t, status="model", imu_kmh=None) for t in range(100, 8000, 200)]
    for r in rows:
        if r["t_ms"] < 2000 or r["t_ms"] > 6000:
            r["flow_per_s"] = 4.
    jump = dict(start_ms=3500, landing_ms=3900)
    assert motion._jump_trend(jump, rows, []) == "carried"
    assert jump["flow_window_ms"] == 3000
    hit = dict(start_ms=5100, end_ms=5700)
    assert motion._jump_trend(jump, rows, [hit]) == "unknown"
    rows[29]["status"] = "stop"
    assert motion._jump_trend(jump, rows, []) == "unknown"


def test_borderline_vertical_recovery_needs_both_impulses_and_little_rotation():
    t = np.arange(0, 3000, 20)
    axes = np.ones((len(t), 3))
    axes[50:65, 0] = 0.
    axes[65:70, 0] = 1.9
    load = np.ones(3000)
    load[800:1000] = load[1300:1500] = 2.
    def check(pole=False, turn=15):
        jump = dict(start_ms=1000, end_ms=1299, landing_ms=1320, turn_deg=turn, landing_supported=True)
        motion._jump_loads([jump], load, 0)
        motion._classify((t, axes), [jump], [], [], pole=pole)
        assert not jump["recovery_supported"]
        return jump["jump_supported"]
    assert check() and not check(pole=True) and not check(turn=90)
    load[:1000] = 1.
    assert not check()


def test_slow_swing_of_a_known_pole_can_mimic_a_jump_and_recovery():
    ticks = np.arange(0, 4000, 20)
    parts = np.ones((len(ticks), 3))
    parts[75:90, 0] = 0.
    parts[90:100, 0] = 3.
    rows = [dict(t_ms=100+200*i, status="short", imu_kmh=3., pole_swing=True) for i in range(20)]

    def classify(samples, pole=True):
        jump = dict(start_ms=1500, end_ms=1799, landing_ms=1950, turn_deg=20, landing_supported=True)
        motion._classify((ticks, parts), [jump], [], samples, pole=pole)
        return jump

    jump = classify(rows)
    assert jump["landing_supported"] and jump["recovery_supported"]
    assert jump["pole_swing"] and jump["possible_handling"] and not jump["jump_supported"]
    assert classify(rows, pole=False)["jump_supported"]
    assert classify([dict(r, imu_kmh=18.) for r in rows])["jump_supported"]
    for status in ("carried", "model", "drift"):
        uncertain = classify([dict(r, status=status) for r in rows])
        assert uncertain["pole_swing"] and uncertain["jump_supported"]
        assert "possible_handling" not in uncertain
    for change in (dict(pole_swing=False), dict(imu_kmh=None), dict(imu_kmh=14.)):
        trace = [r.copy() for r in rows]
        trace[8].update(change)
        assert classify(trace)["jump_supported"]
    assert classify(rows[:8]+rows[9:])["jump_supported"]
    assert classify([])["jump_supported"]


def test_established_fusion_stays_intact_and_can_bracket_a_short_dropout():
    rows = bracket()
    for r in rows:
        if "flow_per_s" in r:
            r["flow_supported"] = False
    speed.compare(rows, [], 1.)
    assert rows[19]["gps_free_source"] == "imu"  # No matches close to either side of the hole.
    for i in [*range(10, 18), *range(22, 30)]:
        rows[i]["flow_per_s"] = 10.
    speed.compare(rows, [], 1.)
    assert not any("before_rts_kmh" in r for r in rows)
    # A sharp loss of quality in the middle prevents the local fusion rule.
    for r in rows[18:22]:
        r.update(imu_kmh=21., imu_error_kmh=20.)
    speed.compare(rows, [], 1.)
    assert all(r["gps_free_source"] == "rts" for r in rows[18:22])
    assert not any("before_rts_kmh" in r for r in rows[:18]+rows[22:])
    rows[19]["disrupted"] = True
    speed.compare(rows, [], 1.)
    assert not any("before_rts_kmh" in r for r in rows)


def test_unknown_mount_keeps_perspective_changes_as_diagnostics_only():
    t = np.arange(6000)
    a = np.zeros((len(t), 3))
    a[:, 1] = 1.
    s = motion.Samples("mock", t, a, np.zeros_like(a))
    flow = {i: dict(flow_per_s=4., clearance_rate=.8, apparent_slope_deg=10.) for i in range(30)}
    _, rows = motion.analyze(s, optical=flow)
    assert all(r["apparent_slope_deg"] == 10. and "height_uncertain" not in r for r in rows)
    _, pole = motion.analyze(s, optical=flow, mount="selfie")
    assert pole[15]["height_uncertain"]
