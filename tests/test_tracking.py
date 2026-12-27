import numpy as np

from sisucutai import camera, plan, tracking as tr, viewpoint
from sisucutai.core import Catalog, Config, ROOT


def test_spherical_flow_recovers_direction_with_outliers():
    rng = np.random.default_rng(16)
    p = tr.bearings(rng.uniform(40, 600, (150, 2)))
    assert np.allclose(np.linalg.norm(p, axis=1), 1)
    for yaw in [-175, -90, 0, 100, 175]:
        rad = np.radians(yaw)
        q = p * rng.uniform(2, 20, (150, 1)) - [np.sin(rad), np.cos(rad), .36]
        q /= np.linalg.norm(q, axis=1, keepdims=True)
        q[:15] = np.roll(q[:15], 1, axis=0)
        estimate, slope, quality = tr.heading(p, q)
        assert abs(estimate-yaw) <= 5 and 10 <= slope <= 30 and quality > .7
    assert tr.heading(p[:3], q[:3]) is None


def test_track_crossing_seam_stops_and_nonzero_source_in():
    data = [(t, (170+t/50+180)%360-180, -10, 110, .9) for t in range(0, 1001, 50)]
    points = tr.smooth(data + [(3200, 0, 0, 110, .9)], "helmet")
    track = dict(mount="helmet", mode="descent", points=points)
    assert abs(tr.describe(track, 500)["yaw"]) > 175
    assert tr.path(track, 2000, 4000, 3200) is None
    keys = tr.path(track, 120, 950, 510)
    s = dict(kind="x4", keyframes=keys, source_in_ms=120, ease="linear")
    assert keys[0]["offset_ms"] == 0 and keys[-1]["offset_ms"] == 830
    assert max(map(abs, camera.yaw_steps(s))) < 21
    assert camera.recording_times(s)[-1]["t"] == .95


def test_near_subject_and_occlusion():
    frame = np.full((640, 640, 3), 210, np.uint8)
    assert tr.subject(frame) is None
    frame[0:270, 245:395] = [80, 55, 20]
    frame[300:355, 532:582] = 0
    yaw, pitch, fov, confidence = tr.subject(frame)
    assert abs(yaw) < 2 and -40 < pitch < 0 and fov > 200 and confidence > .7
    assert tr.motion(frame[:, :, 0].copy(), frame[:, :, 0].copy()) is None


def test_cached_track_override_snapshot_and_flat_bypass(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path
    cfg.vision["backend"] = "codex"
    cat = Catalog(cfg)
    a = dict(kind="x4", asset_id="a", sha256="x", proxy=dict(sha256="y"), range=[0, 2000])
    calls = []
    def compute(cat, a, choice, usage, check):
        calls.append(choice)
        return dict(mount="selfie" if choice == "auto" else choice, mode="full_body",
                    points=[[0, -89, -12, 210], [1000, -65, -15, 215], [2000, -20, -12, 201]])
    monkeypatch.setattr(tr, "calculate", compute)
    monkeypatch.setattr(cat, "check_media", lambda *args: None)
    try:
        assert not tr.ensure(cat, "p", a)["cached"]
        assert tr.ensure(cat, "q", a)["cached"]
        hit = dict(asset_id="a", peak_ms=1000, alternatives=[], proposed_view="v1", view="v1")
        tracks = tr.attach(cat, "p", dict(assets={"a": a}), [hit])
        assert hit["proposed_view"] == "v4" and hit["view"] == "v1"
        tr.ensure(cat, "p", a, "helmet")
        assert tr.saved(cat, a, "p")["mount"] == "helmet"
        assert tr.saved(cat, a, "q")["mount"] == "selfie"
        assert tr.saved(cat, dict(kind="flat"), "p") is None
        shot = dict(kind="x4", asset_id="a", source_in_ms=100, source_out_ms=1900, peak_ms=800, reason="Turn.")
        plan.steer(shot, dict(camera_tracks=tracks))
        assert shot["camera"]["mount"] == "selfie"
        plan.validate_camera(shot, 1800, dict(mapping=dict(verified=True)))
        assert tr.ensure(cat, "p", a, "auto")["cached"]
        assert calls == ["auto", "helmet"]
    finally:
        cat.db.close()


def test_key_budget_and_gap():
    points = [[t, 90*np.sin(t/500), -18, 220] for t in range(0, 25001, 50)]
    track = dict(points=points, mount="selfie", mode="full_body")
    keys = tr.path(track, 0, 25000, 3000)
    assert 20 <= len(keys) <= 64
    assert keys[-1]["offset_ms"] == 25000
    assert tr.path(None, 0, 200, 30) is None
    assert tr.path(dict(points=[]), 0, 200, 30) is None



def test_observer_and_low_confidence_require_no_local_motion_job(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path
    cat = Catalog(cfg)
    a = dict(kind="x4", sha256="a", proxy=dict(sha256="b"), range=[1000, 7000])
    try:
        row = dict(t=2000, mount="selfie", mount_confidence=.35, intent="full_body",
                   activity="skiing", placement="Unclear", setting="snow", target="Skier", evidence="Snow.",
                   situation="snow_run", view=None, target_confidence=.15)
        monkeypatch.setattr(viewpoint, "infer", lambda *_: [row])
        def unused(*args, **kwargs):
            raise AssertionError("Unsupported mount must keep the original scene.")
        monkeypatch.setattr(camera, "native", unused)
        for override in ["observer", "auto"]:
            result = tr.calculate(cat, a, override, None, lambda: None)
            assert result["segments"][0]["signal"] is None and result["measurements"] == 0
            assert tr.path(result, 1000, 7000, 2000) is None
    finally:
        cat.db.close()


def test_event_previews_use_the_track_and_keep_four_comparison_views(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from PIL import Image
    from sisucutai import evidence
    cat = SimpleNamespace(cfg=None)
    c = dict(candidate_id="c1", start_ms=1000, peak_ms=1500, end_ms=2000, proposed_view="v1")
    a = dict(kind="x4")
    track = dict(mount="helmet", mode="descent", points=[[t, 140, -16, 110] for t in range(1000, 2001, 200)])
    monkeypatch.setattr(camera, "presentation", lambda *_: [[t, t] for t in (1000, 1250, 1500, 1750, 1999)])
    def native(cfg, asset, cmd, path, keys, times):
        assert cmd == "preview-reframe"
        assert times == [0, 250, 500, 750, 999]
        assert [k["t"] for k in keys] == [1, 2] and keys[0]["yaw"] == 140
        Image.new("RGB", (1536, 1356)).save(path)
    monkeypatch.setattr(camera, "native", native)
    monkeypatch.setattr(camera, "project", lambda cfg, a, times, names:
                        {1500: {v: Image.new("RGB", (384, 216)) for v in names}})
    assert len(evidence.event(cat, a, c, tmp_path/"c1.jpg", track)) == 5
    assert (tmp_path/"c1-views.jpg").is_file()
