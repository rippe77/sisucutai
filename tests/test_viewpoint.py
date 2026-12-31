"""Deterministic policy tests. No network or original media."""
import json

import jsonschema
import pytest
from PIL import Image

from sisucutai import camera, luna, plan, tracking, viewpoint
from sisucutai.core import ScoutError


def sample(t=1000, **changes):
    data = dict(t=t, mount="chest", placement="Body level", mount_confidence=.93,
                activity="cycling", situation="moving", setting="forest", intent="route",
                view="v2", x=.5, y=.5, target="The route", target_confidence=.86,
                evidence="The handlebars frame the track.")
    return data | changes


def analyse(monkeypatch, labels, kind="x4", override="auto", flow=None):
    a = dict(range=[0, labels[-1]["t"]+1000], kind=kind)
    monkeypatch.setattr(viewpoint, "infer", lambda *_: labels)
    def measure(cat, asset, signal, check):
        if flow is None:
            pytest.fail("Unexpected local motion or snow segmentation")
        return flow
    monkeypatch.setattr(tracking, "measure", measure)
    return tracking.calculate(None, a, override, None, lambda: None)


@pytest.mark.parametrize("mount,mode,pitch,fov", [
    ("helmet", "route", -9, 116), ("chest", "route", -9, 116),
    ("handlebar", "route", -9, 116), ("vehicle", "route", -9, 116),
    ("ski", "equipment", 0, 130), ("backpack", "follow", -24, 154)])
def test_activity_specific_geometry(monkeypatch, mount, mode, pitch, fov):
    s = sample(mount=mount)
    if mount == "ski":
        s.update(activity="skiing", situation="snow_run")
    track = analyse(monkeypatch, [s], flow=[[t, 120, -20, 110] for t in range(0, 2000, 200)])
    result = tracking.describe(track, 1000)
    assert (result["mode"], result["pitch"], result["fov"]) == (mode, pitch, fov)
    assert result["source"] == "flow" and result["yaw"] == 120
    assert tracking.path(track, 300, 1800, 900)[-1]["offset_ms"] == 1500


def test_restaurant_exchange_and_serving_with_same_mount(monkeypatch):
    labels = [sample(mount="table", setting="restaurant", activity="talking", situation="interaction",
                     target="Diners", intent="people", view="v4"),
              sample(3000, mount="table", setting="restaurant", activity="serving",
                     situation="detail", target="Dish", intent="detail", y=.9)]
    track = analyse(monkeypatch, labels, override="chest")
    first = tracking.describe(track, 1999)
    second = tracking.describe(track, 2000)
    assert first["mount"] == second["mount"] == "chest"
    assert first["inferred_mount"] == "table" and first["overridden"]
    assert first["mode"] == "people" and first["yaw"] == -90 and first["target"] == "Diners"
    assert second["mode"] == "detail" and second["pitch"] < -25
    assert second["fov"] < first["fov"]
    assert tracking.hint(track, 1000)["inferred_mount"] == "table"
    assert "restaurant" in json.dumps(tracking.summary(track))


def test_unusual_and_uncertain_mount_and_flat_policy(monkeypatch):
    s = sample(mount="other", placement="Boom facing a climber", intent="full_body",
               activity="climbing", target="Climber")
    track = analyse(monkeypatch, [s])
    assert tracking.describe(track, 1000)["mode"] == "full_body"
    assert tracking.describe(track, 1000)["source"] == "visual"
    assert "Boom" in tracking.summary(track)["segments"][0]["placement"]
    uncertain = analyse(monkeypatch, [sample(mount_confidence=.4, target_confidence=.25)])
    assert tracking.describe(uncertain, 1000)["mount"] == "unknown"
    assert tracking.path(uncertain, 0, 2000, 1000) is None
    flat = analyse(monkeypatch, [sample(view="flat")], "flat")
    assert tracking.describe(flat, 1000)["mode"] == "fit"
    assert tracking.path(flat, 0, 2000, 1000) is None


