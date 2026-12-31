"""Physics and negative controls for local velocity changes."""
import numpy as np
import pytest

from sisucutai import maneuvers, moments, motion


def ride(exit_speed, angle=60., with_flow=True, mount="unknown", direction=1):
    """Travel from rest, steer through a bend, then hold the new course."""
    ticks = np.arange(17000)
    t = ticks/1000
    v = np.interp(t, [0, 2, 5, 6, 7.5, 12, 14], [0, 0, 9, 9, exit_speed, exit_speed, 0])
    yaw = direction*np.deg2rad(angle)*np.clip((t-6)/1.5, 0, 1)
    rate = np.gradient(yaw, .001)
    a = np.column_stack((np.gradient(v, .001)/motion.G, v*rate/motion.G, np.ones_like(t)))
    gyro = np.zeros_like(a)
    gyro[:, 2] = rate
    sample = motion.Samples("synthetic", ticks, a, gyro)
    optical = {i: float(s/1.6) for i, s in enumerate(v[100::200])} if with_flow else None
    return motion.analyze(sample, optical=optical, mount=mount)


@pytest.mark.parametrize("with_flow", [False, True])
@pytest.mark.parametrize("direction", [-1, 1])
@pytest.mark.parametrize("exit_speed", [0., 4.])
def test_controlled_turn_can_end_in_a_stop_or_a_slower_glide(exit_speed, direction, with_flow):
    events, rows = ride(exit_speed, direction=direction, with_flow=with_flow)
    turn, = [e for e in events if e["kind"] == "braking_turn"]
    assert turn["direction"] == ("left" if direction > 0 else "right")
    assert turn["start_ms"] <= turn["peak_ms"] <= turn["end_ms"]
    assert 6000 <= turn["peak_ms"] <= 7500 and turn["speed_delta_kmh"] < -12
    assert turn["rapid_braking"] and turn["local_dv_kmh"] > turn["local_dv_error_kmh"]
    assert turn["stopped_after"] == (exit_speed == 0)
    if exit_speed:
        assert "stop_ms" not in turn and rows[40]["imu_kmh"] > 9
    else:
        assert 7500 <= turn["stop_ms"] <= 8100
    assert not any(e.get("fall_candidate") for e in events)


@pytest.mark.parametrize("options", [dict(exit_speed=9.), dict(exit_speed=0., angle=0.),
                                     dict(exit_speed=4., mount="selfie")])
def test_level_turn_straight_stop_and_camera_swing_do_not_qualify(options):
    events, _ = ride(**options)
    assert not any(e["kind"] == "braking_turn" for e in events)


def test_short_impulse_has_a_separate_error_scale_and_needs_both_edges():
    t = np.arange(6000, 10000, 20)
    a = np.zeros((len(t), 3))
    a[:, 1] = .25
    m = maneuvers.impulse((t, a), 7000, 8000)
    assert m["local_dv_kmh"] == pytest.approx(.25*motion.G*3.6, abs=.01)
    assert m["local_dv_ms"] == 7500 and 0 < m["local_dv_error_kmh"] < 3
    assert maneuvers.impulse((t, a), 6000, 7000) is None
    assert maneuvers.impulse((t, a), 9200, 9999) is None
    assert maneuvers.impulse((np.delete(t, 70), np.delete(a, 70, 0)), 7000, 8000) is None


def test_small_change_does_not_invent_absolute_speed_or_override_motion_evidence():
    t = np.arange(0, 6000, 20)
    parts = np.zeros((len(t), 3))
    jump = dict(start_ms=3000, landing_ms=3400, turn_deg=8, speed_trend="unknown")
    def check(pole=False, hits=(), series=(), **kw):
        result = dict(jump, **kw)
        maneuvers.flight(result, (t, parts), series, hits, pole)
        return result
    e = check()
    assert e["speed_trend"] == "small_change" and "speed_delta_kmh" not in e
    assert check(speed_trend="slowed")["speed_trend"] == "slowed"
    assert check(pole=True)["speed_trend"] == "unknown"
    assert check(turn_deg=90)["speed_trend"] == "unknown"
    assert check(series=[dict(t_ms=4000, status="stop")])["speed_trend"] == "unknown"
    assert check(hits=[dict(start_ms=3500, end_ms=4400)])["speed_trend"] == "unknown"
    parts[165:180, 2] = 2.
    assert check()["speed_trend"] == "unknown"


