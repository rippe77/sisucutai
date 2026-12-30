"""Camera, SDR grade and audio regression cases on local synthetic originals."""
from copy import deepcopy
import json
from pathlib import Path
import wave

import numpy as np
from PIL import Image
import pytest

from sisucutai import audio, camera, cutcheck, film, finish, follow, grading, inventory, soundtrack
from sisucutai.core import Catalog, Config, ROOT, ScoutError, load


@pytest.fixture
def cfg(tmp_path):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"work"
    cfg.root.mkdir()
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    return cfg


def test_natural_camera_preserves_aim_seam_and_overrides():
    points = [[0,178,-26,218],[1000,-179,-23,214],[2000,-175,-28,208]]
    s = dict(source_in_ms=0, source_out_ms=2000, guide=[], mode="selfie")
    old = film.steer(s, False, points)
    assert old[0]["fov"] > 200
    natural = dict(s, framing_style="natural")
    for portrait in (False, True):
        keys = film.steer(natural, portrait, points)
        assert all(abs(k["yaw"]) > 170 for k in keys)
        assert len({k["fov"] for k in keys}) == 1
        assert keys[0]["fov"] < old[0]["fov"]
        assert (keys[0]["fov"] < 125) == portrait
        assert all(k["pitch"] == -12 and k["fov"] == 224 for k in
                   film.steer(dict(natural, guide=[180,-12,224]), portrait, points))
    route = film.steer(dict(natural, mode="route"), False, points)
    assert route[0]["pitch"] <= -35 and route[0]["fov"] == 154


def test_fov_comparison_keeps_reviewed_camera(cfg, monkeypatch):
    cap = cfg.root/"sim.mp4"
    cfg.ff("-f","lavfi","-i","testsrc2=s=192x108:r=30:d=0.5","-c:v","libx264",cap)
    angles = [130,160,190,220]
    shot = dict(shot_id="s01", keyframes=[dict(fov=170,yaw=34),dict(fov=110,yaw=-40)])
    plan = dict(script=dict(aspect="16:9",compare_fov={"s01":angles}), shots=[shot])
    before = deepcopy(plan)

    def clips(cat, data):
        assert [[x["fov"] for x in s["keyframes"]] for s in data["shots"]] == [[a,a] for a in angles]
        assert all(s["keyframes"][1]["yaw"] == -40 for s in data["shots"])
        return [cap]*len(angles)

    monkeypatch.setattr(film, "clips", clips)
    out, = film.compare_angles(None, plan, cfg.root)
    assert Image.open(out).size == (4*416, 5*258)
    assert plan == before


def test_reference_frames_are_opt_in_and_native_only():
    shots = [dict(shot_id=f"s{i:02}", kind=kind, mode=mode) for i, (kind, mode) in enumerate(
        [("x4", "keys"), ("gopro_max", "route"), ("equirect", "keys"), ("flat", "flat")], 1)]
    before = deepcopy(shots)
    film.reference_frames({}, shots)
    assert shots == before
    for bad in [None, ["fpv"], {"s03": "fpv"}, {"s04": "camera"}, {"s05": "world"},
                {"s01": "helmet"}, {"s01": ["world"]}]:
        with pytest.raises(ScoutError):
            film.reference_frames({"shot_reference_frames": bad}, shots)
    for bad in [{"s01": ["fpv"]}, {"s01": ["fpv","fpv"]}, {"s01": ["world","bad"]},
                {"s02": ["fpv","camera"]}, {"s03": ["world","camera"]}]:
        with pytest.raises(ScoutError):
            film.reference_frames({"compare_reference_frames": bad}, shots)
    film.reference_frames({"shot_reference_frames": {"s01":"camera_heading", "s02":"fpv"}}, shots)
    assert [s.get("reference_frame") for s in shots] == ["camera_heading", "fpv", None, None]


