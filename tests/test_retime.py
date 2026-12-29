"""Clock, rhythmic sync and playback proofs on generated footage."""
import wave

import numpy as np
from PIL import Image
import pytest

from sisucutai import audio, feedback, film, finish, inventory, moments, music, retime, soundtrack
from sisucutai.core import Catalog, Config, ROOT, ScoutError, load


def source(kind="flat"):
    a = dict(asset_id="a",creation_time=None,kind=kind,mapping=dict(verified=True),range=[0,10000],
             nominal_rate="30/1",audio=True)
    return dict(id="m",assets=dict(a=a))


def script(**kw):
    return dict(manifest="m",cuts=[[1,1,2,"flat",[],"Action"]],**kw)


def test_integral_inverse_source_keys_and_feedback():
    ramp = [[0,1],[.5,.5],[1.5,.5],["end",1]]
    cfg = script(shot_speed={"s01":ramp})
    cfg["cuts"][0][3:5] = ["keys",[[0,0,0,110],[.5,20,0,90],["end",50,0,130]]]
    shot = film.compile_shots(source("x4"),cfg)[0]
    assert shot["source_out_ms"] == 2250 and shot["timeline_out_ms"] == 2000
    assert [k["offset_ms"] for k in film.steer(shot,False,[])] == [0,375,1250]
    for t in range(-100,2111,7):
        assert retime.output_ms(shot,retime.source_ms(shot,t)) == pytest.approx(t)
    span = feedback.locate(dict(shots=[shot]),"0:00.5-0:01.5")[0]
    assert (span["start_ms"],span["end_ms"]) == (1375,1875)


def test_event_in_ramp_slips_source_and_keeps_music_clock(monkeypatch):
    cfg = script(shot_speed=dict(s01=[[0,1],["end",.5]]),sync_events=dict(s01=dict(moment="jump",point="end")),
                 cues=[[0,10,"end",0,0]])
    grid = dict(beats=[10.,10.5,11.,11.5], downbeats=[10.5],sections=[dict(start_s=11.5)])
    event = dict(kind="jump",start_ms=1470,end_ms=1810)
    monkeypatch.setattr(moments,"events",lambda *_:[event])
    shot = film.compile_shots(source(),cfg,grid=grid)[0]
    assert shot["source_in_ms"] == 935
    assert shot["sync_event"]["timeline_ms"] == 1000
    assert shot["source_out_ms"] == 2435
    cfg["sync_events"]["s01"] = dict(source_ms=1810,to="section",offset_ms=-100)
    shot = film.compile_shots(source(),cfg,grid=grid)[0]
    assert shot["sync_event"]["timeline_ms"] == 1400
    assert shot["source_in_ms"]+retime.source_ms(shot,1400) == 1810
    cfg["sync_events"]["s01"] = dict(moment="jump",point="end",to="downbeat")
    monkeypatch.setattr(moments,"events",lambda *_:[event,event])
    with pytest.raises(ScoutError,match="one matching"):
        film.compile_shots(source(),cfg,grid=grid)
    cfg["sync_events"]["s01"] = dict(source_ms=1810,to="downbeat")
    with pytest.raises(ScoutError,match="No downbeat"):
        film.compile_shots(source(),cfg,grid=dict(grid,downbeats=[4,12,13]))


def test_cut_can_leave_the_pulse_then_return_to_it():
    cfg = script(cut_offsets_ms=dict(s02=200),music="score",cues=[[0,0,"end",0,0]])
    cfg["cuts"] = [[1,t,"2 beats","flat",[],"Turn"] for t in (0,3,6)]
    grid = dict(bpm=120,beats=np.arange(0,20,.5),beats_per_bar=4)
    shots = film.compile_shots(source(),music.fit(None,cfg,grid))
    assert [s["timeline_out_ms"] for s in shots] == [1200,2000,3000]
    assert shots[1]["cut_offset_ms"] == 200
    with pytest.raises(ScoutError):
        film.compile_shots(source(),music.fit(None,dict(cfg,cut_offsets_ms=dict(s02=-900)),grid))