def test_delayed_fall_can_have_a_short_braking_impulse_at_the_later_drop():
    t = np.arange(0, 10000, 20)
    parts = np.zeros((len(t), 3))
    parts[280:320, 1] = -.7
    series = [dict(t_ms=i, status="short" if i < 7000 else "stop", imu_kmh=18. if i < 6000 else 0.)
              for i in range(100, 10000, 200)]
    def check(trend="unknown", pole=False):
        hit = dict(peak_ms=3000, fall_ms=6000)
        return maneuvers.impact(hit, (t, parts), series, trend, pole), hit
    trend, event = check()
    assert trend == "slowed" and event["rapid_braking"] and abs(event["local_dv_ms"]-6000) <= 100
    assert event["braking_before_kmh"] == 18. and event["braking_after_kmh"] == 0.
    assert "rapid_braking" not in check("carried")[1]
    assert "rapid_braking" not in check(pole=True)[1]
    series[30].update(status="unknown", imu_kmh=None)
    assert check()[0] == "unknown"


def test_turn_search_phrases_do_not_match_unrelated_surges():
    assert moments.requested("braking turns") == ["braking_turn"]
    assert moments.requested("stop_turn") == ["stop_turn"]
    assert moments.requested("braking") == ["surge"]


def test_quiet_stop_can_register_late_only_if_already_near_rest():
    rows = [dict(t_ms=100+200*i, status="short", imu_kmh=2.) for i in range(24)]
    rows[-1].update(status="stop", imu_kmh=0.)
    assert maneuvers._stop_after(rows, 0, 2., []) == 4700
    assert maneuvers._stop_after(rows, 0, 2., [dict(start_ms=2500, end_ms=2900)]) is None
    for change in (dict(imu_kmh=4.), dict(disrupted=True), dict(imu_kmh=None), dict(t_ms=3300)):
        trace = [r.copy() for r in rows]
        trace[18].update(change)
        assert maneuvers._stop_after(trace, 0, 2., []) is None
    for row in rows[5:8]:
        row["flow_per_s"] = 2.
    assert maneuvers._stop_after(rows, 0, 2., []) is None


def test_slowing_ground_at_the_exit_of_a_braking_turn_can_lead_to_a_stop():
    rows = [dict(t_ms=100+200*i, status="short", imu_kmh=v, flow_per_s=f)
            for i, (v, f) in enumerate(zip([7., 6., 5.7, 5.3, 5., 4., 2., 0.],
                                           [1.8, 1.6, 1.4, 1.2, 1.05, .8, .4, .1]))]
    rows[-1]["status"] = "stop"
    assert maneuvers._stop_after(rows, 0, 7., []) == 1500
    assert maneuvers._stop_after(rows[:-1], 0, 7., []) is None
    for change in (dict(flow_per_s=2.), dict(flow_per_s=.2), dict(height_uncertain=True),
                   dict(flow_per_s=1.4), dict(disrupted=True), dict(t_ms=900)):
        trace = [r.copy() for r in rows]
        trace[1].update(change)
        assert maneuvers._stop_after(trace, 0, 7., []) is None


@pytest.mark.parametrize("flow", [[1.8, 1.6, 1.4, 1.4, 1.4], [1.8, 1.6, 1.2, 1.3, 1.5],
                                  [1.8, 1.6, 1.3, 1.29, 1.28], [1.8, None, 1.4, 1.2, 1.]])
def test_stable_or_resumed_ground_motion_separates_a_later_stop(flow):
    rows = [dict(t_ms=100+200*i, status="short", imu_kmh=7.-.75*i) for i in range(len(flow))]
    for row, value in zip(rows, flow):
        if value is not None:
            row["flow_per_s"] = value
    rows.append(dict(t_ms=1100, status="stop", imu_kmh=0.))
    assert maneuvers._stop_after(rows, 0, 7., []) is None


@pytest.mark.parametrize("dip", [.8, None])
def test_renewed_motion_after_a_sliding_exception_breaks_the_link(dip):
    # Three declining bins already used the sliding exception. Two more
    # moving bins after losing that trend must not start a fresh grace period.
    flow = [1.4, 1.2, 1.05, dip, 1.6, 2., .8, .4, .1]
    rows = [dict(t_ms=100+200*i, imu_kmh=v, status="short")
            for i, v in enumerate([.2, .0, .2, .1, 1., 1.7, 1.3, .4, .0])]
    for row, value in zip(rows, flow):
        if value is not None:
            row["flow_per_s"] = value
    rows[-1]["status"] = "stop"
    assert maneuvers._stop_after(rows, 0, .2, []) is None
    # The original allowance for a short isolated optical spike still applies.
    assert maneuvers._stop_after(rows, 3, .1, []) == 1700
