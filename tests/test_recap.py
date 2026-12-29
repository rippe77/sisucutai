import numpy as np
import pytest
from PIL import Image

from sisucutai import recap
from sisucutai import film, inventory
from sisucutai.core import ScoutError


def test_burst_survives_blank_and_keeps_context():
    rows = [dict(t=100+i*200, motion=0, burst=10 if i == 71 else 0, db=None) for i in range(1200)]
    groups = recap.sample_groups(rows, 240000)
    assert len(groups) == 3
    assert {13500, 14300, 15100} <= set(groups[0])
    assert all(1 <= len(g) <= 12 and g == sorted(set(g)) for g in groups)


def test_projection_orientation():
    north = np.zeros((384, 384, 3), np.uint8)
    north[:150, 150:234] = (255, 0, 0)
    east = np.rot90(north, -1)
    sheet = np.asarray(recap.panels(north))
    assert tuple(sheet[90, 160]) == (255, 0, 0)
    assert tuple(np.asarray(recap.panels(east))[90, 480]) == (255, 0, 0)
    assert not sheet[270, 160].any()
    assert max(sheet.shape) <= 768


def test_luna_slot_alignment(monkeypatch):
    def bad(*args):
        return dict(items=[dict(slot=1), dict(slot=1)]), {}
    monkeypatch.setattr(recap.luna, "invoke", bad)
    with pytest.raises(ScoutError):
        recap.observe([Image.new("RGB", (10, 10))]*2, "flat")


def test_proxy_stamp_only_one_second_with_audio():
    a = dict(creation_time="2026-01-02T03:04:05Z", audio=True, duration_ms=15000)
    b = dict(a,creation_time="2026-01-02T03:04:06Z")
    assert inventory.compatible_clocks(a,b)
    assert not inventory.compatible_clocks(a,dict(b,audio=False))
    assert not inventory.compatible_clocks(a,dict(b,duration_ms=15500))
    assert not inventory.compatible_clocks(a,dict(b,creation_time="2026-01-02T03:04:07Z"))


def test_camera_path_and_edit_guards():
    a = dict(asset_id="A",creation_time="",kind="x4",mapping=dict(verified=True),range=[0,200000])
    inv = dict(id="M",assets={"A":a})
    cut = [1,2,5,"selfie",[],"Spray"]
    script = dict(manifest="M",cuts=[cut])
    shot = film.compile_shots(inv,script)[0]
    points = [[2100,176,-22,210],[6500,-176,-20,220]]
    for portrait in (False,True):
        keys = film.steer(shot,portrait,points)
        assert keys[0]["offset_ms"] == 0 and keys[-1]["offset_ms"]==5000
        assert all(abs(k["yaw"]) > 170 for k in keys)
        assert (keys[0]["fov"] < 130) == portrait
    with pytest.raises(ScoutError):
        film.compile_shots(inv,dict(script, cuts=[cut,cut]))
    with pytest.raises(ScoutError):
        film.compile_shots(inv,dict(script, cuts=[[1,0,181,"selfie",[],"Too long"]]))
    with pytest.raises(ScoutError):
        film.compile_shots(inv,dict(script, manifest="stale"))


def test_search_reuses_evidence_and_suppresses_nearby_hits():
    rows = [dict(t=t, cue="Snow plume", activity="downhill", mount="selfie",
                 value=score, spray=4, depth=2) for t,score in [(100,7),(200,10),(12300,6)]]
    batch = dict(items=rows,usage=dict(input_tokens=1024,output_tokens=52,cached_input_tokens=0))
    result = dict(ready=1,images=3,videos=[dict(asset_id="A",number=1,measurements=65,batches=[batch])])
    found = recap.search(result, "selfie snow")
    assert [r["t"] for r in found["items"]] == [200,12300]
    assert found["usage"]["input_tokens"] == 1024
    assert recap.search(result, "skinning")["items"] == []


def test_search_reserves_spray_bonus_for_powder_requests():
    rows = [dict(t=t, cue="Snow spray", activity="skiing", mount="selfie",
                 value=score, spray=amount, depth=amount, tags=["edge_turn"])
            for t,score,amount in [(100,8,1),(8200,7,4)]]
    batch = dict(items=rows,usage=dict(input_tokens=1,output_tokens=1,cached_input_tokens=0))
    result = dict(ready=1, images=2, videos=[
        dict(asset_id="A",number=1,measurements=65,batches=[batch])])
    assert recap.search(result, "edge turn")["items"][0]["t"] == 100
    assert recap.search(result, "snow spray")["items"][0]["t"] == 8200


