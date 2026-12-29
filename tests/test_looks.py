"""Projection selection, film colour continuity and private LUT snapshots."""
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from sisucutai import camera, equirect, film, finish, grading, inventory, looks
from sisucutai.core import Catalog, Config, ROOT, ScoutError, digest, publish


@pytest.fixture
def cfg(tmp_path):
    cfg = Config(ROOT/"settings.example.toml")
    cfg.root = tmp_path/"work with spaces"
    cfg.root.mkdir()
    return cfg


def cube(path):
    # Exchange red and blue. In .cube files red is the fastest axis.
    lines = ["# Test", 'TITLE "Swap"', "LUT_3D_SIZE 2", "DOMAIN_MIN 0 0 0", "DOMAIN_MAX 1 1 1"]
    for b in (0,1):
        for g in (0,1):
            for r in (0,1):
                lines.append(f"{b} {g} {r}")
    path.write_text("\n".join(lines)+"\n", encoding="utf-8")
    return path.name


@pytest.mark.parametrize("name,limit", camera.FOV_LIMITS.items())
def test_optics_and_native_bounds(name, limit):
    media = dict(path="input.insv",nominal_rate="24/1")
    for original in (False,True):
        keys = [dict(t=t,yaw=0,pitch=0,fov=limit) for t in (0,1)]
        spec = camera.shot_spec(media, keys, (640,360), original, projection=name)
        assert spec["projection"] == name
        keys[1]["fov"] += .1
        with pytest.raises(ScoutError, match=name):
            camera.shot_spec(media, keys, (640,360), original, projection=name)
    directions = equirect.rays((101,61),120,name)
    assert np.allclose(np.linalg.norm(directions,axis=-1),1,atol=1e-5)
    assert np.allclose(directions[30,50],[0,0,1])
    assert np.allclose(directions[:,0,0],-directions[:,-1,0])
    assert 58 < np.degrees(np.arccos(directions[30,-1,2])) < 60


def test_optical_geometry():
    rays = {name:equirect.rays((101,61),120,name) for name in camera.FOV_LIMITS}
    for i, a in enumerate(rays):
        for b in list(rays)[i+1:]:
            assert not np.allclose(rays[a],rays[b])
    flat = rays["rectilinear"]
    assert np.allclose(flat[0,:,1]/flat[0,:,2],flat[0,0,1]/flat[0,0,2])
    cylinder = rays["panini"]
    assert np.allclose(cylinder[:,10,0]/cylinder[:,10,2],cylinder[0,10,0]/cylinder[0,10,2])


def test_plan_and_cached_projection_variants(cfg,monkeypatch):
    cfg.nvidia = True
    cat = Catalog(cfg)
    try:
        a = dict(asset_id="a",kind="x4",sha256="test",creation_time=None,mapping=dict(verified=True),range=[0,4000])
        inv = dict(id="demo",assets={"a":a})
        monkeypatch.setattr(cat,"inventory",lambda _:inv)
        monkeypatch.setattr(cfg,"render_id",lambda kind:"mock")
        monkeypatch.setattr(cfg,"probe",lambda path:dict(streams=[dict(codec_type="video",duration="2")]))
        calls = []

        def native(cfg,a,cmd,path,keys,**kw):
            calls.append(kw["projection"])
            path.write_bytes(b"test")
            return {}

        monkeypatch.setattr(camera,"native",native)
        script = dict(aspect="16:9",manifest="demo",cuts=[[1,0,2,"keys",[[0,0,0,120],[2,20,0,120]],"Turn"]])
        for rev,name in enumerate((None,"panini","stereographic","fisheye","panini"),1):
            choice = dict(shot_projections=dict(s01=name)) if name else {}
            data = film.plan(cat,"p",dict(script,**choice),"test",rev)[1]
            film.clips(cat,data)
        assert calls == ["stereographic","panini","fisheye"]
        cfg.nvidia = False
        with pytest.raises(ScoutError,match="adapter"):
            film.plan(cat,"p",dict(script,shot_projections={"s01":"rectilinear"}),"test",6)
    finally:
        cat.db.close()


def test_projection_variants_validate_widths_before_render(cfg):
    shots = [dict(shot_id="s01",kind="equirect",keyframes=[dict(fov=170)]),dict(shot_id="s02",kind="flat")]
    for invalid in [dict(shot_projections=dict(s01="rectilinear")),dict(shot_projections=dict(s02="panini")),
                    dict(shot_projections=dict(s01="auto")),dict(compare_projections={"s01":{"panini":120}}),
                    dict(compare_projections={"s01":{"panini":160,"rectilinear":160}}),
                    dict(shot_projections=dict(s01="panini"),compare_fov=dict(s01=[145,185]))]:
        with pytest.raises(ScoutError):
            film.projection_choices(cfg,invalid,shots)
    film.projection_choices(cfg,dict(shot_projections=dict(s01="panini")),shots)
    assert shots[0]["projection"] == "panini"


