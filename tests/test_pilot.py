import copy
import json
from pathlib import Path
import shutil

from PIL import Image
import numpy as np
import pytest

from sisucutai import assembly, camera, cli, evidence, inventory, plan, scout, vision
from sisucutai.core import Catalog, Codecs, Config, Renderer, ROOT, ScoutError, load, publish

BRIEF = ROOT/"briefs/powder-pilot-25.json"


def test_revision_publish_retries_transient_lock_only(tmp_path, monkeypatch):
    stage, dest = tmp_path/"stage", tmp_path/"v001"
    stage.mkdir()
    original = Path.rename
    attempts = []

    def flaky(path, target):
        attempts.append(path)
        if len(attempts) == 1:
            raise PermissionError
        return original(path, target)

    monkeypatch.setattr(Path, "rename", flaky)
    plan.publish_revision(stage, dest)
    assert dest.is_dir() and len(attempts) == 2
    stage.mkdir()
    with pytest.raises(ScoutError):
        plan.publish_revision(stage, dest)
    assert stage.is_dir() and dest.is_dir() and len(attempts) == 2


@pytest.fixture
def local(tmp_path):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.vision["backend"] = "mock"
    cfg.root = tmp_path/"data"
    cat = Catalog(cfg)
    source = tmp_path/"Camera clips ☃"
    source.mkdir()
    inventory.register(cat, "p", source)
    try:
        yield cat, source
    finally:
        cat.db.close()


def test_limits_and_midpoints():
    assets = {k: {"duration_ms": t} for k, t in zip("abc", [2000, 400000, 490000])}
    inventory.coverage(assets, {"a":[1000, 2000]})
    assert assets["b"]["range"] == [0,299500] and assets["c"]["range"] == [0,299500]
    with pytest.raises(ScoutError):
        inventory.coverage(assets, {"b":[0,390000], "c":[0,309000]})
    with pytest.raises(ScoutError):
        inventory.coverage(dict(assets, d=assets["a"]), {})
    assert scout.midpoints(1, 4138) == [1001, 3001, 4069]
    assert scout.midpoints(1000,1001) == [1000]


def test_text_hints_keep_raw_model_tags():
    profile = load(ROOT/"profiles/powder.json")
    obs = dict(vision.fixture(0, ["v3"]), tags=["skiing", "person", "snow"],
               evidence="A skier is kicking up snow, with trees in the background.")
    hit = scout.score(dict(t=1000, observation=obs), profile, [], 0)
    assert hit["components"]["protected"]
    assert hit["phrase_matches"] == {"snow_spray":"kicking up snow", "trees":"trees"}
    assert hit["model_tags"] == obs["tags"] and "snow_spray" not in obs["tags"]
    assert scout.evidence_cues("There is no snow spray. Possibly a group of skiers.", profile) == {}
    assert scout.evidence_cues("Snow sprays around the skier.", {}) == {}


def test_clock_wrap_and_camera_validation():
    example = load(ROOT/"examples/plan.example.json")
    shot = example["shots"][1]
    assert camera.recording_times(shot) == load(ROOT/"examples/recording-times.expected.json")["s2"]
    assert camera.yaw_steps(shot) == [9,9]
    assert 4500 in camera.offsets(shot) and max(camera.offsets(shot)) < 9000
    assets = {s["asset_id"]: dict(kind=s["kind"], range=[0,16000], mapping=dict(verified=True))
              for s in example["shots"]}
    items = [dict(s, start_ms=s["source_in_ms"], end_ms=s["source_out_ms"]) for s in example["shots"]]
    assert plan.validate(example, assets, items) == 25000
    for i, patch in [(1,dict(kind="flat")), (0,dict(keyframes=[])), (1,dict(keyframes=[])),
                     (0,dict(source_in_ms=-1)), (3,dict(timeline_in_ms=19999)),
                     (2,dict(framing=dict(mode="crop",rotation_applied=True,rect=[0,0,2,1], reviewed=True)))]:
        bad = copy.deepcopy(example)
        bad["shots"][i].update(patch)
        with pytest.raises(ScoutError):
            plan.validate(bad, assets, items)
    lock = copy.deepcopy(example)
    lock["shots"][0]["locked"] = True
    with pytest.raises(ScoutError):
        plan.validate(example, assets, items, lock)