def test_detail_covers_quiet_pole_reveal():
    from sisucutai import adaptive
    item = dict(t=5100, value=5, confidence=1, visibility=1, activity="standing")
    assert not adaptive.detail([item],0,16000)
    assert adaptive.detail([dict(item,tags=["elevated_pole"])],0,16000) == [
        4350,4600,4850,5350,5600,5850]


def test_uhd_plans_and_wide_ski_camera_preserve_old_revisions():
    points = [[0,172,-11,110],[2000,-175,-14,110]]
    shot = dict(source_in_ms=0,source_out_ms=2000,mode="route",guide=[])
    for aspect, expected in [("16:9",(3840,2160)),("9:16",(2160,3840))]:
        data = dict(script=dict(aspect=aspect),revision=5,size=list(film.SIZES[aspect]))
        assert film.output_size(data)==expected
        del data["size"]
        assert film.output_size(data)==tuple(n//2 for n in expected)
        keys = film.steer(shot,aspect=="9:16",points)
        for key in keys:
            assert key["pitch"] <= -30
            assert key["fov"] > (82 if aspect=="9:16" else 113)
            assert abs(key["yaw"])>=170


@pytest.mark.parametrize("rate,count", [("30000/1001",144), ("24/1",115)])
def test_native_frame_clock_keeps_linear_time_and_wide_angles(rate, count):
    from sisucutai import camera
    media = dict(path="input.insv", nominal_rate=rate)
    keys = [dict(t=10.4,yaw=177,pitch=-12,fov=216), dict(t=12.8,yaw=-178,pitch=-7,fov=202),
            dict(t=15.2,yaw=-165,pitch=-10,fov=192)]
    spec = camera.shot_spec(media, keys, (3840,2160), True)
    assert spec["duration_frames"] == count and spec["projection"] == "stereographic"
    assert [k["value"] for k in spec["yaw_deg"]] == [177,-178,-165]
    assert spec["source_time_s"][0]["value"] == 10.4
    assert all(k["ease"] == "linear" for k in spec["source_time_s"])
    assert abs(spec["source_time_s"][-1]["value"]-15.2) < .021
    assert spec["pitch_deg"][1]["ease"] == "smooth"
    assert spec["sound"] == "none" and spec["virtual_shutter_angle_deg"][0]["value"] == 0


def test_nvidia_native_requires_verified_hardware(tmp_path, monkeypatch):
    import json
    from sisucutai import camera
    from sisucutai.core import Codecs, Config, Renderer, ROOT, load
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path
    cfg.tools["reframe360"] = "mock"
    cfg.renderer = Renderer(shots=True, nvenc=True, nvdec=True)
    cfg.native_codecs = Codecs(True, True)
    path = tmp_path/"out.mp4"
    media = dict(path=tmp_path/"test.insv", nominal_rate="24/1")
    keys = [dict(t=t,yaw=1,pitch=2,fov=190) for t in (10,11)]
    facts = dict(rendered_from=str(media["path"]), encoder="h264_nvenc", decoder="nvdec",
                 validation=dict(valid=True), verification=dict(verified=True,frame_count=24,width=3840,height=2160))
    def fake(args, timeout):
        assert args[1:3] == ["clip","export"]
        assert args[4:8] == ["--decoder","nvdec","--encoder","nvenc"]
        assert load(args[3])["recording"] == str(media["path"])
        path.write_bytes(b"test")
        return json.dumps(facts)
    monkeypatch.setattr(camera, "run", fake)
    camera.x4_clip(cfg, media, path, keys, (3840,2160), True)
    for bad in [dict(decoder="software"), dict(encoder="libx264"), dict(verification=dict(verified=False))]:
        with pytest.raises(ScoutError), monkeypatch.context() as m:
            for name,value in bad.items():
                m.setitem(facts, name, value)
            camera.x4_clip(cfg, media, path, keys, (3840,2160), True)


def test_video_cache_changes_for_nvidia_and_build_updates(tmp_path, monkeypatch):
    from sisucutai.core import Codecs, Config, Renderer, ROOT
    cfg = Config(ROOT/"settings.example.toml")
    cfg.renderer = Renderer(shots=True, nvenc=True, nvdec=True)
    for tool in ("reframe360","ffmpeg"):
        binary = tmp_path/(tool+".exe")
        binary.write_bytes(b"first build")
        cfg.tools[tool] = str(binary)
    cfg.native_ffmpeg = cfg.tools["ffmpeg"]
    cfg.codecs = cfg.native_codecs = Codecs()
    assert cfg.decode_args() == [] and cfg.encode_args()[1] == "libx264"
    original = cfg.render_id("x4")
    cfg.codecs = cfg.native_codecs = Codecs(True, True)
    assert cfg.decode_args() == ["-hwaccel","cuda"]
    assert cfg.encode_args()[1] == "h264_nvenc"
    gpu = cfg.render_id("x4")
    assert gpu != original and cfg.render_id("x4") == gpu
    (tmp_path/"reframe360.exe").write_bytes(b"second build")
    assert gpu != cfg.render_id("x4")
    gpu = cfg.render_id("x4")
    (tmp_path/"ffmpeg.exe").write_bytes(b"updated codec build")
    assert gpu != cfg.render_id("x4")


def test_delayed_first_frame_is_kept_in_both_shapes(tmp_path,monkeypatch):
    """Reproduce the 33 ms leading offset found in a native render."""
    from sisucutai import finish
    from sisucutai.core import Catalog, Config, publish, digest
    cfg = Config()
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    cfg.root = tmp_path
    cat = Catalog(cfg)
    monkeypatch.setattr(film, "SIZES", {"16:9":(320,180),"9:16":(180,320)})
    monkeypatch.setattr(finish,"lettering",lambda size,path,*_: Image.new("RGBA",size).save(path))
    audio = tmp_path/"sound.wav"
    cfg.ff("-f","lavfi","-i","sine=440:r=48000:d=7","-ac",2,audio)
    monkeypatch.setattr(finish,"mix",lambda *_: audio)
    try:
        for aspect,(w,h) in film.SIZES.items():
            path = film.cache(cfg)/f"clip{w}.mp4"
            cfg.ff("-f","lavfi","-i",f"testsrc2=size={w}x{h}:rate=30:duration=5",
                   "-vf","setpts=PTS+1","-c:v","libx264","-fps_mode","passthrough",path)
            assert .03 < float(cfg.probe(path)["streams"][0]["start_time"]) < .04
            slow = film.cache(cfg)/f"slow{w}.mp4"
            cfg.ff("-f","lavfi","-i",f"testsrc2=size={w}x{h}:rate=24:duration=2",
                   "-c:v","libx264","-video_track_timescale",12288,slow)
            monkeypatch.setattr(film,"clips",lambda *args,**kwargs: [path,slow])
            script = dict(name="Test",title=["Test","2026"],credit="test",license="test",aspect=aspect,
                          title_time=[0,1.5])
            shot = dict(shot_id="s1",timeline_in_ms=0,timeline_out_ms=5000,source_in_ms=0,source_out_ms=5000)
            second = dict(shot_id="s2",timeline_in_ms=5000,timeline_out_ms=7000,source_in_ms=0,source_out_ms=2000)
            data = dict(script=script,shots=[shot,second],edit=f"test{w}")
            publish(tmp_path/"preview.json",dict(plan=digest(data)))
            finish.render(cat,data,tmp_path)
            stats = finish.qa(cat,data,tmp_path)
            assert stats["frames"]==210 and stats["audio_duration"]==7
            assert len(stats["repeated_frames"]) < 16
            publish(tmp_path/"qa.json", dict(stats, visual_review="checked", delivery="approved.mp4",
                                             human_approval="approved", frames=0))
            rerun = finish.qa(cat,data,tmp_path)
            assert rerun["frames"] == 210 and rerun["visual_review"] == "checked"
            assert rerun["delivery"] == "approved.mp4" and rerun["human_approval"] == "approved"
    finally:
        cat.db.close()



def test_negated_event_does_not_count_as_a_positive_search_hit():
    rows = [dict(t=t,cue=cue,activity="skiing",mount="selfie",value=6,spray=0,depth=0)
            for t,cue in [(100,"Clean turns. No fall is evident."),
                          (6200,"No obvious spray, but a fall without injury."),
                          (12100,"The shadow falls across the slope near the fall line."),
                          (19000,"A waterfall behind the trees.")]]
    batch = dict(items=rows,usage=dict(input_tokens=0,output_tokens=0,cached_input_tokens=0))
    result = dict(ready=1,images=2,videos=[
        dict(asset_id="A",number=1,measurements=65,batches=[batch])])
    assert [s["t"] for s in recap.search(result,"fall")["items"]] == [6200]
    assert [s["t"] for s in recap.search(result,"no fall")["items"]] == [100]
    assert not recap.search(result,"spray")["items"]
    assert rows[0]["cue"].endswith("No fall is evident.")
