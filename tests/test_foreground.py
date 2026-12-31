"""Lightweight tests for the SAM boundary. No model downloads or hardware needed."""
from collections import deque
from types import SimpleNamespace

import numpy as np
from PIL import Image
import pytest

from sisucutai import film, foreground as fg, graphics, sam_worker
from sisucutai.core import ScoutError, load, publish


@pytest.mark.parametrize("name,bad", [("presence", .4), ("presence", 1), ("buffer", 0), ("min_size", 1023), ("resize", "other"), ("margin", .26), ("min_area", 1.1), ("padding", .5), ("follow", -1), ("follow", 1.1), ("expand", 25),
                                      ("expand", 1.5), ("feather", -1), ("threshold", 0), ("threshold", 1),
                                      ("softness", 9), ("smoothing", 1), ("device", "gpu"), ("on_lost", "bad")])
def test_bad_options(name, bad):
    with pytest.raises(ScoutError, match="--mask-"):
        fg.MaskOptions(**{name: bad})


def test_matte():
    raw = np.full((256, 256), -5, dtype=np.float32)
    assert fg.matte(raw, fg.MaskOptions()) is None
    raw[50:190, 70:180] = 5
    raw[120, 110] = -.1
    hard = fg.matte(raw, fg.MaskOptions(softness=0, feather=0))
    assert set(np.unique(hard)) == {0, 255}
    assert fg.matte(raw, fg.MaskOptions(expand=1)).sum() > hard.sum()
    assert fg.matte(raw, fg.MaskOptions(expand=-1)).sum() < hard.sum()
    assert fg.matte(raw, fg.MaskOptions(threshold=.4)).sum() > fg.matte(raw, fg.MaskOptions(threshold=.6)).sum()
    assert np.any(fg.matte(raw, fg.MaskOptions()) != hard)
    assert np.any(fg.matte(raw, fg.MaskOptions(smoothing=.3), hard) != fg.matte(raw, fg.MaskOptions()))
    raw[0, 0] = np.nan
    with pytest.raises(ScoutError):
        fg.matte(raw, fg.MaskOptions())


@pytest.mark.parametrize("size", [(1920, 1080), (1080, 1920)])
def test_moving_window_and_fixed_union(size):
    boxes = {0: [20, 200, 190, 410], 12: [820, 610, 1000, 900]}
    moving = fg.window(boxes, size, fg.MaskOptions())
    fixed = fg.window(boxes, size, fg.MaskOptions(follow=0))
    assert moving[0] <= .02 and .19 <= moving[2] < .82
    assert fixed[0] <= .02 and fixed[2] == 1 and fixed[1] <= .2 and fixed[3] >= .9
    assert fg.window(boxes, size, fg.MaskOptions(crop=[0, 100, 1000, 900])) == [0, .1, 1, .9]
    with pytest.raises(ScoutError, match="mask-crop"):
        fg.window(boxes, size, fg.MaskOptions(crop=[0, 0, 800, 900]))


def test_follow_ignores_jitter_and_partial_loss_and_limits_step():
    scores = np.zeros((256, 256), np.float32)

    def advance():
        return sam_worker.follow(scores, (100, 5, 100, 100), (300, 180), .5, 200, 0,
                                 history=deque(maxlen=8), floor=(80, 80), padding=1.33)[:2]

    assert advance() == (100, 5)
    scores[:10, 230:240] = 1
    assert advance() == (100, 5)
    scores[80:170, 90:170] = 1
    assert advance() == (100, 5)
    scores.fill(0)
    scores[:80, 190:] = 1
    assert advance() == (106, 0)
    assert sam_worker.recenter(100, 300, 290) == 200