def test_sphere_boundaries_and_swing_times():
    frames = [[ms, ix] for ix, ms in enumerate([99, 132, 165, 198, 231])]
    assert evidence.sphere_times(frames, 100, 230, [0, 65, 129]) == [132, 165, 198]
    shot = dict(shot_id="s2", source_in_ms=3000, source_out_ms=12000, timeline_in_ms=4000)
    fact = {"swings": [{"from": 2.98, "to": 3.5, "most_degrees_per_second": 120.0}]}
    issues = assembly.camera_warnings({"shots":[shot]}, [dict(shot_id="s2", facts=[fact,fact])])
    assert len(issues) == 1 and issues[0]["timeline_ms"] == 4000 and issues[0]["end_ms"] == 4500


def test_config_and_scope(local, monkeypatch, tmp_path):
    cat, source = local
    settings = tmp_path/"user.toml"
    settings.write_text("data_root = 'local store'\n", encoding="utf-8")
    monkeypatch.setenv("SISUCUTAI_CONFIG", str(settings))
    assert Config().root == tmp_path/"local store"
    assert Config(ROOT/"settings.example.toml").path != settings
    with pytest.raises(ScoutError):
        inventory.register(cat, "q", tmp_path)
    with pytest.raises(ScoutError):
        inventory.register(cat, "q", cat.cfg.root)
    with cat.job("p", "outer"):
        with pytest.raises(ScoutError, match="already running"):
            with cat.job("p", "inner"):
                pass


def test_alignment_rejects_drift(monkeypatch):
    x = np.random.default_rng(42).integers(-500, 500, 4000)
    assert inventory.correlate(x, np.roll(x, 32)) == 4
    assert inventory.correlate(np.zeros(4000), x) is None
    a = dict(range=[0,5000], audio=True, proxy=dict(audio=True,duration_ms=5000,nominal_rate="25/1"))
    monkeypatch.setattr(inventory, "pcm", lambda cfg, m, start, end: np.roll(x, 200 if m is a and start else 0))
    r = inventory.align(None, a)
    assert not r["verified"] and len(r["anchors"]) == 3 and r["drift_ms"] == 25


def test_silent_clock_needs_motion(local):
    cat, root = local
    cat.cfg.tools["reframe360"] = "injected"
    cat.cfg.renderer = Renderer(shots=True)
    proxy = root/"LRV_20260101_120000_01_007.lrv"
    original = root/"VID_20260101_120000_00_007.insv"
    video(cat.cfg, proxy, "320x160")
    shutil.copyfile(proxy,original)
    summary = inventory.scan(cat,"p")
    assert summary["asset_count"] == 1
    assert summary["x4_lens_question"]["asset_ids"] == [summary["coverage"][0]["asset_id"]]
    assert "x4_lens_question" not in inventory.scan(cat, "p")
    mapping = summary["coverage"][0]["mapping"]
    assert mapping["verified"] and mapping["method"] == "lens motion correlation"
    assert [r["lag_ms"] for r in mapping["anchors"]] == [0,0,0]
    cat.cfg.ff("-f","lavfi","-i","color=size=320x160:duration=4","-c:v","libx264",
               "-f","mp4","-y",proxy)
    assert inventory.scan(cat,"p")["asset_count"] == 0


def test_pairs_and_damage(local):
    cat, root = local
    original = root/"VID_20260101_120000_00_001.insv"
    assert inventory.pair_key(original) == inventory.pair_key(root/"LRV_20260101_120000_11_001.lrv")
    for p in (root/"LRV_20260101_120000_01_002.lrv", root/"LRV_20260101_120001_01_001.lrv",
              root/"cam2"/"LRV_20260101_120000_01_001.lrv"):
        assert inventory.pair_key(original) != inventory.pair_key(p)
    (root/"bad.mov").write_bytes(b"damaged")
    (root/"orphan.lrv").write_bytes(b"?")
    result = inventory.scan(cat, "p")
    assert result["asset_count"] == 0 and len(result["unresolved"]) == 2


