"""Known rigid-arm motion and sensor reliability controls."""
import json

import cv2
import numpy as np
import pytest

from sisucutai import motion, riding, speed


def rotating_pole(push=0.):
    """Integrate an independent camera orientation at 1 kHz."""
    t = np.arange(16000)
    sec = t*.001
    w = np.stack([.7*np.sin(sec*12), 1.2*np.sin(sec*9), 2.1*np.sin(sec*13)], axis=1)
    arm = [.64, 0., 0.]
    orientation = np.eye(3)
    a = np.empty_like(w)
    a[0] = [push, 0., 1.]
    for j, step in enumerate(.0005*(w[1:]+w[:-1]), 1):
        orientation = orientation@cv2.Rodrigues(step)[0]
        a[j] = orientation.T@a[0]
    a += (np.cross(np.gradient(w, .001, axis=0), arm)+np.cross(w, np.cross(w, arm)))/speed.G
    return motion.Samples("mock", t, a, w)


@pytest.mark.parametrize("push", [0., .1])
def test_separate_rigid_pole_motion_and_translation(push):
    s = rotating_pole(push)
    prior = s.accel.copy()
    _, lever = riding.mount_model(s)
    assert lever.fit > .9
    (raw, _), swing = speed.kinematics(s, lever)
    wanted = np.array([push, 0., 1.])
    before = np.linalg.norm(raw-wanted, axis=1).mean()
    corrected = raw-swing.acceleration_g
    after = np.linalg.norm(corrected-wanted, axis=1).mean()
    assert after < .1*before
    assert corrected[2:-2].mean(0) == pytest.approx(wanted, abs=.005)
    _, rows = motion.analyze(s, mount="selfie")
    assert rows[0]["lever_model"]["fit"] > .9 and "mount_estimate" not in rows[0]
    assert max(r["lever_kmh"] for r in rows) > 2
    assert not any(r["status"] == "stop" for r in rows)
    np.testing.assert_array_equal(prior, s.accel)
    json.dumps(rows, allow_nan=False)


def test_quiet_or_inconsistent_pole_does_not_get_a_correction():
    s = rotating_pole()
    s.gyro[:] = 0.
    assert riding.mount_model(s) == (None, None)
    _, rows = motion.analyze(s, mount="selfie")
    assert not any("lever_kmh" in r or "lever_model" in r for r in rows)
    s = rotating_pole()
    s.accel[8000:] *= -1
    assert riding.mount_model(s)[1] is None


def test_constant_spin_needs_centripetal_correction_even_at_constant_rate():
    # A pure spin alone cannot determine arm length. Supply a known lever.
    t = np.arange(3000)
    gyro = np.tile([0., 0., 2.], (len(t), 1))
    accel = np.tile([-2./speed.G, 0., 1.], (len(t), 1))
    sample = motion.Samples("mock", t, accel, gyro)
    lever = riding.Lever(np.array([.5, 0., 0.]), np.ones(1), 1.)
    (raw, _), swing = speed.kinematics(sample, lever)
    assert np.linalg.norm((raw-swing.acceleration_g)[1:-1, :2], axis=1).max() < .001
    assert np.linalg.norm(swing.velocity_kmh, axis=1).mean() == pytest.approx(3.6, abs=.05)


def trace(**changes):
    rows = [dict(t_ms=100+200*i, status="model", imu_kmh=30., imu_error_kmh=5.,
                 flow_supported=True, flow_per_s=10.) for i in range(14)]
    rows[6].update(changes)
    return rows


def test_image_reliability_tracks_pole_spray_and_inertial_quality():
    def at(**changes):
        rows = trace(**changes)
        speed.compare(rows, [], 1.)
        assert rows[6]["gps_free_error_kmh"] > 0
        return rows[6]
    normal = at()
    assert normal["gps_free_source"] == "fused"
    assert 0 < at(contrast_drop=.6)["ground_weight"] < at(lever_kmh=5.)["ground_weight"] < normal["ground_weight"]
    assert at(imu_error_kmh=15.)["ground_weight"] > normal["ground_weight"]
    assert at(flow_per_s=18.)["ground_weight"] < normal["ground_weight"]
    assert normal["visual_kmh"] == 36 and normal["imu_kmh"] == 30
    assert at(height_uncertain=True)["ground_weight"] == 0


def test_gps_quality_changes_only_the_displayed_estimate():
    rows = trace()
    speed.compare(rows, [(1300, 40., 1.)], 1.)
    mid = rows[6]
    independent = mid["gps_free_kmh"]
    assert mid["gps_weight"] == 1 and mid["speed_kmh"] == 40
    speed.compare(rows, [(1300, 40., 4.5)], 1.)
    assert mid["gps_kmh"] == 40 and mid["source"] == "gps_fused"
    assert mid["gps_free_kmh"] == independent < mid["speed_kmh"] < 40
    assert 0 < mid["gps_weight"] < 1
    speed.compare(rows, [(1300, 36.), (1301, 44.)], 1.)
    assert mid["gps_weight"] < 1 and mid["gps_free_kmh"] == independent
    speed.compare(rows, [])
    assert "gps_weight" not in mid and "ground_error_kmh" not in mid
    assert mid["ground_weight"] == 0 and mid["gps_free_error_kmh"] == mid["imu_error_kmh"]