def test_reference_frame_comparison_reuses_only_matching_clips(cfg, monkeypatch):
    cat = Catalog(cfg)
    try:
        asset = dict(asset_id="a", kind="x4", sha256="test", creation_time=None,
                     mapping=dict(verified=True), range=[0,4000])
        inv = dict(id="demo", assets={"a": asset})
        cat.put("manifest", "p", inv)
        monkeypatch.setattr(cat, "inventory", lambda p: inv)
        monkeypatch.setattr(cfg, "render_id", lambda kind: "mock")
        monkeypatch.setitem(film.SIZES, "16:9", (192,108))
        sample = cfg.root/"test.mp4"
        cfg.ff("-f", "lavfi", "-i", "testsrc2=s=192x108:r=30:d=1", "-c:v", "libx264", sample)
        calls = []

        def native(cfg, a, cmd, path, keys, **opts):
            calls.append((opts["reference_frame"], opts["original"]))
            path.write_bytes(sample.read_bytes())
            return dict(reference_frame=opts["reference_frame"])

        monkeypatch.setattr(camera, "native", native)
        script = dict(aspect="16:9", manifest="demo",
                      cuts=[[1,0,1,"keys",[[0,0,-12,120],[1,0,-12,120]],"Hold."]])
        folder, default = film.plan(cat, "p", script, "movie", 1)
        assert "reference_frame_previews" not in film.preview(cat, default, folder)["checks"]
        world, = film.clips(cat, default)
        assert calls == [("world", False)]
        modes = ["world", "fpv", "camera_heading"]
        script.update(shot_reference_frames={"s01":"fpv"}, compare_reference_frames={"s01":modes})
        folder, plan = film.plan(cat, "p", script, "movie", 2)
        before = deepcopy(plan)
        checks = film.preview(cat, plan, folder)["checks"]
        assert plan == before and checks["reference_frames"] == {"s01":"fpv"}
        comparison = checks["reference_frame_previews"]["s01"]
        assert Path(comparison["sheet"]).is_file()
        assert comparison["clips"]["world"] == str(world)
        assert len(set(comparison["clips"].values())) == 3
        assert calls == [(mode,False) for mode in modes]
        for data in (plan, default, plan):
            film.clips(cat, data, original=True)
        assert calls[3:] == [("fpv", True), ("world", True)]
    finally:
        cat.db.close()


def test_tracking_never_borrows_a_world_box_or_path_for_fpv():
    asset = dict(kind="x4", sha256="video")
    world = dict(mode="route", source_in_ms=0, source_out_ms=1200)
    assert film.path_for(asset, world) == film.path_for(asset, dict(world, reference_frame="world"))
    assert film.path_for(asset, world) != film.path_for(asset, dict(world, reference_frame="fpv"))
    shot = dict(world, mode="track", reference_frame="fpv", guide={"target":"rider"})
    with pytest.raises(ScoutError, match="world coordinates"):
        follow.anchors(None, asset, shot)
    shot["guide"] = {"view":"down", "box":[100,200,300,450]}
    assert follow.anchors(None, asset, shot)[0]["box"] == shot["guide"]["box"]


def test_frontal_review_warns_about_requested_wide_angles(monkeypatch):
    monkeypatch.setattr(cutcheck, "mounts", lambda *args: ["pole"])
    monkeypatch.setattr(film, "inventory_for_plan", lambda *args: {"assets": {}})
    monkeypatch.setattr(cutcheck.published, "reuse", lambda *args: [])
    s = dict(shot_id="s01", mode="keys", timeline_in_ms=0, timeline_out_ms=500,
             keyframes=[dict(yaw=0,fov=125,offset_ms=0),dict(yaw=0,fov=145,offset_ms=500)])
    data = dict(script=dict(aspect="9:16"), shots=[s], project="p", edit="e")
    report = cutcheck.summary(None, data)
    assert report["warnings"][0]["issue"] == "wide_angle"
    assert report["horizontal_fov"]["s01"] == dict(min_deg=125, max_deg=145)