def test_backpack_follow_uses_subject_when_stopped_and_never_chases_a_jump(monkeypatch):
    labels = [sample(mount="backpack", view="v1", x=.3), sample(3000, mount="backpack", view="v1", x=.7),
              sample(5000, mount="backpack", view="v3")]
    track = analyse(monkeypatch, labels, flow=[])
    keys = tracking.path(track, 0, 6000, 1000)
    assert keys[0]["yaw"] < 0 < keys[-1]["yaw"] < 55
    assert max(map(abs, camera.yaw_steps(dict(keyframes=keys)))) < 65


def test_repositioning_and_activity_change_keep_their_own_direction(monkeypatch):
    labels = [sample(), sample(3000, mount="helmet", mount_confidence=.71), sample(5000),
              sample(7000, mount="handheld", situation="interaction", intent="people"),
              sample(9000, mount="handheld", situation="interaction", intent="people")]
    track = analyse(monkeypatch, labels, flow=[])
    assert track["mount"] == "mixed" and len(track["segments"]) == 2
    assert tracking.describe(track, 3000)["mount"] == "chest"
    assert tracking.describe(track, 7000)["mode"] == "people"
    assert tracking.describe(track, 7000)["start_ms"] == 6000


def test_general_plan_and_camera_attributes(monkeypatch):
    track = analyse(monkeypatch, [sample(mount="table", setting="restaurant", activity="dining",
                                         situation="interaction", intent="people")])
    hit = dict(asset_id="a", candidate_id="c", tags=["dining"], peak_ms=1000, score=.8,
               view="v1", proposed_view="v1", camera=tracking.describe(track, 1000), alternatives=[])
    brief = dict(id="dinner", profile="general", sections=[dict(name="At the table", seconds=2)])
    selection = dict(items=[hit], camera_tracks={"a": track}, brief=brief, backend="codex")
    asset = dict(kind="x4", range=[0, 5000], width=4000, height=2000, audio=True)
    s, = plan.direct("p", "e", selection, {"a": asset})["shots"]
    assert s["camera"]["mode"] == "people" and s["keyframes"][0]["yaw"] == 90


def test_context_tail_and_output_validation(monkeypatch):
    for n in (1, 6, 12, 13, 14, 24, 25, 30, 65):
        groups = list(viewpoint.batches(list(range(n))))
        assert all(1 <= len(images) <= 12 for images, _ in groups)
        assert [x for images, skip in groups for x in images[skip:]] == list(range(n))
        if n > 12:
            assert len(groups[-1][0]) >= 6
    reply = sample(slot=1)
    reply.pop("t")
    jsonschema.validate({"items": [reply]}, viewpoint.schema("x4", 1))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"items": [dict(reply, x=1.5)]}, viewpoint.schema("x4", 1))
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({"items": [reply]}, viewpoint.schema("flat", 1))
    monkeypatch.setattr(luna, "invoke", lambda *_: (dict(items=[reply.copy(), reply.copy()]), {}))
    with pytest.raises(ScoutError):
        viewpoint.request([Image.new("RGB", (10, 10))]*2, "x4", camera.VIEWS)



def test_camera_adjustment_kept_for_review_and_skipped_in_automatic_cut(monkeypatch):
    labels = [sample(activity="adjusting_camera", situation="interaction", intent="people"),
              sample(3000, activity="greeting", situation="interaction", intent="people")]
    track = analyse(monkeypatch, labels)
    first, second = [tracking.describe(track, t) for t in (1000, 3000)]
    assert first["handling"] and first["review"] and not second["handling"]
    primary = dict(tags=["reaction"], camera=first, score=.98)
    usable = dict(tags=["group"], camera=second, score=.5)
    candidate = dict(primary, alternatives=[usable])
    assert list(plan.choices(3, [candidate])) == [(candidate, usable, True)]