def test_split_varispeed_sound_is_sample_accurate_and_subtitles_follow(monkeypatch):
    cfg = script(shot_speed=dict(s02=.5),audio_cuts_ms=dict(s02=-160,s03=100))
    cfg["cuts"] = [[1,t,1,"flat",[],""] for t in (0,3,5)]
    inv = source()
    shots = film.compile_shots(inv,cfg)
    soundtrack.plan(cfg,shots,inv["assets"],[],{})
    shot = shots[1]
    assert soundtrack.span(shot) == (2920,3550)
    pcm = np.zeros((630*48,2),np.float32)
    pcm[330*48,:] = 1
    out = retime.audio(pcm,shot)
    assert len(out) == 1260*48 and out[:,0].argmax() == 660*48
    monkeypatch.setattr(audio,"cached",lambda *_:dict(speech=[dict(start_ms=2960,end_ms=3250,text="Hi")]))
    cue = audio.timeline(None,inv,shots)[0]
    assert (cue["start_ms"],cue["end_ms"]) == (920,1500)
    muted = finish.camera_audio(None,inv["assets"]["a"],2920,3550,False,dict(mute=True),{},shot=shot)
    assert len(muted) == len(out) and not muted.any()


@pytest.mark.parametrize("bad", [
    dict(shot_speed=dict(s01=0)), dict(shot_speed=dict(s01=True)), dict(shot_speed=dict(s01=5)),
    dict(shot_speed=dict(s02=.5)),dict(shot_speed=dict(s01=[[0,1],[1,.5]])),
    dict(shot_speed=dict(s01=[[0,.5],[0,.3],["end",1]])),dict(frame_sampling=dict(s01="motion")),
    dict(flat_zooms=dict(s01=[[0,1,0,0],["end",1.3,1.1,.5]])),dict(cut_offsets_ms=dict(s01=10))])
def test_bad_keys_and_rates(bad):
    with pytest.raises(ScoutError):
        film.compile_shots(source(),script(**bad))


def test_only_allow_repeats_that_fit_slow_frame_cadence():
    shots = film.compile_shots(source(),script(shot_speed=dict(s01=.25)))
    assert not finish.unexpected_freezes(shots,[1,2,3,5,6,7])
    assert finish.unexpected_freezes(shots,[1,2,3,4])
    assert finish.unexpected_freezes(film.compile_shots(source(),script()),[1,2])


@pytest.fixture
def cfg(tmp_path):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"work"
    cfg.root.mkdir()
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    return cfg


@pytest.mark.parametrize("mode",["frames","blend","motion"])
def test_frame_sampling_and_timed_brightness_change(cfg,mode):
    shot = film.compile_shots(source(),script(shot_speed=dict(s01=[[0,1],["end",.5]]),
                                            frame_sampling=dict(s01=mode)))[0]
    chain = retime.playback_filter(shot)
    raw = cfg.ff("-f","lavfi","-i","color=black:s=128x80:r=30:d=1.5,drawbox=color=white:t=fill:enable='gte(t,0.875)'",
                 "-vf",chain,"-pix_fmt","gray","-f","rawvideo","-")
    frames = np.frombuffer(raw,np.uint8).reshape(-1,80,128)
    assert len(frames) == 60
    assert abs(np.argmax(frames.mean((1,2)) > 130)-30) <= 1


def test_flat_zoom_follows_chosen_centre(cfg):
    shot = film.compile_shots(source(),script(flat_zooms=dict(s01=[[0,1,.5,.5],["end",2,.75,.5]])))[0]
    raw = cfg.ff("-f","lavfi","-i","color=black:s=320x180:r=30:d=2,drawbox=x=160:y=0:w=160:h=180:color=white:t=fill",
                 "-vf",retime.zoom_filter(shot,160,90),"-pix_fmt","gray","-f","rawvideo","-")
    frames = np.frombuffer(raw,np.uint8).reshape(-1,90,160)
    assert len(frames)==60 and 120 < frames[0].mean() < 135 and frames[-1].mean()>240


