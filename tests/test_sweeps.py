"""Exercise local camera motion cues with artificial projection panels."""
import math

import numpy as np
from PIL import Image, ImageDraw
import pytest

from sisucutai import sweeps, film, finish, recap
from sisucutai.core import Catalog, Config, ROOT, ScoutError


def projection(yaw, r=42, value=225):
    im = Image.new("RGB",(640,680),(value,)*3)
    x = 320+round(math.sin(math.radians(yaw))*r)
    y = 520-round(math.cos(math.radians(yaw))*r)
    ImageDraw.Draw(im).ellipse((x-6,y-9,x+6,y+9),fill=(34,50,73))
    return im


def test_foreground_accepts_a_small_target_away_from_the_axis():
    yaw,pitch = sweeps.foreground(projection(90),254)
    assert abs(yaw-90)<2 and -40<pitch<-28
    assert sweeps.foreground(projection(0,r=2),254) is None
    assert sweeps.foreground(projection(20,value=88),254) is None
    assert sweeps.foreground(Image.new("RGB",(640,360)),254) is None


def test_sweep_wraparound_height_change_and_gaps():
    points=[(0,125,-32),(3000,175,-28),(6000,-149,-17),(9000,-103,-12)]
    assert sweeps.intervals(points)[0]["estimated_arc_deg"] == 132
    assert not sweeps.intervals([(0,40,-24),(1000,100,-22),(12000,166,-27)])
    assert not sweeps.intervals([(0,40,-24),(3000,41,-22),(6000,40,-23)])
    lift = sweeps.intervals([(0,23,10),(2500,15,-5),(5000,10,-37)])
    assert "height_change_candidate" in lift[0]["tags"]


def test_cached_sweep_is_searchable_without_altering_observations(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path
    cat = Catalog(cfg)
    try:
        folder = tmp_path/"projects"/"p"/"recap-frames"
        folder.mkdir(parents=True)
        rows = []
        for i,yaw in enumerate([20,75,120]):
            t = i*3000
            rows.append(dict(t=t,activity="standing",mount="unknown",tags=["snow"],
                             value=6,spray=0,depth=0,cue="A person on a ridge."))
            projection(yaw).save(folder/f"test-{t}.jpg")
        batch = dict(key="test",items=rows,usage=dict(input_tokens=0,output_tokens=0,cached_input_tokens=0))
        v = dict(number=1,asset_id="x4-a",adaptive_complete=True,batches=[batch],measurements=0)
        data = dict(project="p",videos=[v],images=3,ready=1)
        sweeps.attach(cat,data,254,refresh=True)
        assert v.pop("sweeps")[0]["start_ms"] == 0
        rows.append(dict(rows[0],t=1200,activity="skiing"))
        assert sweeps.candidates(v,folder,254) == []
        rows.pop()
        monkeypatch.setattr(sweeps,"candidates",lambda *a: pytest.fail("unwanted image access"))
        sweeps.attach(cat,data,254)
        items=recap.search(data,"camera sweep")["items"]
        assert items[0]["sweep_candidate"]["end_ms"] == 6000
        assert rows[0]["tags"] == ["snow"] and "sweep_candidate" not in rows[0]
        v["corrections"]=[dict(t=3000,activity="skiing")]
        sweeps.attach(cat,data,254)
        assert "sweeps" not in v
        v.pop("corrections")
        sweeps.attach(cat,data,254)
        assert v["sweeps"]
        batch["key"]="other"
        sweeps.attach(cat,data,254)
        assert "sweeps" not in v
    finally:
        cat.db.close()


def test_manual_sweep_holds_angular_speed_between_keys(tmp_path,monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path
    cat=Catalog(cfg)
    try:
        asset=dict(asset_id="x4-a",creation_time=None,kind="x4",range=[0,8000],mapping={"verified":True})
        inv=dict(id="demo",assets={"x4-a":asset})
        monkeypatch.setattr(cat,"inventory",lambda project:inv)
        script=dict(aspect="16:9",manifest="demo",linear_shots=["s01"],
                    cuts=[[1,0,6,"keys",[[0,125,-32,130],[6,235,-14,105]],"Orbit."]])
        data=film.plan(cat,"p",script,"movie",1)[1]
        assert data["shots"][0]["ease"] == "linear"
        with pytest.raises(ScoutError,match="linear_shots"):
            film.plan(cat,"p",dict(script,linear_shots=["s10"]),"movie",2)
    finally:
        cat.db.close()


def test_wind_filter_is_optional_and_bounded():
    class Fake:
        def ff(self,*args):
            self.filter=args[args.index("-af")+1]
            return np.zeros((480,2),dtype=np.float32).tobytes()
    cfg=Fake()
    a=dict(audio=True,start_s=0,format_start=0,path="synthetic")
    finish.sound(cfg,a,0,480)
    assert "highpass=f=105" in cfg.filter
    finish.sound(cfg,a,0,480,True)
    assert "highpass=f=190" in cfg.filter
    with pytest.raises(ScoutError):
        finish.sound(cfg,a,0,480,"yes")


def test_lens_choice_survives_planning_preview_and_export(tmp_path, monkeypatch):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root, cfg.nvidia = tmp_path, True
    cat = Catalog(cfg)
    try:
        x4 = dict(asset_id="x4-a", kind="x4", creation_time=None, range=[0,8000],
                  mapping={"verified":True}, sha256="test")
        inv = dict(id="demo", assets={"x4-a":x4})
        monkeypatch.setattr(cat, "inventory", lambda p: inv)
        monkeypatch.setattr(cfg, "render_id", lambda kind: "fake")
        monkeypatch.setattr(cfg, "probe", lambda path: {"streams":[dict(codec_type="video",
                            width=3840,height=2160,duration="6.000")]})
        calls = []
        def native(cfg, a, cmd, path, keys, **kw):
            calls.append((kw["original"], kw["lens_profile"]))
            path.write_bytes(b"synthetic")
            return dict(lens_profile=kw["lens_profile"])
        monkeypatch.setattr(film.camera, "native", native)
        script = dict(aspect="16:9",manifest="demo",
                      cuts=[[1,0,6,"keys",[[0,125,-32,130],[6,235,-14,105]],"Orbit."]])
        for rev,profile in enumerate(["auto","bare","guard","nd","auto","bare"],1):
            script["lens_profiles"] = {"x4-a":profile} if rev!=1 else {}
            data = film.plan(cat, "p", script, "movie", rev)[1]
            assert data["shots"][0].get("lens_profile","auto") == profile
            for original in (False,True):
                film.clips(cat,data,original)
        assert calls == [(o,p) for p in ("auto","bare","guard","nd") for o in (False,True)]
        for bad in [{"x4-b":"bare"},{"x4-a":"wrong"},["auto"]]:
            with pytest.raises(ScoutError,match="lens_profiles"):
                film.plan(cat,"p",dict(script,lens_profiles=bad),"movie",7)
        cfg.nvidia=False
        with pytest.raises(ScoutError,match="adapter"):
            film.plan(cat,"p",script,"movie",8)
    finally:
        cat.db.close()


def test_explicit_optics_on_native_camera_specs():
    keys=[dict(t=t,yaw=1,pitch=2,fov=160) for t in (10,11)]
    media=dict(path="input.insv",nominal_rate="24/1")
    for original in [False,True]:
        spec=film.camera.shot_spec(media,keys,(1920,1080),original,lens_profile="bare")
        assert spec["lens_profile"]=="bare"
        assert film.camera.shot_spec(media,keys,(1920,1080),original)["lens_profile"]=="auto"
