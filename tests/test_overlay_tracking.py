"""One local target, measured on the final framing without model calls."""
from types import SimpleNamespace

import cv2
import numpy as np
from PIL import Image
import pytest

from sisucutai import graphics, overlay_tracking
from sisucutai.core import ScoutError, load, publish


def moving():
    rng = np.random.default_rng(42)
    patch = rng.integers(30, 250, (80, 80), dtype=np.uint8)
    for i in range(41):
        image = np.full((300, 400), 15, np.uint8)
        side = 80-i
        x, y = 40+5*i, 60+i
        image[y:y+side, x:x+side] = cv2.resize(patch, (side, side), interpolation=cv2.INTER_AREA)
        yield image


def test_label_moves_and_scales_on_a_receding_object():
    trace = list(overlay_tracking.measure(moving(), {0: [100, 200, 300, 467]}))
    assert len(trace) == 41
    for i, (x, y, w, h) in enumerate(trace):
        assert x*400 == pytest.approx(80+4.5*i, abs=2)
        assert y*300 == pytest.approx(100+.5*i, abs=2)
        assert w*400 == pytest.approx(80-i, abs=4)
        assert h*300 == pytest.approx(80-i, abs=4)


def test_hide_recover_and_allow_explicit_correction():
    frames = list(moving())
    blank = np.full_like(frames[0], 15)
    images = [blank, frames[0], frames[1], blank, blank, frames[2], *([blank]*20), frames[3], frames[4]]
    boxes = {1: [100, 200, 300, 467], 27: [150, 213, 340, 467]}
    trace = list(overlay_tracking.measure(images, boxes))
    assert trace[0] is None and trace[2] is not None
    assert trace[3:5] == [None, None] and trace[5] is not None
    assert trace[6:27] == [None]*21
    assert trace[27][0] == pytest.approx(.245)


def test_tracking_clip_alignment_and_eof(tmp_path):
    path = tmp_path/"proof.avi"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (400, 300))
    for image in list(moving())[:6]:
        writer.write(cv2.cvtColor(image, cv2.COLOR_GRAY2BGR))
    writer.release()
    boxes = {0: [150, 213, 340, 467]}
    result = overlay_tracking.trace(path, 4, 2, boxes, (800, 600))
    assert result[1][0] > result[0][0]
    with pytest.raises(ScoutError, match="aspect"):
        overlay_tracking.trace(path, 0, 1, boxes, (600, 800))
    with pytest.raises(ScoutError, match="ends"):
        overlay_tracking.trace(path, 4, 3, boxes, (800, 600))


def test_track_options_reject_wrong_sources_and_invalid_seeds(tmp_path):
    root = tmp_path/"data"
    root.mkdir()
    (tmp_path/"other.mp4").touch()
    (root/"video.mp4").touch()
    box = [0, 100, 100, 200, 200]
    for video, start, boxes in [(None, 0, [box]), ("../other.mp4", 0, [box]), ("video.mp4", -1, [box]),
                                ("video.mp4", 0, []), ("video.mp4", 0, [box, box]),
                                ("video.mp4", 0, [[10, *box[1:]]]), ("video.mp4", 0, [[1, 200, 0, 100, 900]])]:
        with pytest.raises(ScoutError):
            graphics.tracking_input(root, video, start, boxes, 10)


def test_local_three_is_optional_and_tracking_survives_style_changes(tmp_path, monkeypatch):
    cfg = SimpleNamespace(root=tmp_path, analysis_dir=lambda project: tmp_path/"analysis")
    source = tmp_path/"badge.html"
    source.write_text("first")
    movie = tmp_path/"clip.mp4"
    movie.write_bytes(b"private")
    calls = []

    def trace(*args):
        calls.append(args)
        return [[.5, .5, .25, .3], None]

    def render(args, **kw):
        folder, w, h, count = args[-4:]
        options = load(folder/"options.json")
        assert "clip.mp4" not in str(options) and "private" not in str(options)
        if options["three"]:
            publish(folder/"webgl.json", '"software"')
        for i in range(count):
            Image.new("RGBA", (w, h)).save(folder/f"{i:04d}.png")

    monkeypatch.setattr(overlay_tracking, "trace", trace)
    monkeypatch.setattr(graphics, "dependencies", lambda *args: ("node", tmp_path, "chrome"))
    monkeypatch.setattr(graphics, "run", render)

    def proof(**options):
        return graphics.render(cfg, "trip", "badge.html", "16:9", 2, hd=True, video="clip.mp4",
                               boxes=[[0, 100, 100, 200, 300]], **options)

    first = proof(three=True)
    assert first["webgl"] == "software" and {"three", "esbuild"} <= first["versions"].keys()
    assert first["tracking"]["visible"] == 1 and first["tracking"]["first_missing"] == 1
    assert proof(three=True)["reused"]
    flat = proof()
    assert not {"three", "esbuild"} & flat["versions"].keys() and flat["art"] != first["art"]
    source.write_text("new style")
    assert proof()["art"] != flat["art"] and len(calls) == 1
    assert proof(start=30)["art"] != flat["art"] and len(calls) == 2
    movie.write_bytes(b"new clip")
    assert not proof()["reused"] and len(calls) == 3