def test_vision_contract(local, monkeypatch):
    import jsonschema
    cat, _ = local
    v = cat.cfg.vision
    v["endpoint"] = "http://example.org"
    with pytest.raises(ScoutError):
        vision.request(cat.cfg, "tags")
    v.update(backend="ollama", endpoint="http://127.0.0.1:11434")
    calls = []
    def reply(cfg, route, payload=None):
        if route == "tags":
            return {"models":[{"name":v["model"],"digest":"local-digest"}]}
        calls.append(payload)
        if len(calls) == 1:
            raise MemoryError
        obs = vision.fixture(0, ["flat"])
        if len(calls) == 2:
            obs["best_view"] = "other"
        return dict(message=dict(content=json.dumps(obs)))
    monkeypatch.setattr(vision, "request", reply)
    engine = vision.Vision(cat)
    obs, size = engine.observe("a", Image.new("RGB",(200,100)), {"flat":{}}, 100)
    assert obs["best_view"] == "flat" and size == (150,75)
    assert len(calls) == 3 and engine.retries == 2
    assert calls[-1]["format"]["properties"]["best_view"]["enum"] == ["flat"]
    assert engine.response_format(camera.VIEWS) == vision.SCHEMA
    assert engine.inference_key(["flat"]) != engine.inference_key(camera.VIEWS)
    assert not calls[-1]["stream"] and "{view_ids}" not in calls[-1]["messages"][0]["content"]
    with pytest.raises(jsonschema.ValidationError):
        vision.validate(dict(obs, confidence=1.5), ["flat"])
    monkeypatch.setattr(vision, "model", lambda cfg: None)
    assert engine.key == vision.Vision(cat).key
    v["backend"] = "mock"
    assert engine.key != vision.Vision(cat).key


def video(cfg, path, size, seconds=4, tone=False, pts=0):
    args = ["-f","lavfi","-i",f"testsrc2=size={size}:rate=25:duration={seconds}"]
    if tone:
        args += ["-f","lavfi","-i",f"anoisesrc=seed=42:amplitude=0.1:duration={seconds}", "-c:a","aac"]
    cfg.ff(*args, "-c:v", "libx264", "-threads", 2, "-preset","ultrafast", "-output_ts_offset", pts,
           "-f","mp4","-n",path)


def test_pilot_projection_answer_keeps_ranges_and_source(local):
    cat, root = local
    src = root/"panorama.mp4"
    video(cat.cfg, src, "320x160")
    video(cat.cfg, root/"ordinary.mp4", "320x180")
    cat.cfg.ff("-i", src, "-c:v", "copy", root/"other.mov")
    before = inventory.fingerprint(src)
    options = {src.name: {"range": [400, 1800]}}
    initial = inventory.scan(cat, "p", options)
    assert initial["asset_count"] == 3 and not initial["unresolved"]
    aid, = initial["mp4_projection_question"]["asset_ids"]
    args = cli.parser().parse_args(["scan", "--project", "p", "--projection", aid+"=equirect"])
    assert "mp4_projection_question" not in cli.dispatch(cat, args)
    result = inventory.scan(cat, "p")
    assert "mp4_projection_question" not in result
    sphere, = [a for a in result["coverage"] if a["kind"] == "equirect"]
    assert sphere["range"] == [400, 1800] and sphere["mapping"]["verified"]
    assert inventory.fingerprint(src) == before
    assert cat.get("scan_options", "p") == options
    assert inventory.scan(cat, "p", projections=[sphere["asset_id"]+"=auto"]) == initial


