"""Resolve interchange checks with synthetic footage and a real audio/video mux."""
from pathlib import Path
import wave

import pytest

from sisucutai import cli, film, inventory, timeline
from sisucutai.core import Catalog, Config, ROOT, ScoutError, load, publish


def test_extend_holds_360_edges_and_keeps_source_keys_in_place():
    shot = dict(source_in_ms=500, source_out_ms=2000, timeline_in_ms=0, timeline_out_ms=2000,
                speed_curve=[[0,.5,0],[2000,1,1500]], audio_in_ms=450, audio_start_offset_ms=-100,
                keyframes=[dict(offset_ms=0,yaw=45), dict(offset_ms=1500,yaw=90)])
    padded, head, length, count = timeline.extend(shot, (0, 4000), 60, -3, 60)
    assert (head,length,count) == (30,60,150)
    assert padded["speed_curve"] == [[0,.5,0],[1000,.5,500],[3000,1,2000],[5000,1,4000]]
    assert [(k["offset_ms"],k["yaw"]) for k in padded["keyframes"]] == [
        (0,45),(500,45),(2000,90),(4000,90)]
    assert "audio_start_offset_ms" not in padded and "audio_in_ms" not in padded
    assert shot["keyframes"][0]["offset_ms"] == 0
    assert shot["speed_curve"][0][0] == 0


def test_boundaries_and_feedback():
    shot = dict(shot_id="s01",asset_id="a",source_in_ms=500,source_out_ms=1500)
    asset = dict(range=[0,4000])
    entry = dict(action="reject",asset_id="a",tag=None,start_ms=1700,end_ms=2300)
    assert timeline.available(shot,asset,[entry]) == (0,1700)
    with pytest.raises(ScoutError,match="rejected"):
        timeline.available(dict(shot,audio_out_ms=1750),asset,[entry])


def test_fractional_handles_shift_tracking_on_the_source_clock():
    shot = dict(source_in_ms=500,source_out_ms=2500,timeline_in_ms=0,timeline_out_ms=1000,
                speed_curve=[[0,2,0],[1000,2,2000]],framing=dict(centers=[[0,.4,.5],[2000,.6,.5]]))
    padded, head, length, count = timeline.extend(shot,(0,3000),15,0,30)
    assert (head,length,count) == (7,30,44)
    assert padded["framing"]["centers"][0][0] == 500-padded["source_in_ms"]
    assert shot["framing"]["centers"][0][0] == 0


@pytest.mark.parametrize("seconds", [-1, float("nan"), float("inf")])
def test_bad_handles(seconds):
    with pytest.raises(ScoutError, match="nonnegative"):
        timeline.export(None, "p", "e", 1, seconds)


def test_timeline(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"local työ"
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    root = tmp_path/"sources"
    root.mkdir()
    cfg.root.mkdir()
    cfg.ff("-f","lavfi","-i","testsrc2=s=320x180:r=60:d=6","-f","lavfi","-i","sine=frequency=440:duration=6",
           "-c:v","libx264","-c:a","aac",root/"example.mp4")
    cfg.ff("-f","lavfi","-i","sine=frequency=220:duration=4",cfg.root/"track.wav")
    cat = Catalog(cfg)
    try:
        cat.put("source","p",str(root))
        inv = inventory.scan(cat,"p",roots=[root])
        cat.put("manifest","p",inv)
        script = dict(manifest=inv["id"],aspect="16:9",name="A",music="track.wav",music_db=[[0,-9]],
                      natural_db=[[0,-2]],cues=[[0,0,"end",.1,.1]],shot_speed=dict(s02=.5),
                      flat_zooms=dict(s02=[[0,1,.5,.5],["end",1.3,.5,.5]]),
                      audio_cuts_ms=dict(s02=-100),cuts=[[1,.3,1.15,"flat",[],"One"],[1,5,1.15,"flat",[],"Two"]])
        monkeypatch.setitem(film.SIZES,"16:9",(320,180))
        monkeypatch.setitem(film.HD,"16:9",(960,540))
        folder, data = film.plan(cat,"p",script,"movie",1)
        args = cli.parser().parse_args(["export-timeline","--project","p","--edit","movie","--revision","1"])
        assert args.handles == 2
        with pytest.raises(ScoutError, match="preview"):
            cli.dispatch(cat,args)
        film.preview(cat,data,folder)
        original = (folder/"plan.json").read_bytes()
        assert not (cfg.root/"projects/p/exports").exists()
        for handles in [2,0]:
            args.handles = handles
            result = cli.dispatch(cat,args)
            path = Path(result["timeline"])
            picture, camera, music = load(path)["tracks"]["children"]
            assert result["frames"] == 69
            assert result["adjusted_handle_frames"] == (
                {"s01":dict(before=9,after=60), "s02":dict(before=60,after=25)} if handles
                else {"s02":dict(before=3,after=0)})
            assert [t["kind"] for t in (picture,camera,music)] == ["Video","Audio","Audio"]
            for track, lengths in zip((picture,camera,music), ([35,34],[32,37],[69])):
                assert [c["source_range"]["duration"]["value"] for c in track["children"]] == lengths
            assert [c["source_range"]["start_time"]["value"] for c in picture["children"]] == (
                [9,60] if handles else [0,3])
            assert camera["children"][1]["source_range"]["start_time"]["value"] == (57 if handles else 0)
            for i, count in enumerate([104,119] if handles else [35,37]):
                ref = picture["children"][i]["media_references"]["DEFAULT_MEDIA"]
                mp4 = path.parent/f"s0{i+1}.mp4"
                assert ref["target_url"] == mp4.as_uri()
                assert ref["available_range"]["duration"]["value"] == count
                video, sound = cfg.probe(mp4)["streams"]
                assert video["codec_name"] == "h264" and int(video["nb_frames"]) == count
                assert sound["codec_name"] == "aac"
                cfg.ff("-i",mp4,"-f","null","-")
            with wave.open(str(path.parent/"music.wav")) as audio:
                assert audio.getnframes() == 69*1600
            if handles:
                first = path
            else:
                assert first != path and first.exists()
        assert original == (folder/"plan.json").read_bytes()
        assert not (folder/"movie.mp4").exists()
        def fail_mux(*args):
            raise ScoutError("TOOL_ERROR", "Test interruption")

        monkeypatch.setattr(timeline, "mp4", fail_mux)
        with pytest.raises(ScoutError, match="interruption"):
            cli.dispatch(cat,args)
        assert set(path.parent.parent.iterdir()) == {first.parent,path.parent}
        publish(folder/"preview.json",dict(plan="stale"))
        with pytest.raises(ScoutError, match="preview"):
            cli.dispatch(cat,args)
    finally:
        cat.db.close()