def test_stitched_slow_motion_sync_and_zoom_in_same_plan(cfg,tmp_path,monkeypatch):
    movie = tmp_path/"sphere.mp4"
    cfg.ff("-f","lavfi","-i","testsrc2=s=320x160:r=24:d=3","-c:v","libx264",movie)
    a = dict(inventory.inspect(cfg,movie),kind="equirect",asset_id="a",mapping={"verified":True},
             sha256="test",range=[0,3000],creation_time=None)
    inv = dict(id="m",assets=dict(a=a))
    cat = Catalog(cfg)
    try:
        cat.put("manifest","p",inv)
        monkeypatch.setattr(cat,"inventory",lambda _:inv)
        monkeypatch.setattr(music,"analyze",lambda *a,**kw:dict(beats=[.2,.7,1.2,1.7,2.2],
                                                               bpm=120,beats_per_bar=4,downbeats=[1.2]))
        monkeypatch.setitem(film.HD,"16:9",(160,90))
        guide = [[0,0,0,130],[.8,12,0,110],["end",34,0,140]]
        config = dict(manifest="m",aspect="16:9",music="song.wav",cues=[[0,.2,"end",0,0]],
                      shot_speed=dict(s01=.5),frame_sampling=dict(s01="blend"),
                      sync_events=dict(s01=dict(source_ms=1200,to="downbeat")),
                      cuts=[[1,.6,"1 bar","keys",guide,"Zoom on the accent"]])
        folder,data = film.plan(cat,"p",config,"e",1)
        shot = data["shots"][0]
        assert shot["source_in_ms"] == 700 and shot["source_out_ms"] == 1700
        assert shot["keyframes"][-1]["offset_ms"] == 1000
        check = film.preview(cat,data,folder)["checks"]
        assert check["rhythm"]["s01"]["sync_event"]["timeline_ms"] == 1000
        assert any(w["issue"]=="slow_motion_cadence" for w in check["warnings"])
        assert cfg.probe(film.clips(cat,data)[0])["streams"][0]["nb_frames"] == "60"
        monkeypatch.setattr(music,"analyze",lambda *a,**kw:pytest.fail("Replanned a frozen sync decision"))
        assert film.plan(cat,"p",config,"e",1)[1] == data
    finally:
        cat.db.close()


def test_end_to_end_ramp_at_60fps(cfg,tmp_path,monkeypatch):
    root = tmp_path/"sources"
    root.mkdir()
    cfg.ff("-f","lavfi","-i","testsrc2=s=320x180:r=60:d=7","-f","lavfi","-i","sine=frequency=440:duration=7",
           "-c:v","libx264","-c:a","aac",root/"example.mp4")
    cfg.ff("-f","lavfi","-i","sine=frequency=220:duration=6",cfg.root/"score.wav")
    cat = Catalog(cfg)
    try:
        cat.put("source","p",str(root))
        inv = inventory.scan(cat,"p",roots=[root])
        cat.put("manifest","p",inv)
        cfg1 = dict(manifest=inv["id"],aspect="16:9",name="A",title="B",title_time=[0,1],
                    credit="Song",license="Test",music="score.wav",music_db=[[0,-9]],natural_db=[[0,-2]],
                    cues=[[0,0,"end",.1,.1]],grade=[1,1],audio_review=True,
                    shot_speed=dict(s01=.5,s02=[[0,1],[.4,.5],[1,.5],["end",1.5]]),
                    flat_zooms=dict(s02=[[0,1,.5,.5],["end",1.5,.65,.4]]),
                    cut_offsets_ms=dict(s02=100),audio_cuts_ms=dict(s02=-100,s03=80),
                    cuts=[[1,t,1.6,"flat",[],"Test"] for t in (.4,2.4,4.4)])
        monkeypatch.setitem(film.SIZES,"16:9",(320,180))
        monkeypatch.setattr(finish,"lettering",lambda size,path,*_:Image.new("RGBA",size).save(path))
        folder,data = film.plan(cat,"p",cfg1,"e",1)
        preview = film.preview(cat,data,folder)
        assert preview["checks"]["rhythm"]["s02"]["cut_offset_ms"] == 100
        assert load(folder/"audio-review.json")["s02"]["source_range_ms"] == [2300,3620]
        finish.render(cat,data,folder)
        with wave.open(str(folder/"mix.wav")) as audio_file:
            assert audio_file.getnframes()==4800*48
        assert finish.qa(cat,data,folder)["frames"] == 144
    finally:
        cat.db.close()