def test_offline_digest_and_escaped_review(local, monkeypatch):
    cat, root = local
    video(cat.cfg, root/"test.mp4","320x180")
    inventory.scan(cat,"p")
    cat.cfg.vision["backend"] = "ollama"
    monkeypatch.setattr(vision,"model",lambda cfg: "digest-one")
    monkeypatch.setattr(scout,"usage",lambda cfg: {})
    obs = dict(vision.fixture(0,["flat"]), evidence="<script>untrusted</script>")
    monkeypatch.setattr(vision,"request",lambda *args: dict(message=dict(content=json.dumps(obs))))
    assert scout.analyze(cat,"p")["vision_calls"] == 2
    monkeypatch.setattr(vision,"model",lambda cfg: None)
    assert scout.analyze(cat,"p")["cache_hits"] == 2
    assert scout.select(cat,"p","cache",BRIEF,False)["vision_calls"] == 0
    page = Path(evidence.review(cat,"p","cache")["report_path"]).read_text(encoding="utf-8")
    assert "&lt;script&gt;untrusted" in page and "<script>untrusted" not in page
    monkeypatch.setattr(vision,"model",lambda cfg: "digest-two")
    assert scout.analyze(cat,"p")["vision_calls"] == 2
    cat.cfg.vision["backend"] = "mock"
    with pytest.raises(ScoutError):
        scout.selection(cat,"p","cache")


def test_output_review_uses_decoded_pixels_and_separate_cache(local, monkeypatch):
    cat, _ = local
    cat.cfg.vision["backend"] = "ollama"
    monkeypatch.setattr(vision, "model", lambda cfg: "test-digest")
    obs = vision.fixture(0, ["flat"])
    monkeypatch.setattr(vision, "request", lambda *args: dict(message=dict(content=json.dumps(obs))))
    shots = [dict(shot_id="a", kind="flat", timeline_in_ms=0, timeline_out_ms=80),
             dict(shot_id="b", kind="x4", timeline_in_ms=80, timeline_out_ms=160)]
    saved = dict(basis="ollama", shots=shots)
    frames = np.zeros((4, 180, 320, 3), dtype=np.uint8)
    frames[2:] = 127
    result = assembly.output_observations(cat, saved, frames, [0, 1, 2, 3])
    assert result["vision_calls"] == result["cache_hits"] == 2
    assert [r["timeline_ms"] for r in result["frames"]] == [0, 40, 80, 120]
    assert [r["kind"] for r in result["frames"]] == ["flat", "flat", "x4", "x4"]
    assert not cat.db.execute("SELECT id FROM records WHERE category='observations'").fetchall()
    monkeypatch.setattr(vision, "model", lambda cfg: None)
    frames[3] = 255
    retry = assembly.output_observations(cat, saved, frames, [0, 1, 2, 3])
    assert retry["cache_hits"] == 3 and retry["failed_count"] == 1 and not retry["vision_calls"]
    assert retry["frames"][-1]["observation"] is None


@pytest.mark.parametrize("backend", ["software", "nvidia"])
def test_short_sound_and_vfr(local, tmp_path, backend):
    cat, root = local
    cfg = cat.cfg
    if backend == "software":
        cfg.codecs = Codecs()
    elif not cfg.codecs.nvenc:
        pytest.skip("Needs working NVIDIA encoding")
    path = root/"variable.mp4"
    cfg.ff("-f","lavfi","-i","testsrc2=size=320x180:rate=30:duration=3",
           "-f","lavfi","-i","sine=frequency=400:duration=1",
           "-vf",r"select=not(eq(mod(n\,10)\,8))","-fps_mode","vfr","-c:v","libx264",
           "-c:a","aac","-output_ts_offset",3,path)
    inventory.scan(cat,"p")
    a = next(iter(cat.inventory("p")["assets"].values()))
    times = camera.presentation(cat,a)
    assert len(set(np.diff([t[1] for t in times]))) > 1
    segment = tmp_path/"padded.mov"
    s = dict(source_in_ms=0,source_out_ms=3000, framing=camera.FIT)
    assembly.segment(cfg,a,s,segment,75,tmp_path)
    if backend == "nvidia":
        assert "h264_nvenc" in cfg.probe(segment)["streams"][0]["tags"]["encoder"]
    samples = inventory.pcm(cfg,inventory.inspect(cfg,segment),0,3000)
    assert np.abs(samples[:4000]).max() > 300 and np.abs(samples[-4000:]).max() == 0


