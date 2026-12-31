"""Object selection, soft mattes and optional Resolve layers without fetching a model."""
from collections import deque
from contextlib import contextmanager
from types import SimpleNamespace
import json

import numpy as np
from PIL import Image
import pytest

from sisucutai import cli, film, foreground, graphics, object_layers, sam_worker, timeline
from sisucutai.core import Config, ROOT, ScoutError, load, publish


@pytest.fixture
def scene(tmp_path, monkeypatch):
    cfg = SimpleNamespace(root=tmp_path, analysis_dir=lambda p: tmp_path/"analysis")
    size = (192, 108)
    monkeypatch.setitem(film.HD, "16:9", size)
    (tmp_path/"clip.mp4").touch()
    (tmp_path/"text.html").touch()
    jobs = []
    monkeypatch.setattr(graphics, "dependencies", lambda *a: ("node", tmp_path, "chrome"))
    monkeypatch.setattr(foreground.runtime, "locations", lambda root: (root, root/"text.html"))
    monkeypatch.setattr(foreground.runtime, "verify", lambda path: None)

    def capture(args, **kw):
        for i in range(3):
            Image.new("RGBA", size, (9, 8, 7, 126)).save(args[4]/f"{i:04d}.png")

    def worker(args, cwd, **kw):
        job = load(cwd/"job.json")
        jobs.append(job)
        first = min(map(int, job["boxes"]))
        count = job["frames"]-first
        raw = np.full((count, 256, 256), -5, dtype="<f2")
        left = job.get("points", {}).get(str(first), [[100]])[0][0] < 500
        raw[:, 40:210, 30:150 if left else 230] = 5
        if not left:
            raw[:, :, :110] = -5
        raw.tofile(cwd/"scores.bin")
        publish(cwd/"result.json", dict(device="cpu", error=None, presence=[.99, .6, .99][:count],
                                        windows=[[0, 0, 1, 1]]*count))

    @contextmanager
    def video(path):
        yield SimpleNamespace(read=lambda: (True, np.full((108, 192, 3), (10, 20, 100), np.uint8)))

    monkeypatch.setattr(graphics, "run", capture)
    monkeypatch.setattr(foreground, "run", worker)
    monkeypatch.setattr(object_layers, "open_video", video)

    def render(recipe=None, html=None, **options):
        if recipe is not None:
            (tmp_path/"scene.json").write_text(json.dumps(recipe))
            options["objects"] = "scene.json"
        return graphics.render(cfg, "trip", html, "16:9", 3, True, video="clip.mp4", **options)

    return cfg, render, jobs


def test_cutout_preserves_straight_alpha():
    rgb = Image.new("RGB", (2, 1), (255, 0, 80))
    alpha = Image.new("L", (2, 1))
    alpha.putpixel((1, 0), 64)
    layer = object_layers._cutout(rgb, alpha, {})
    assert layer.getpixel((0, 0)) == (0, 0, 0, 0)
    assert layer.getpixel((1, 0)) == (255, 0, 80, 64)


def test_select_from_shared_box_and_reuse(scene):
    cfg, render, jobs = scene
    args = cli.parser().parse_args(["graphics", "--project", "test", "--html", "text.html", "--frames", "3",
                                    "--aspect", "16:9", "--hd", "--track-video", "clip.mp4",
                                    "--mask-box", "0", "0", "0", "1000", "1000",
                                    "--mask-select", "rock", "200", "450", "--mask-select", "pack", "710", "450",
                                    "--mask-point", "0", "500", "100", "0"])

    def run():
        return cli.dispatch(SimpleNamespace(cfg=cfg, get=lambda *a: True), args)

    result = run()
    assert "split_layers" not in result and run()["reused"]
    assert jobs[0]["boxes"] == jobs[1]["boxes"]
    assert jobs[0]["points"]["0"] == [[200, 450, 1], [710, 450, 0], [500, 100, 0]]
    assert jobs[1]["points"]["0"] == [[710, 450, 1], [200, 450, 0], [500, 100, 0]]
    with Image.open(cfg.root/result["art"]/"0000.png") as im:
        assert [im.getpixel((x, 55))[3] for x in (4, 45, 96, 142)] == [126, 0, 0, 0]
    args.mask_presence = .8
    changed = run()
    assert changed["art"] != result["art"] and len(jobs) == 2
    assert changed["objects"]["rock"]["scores_reused"]
    with Image.open(cfg.root/changed["art"]/"0001.png") as im:
        assert im.getchannel("A").getextrema() == (0, 0)