def test_histogram_and_colour_proposal_preserve_dark_and_neutral_scenes():
    im = np.full((90,160,3), (194,198,215), np.uint8)
    im[:20] = 15
    stats = grading.measure([Image.fromarray(im)])
    assert sum(stats["histogram"]) == 90*160
    assert grading.suggest(stats)["temperature"] > 0
    assert grading.suggest(stats)["shadows"] > 0
    assert grading.suggest(grading.measure([Image.new("RGB",(80,45))])) == {}
    assert grading.suggest(stats, dict(stats, percentiles=[16,175,199]))["exposure_ev"] < 0


@pytest.mark.parametrize("spec", [dict(noise=1), dict(contrast=float("nan")), dict(exposure_ev=3),
                                   dict(saturation=True), dict(temperature="1,negate")])
def test_bad_grade_is_rejected(spec):
    with pytest.raises(ScoutError):
        grading.validate(dict(shot_grades=dict(s01=spec)), [dict(shot_id="s01")])


def split():
    return [dict(asset_id=k,shot_id=f"s{i+1:02d}",source_in_ms=500,source_out_ms=1500,
                 timeline_in_ms=1000*i,timeline_out_ms=1000*i+1000) for i,k in enumerate("abc")]


def test_j_and_l_cuts_move_sound_and_subtitles_together(monkeypatch):
    shots = split()
    assets = {k:dict(range=[0,2000], audio=True, name=k) for k in "abc"}
    soundtrack.plan(dict(audio_cuts_ms=dict(s02=-200,s03=300)), shots, assets, [], {})
    assert [soundtrack.span(s) for s in shots] == [(500,1300),(300,1800),(800,1500)]
    assert [s["timeline_in_ms"] for s in shots] == [0,1000,2000]
    speech = [dict(start_ms=310,end_ms=470,text="Lead"),dict(start_ms=1520,end_ms=1780,text="Tail")]
    monkeypatch.setattr(audio, "cached", lambda cat, a: dict(speech=speech if a["name"]=="b" else []))
    cues = audio.timeline(None, dict(assets=assets), shots)
    assert [(s["start_ms"],s["end_ms"]) for s in cues] == [(810,970),(2020,2280)]


@pytest.mark.parametrize("bad", [dict(audio_cuts_ms={"s01":1}),dict(audio_cuts_ms={"s02":501}),
                                 dict(audio_cuts_ms={"s02":500,"s03":-500}),dict(shot_audio={"s55":{}}),
                                 dict(shot_audio={"s01":dict(profile="broken")}),dict(target_lufs=-1),
                                 dict(shot_audio={"s01":dict(strength=-1)})])
def test_invalid_audio_controls(bad):
    with pytest.raises(ScoutError):
        soundtrack.plan(bad, split(), {k:dict(range=[0,2000]) for k in "abc"}, [], {})


def test_extended_sound_cannot_include_rejected_material():
    decisions = [dict(action="reject",asset_id="a",start_ms=1501,end_ms=1550,tag=None)]
    with pytest.raises(ScoutError, match="rejected"):
        soundtrack.plan(dict(audio_cuts_ms=dict(s02=200)), split(), {k:dict(range=[0,2000]) for k in "abc"},
                        decisions, {})


def test_noise_and_silence():
    samples = np.arange(8000)/8000
    low = soundtrack.noise(np.sin(2*np.pi*samples*60)*10000)
    assert low["possible_wind"] and low["low_energy_share"] > .95
    assert not soundtrack.noise(np.sin(2*np.pi*samples*920)*10000)["possible_wind"]
    assert soundtrack.noise(np.zeros(8000))["low_energy_share"] is None
    json.dumps(low)


@pytest.mark.parametrize("profile", ["natural","wind","speech","denoise"])
def test_profile_keeps_impulse_time_and_tail(cfg, profile):
    path = cfg.root/"pulse.wav"
    samples = np.zeros((96000,2),np.float32)
    samples[[34000,71900]] = .85
    finish.write_wave(path, samples)
    a = dict(audio=True, start_s=0,format_start=0,path=path,kind="flat")
    result = finish.sound(cfg, a, .5, 48000, controls=dict(profile=profile))
    assert result.shape == (48000,2)
    assert np.abs(result[:30000,0]).argmax() == 10000
    assert np.abs(result[30000:,0]).argmax()+30000 == 47900


