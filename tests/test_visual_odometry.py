"""Source-clock, scale and coverage controls for the optional odometry experiment."""
import numpy as np
import pytest

from checks import visual_odometry as vo


def test_camera_centre_is_invariant_to_camera_rotation():
    pose = np.eye(4)
    pose[:3, :3] = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
    pose[:3, 3] = -pose[:3, :3] @ [3, 4, 5]
    assert vo.centre(pose) == pytest.approx([3, 4, 5])


def test_missing_pose_splits_scale_even_inside_one_bin():
    poses = [np.array([i, 0, 0]) for i in range(24)]
    poses[5] = None
    rows = [dict(t_ms=100+200*i, gps_free_kmh=18., gps_kmh=19.) for i in range(18)]
    bins = list(vo.intervals(poses, 10., 1000, rows))
    assert [r["t_ms"] for _, r, _ in bins] == [1100, 1300, *range(1700, 3300, 200)]
    assert all(rate == 10. for _, _, rate in bins)
    assert vo.compare(bins)["scaled_bins"] == 0


def test_scale_uses_only_prior_gps_free_estimates_and_paired_errors():
    rows = [dict(t_ms=100+200*i, gps_free_kmh=18., gps_kmh=500.) for i in range(8)]
    rows.extend([dict(t_ms=1700, gps_free_kmh=16., gps_kmh=12.),
                 dict(t_ms=1900, gps_free_kmh=30.),
                 dict(t_ms=2100, gps_free_kmh=None, gps_kmh=10.)])
    samples = [(0, r, 2. if i < 8 else 1.) for i, r in enumerate(rows)]
    result = vo.compare(samples)
    assert result == dict(complete_bins=11, scaled_bins=3, paired_gps_bins=1,
                          baseline_mae_kmh=4., odometry_mae_kmh=3.)
    rows[3]["gps_kmh"] = 0.
    assert vo.compare(samples) == result
    rows[3]["disrupted"] = True
    assert vo.compare(samples)["scaled_bins"] == 0


def test_degenerate_solve_can_recover_without_swallowing_other_errors(monkeypatch):
    class Camera:
        def get(self, key):
            return 64

        def read(self):
            return True, np.zeros((64, 64, 3), np.uint8)

    class Tracker:
        calls = 0
        resets = 0

        def processFrame(self, image):
            self.calls += 1
            if self.calls != 2:
                exc = vo.cv.error()
                exc.func = "solvePoly" if self.calls == 1 else "unknown"
                raise exc
            return True

        def getLastPose(self):
            return np.eye(4)

        def reset(self):
            self.resets += 1

    tracker = Tracker()
    monkeypatch.setattr(vo.cv.slam, "VisualOdometry_create", lambda *args: tracker)
    poses, failures = vo.track(Camera(), 90., 2)
    assert failures == tracker.resets == 1
    assert poses[0] is None and np.array_equal(poses[1], np.zeros(3))
    with pytest.raises(vo.cv.error):
        vo.track(Camera(), 90., 1)


def test_real_cli_report_rejects_batch_metadata(tmp_path, monkeypatch):
    trace = tmp_path/"batch.json"
    trace.write_text('{"data":{"items":[{"asset_id":"one","samples":20}]}}')
    monkeypatch.setattr("sys.argv", ["check", "unused.mp4", "--fov", "90", "--trace", str(trace)])
    with pytest.raises(SystemExit) as exc:
        vo.main()
    assert exc.value.code == 2