def test_crop_translates_then_grows_and_holds_during_spray():
    scores = np.zeros((256, 256), np.float32)

    def advance(rect, min_area=200):
        return sam_worker.follow(scores, rect, (3840, 2160), .5, min_area, .1,
                                 history=deque(maxlen=8), floor=(900, 900), padding=1.33)

    start = (950, 400, 1000, 1000)
    scores[70:180, 90:236] = 1
    shifted = advance(start)
    assert shifted[0] > start[0] and shifted[2:] == start[2:]
    scores[5:251, 5:251] = 1
    grown = advance(shifted)
    assert grown[2] == grown[3] and grown[2] >= 1200
    scores.fill(0)
    scores[60:100, 10:60] = 1
    assert advance(grown, min_area=2001) == grown
    resumed = advance(grown, min_area=2000)
    assert resumed[0] < grown[0] and resumed[2] >= grown[2]
    assert advance((0, 0, 3840, 2160)) == (0, 0, 3840, 2160)


def test_crop_buffers_recent_extents_and_respects_pixel_floor():
    history = deque(maxlen=8)
    scores = np.zeros((256, 256), np.float32)

    def advance(rect):
        return sam_worker.follow(scores, rect, (3840, 2160), .5, 100, .1,
                                 history=history, floor=(1024, 1024), padding=1.33)

    original = (1000, 200, 1280, 1280)
    scores[28:228, 28:228] = 1
    rect = advance(original)
    scores.fill(0)
    scores[78:178, 78:178] = 1
    for _ in range(7):
        rect = advance(rect)
        assert rect == original
    rect = advance(rect)
    assert 1267 <= rect[2] < 1280
    scores.fill(0)
    assert advance(rect) == rect and not history
    scores[78:178, 78:178] = 1
    for _ in range(80):
        rect = advance(rect)
        assert min(rect[2:]) >= 1024
    assert rect[2] < 1060


def test_cache_key_inputs(tmp_path):
    path = tmp_path/"video.mp4"
    path.touch()

    def key(size=(1920, 1080), start=0, **kw):
        return fg.plan(path, start, 8, {0: [380, 125, 670, 620]}, size, fg.MaskOptions(**kw))[0]

    original = key()
    assert key((3840, 2160), feather=0, threshold=.3, smoothing=.5) == original
    assert len({original, key(start=1), key(padding=2), key(device="cpu"), key(follow=0),
                key(margin=.08), key(min_area=.4), key(resize="cubic"), key(min_size=1280)}) == 9
    path.write_bytes(b"changed")
    assert key() != original


def test_point_guidance_is_tied_to_boxes_and_invalidates_scores(tmp_path):
    video = tmp_path/"clip.mp4"
    video.touch()

    def plan(points):
        return fg.plan(video, 0, 3, {0: [200, 200, 700, 800]}, (1920, 1080), fg.MaskOptions(point=points))

    items = [[0, 360, 500, 1], [0, 220, 220, 0]]
    key, job = plan(items)
    assert job["points"] == {0: [[360, 500, 1], [220, 220, 0]]}
    assert key != plan(None)[0] and key != plan(items[:1])[0]
    for bad in ([1, 200, 200, 1], [0, 500, 500, -1], [0, 1000, 0, 1], [0, 360, 500, 0]):
        with pytest.raises(ScoutError, match="mask-point"):
            plan([*items, bad])