def test_meter_and_safe_target(cfg):
    path = cfg.root/"level.wav"
    pcm = np.sin(np.arange(96000)[:,None]*2*np.pi*440/48000)*np.array([[.2,.2]])
    finish.settle(cfg, path, pcm, target=-19)
    stats = soundtrack.loudness(cfg, path)
    assert abs(stats["integrated_lufs"]+19) < .3
    assert stats["true_peak_dbtp"] < -1
    finish.write_wave(path, pcm*0)
    stats = soundtrack.loudness(cfg, path)
    assert stats["integrated_lufs"] is None and stats["true_peak_dbtp"] is None


def test_final_grade_is_frame_gated_and_split_audio_is_exact(cfg,tmp_path,monkeypatch):
    source = tmp_path/"media"
    source.mkdir()
    cfg.ff("-f","lavfi","-i","testsrc2=size=320x180:rate=30:duration=6,hue=s=0",
           "-f","lavfi","-i","sine=frequency=1100:sample_rate=48000:duration=6",
           "-c:v","libx264","-c:a","aac",source/"sample.mp4")
    cfg.ff("-f","lavfi","-i","sine=frequency=200:duration=5",cfg.root/"score.wav")
    cat = Catalog(cfg)
    try:
        cat.put("source","p",str(source))
        inv = inventory.scan(cat,"p",roots=[source])
        cat.put("manifest","p",inv)
        script = dict(manifest=inv["id"],aspect="16:9",name="Demo",title="Demo",title_time=[0,1.3],
                      credit="Song",license="Test",music="score.wav",music_db=[[0,-9]],natural_db=[[0,-2]],
                      cues=[[0,0,3.6,.1,.1]],grade=[1,1],audio_review=True,colour_review=True,
                      shot_grades=dict(s02=dict(temperature=1,contrast=1.02,shadows=.1,highlights=-.2,
                                               exposure_ev=.1,saturation=1.15,tint=.1)),
                      shot_audio=dict(s02=dict(profile="denoise",strength=.5,gain_db=1)), target_lufs=-18,
                      audio_cuts_ms=dict(s02=-150,s03=150),
                      cuts=[[1,t,1.2,"flat",[],"Test"] for t in (.4,2.4,4.4)])
        monkeypatch.setitem(film.SIZES, "16:9", (320,180))
        monkeypatch.setattr(finish, "lettering", lambda size,path,*_: Image.new("RGBA",size).save(path))
        folder, data = film.plan(cat, "p", script, "e", 1)
        preview = film.preview(cat,data,folder)
        assert Path(preview["checks"]["colour"]["sheets"][0]).exists()
        assert load(folder/"audio-review.json")["s02"]["source_range_ms"] == [2250,3750]
        with wave.open(str(folder/"audio-s02.wav")) as comparison:
            assert comparison.getnframes() == 3500*48
        assert not (folder/"audio-s01.wav").exists()
        assert load(folder/"colour.json")["s01"]["selected"] == {}
        done = finish.render(cat,data,folder)
        with wave.open(str(folder/"mix.wav")) as audio_file:
            assert audio_file.getnframes() == 3600*48
        assert load(folder/"sound.json")["sources"][1]["profile"] == "denoise"
        report = finish.qa(cat,data,folder)
        assert report["loudness"]["true_peak_dbtp"] <= -1
        raw = cfg.ff("-i",done["video"],"-an","-pix_fmt","rgb24","-f","rawvideo","-")
        rgb = np.frombuffer(raw,np.uint8).reshape(108,-1,3).mean(axis=1)
        warmth = rgb[:,0]-rgb[:,2]
        assert min(warmth[36:72]) > 8
        assert max(abs(warmth[[0,35,72,81]])) < 3
    finally:
        cat.db.close()
