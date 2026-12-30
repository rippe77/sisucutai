import numpy as np
from PIL import Image, ImageDraw
import pytest

from sisucutai import adaptive, audio, camera, cli, feedback, film, finish, follow, recap
from sisucutai.core import Catalog, Config, ROOT, ScoutError, load, publish, retain_review


@pytest.fixture
def project(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"data"
    cat = Catalog(cfg)
    a = dict(asset_id="flat-a", kind="flat", sha256="test", range=[0,8000], duration_ms=8000,
             width=640,height=360,sar="1:1",rotation=0,audio=True,creation_time=None)
    cat.put("source","p",str(tmp_path/"src"))
    cat.put("roots","p",[str(tmp_path/"src")])
    cat.put("manifest","p",dict(id="M",assets={"flat-a":a}))
    monkeypatch.setattr(cat,"check_media",lambda *args:None)
    try:
        yield cat,a
    finally:
        cat.db.close()


def test_ridge_card_keeps_the_other_end_of_the_frame_transparent(tmp_path, monkeypatch):
    from PIL import ImageFont, Image
    builtin = ImageFont.load_default(size=20)
    monkeypatch.setattr(ImageFont, "truetype", lambda *args: builtin)
    monkeypatch.setattr(type(builtin), "font_variant", lambda self, **kw: self)
    for size in [(960,540),(540,960)]:
        for closing in (False,True):
            output = tmp_path / "title.png"
            finish.ridge_card(size,output,["NORTH","RIDGE","APRIL"],closing)
            with Image.open(output) as image:
                alpha = np.asarray(image.getchannel("A"))
                assert image.size == size
                assert alpha[0 if closing else -1].max() == 0
                assert alpha.max() == 255


def test_credit_is_specific_to_track(tmp_path,monkeypatch):
    drawn = []
    monkeypatch.setattr(ImageDraw.ImageDraw,"text",lambda self,xy,text,**kw: drawn.append(text))
    from PIL import ImageFont
    font = ImageFont.load_default()
    monkeypatch.setattr(ImageFont,"truetype",lambda *args:font)
    finish.lettering((1080,1920),tmp_path/"a.png","New track",True)
    assert "".join(drawn) == "New track"
    drawn.clear()
    finish.lettering((1080,1920),tmp_path/"b.png","Another",True,"Original score")
    assert "".join(drawn) == "AnotherOriginal score"


@pytest.mark.parametrize("key",["video_sha256","delivery_sha256","draft_sha256"])
def test_preserve_review_and_archive_changed_video(tmp_path,key):
    path = tmp_path/"qa.json"
    old = {key:"same","delivery":"clip.mp4","notes":["review"],"human_approval":"accepted",
           "visual_review":"reviewed","frames":123}
    publish(path,old)
    report = dict(frames=124)
    retain_review(path,report,"same")
    assert report["frames"]==124 and report["visual_review"]=="reviewed"
    assert report["delivery"]=="clip.mp4" and report["human_approval"]=="accepted"
    other = {}
    retain_review(path,other,"changed")
    assert other=={} and load(next((tmp_path/"qa-history").glob("*.json")))==old


def test_general_sampling_quiet_and_burst():
    rows = [dict(t=i*200+100,burst=0,motion=0,db=-30) for i in range(360)]
    rows[64]["motion"] = 100
    times = adaptive.coarse(rows,0,72000,[dict(start_ms=27000,end_ms=27900)])
    assert 12900 in times and 27450 in times
    assert max(np.diff(times))<=4000 and times==sorted(set(times))
    items = [dict(t=t,confidence=.5,value=10,visibility=.3,activity="cooking") for t in times]
    samples = adaptive.detail(items,0,72000)
    assert 0<len(samples)<=24 and samples==sorted(set(samples))


def test_general_then_window_resumes_by_actual_frame(project,monkeypatch):
    cat,a = project
    cat.cfg.vision["astra_context"] = False
    monkeypatch.setattr(camera,"presentation",lambda *args:[[i,i] for i in range(0,8000,40)])
    monkeypatch.setattr(recap,"projected",lambda _,a,t:[Image.new("RGB",(32,24)) for i in t])
    monkeypatch.setattr(recap,"signals",lambda *args:[dict(t=i,db=None,motion=0,burst=0) for i in range(0,8000,200)])
    monkeypatch.setattr(adaptive.luna.Luna,"check",lambda self:None)
    calls = []
    def infer(images,kind,times,stage,thread,client,profile):
        assert kind=="flat" and 1<=len(images)<=12
        assert bool(thread) == bool(calls)
        calls.append(len(images))
        return dict(summary="Test",recording_summary="Video",usage=dict(input_tokens=2,output_tokens=3,
                    cached_input_tokens=0,thread_id="10000000-0000-4000-8000-000000000001"),
                    items=[dict(view="flat",box=[100,20,300,800],confidence=.8,visibility=.8,
                                value=9,depth=0,spray=0,mount="tripod",activity="repairing",
                                subject="blue helmet",cue="passes wrench",setting="shop",tags=["bike"])
                           for i in images])
    monkeypatch.setattr(adaptive,"observe",infer)
    first = adaptive.analyze(cat,"p")
    assert first["calls"]==2 and first["revision_checks"]==0 and first["general_ready"]==1 and first["legacy_ready"]==0
    evidence = next((cat.cfg.root/"projects"/"p"/"recap-frames").glob("*.jpg"))
    other_cache = cat.cfg.root/"projects"/"other"/"recap-frames"
    other_cache.mkdir(parents=True)
    evidence.rename(other_cache/evidence.name)
    assert adaptive.analyze(cat,"p")["calls"]==0
    assert evidence.is_file() and (other_cache/evidence.name).is_file()
    assert "Preview unavailable" not in (cat.cfg.root/"projects"/"p"/"conversation.html").read_text(encoding="utf-8")
    assert adaptive.analyze(cat,"p",asset="flat-a",start=0,end=6000)["calls"]>0
    assert adaptive.analyze(cat,"p",asset="flat-a",start=0,end=6000)["calls"]==0
    results = adaptive.items(cat,a)
    assert len(set(s["t"] for s in results))==len(results)==sum(calls)
    assert recap.search(recap.report(cat,"p"),"bike blue")["items"]
    # The first available frame in a narrow trim can follow the nearest out-of-range one.
    adaptive.analyze(cat,"p",asset="flat-a",start=1,end=41)
    assert 40 in {s["t"] for s in adaptive.items(cat,a)}
    with pytest.raises(ScoutError, match="No frame"):
        adaptive.analyze(cat,"p",asset="flat-a",start=1,end=40)
    with pytest.raises(ScoutError):
        adaptive.analyze(cat,"p",asset="flat-a",start=-10,end=100)
    assert not (cat.cfg.root/"projects"/"p"/"recap.html").exists()


def test_bounded_follow_reacquires_texture_in_both_directions():
    texture = np.random.default_rng(42).integers(0,255,(25,20),dtype=np.uint8)
    frames = []
    for i in range(17):
        frame = np.zeros((100,200),np.uint8)
        if i not in (7,8,9):
            frame[25:50,30+i*3:50+i*3] = texture
        frames.append((100*i,frame))
    seeds = [dict(t=400,box=[210,250,310,500],view="flat",confidence=1)]
    points = list(follow.follow(frames,seeds))
    assert points[0][0]==0 and points[-1][0]==1600
    assert all(t not in (700,800,900) and abs(x-(40+.03*t))<2 for t,x,*rest in points)


def test_tracking_camera_handles_yaw_wrap_and_composition():
    observations = [[0,173,-12,25,.95],[200,178,-11,28,.8],[400,-179,-10,28,.94],[600,-172,-9,32,.8]]
    times = np.arange(0,601,100)
    keys,info = follow.spherical(observations,times,True,False)
    assert all(abs(k["yaw"])>160 for k in keys)
    assert info["composition"] in info["scores"] and len(info["scores"])==3
    assert max(map(abs,camera.yaw_steps(dict(keyframes=keys)))) <= 10.51
    assert keys[0]["offset_ms"]==0 and keys[-1]["offset_ms"]==600


def test_flat_crop_filter_and_fallback(project,tmp_path):
    cat,a = project
    rows = [[t,200+t/6,180,60,120,.95] for t in range(0,1001,100)]
    path = follow.flat(a,rows,np.arange(0,1001,100),True)
    assert path["centers"][0][1] < path["centers"][-1][1]
    assert follow.flat(a,[[0,320,180,600,340,.95]],np.array([0,500]),True)=="fit"
    if cat.cfg.tools["ffmpeg"]:
        cat.cfg.ff("-f","lavfi","-i","testsrc2=s=640x360:r=10:d=1","-vf",
                   follow.crop_filter(path)+"scale=180:320","-f","null","-")


def test_speech_trimming_ducking_and_srt(project,tmp_path):
    cat,a = project
    cue = dict(start_ms=200,end_ms=1000,text="one two",
               words=[dict(start_ms=200,end_ms=400,text="one"),dict(start_ms=500,end_ms=1000,text=" two")])
    cat.put("audio_result",audio.index_key(a),dict(speech=[cue]))
    shots = [dict(asset_id="flat-a",shot_id="s01",source_in_ms=450,source_out_ms=900,timeline_in_ms=1200)]
    cues = audio.timeline(cat,cat.inventory("p"),shots)
    assert cues==[dict(text="two",start_ms=1250,end_ms=1650,shot_id="s01")]
    music = np.ones((3000,2),np.float32)
    audio.duck(music,cues*2,12,1000)
    assert music[1400,0]==pytest.approx(10**(-12/20)) and music[0,0]==1 and music[-1,0]==1
    audio.subtitles(tmp_path,cues)
    assert "00:00:01,250 --> 00:00:01,650\ntwo" in (tmp_path/"subtitles.srt").read_text()
    with pytest.raises(ScoutError):
        audio.subtitles(tmp_path,[])


def test_audio_cache_silence_and_events(project,monkeypatch):
    cat,a = project
    def example(cfg,a,lo,hi):
        pcm = np.zeros(16*(hi-lo),np.float32)
        pcm[16000:17100] = .5
        return pcm
    monkeypatch.setattr(audio,"decode",example)
    assert audio.analyze(cat,"p",mode="levels")["analyzed"]==1
    assert audio.analyze(cat,"p",mode="levels")["analyzed"]==0
    assert audio.search(cat,"p",query="sudden")["items"][0]["start_ms"]==1000
    a["audio"] = None
    cat.put("manifest","p",dict(id="M",assets={"flat-a":a}))
    assert audio.analyze(cat,"p")["recordings"][0]["state"]=="no_audio"


def test_feedback_ranges_and_project_isolation(project):
    cat,a = project
    def apply(*args):
        return feedback.command(cat,cli.parser().parse_args(["feedback","--project","p",*args]))
    script=dict(aspect="16:9",manifest="M",cuts=[[1,1,2,"flat",[],"People talking."]])
    folder,plan=film.plan(cat,"p",script,"movie",1)
    args = ["--edit","movie","--shot","s01","--revision","1"]
    apply("--action","keep",*args)
    assert not feedback.active(cat,"other")
    with pytest.raises(ScoutError,match="kept"):
        film.plan(cat,"p",dict(script,cuts=[[1,4,2,"flat",[],"Another shot."]]),"movie",2)
    apply("--action","reject",*args)
    assert feedback.adjust(feedback.active(cat,"p"),a["asset_id"],1000,[],1)[0] is None
    assert feedback.adjust(feedback.active(cat,"p"),a["asset_id"],3000,[],1)[0]==1
    with pytest.raises(ScoutError,match="rejected"):
        film.plan(cat,"p",script,"other",1)
    assert film.plan(cat,"p",script,"movie",1)[1]==plan
    assert load(folder/"plan.json")==plan
    apply("--action","clear",*args)
    apply("--action","prefer","--tag","cooking")
    assert feedback.adjust(feedback.active(cat,"p"),a["asset_id"],3000,["cooking"],.4)[0]>.4
    assert len(apply("--history")["items"])==4


def test_locked_shots_and_camera_feedback(project):
    cat,a = project
    shot = dict(shot_id="s01",asset_id="flat-a",source_in_ms=0,source_out_ms=1500,locked=True)
    before = shot.copy()
    decision = dict(id=1,action="wider",asset_id="flat-a",start_ms=0,end_ms=900,tag=None)
    feedback.constrain([decision],[shot],"film")
    assert shot==before
    with pytest.raises(ScoutError,match="rejected"):
        feedback.constrain([dict(decision,action="reject")],[shot],"film")
    shot["locked"]=False
    feedback.constrain([decision],[shot],"film")
    assert shot["feedback_ids"]==[1] and shot["framing_review"]
    feedback.constrain([], [shot],"film")
    assert "feedback_ids" not in shot and "framing_review" not in shot


def test_tracking_reuses_only_measurements_in_the_same_reference_frame(project, monkeypatch):
    cat, _ = project
    asset = dict(kind="x4", sha256="test", range=[0,8000])
    shot = dict(source_in_ms=500, source_out_ms=2000, mode="route")
    renders = []

    def native(cfg, a, cmd, path, keys, **options):
        renders.append(options["reference_frame"])
        path.touch()

    monkeypatch.setattr(camera, "native", native)
    monkeypatch.setattr(film.tracking, "measurements", lambda *args: [])
    monkeypatch.setattr(follow, "frames", lambda *args: [])
    monkeypatch.setattr(follow, "follow", lambda *args: [[500,80,80,12,12,1]])
    for frame in ("world", "fpv", "world", "fpv"):
        request = dict(shot, reference_frame=frame)
        film.measure(cat, asset, request)
        follow.measure(cat, asset, dict(request, mode="track"), [{"subject":"manual"}])
    assert renders == ["world", "world", "fpv", "fpv"]


def test_only_focal_subject_can_seed_tracking(project,monkeypatch):
    cat,a = project
    shot = dict(guide={"target":"blue jacket"},source_in_ms=0,source_out_ms=1300)
    seed = dict(t=200,subject="rider in red",visibility=.85,confidence=.73,view="flat",box=[100,20,500,700],
                cue="A second person in a blue jacket rides by",tags=["blue"])
    monkeypatch.setattr(adaptive,"items",lambda *args:[seed])
    with pytest.raises(ScoutError,match="No supported target"):
        follow.anchors(cat,a,shot)
    seed["subject"]="rider in a blue jacket"
    assert follow.anchors(cat,a,shot)==[seed]
    seed["framing_confidence"]=.1
    with pytest.raises(ScoutError,match="No supported target"):
        follow.anchors(cat,a,shot)
    seed.update(framing_confidence=.85, confidence=.1)
    assert follow.anchors(cat,a,shot)==[seed]
    seed["box"]=[0,0,1000,1000]
    with pytest.raises(ScoutError,match="No supported target"):
        follow.anchors(cat,a,shot)


def test_moving_flat_subject_is_centered_in_decoded_portrait(project,tmp_path):
    import cv2
    cat,a=project
    if not cat.cfg.tools["ffmpeg"] or not cat.cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    path = tmp_path/"moving.mp4"
    src = cv2.VideoWriter(str(path),cv2.VideoWriter_fourcc(*"mp4v"),12,(640,360))
    assert src.isOpened()
    patch = np.random.default_rng(42).integers(90,255,(90,64,3),dtype=np.uint8)
    for i in range(24):
        frame = np.zeros((360,640,3),np.uint8)
        frame[90:180,128+12*i:192+12*i] = patch
        src.write(frame)
    src.release()
    a.update(path=str(path),audio=False)
    cat.put("manifest","p",dict(id="M",assets={"flat-a":a}))
    script = dict(manifest="M",aspect="9:16",
                  cuts=[[1,0,2,"track",dict(view="flat",box=[200,250,300,500]),"Follow subject"]])
    folder,data = film.plan(cat,"p",script,"movie",1)
    assert isinstance(data["shots"][0]["framing"],dict)
    assert not film.preview(cat,data,folder)["review"]
    with follow.tracking.video(film.clips(cat,data)[0]) as cap:
        for i in [3,31,56]:
            cap.set(cv2.CAP_PROP_POS_FRAMES,i)
            ok,frame = cap.read()
            assert ok
            x = np.where(frame.mean(axis=2)>60)[1]
            assert len(x)>100 and .35 < x.mean()/frame.shape[1] < .65