def test_sam_render_and_cache(tmp_path, monkeypatch):
    cfg = SimpleNamespace(root=tmp_path, analysis_dir=lambda project: tmp_path/"analysis")
    html = tmp_path/"text.html"
    html.touch()
    (tmp_path/"clip.mp4").touch()
    params = dict(video="clip.mp4")
    args = (cfg, "trip", "text.html", "16:9", 3)
    with pytest.raises(ScoutError, match="track-video"):
        graphics.render(*args, behind_person=True)
    with pytest.raises(ScoutError, match="behind-person"):
        graphics.render(*args, mask_options=dict(feather=0))
    monkeypatch.setattr(graphics, "dependencies", lambda *args: ("node", tmp_path, "chrome"))
    monkeypatch.setitem(film.HD, "16:9", (192, 108))

    def capture(args, **kw):
        for i in range(3):
            Image.new("RGBA", (192, 108), (9, 8, 7, 126)).save(args[4]/f"{i:04d}.png")

    monkeypatch.setattr(graphics, "run", capture)
    prompt = [[0, 360, 360, 640, 640]]
    def render(**options):
        return graphics.render(*args, hd=True, behind_person=True, mask_options=dict(box=prompt, **options), **params)

    with pytest.raises(ScoutError, match="runtime"):
        render()
    with pytest.raises(ScoutError, match="moving crop"):
        render(follow=0, min_area=.2)
    with pytest.raises(ScoutError, match="fixed"):
        render(crop=[0, 0, 1000, 1000], follow=.5)
    monkeypatch.setattr(fg.runtime, "locations", lambda root: (root, html))
    monkeypatch.setattr(fg.runtime, "verify", lambda path: None)
    jobs = []

    def worker(args, cwd, **kw):
        jobs.append(load(cwd/"job.json"))
        raw = np.full((3, 256, 256), -3, dtype="<f2")
        raw[::2, 50:200, 60:180] = 3
        raw.tofile(cwd/"scores.bin")
        publish(cwd/"result.json", dict(device="cpu", error=None, presence=[.99, .5, .76],
                                        windows=[[.25, 0, .75, 1], [.25, 0, .75, 1], [.5, 0, 1, 1]]))

    monkeypatch.setattr(fg, "run", worker)
    result = render()
    assert "tracking" not in result and render()["reused"]
    assert result["occlusion"]["visible"] == 2 and result["occlusion"]["first_missing"] == 1
    assert result["occlusion"]["options"]["resize"] == "area"
    assert result["occlusion"]["first_crop_contact"] is None
    assert not result["occlusion"]["scores_reused"] and result["occlusion"]["moving"]
    with Image.open(tmp_path/result["art"]/"0000.png") as im:
        assert im.getpixel((96, 54)) == (9, 8, 7, 0)
        assert im.getpixel((10, 54)) == (9, 8, 7, 126)
    with Image.open(tmp_path/result["art"]/"0001.png") as im:
        assert im.getchannel("A").getextrema() == (0, 0)
    with Image.open(tmp_path/result["art"]/"0002.png") as im:
        assert im.getpixel((144, 54))[3] == 0 and im.getpixel((96, 54))[3] == 126
    html.write_text("changed")
    changed = render(on_lost="show", threshold=.44)
    assert result["art"] != changed["art"] and changed["occlusion"]["scores_reused"]
    with Image.open(tmp_path/changed["art"]/"0001.png") as im:
        assert im.getchannel("A").getextrema() == (126, 126)
    with pytest.raises(ScoutError, match="frame 1"):
        render(on_lost="error")
    strict = render(presence=.9)
    assert strict["occlusion"]["visible"] == 1 and strict["occlusion"]["below_presence"] == 2
    assert len(jobs) == 1
    monkeypatch.setattr(graphics, "_track", lambda *args: [None, None, None])
    params["boxes"] = [[0, 410, 410, 550, 550]]
    assert render()["occlusion"]["scores_reused"]
    assert render(follow=0)["tracking"]["visible"] == 0
    assert len(jobs) == 2
    assert render(crop=[0, 0, 1000, 1000])["occlusion"]["options"]["resize"] == "area"
    assert render(crop=[0, 0, 1000, 1000], resize="cubic")["occlusion"]["options"]["resize"] == "cubic"