def test_fixed_reference_does_not_follow_the_last_cut():
    base = dict(percentiles=[45,120,199],neutral_rgb=[176,180,185],chroma=15,black_pct=0,white_pct=0)
    warm = dict(base,percentiles=[45,130,205],neutral_rgb=[186,183,173],chroma=18)
    different = dict(base,percentiles=[10,28,125])
    # A snow cloud can have a similar median and highlights with very little contrast.
    whiteout = dict(base,percentiles=[135,150,185])
    assert grading.match(base,base) == ({},"comparable")
    assert grading.match(base,warm)[0]["temperature"] > 0
    assert grading.match(base,warm)[0]["exposure_ev"] > 0
    assert grading.match(warm,base)[0]["temperature"] < 0
    assert grading.match(base,different)[0] == {}
    assert grading.match(whiteout,base) == ({},"different_light")
    assert grading.match(base,whiteout) == ({},"different_light")
    stats = dict(s01=different,s02=base,s03=warm)
    assert grading.reference_shot(stats,"auto") == "s02"
    assert grading.reference_shot(stats,"s03") == "s03"
    with pytest.raises(ScoutError):
        grading.validate(dict(colour_reference="s05"),[dict(shot_id="s01")])


@pytest.mark.parametrize("value", [-1,1.3,True,float("nan")])
def test_bad_strength(cfg,value):
    name = cube(cfg.root/"swap.cube")
    with pytest.raises(ScoutError):
        looks.freeze(cfg,dict(script=dict(lut=dict(file=name,strength=value))),cfg.root)


def test_lut_rejects_bad_files(cfg,tmp_path):
    cube(tmp_path/"outside.cube")
    for name in ("../outside.cube","absent.cube","invalid.png"):
        with pytest.raises(ScoutError):
            looks.freeze(cfg,dict(script=dict(lut=dict(file=name))),cfg.root)
    for text in ("LUT_1D_SIZE 2", "LUT_3D_SIZE 2\n0 0 0", "LUT_3D_SIZE 2\n"+"nan 0 0\n"*8,
                 "LUT_3D_SIZE 200", "LUT_3D_SIZE A", "DOMAIN_MAX 2 2 2"):
        (cfg.root/"bad.cube").write_text(text)
        with pytest.raises(ScoutError):
            looks.freeze(cfg,dict(script=dict(lut=dict(file="bad.cube"))),cfg.root)


def test_cube_snapshot_and_strength(cfg):
    folder = cfg.root/"a test's revision"
    folder.mkdir()
    name = cube(cfg.root/"odd's [name].cube")
    data = dict(script=dict(lut=dict(file=name,strength=.25),grade=[1,1]))
    looks.freeze(cfg,data,folder)
    saved = folder/looks.SNAPSHOT
    assert np.allclose(looks.parse(saved.read_bytes())[1][1],[.75,0,.25])
    (cfg.root/name).write_text("replaced")
    assert "lut3d" in grading.film_filter(data,folder)
    saved.write_text("changed")
    with pytest.raises(ScoutError,match="snapshot"):
        grading.film_filter(data,folder)


def test_lut_assembly_keeps_artwork_ungraded(cfg,tmp_path,monkeypatch):
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    folder = cfg.root/"look's test"
    folder.mkdir()
    original = tmp_path/"source.mp4"
    cfg.ff("-f","lavfi","-i","color=red:s=320x180:r=30:d=3","-c:v","libx264",original)
    audio = folder/"mix.wav"
    finish.write_wave(audio,np.zeros((3*48000,2),np.float32))
    monkeypatch.setattr(film,"clips",lambda *a,**kw:[original])
    monkeypatch.setattr(film,"cache",lambda cfg:tmp_path)
    monkeypatch.setattr(finish,"mix",lambda *_:audio)
    monkeypatch.setattr(finish,"lettering",lambda size,path,*_:Image.new("RGBA",size,"red").save(path))
    script = dict(aspect="16:9",title="Test",name="Swap",title_time=[0,1],credit="Test",license="Test",
                  credit_time=[2,2.95],grade=[1,1],lut=dict(file=cube(cfg.root/"swap.cube")))
    shot = dict(shot_id="s01",source_in_ms=0,source_out_ms=3000,timeline_in_ms=0,timeline_out_ms=3000)
    data = dict(script=script,shots=[shot],edit="test",size=[320,180])
    looks.freeze(cfg,data,folder)
    proof = grading.proof(cfg,Image.new("RGB",(48,32),"red"),{},folder,grading.film_filter(data,folder))
    assert proof.getpixel((8,8))[2] > 220
    publish(folder/"preview.json",dict(plan=digest(data)))
    output = finish.render(SimpleNamespace(cfg=cfg),data,folder)["video"]
    for time,channel in [(.5,0),(1.6,2)]:
        raw = cfg.ff("-ss",time,"-i",output,"-frames:v",1,"-pix_fmt","rgb24","-f","rawvideo","-")
        assert np.frombuffer(raw,np.uint8).reshape(-1,3).mean(axis=0)[channel] > 220


def test_stitched_comparison_and_render_use_each_projection(cfg,tmp_path):
    if not cfg.tools["ffmpeg"] or not cfg.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    src = tmp_path/"world.mp4"
    cfg.ff("-f","lavfi","-i","testsrc2=s=320x160:r=25:d=0.4","-c:v","libx264",src)
    a = dict(inventory.inspect(cfg,src),kind="equirect",mapping={"verified":True})
    keys = [dict(t=t,yaw=0,pitch=10,fov=120) for t in (0,.4)]
    outputs = []
    for name in camera.FOV_LIMITS:
        path = tmp_path/(name+".mp4")
        camera.native(cfg,a,"reframe-clip",path,keys,size=(160,90),projection=name)
        raw = cfg.ff("-i",path,"-pix_fmt","rgb24","-f","rawvideo","-")
        assert len(raw) == 10*160*90*3
        outputs.append(raw)
    assert len(set(outputs)) == 4