def test_selections_and_named_layers(scene):
    cfg, render, jobs = scene
    scene_data = dict(boxes=[[0, 0, 0, 1000, 1000]], objects=[
        dict(id="rock", mask=dict(point=[[0, 230, 450, 1]])),
        dict(id="pack", mask=dict(point=[[0, 710, 450, 1]], threshold=.6))])
    basic = render(scene_data)
    with Image.open(cfg.root/basic["art"]/"0000.png") as im:
        assert im.getpixel((142, 55)) == (100, 20, 10, 255)
        assert im.getpixel((4, 55)) == (0, 0, 0, 0)
    layers = [dict(id="pair", objects=["rock", "pack"], combine="intersection"),
              dict(id="title", art="html", behind=["rock"]),
              dict(id="detail", objects=["rock", "pack"], combine="subtract", exposure=1)]
    result = render(dict(scene_data, layers=layers), "text.html", split_layers=True)
    assert len(jobs) == 2
    assert result["split_layers"] == ["pair", "title", "detail"]
    folder = cfg.root/result["art"]
    with Image.open(folder/"layers"/"000"/"0000.png") as im:
        assert [im.getpixel((x, 55))[3] for x in (45, 96, 142)] == [0, 255, 0]
    with Image.open(folder/"0000.png") as im:
        assert im.getpixel((45, 55)) == (200, 40, 20, 255)
        assert im.getpixel((96, 55)) == (100, 20, 10, 255)
        assert im.getpixel((142, 55)) == (9, 8, 7, 126)
    scene_data["objects"][0]["mask"]["point"][0][1] = 300
    render(scene_data)
    assert len(jobs) == 3


def test_missing_one_object_only_hides_affected_art(scene):
    cfg, render, jobs = scene
    objects = [dict(id="stones", boxes=[[0, 0, 0, 1000, 1000]]),
               dict(id="pack", boxes=[[1, 0, 0, 1000, 1000]], mask=dict(point=[[1, 710, 450, 1]]))]
    hidden = render(dict(objects=objects), "text.html")
    with Image.open(cfg.root/hidden["art"]/"0000.png") as im:
        assert im.getchannel("A").getextrema() == (0, 0)
    objects[1]["mask"]["on_lost"] = "show"
    shown = render(dict(objects=objects), "text.html")
    with Image.open(cfg.root/shown["art"]/"0000.png") as im:
        assert im.getpixel((45, 55))[3] == 0 and im.getpixel((142, 55))[3] == 126
    assert len(jobs) == 2 and shown["objects"]["pack"]["first_missing"] == 0
    objects[1]["mask"]["on_lost"] = "error"
    with pytest.raises(ScoutError, match="pack.*frame 0"):
        render(dict(objects=objects), "text.html")
    assert not list((cfg.root/"analysis"/"graphics").glob("*.partial"))


@pytest.mark.parametrize("points", [
    [["rock", "850", "400"]], [["rock", "200", "400"], ["other", "200", "400"]],
    [["../../bad", "220", "400"]], [["rock", "a", "200"]]])
def test_bad_shared_points(scene, points):
    cfg, render, jobs = scene
    with pytest.raises(ScoutError):
        render(mask_options=dict(box=[[0, 100, 100, 800, 900]], select=points))
    assert not jobs


def test_select_region_and_invert(scene):
    cfg, render, jobs = scene
    controls = dict(box=[[0, 0, 0, 1000, 1000]], select=[["ground","100","500"],["ground","200","600"]])
    result = render(mask_options=controls)
    assert len(jobs) == 1 and len(result["objects"]) == 1
    assert jobs[0]["points"]["0"] == [[100, 500, 1], [200, 600, 1]]
    data = dict(objects=[dict(id="ground", boxes=controls["box"])],
                layers=[dict(id="sky", objects=["ground"], invert=True, saturation=0, blur=2)])
    with Image.open(cfg.root/render(data)["art"]/"0000.png") as im:
        assert im.getpixel((45, 55))[3] == 0
        assert im.getpixel((4, 55))[3] == 255 and len(set(im.getpixel((4, 55))[:3])) == 1