def test_cli_forwards_mask_controls(monkeypatch):
    from sisucutai import cli
    args = cli.parser().parse_args(["graphics", "--project", "test", "--html", "art.html", "--frames", "2",
                                    "--mask-buffer", "7", "--mask-min-size", "1200", "--mask-resize", "cubic",
                                    "--aspect", "16:9", "--behind-person", "--mask-padding", "2.1",
                                    "--mask-expand", "-1", "--mask-threshold", ".47", "--mask-feather", "0",
                                    "--mask-smoothing", ".33", "--mask-on-lost", "show", "--mask-device", "cpu",
                                    "--mask-box", "0", "120", "180", "400", "800", "--mask-follow", ".65",
                                    "--mask-margin", ".12", "--mask-min-area", ".18"])
    monkeypatch.setattr(graphics, "render", lambda *args, **kwargs: kwargs)
    values = cli.dispatch(SimpleNamespace(cfg=None, get=lambda *a: True), args)
    assert values["behind_person"] is True
    assert values["mask_options"] == dict(padding=2.1, expand=-1, threshold=.47, feather=0., follow=.65,
                                          margin=.12, min_area=.18, buffer=7, min_size=1200, resize="cubic",
                                          box=[[0, 120, 180, 400, 800]], device="cpu", smoothing=.33, on_lost="show")


def test_full_frame_is_a_fixed_crop():
    from sisucutai import cli
    args = cli.parser().parse_args(["graphics", "--project", "test", "--html", "title.html", "--frames", "3",
                                    "--aspect", "16:9", "--behind-person", "--mask-full-frame",
                                    "--mask-point", "0", "99", "212", "1", "--mask-point", "0", "120", "272", "0"])
    assert args.mask_point == [[0, 99, 212, 1], [0, 120, 272, 0]]
    assert args.mask_crop == [0, 0, 1000, 1000]


def test_worker_uses_overlay_clock_and_restarts_at_new_boxes(tmp_path, monkeypatch):
    import sys
    from contextlib import nullcontext
    import cv2

    positions, outputs, prompts, windows, presence = [], [], [], [], []
    class Video:
        def isOpened(self):
            return True

        def get(self, key):
            return {cv2.CAP_PROP_FPS: 30, cv2.CAP_PROP_FRAME_WIDTH: 2560, cv2.CAP_PROP_FRAME_HEIGHT: 1440,
                    cv2.CAP_PROP_POS_FRAMES: positions[-1] if positions else 0}[key]

        def set(self, key, value):
            assert key == cv2.CAP_PROP_POS_FRAMES
            positions.append(value)
            return True

        def read(self):
            return True, np.zeros((1440, 2560, 3), dtype=np.uint8)

        def release(self):
            pass

    class Model:
        @classmethod
        def from_pretrained(cls, path, local_files_only, **kwargs):
            assert path == "local" and local_files_only
            return cls()

        def to(self, device):
            return self

        def eval(self):
            return self

        def init_video_session(self, **kwargs):
            def get_output(obj, index, key, is_conditioning_frame):
                assert obj == 0 and key == "object_score_logits" and is_conditioning_frame == (index == 0)
                return SimpleNamespace(sigmoid=lambda: SimpleNamespace(item=lambda: .93))

            return SimpleNamespace(processed_frames={}, get_output=get_output)

        def add_inputs_to_inference_session(self, frame_idx, input_boxes, **kwargs):
            assert frame_idx == 0
            prompts.append((input_boxes, kwargs))

        def __call__(self, **kw):
            if "images" in kw:
                assert kw["images"].shape == (1024, 1024, 3)
                return SimpleNamespace(pixel_values=[0], original_sizes=[(1024, 1024)])
            outputs.append(kw["frame_idx"])
            scores = np.full((256, 256), -1., np.float32)
            scores[:, 130:220] = 2.
            return SimpleNamespace(pred_masks=SimpleNamespace(cpu=lambda: SimpleNamespace(
                squeeze=lambda: SimpleNamespace(numpy=lambda: scores))))

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cv2, "VideoCapture", lambda path: Video())
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace(inference_mode=nullcontext))
    monkeypatch.setitem(sys.modules, "transformers", SimpleNamespace(Sam2VideoModel=Model, Sam2VideoProcessor=Model))
    job = dict(model="local", video="local", start=20, frames=5, crop=[0, 0, .5, 1], aspect=16/9,
               boxes={"1": [50, 200, 300, 800], "3": [650, 200, 950, 800]}, follow=.5, margin=.1, min_area=.2, buffer=1,
               min_size=1024, padding=1.33, points={"1": [[250, 500, 1], [125, 250, 0]]})
    assert sam_worker.segment(job, "cpu", windows, presence) is None
    assert presence == [.93]*4
    assert positions == [21] and outputs == [0, 1, 0, 1] and len(prompts) == 2
    assert prompts[0][1]["input_points"] == [[[[512., 512.], [256., 256.]]]]
    assert prompts[0][1]["input_labels"] == [[[1, 0]]] and "input_points" not in prompts[1][1]
    assert windows[0][0] < windows[1][0] < windows[2][0] == .5
    assert (tmp_path/"scores.bin").stat().st_size == 4*256*256*2
    assert sam_worker.segment(dict(job, aspect=1), "cpu", windows, presence) == "aspect"
    assert sam_worker.segment(dict(job, points={"1": [[999, 300, 1]]}), "cpu", windows, presence) == "point"
    small = dict(job, crop=[.1, .2, .4, .5], follow=0)
    assert sam_worker.segment(dict(small, fixed_crop=True), "cpu", windows, presence) == "small"
    small["boxes"] = {"1": [120, 230, 290, 400]}
    assert sam_worker.segment(small, "cpu", windows, presence) is None
    assert (windows[0][2]-windows[0][0])*2560 == pytest.approx(1024)
    assert (windows[0][3]-windows[0][1])*1440 == pytest.approx(1024)