def test_rotation_pts_rename_resume_and_refine(local, monkeypatch, tmp_path):
    cat, root = local
    cfg = cat.cfg
    cfg.tools["reframe360"] = None
    video(cfg, tmp_path/"original.mp4", "320x180", 6)
    phone = root/"phone rotated.mp4"
    cfg.ff("-display_rotation", 90, "-i", tmp_path/"original.mp4", "-c", "copy", "-output_ts_offset", 5, phone)
    shutil.copyfile(phone, root/"duplicate.mp4")
    result = inventory.scan(cat, "p")
    assert result["duplicates"] == 1 and result["asset_count"] == 1
    a = next(iter(cat.inventory("p")["assets"].values()))
    assert a["rotation"] in (90,270) and a["start_s"] == 5
    assert camera.presentation(cat, a)[0][0] == 0
    assert camera.flat_frame(cfg, a, a["start_pts"]).size == (180,320)
    assert camera.framing(a, camera.FIT)[1] == [438,0]
    with monkeypatch.context() as m:
        original = vision.Vision.observe
        def interrupt(engine, *args):
            if engine.calls:
                raise KeyboardInterrupt
            return original(engine, *args)
        m.setattr(vision.Vision, "observe", interrupt)
        with pytest.raises(KeyboardInterrupt):
            scout.analyze(cat, "p")
    assert scout.analyze(cat, "p")["cache_hits"] == 1
    phone.rename(root/"renamed.mp4")
    (root/"duplicate.mp4").rename(root/"z.mp4")
    assert inventory.scan(cat, "p")["coverage"][0]["asset_id"] == a["asset_id"]
    a = cat.inventory("p")["assets"][a["asset_id"]]
    assert Path(a["path"]).name == "renamed.mp4"
    assert scout.analyze(cat, "p")["vision_calls"] == 0
    assert scout.select(cat, "p","other",BRIEF,False)["vision_calls"] == 0
    refined = scout.select(cat, "p","test",BRIEF,True)
    assert 0 < sum(y-x for w in refined["windows"].values() for x,y in w) <= 600
    assert scout.select(cat, "p","test",BRIEF,True)["vision_calls"] == 0
    s = dict(source_in_ms=1200, source_out_ms=2200, framing=camera.FIT)
    segment = tmp_path/"segment.mov"
    assembly.segment(cfg, a, s, segment, 25, tmp_path)
    assert inventory.inspect(cfg, segment)["rotation"] == 0
    (root/"z.mp4").write_bytes(b"changed")
    assert inventory.scan(cat, "p")["unresolved"]


def fake_native(cfg, calls):
    """Exercise the same 0.6 preview protocol with a synthetic X4 proxy."""
    def invoke(args, timeout):
        tool, noun, verb, input_path = args[:4]
        assert tool == "injected"
        output = Path(args[args.index("-o")+1])
        frames = [int(f) for f in args[args.index("--frames")+1].split(",")] if "--frames" in args else []
        if (noun, verb) == ("recording", "inspect"):
            path = str(input_path)
            calls.append(("inspect-sphere", path))
            facts = dict(looked_at=path, shown_frames=frames, shown_at_s=[f/25 for f in frames])
        else:
            assert (noun,verb) == ("shot","preview")
            spec = load(input_path)
            path = spec["recording"]
            calls.append(("preview-reframe" if frames else "reframe-clip", path))
            facts = dict(rendered_from=path, validation=dict(valid=True), is_preview=True, source_quality="proxy")
        assert Path(path).suffix == ".lrv"
        if not frames:
            assert "--encoder" not in args and args[args.index("--color-grade")+1] == "rec709"
            video(cfg, output, "320x180", spec["duration_frames"]/25)
            return json.dumps(facts)
        count = len(frames)
        cols = 1
        while True:
            w = 1536 // cols // 2 * 2
            h = w*9//16//2*2 + 20
            rows = (count+cols-1)//cols
            if rows*h <= 1536:
                break
            cols += 1
        Image.new("RGB", (w*cols,h*rows), "green").save(output)
        return json.dumps(facts)
    return invoke