def test_stack_previous_renders_without_inference(scene):
    cfg, render, jobs = scene
    source = render(dict(objects=[dict(id="ground", boxes=[[0, 0, 0, 1000, 1000]])]))
    Image.new("RGB", (192, 108), (0, 11, 0)).save(cfg.root/"plate.png")
    recipe = dict(layers=[dict(id="plate", art="plate.png"), dict(id="slope", art=source["art"])])
    publish(cfg.root/"stack.json", recipe)
    result = graphics.render(cfg, "trip", None, "16:9", 3, True, objects="stack.json", split_layers=True)
    assert len(jobs) == 1 and result["split_layers"] == ["plate", "slope"]
    with Image.open(cfg.root/result["art"]/"0000.png") as im:
        assert im.getpixel((4, 55)) == (0, 11, 0, 255)
        assert im.getpixel((45, 55)) == (100, 20, 10, 255)


def test_group_flag_separates_cache_and_same_id_guides_one_session(scene):
    cfg, render, jobs = scene
    controls = dict(box=[[0, 0, 0, 1000, 1000]], select=[["pair", "200", "400"], ["pair", "700", "450"]])
    render(mask_options=controls)
    render(mask_options=dict(controls, group=True))
    assert len(jobs) == 2 and "group" not in jobs[0] and jobs[1]["group"]
    assert jobs[1]["points"]["0"] == [[200, 400, 1], [700, 450, 1]]


def test_group_crop_keeps_two_disconnected_regions():
    scores = np.zeros((256, 256), np.float32)
    scores[70:180, 5:55] = scores[70:180, 210:249] = 1
    rect = (500, 500, 1024, 1024)
    def steer(group):
        return sam_worker.follow(scores, rect, (2048, 2048), .5, 0, .1,
                                 history=deque(maxlen=8), floor=(1024, 1024), padding=1.33, group=group)
    x, _, width, _ = steer(True)
    assert x+width*.1 <= 520 and x+width*.9 >= 1496
    assert steer(False) != steer(True)


@pytest.mark.parametrize("bad", [
    {}, {"objects": []}, {"objects": [dict(id="a", boxes=[[0, 1]])]},
    {"objects": [dict(id="../a")]}, {"objects": [dict(id="a"), dict(id="a")]},
    {"objects": [dict(id="a", mask=dict(point=[[0, 1, 2]]))]},
    {"objects": [dict(id="a", mask=dict(threshold="bad"))]},
    {"layers": [dict(id="x", objects=["missing"])]}, {"layers": [dict(id="x", objects=["a"], blur=-1)]},
    {"layers": [dict(id="x", art="../outside.png")]}, {"layers": [dict(id="x", art="html")]}])
def test_bad_input_before_inference(scene, bad):
    cfg, render, jobs = scene
    with pytest.raises(ScoutError):
        render(dict(boxes=[[0, 0, 0, 1000, 1000]], objects=[dict(id="a")]) | bad if bad else bad)
    assert not jobs


def test_resolve_keeps_named_layers_in_order(scene, tmp_path):
    cfg, render, jobs = scene
    conf = Config(ROOT/"settings.example.toml")
    conf.root = tmp_path
    if not conf.tools["ffmpeg"] or not conf.tools["ffprobe"]:
        pytest.skip("Needs FFmpeg and FFprobe")
    result = render(dict(objects=[dict(id="a"), dict(id="b", mask=dict(point=[[0, 710, 450, 1]]))],
                         boxes=[[0, 0, 0, 1000, 1000]]),
                    html="text.html", split_layers=True)
    work = tmp_path/"resolve"
    work.mkdir()
    Image.new("RGBA", (192, 108)).save(tmp_path/"credit.png")
    script = dict(aspect="16:9", title_art=result["art"], credit_art="credit.png", title_time=[.5, .6], credit_time=[1, 2])
    data = dict(script=script, shots=[dict(timeline_out_ms=2000)], size=[192, 108])
    tracks = timeline.graphics(conf, data, work, work, 60)
    assert [t["name"] for t in tracks] == ["Graphics / graphic", "Graphics / a", "Graphics / b", "Credits"]
    for row in tracks[:3]:
        assert [i["source_range"]["duration"]["value"] for i in row["children"]] == [15, 3, 42]
    assert len(list(work.glob("*.mov"))) == 4 and not (work/"title.mov").exists()