def test_device_auto_retries_after_cuda_oom(tmp_path, monkeypatch):
    import sys
    attempts = []
    torch = SimpleNamespace(set_num_threads=lambda n: None, set_num_interop_threads=lambda n: None,
                            cuda=SimpleNamespace(is_available=lambda: True, OutOfMemoryError=MemoryError,
                                                 empty_cache=lambda: None))

    def compute(job, device, windows, presence):
        attempts.append(device)
        if device == "cuda":
            raise MemoryError()

    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sam_worker, "segment", compute)
    monkeypatch.setattr(sam_worker.os, "environ", dict(sam_worker.os.environ))
    import cv2
    monkeypatch.setattr(cv2, "setNumThreads", lambda n: None)
    publish(tmp_path/"job.json", dict(device="auto"))
    assert sam_worker.main()["fallback"] == "cuda_oom" and attempts == ["cuda", "cpu"]
    publish(tmp_path/"job.json", dict(device="cuda"))
    assert sam_worker.main()["error"] == "memory"
    torch.cuda.is_available = lambda: False
    assert sam_worker.main()["error"] == "cuda"
    assert attempts == ["cuda", "cpu", "cuda"]


def test_offline_masks_do_not_download_or_trust_bad_weights(tmp_path, monkeypatch):
    cfg = SimpleNamespace(root=tmp_path)
    runtime = fg.runtime
    monkeypatch.setattr(runtime.urllib.request, "urlopen", lambda *a, **k: pytest.fail("network"))
    with pytest.raises(ScoutError, match="offline"):
        runtime.install(cfg, offline=True)
    model, _ = runtime.locations(tmp_path)
    model.mkdir()
    for name in runtime.FILES:
        (model/name).write_bytes(b"bad")
    with pytest.raises(ScoutError, match="invalid"):
        runtime.install(cfg, offline=True)


def test_publication_retries_transient_windows_lock_only(tmp_path, monkeypatch):
    from sisucutai import core
    target = tmp_path/"ready"
    calls = []

    def rename(dest):
        calls.append(dest)
        if len(calls) != 2:
            error = PermissionError("locked")
            error.winerror = 5
            raise error
        dest.mkdir()

    monkeypatch.setattr(core.time, "sleep", lambda delay: None)
    stage = SimpleNamespace(rename=rename)
    core.promote_folder(stage, target)
    assert target.exists() and len(calls) == 2
    with pytest.raises(PermissionError):
        core.promote_folder(stage, target)
    assert len(calls) == 3