def test_mixed_draft_and_revision(local, tmp_path, monkeypatch):
    cat, root = local
    cfg = cat.cfg
    cfg.tools["reframe360"] = "injected"
    cfg.renderer = Renderer(shots=True)
    monkeypatch.setattr(cfg, "renderer_id", lambda kind: "mock-renderer")
    calls = []
    monkeypatch.setattr(camera, "run", fake_native(cfg, calls))
    video(cfg, root/"landscape.mp4","320x180", 10)
    video(cfg, root/"portrait.mov","180x320", 10)
    proxy = root/"LRV_20260101_120000_11_001.lrv"
    original = root/"VID_20260101_120000_00_001.insv"
    video(cfg, proxy, "320x160", 10, True)
    cfg.ff("-i",proxy,"-map","0:v","-map","0:v","-map","0:a","-vf","scale=160:160",
           "-c:v","libx264","-preset","ultrafast","-c:a","copy","-f","mp4",original)
    extra = root/"LRV_20260101_120000_01_001.lrv"
    shutil.copyfile(proxy,extra)
    assert "ambiguous" in inventory.scan(cat, "p")["unresolved"][0]["reason"]
    extra.rename(tmp_path/"extra.lrv")
    before = {p.name: inventory.fingerprint(p) for p in root.iterdir()}
    assert inventory.scan(cat, "p")["asset_count"] == 3
    assert scout.analyze(cat, "p")["failed_count"] == 0
    scout.select(cat, "p","mixed",BRIEF,False)
    data = scout.selection(cat,"p","mixed")
    inv = cat.inventory("p")
    chosen = []
    for c in data["items"]:
        if c["asset_id"] not in [s["asset_id"] for s in chosen]:
            chosen.append(c)
    # Order explicitly as landscape, X4, portrait.
    chosen.sort(key=lambda c: 1 if c["kind"]=="x4" else 0 if inv["assets"][c["asset_id"]]["width"]==320 else 2)
    shots = []
    cursor = 0
    for i,c in enumerate(chosen):
        length = (8000,9000,8000)[i]
        start = max(0,c["peak_ms"]-length//2)
        start = min(start,inv["assets"][c["asset_id"]]["duration_ms"]-length)
        s = dict(shot_id=f"s{i}", asset_id=c["asset_id"], candidate_id=c["candidate_id"], kind=c["kind"],
                 section="Test", reason="Mixed routing check.", source_in_ms=start, source_out_ms=start+length,
                 peak_ms=c["peak_ms"], timeline_in_ms=cursor, timeline_out_ms=cursor+length)
        cursor += length
        if c["kind"] == "flat":
            s["framing"] = camera.FIT
        else:
            s["keyframes"] = [dict(offset_ms=t, **camera.VIEWS["v1"]) for t in (0,length)]
        shots.append(s)
    proposal = tmp_path/"plan.json"
    publish(proposal, dict(schema_version=1, project_id="p",edit_id="mixed",brief_id="powder-pilot-25",
                           shots=shots,revision=1,base_revision=0))
    plan.save(cat, "p","mixed",proposal)
    saved, folder = plan.read(cat,"p","mixed",1)
    assert [s["kind"] for s in saved["shots"]] == ["flat","x4","flat"]
    evidence.preview(cat,"p",saved,folder)
    assembly.draft(cat,"p",saved,folder)
    qa = assembly.qa(cat,saved,folder)
    assert qa["duration_s"] == 25 and qa["video_frames"] == 625 and qa["technical"] == "pass"
    assert set(c[0] for c in calls) == {"inspect-sphere","preview-reframe","reframe-clip"}
    assert all(c[1] == str(proxy) for c in calls)
    assert sum(c[0]=="reframe-clip" for c in calls) == 1
    assert {p.name: inventory.fingerprint(p) for p in root.iterdir()} == before
    with pytest.raises(ScoutError, match="Stale"):
        plan.save(cat,"p","mixed",proposal)
    revised = copy.deepcopy(saved)
    revised.update(revision=2, base_revision=1)
    revised["shots"][2]["framing"] = dict(mode="crop",rotation_applied=True,rect=[0,.25,1,.5],reviewed=True)
    publish(proposal,revised)
    plan.save(cat,"p","mixed",proposal)
    second, folder2 = plan.read(cat,"p","mixed",2)
    evidence.preview(cat,"p",second,folder2)
    assert assembly.draft(cat,"p",second,folder2)["reused_shots"] == 2
    assert assembly.qa(cat,second,folder2)["technical"] == "pass"
    assert load(folder/"plan.json") == saved and folder2 != folder