def test_completed_activity_batches_survive_interruption(monkeypatch, tmp_path):
    from sisucutai.core import Catalog, Config, ROOT
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path
    cfg.vision.update(backend="codex", workers=1)
    cfg.settings["privacy"]["allow_codex_images"] = True
    cat = Catalog(cfg)
    a = dict(asset_id="test", sha256="test", kind="flat", range=[0, 28000])
    monkeypatch.setattr(luna, "available", lambda: True)
    monkeypatch.setattr(camera, "presentation", lambda *_: [[t, t] for t in range(1000, 28000, 2000)])
    monkeypatch.setattr(viewpoint, "sheets", lambda cfg, a, samples: [t for t, _ in samples])
    calls = []

    def request(images, kind, views):
        calls.append(images)
        if len(calls) == 2:
            raise ScoutError("CODEX_FAILED", "Quota")
        result = [dict(sample(), activity=f"sample_{i}", target=str(t)) for i, t in enumerate(images)]
        for row in result:
            row.pop("t")
        return result, dict(count=len(images))

    monkeypatch.setattr(viewpoint, "request", request)
    try:
        with pytest.raises(ScoutError):
            viewpoint.infer(cat, a, None, lambda: None)
        results = viewpoint.infer(cat, a, None, lambda: None)
        assert [len(x) for x in calls] == [12, 8, 8]
        assert len(results) == 14 and all(str(r["t"]) == r["target"] for r in results)
        assert results[11]["activity"] == "sample_11"
        assert results == viewpoint.infer(cat, a, None, lambda: None)
        assert len(calls) == 3
    finally:
        cat.db.close()


def test_brief_mount_error_spans_batches_without_mutating_observations():
    samples = [sample(t, mount="selfie" if t in (4000, 5000) else "helmet") for t in range(0, 10000, 1000)]
    batches = [dict(items=samples[5:]), dict(items=samples[:5])]
    fixed = viewpoint.stable_batches(batches)
    assert [b["items"][0]["t"] for b in fixed] == [5000, 0]
    assert all(r["mount"] == "helmet" for b in fixed for r in b["items"])
    assert fixed[0]["items"][0]["observed_mount"] == "selfie"
    assert samples[4]["mount"] == samples[5]["mount"] == "selfie"
    asset = dict(range=[0, 10000], kind="x4")
    segment, = tracking.split(asset, samples, "auto")
    assert segment["mount"] == "helmet" and segment["samples"][5]["inferred_mount"] == "selfie"
    forced, = tracking.split(asset, samples, "backpack")
    assert forced["mount"] == "backpack" and forced["samples"][5]["overridden"]


@pytest.mark.parametrize("change", [dict(changed=["mount"]), dict(activity="adjusting_camera"),
                                    dict(correction={"turn": 3}), dict(overridden=True), dict(mount="handheld")])
def test_protected_mount_changes_are_retained(change):
    rows = [sample(i*1000) for i in range(5)]
    rows[2].update(mount="helmet")
    rows[2].update(change)
    assert viewpoint.stable_mounts(rows) == rows


def test_mount_filter_respects_time_and_real_changes():
    long = [sample(i*4000, mount="selfie" if i in (2, 3, 4) else "helmet") for i in range(7)]
    assert viewpoint.stable_mounts(long) == long
    assert viewpoint.stable_mounts(long[:4]) == long[:4]
    sparse = [sample(1000), sample(13000, mount="selfie", mount_confidence=.75), sample(24000)]
    assert viewpoint.stable_mounts(sparse) == sparse


def test_quick_return_to_trusted_placement_and_legacy_gap():
    rows = [sample(1000), sample(3000, mount="selfie"), sample(5000)]
    assert viewpoint.stable_mounts(rows)[1]["mount"] == "chest"
    rows[1] = dict(t=3000)
    assert viewpoint.stable_mounts(rows) == rows
