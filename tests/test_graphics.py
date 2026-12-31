from types import SimpleNamespace

import pytest
from PIL import Image

from sisucutai import graphics
from sisucutai.core import ScoutError


def config(root):
    return SimpleNamespace(root=root, analysis_dir=lambda project: root/"projects"/project/"analysis")


def test_graphics_is_local_cached_and_shape_specific(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    source = tmp_path/"intro.html"
    source.write_text("<div></div>")
    monkeypatch.setattr(graphics, "dependencies", lambda cfg, versions: ("node", tmp_path, "chrome"))
    calls = []

    def capture(args, **kw):
        calls.append(args)
        folder, w, h, count = args[-4:]
        for i in range(count):
            Image.new("RGBA", (w, h)).save(folder/f"{i:04d}.png")

    monkeypatch.setattr(graphics, "run", capture)

    def render(aspect="16:9"):
        return graphics.render(cfg, "trip", "intro.html", aspect, 2, hd=True)

    wide = render()
    assert wide["size"] == [1920, 1080] and not wide["reused"]
    assert render()["reused"] and len(calls) == 1
    assert render("9:16")["art"] != wide["art"]
    source.write_text("<div>new</div>")
    assert render()["art"] != wide["art"]
    assert (tmp_path/wide["art"]/"source.html").read_text() == "<div></div>"
    source.write_text("<div></div>")
    (tmp_path/wide["art"]/"0001.png").unlink()
    with pytest.raises(ScoutError, match="Incomplete"):
        render()


def test_graphics_refuses_bad_sources_and_partial_output(tmp_path, monkeypatch):
    root = tmp_path/"data"
    root.mkdir()
    cfg = config(root)
    (tmp_path/"outside.html").touch()
    with pytest.raises(ScoutError, match="trusted"):
        graphics.render(cfg, "trip", "../outside.html", "16:9", 10)
    (root/"art.html").touch()
    monkeypatch.setattr(graphics, "dependencies", lambda cfg, versions: ("node", root, "chrome"))
    monkeypatch.setattr(graphics, "run", lambda args, **kw: Image.new("RGB", (4, 4)).save(args[4]/"0000.png"))
    with pytest.raises(ScoutError, match="RGBA"):
        graphics.render(cfg, "trip", "art.html", "16:9", 1)
    assert not list((cfg.analysis_dir("trip")/"graphics").iterdir())
