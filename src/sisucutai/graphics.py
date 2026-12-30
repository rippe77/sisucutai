"""Generate optional title or credit frame sequences from trusted inline HTML."""
import os
from pathlib import Path
import shutil
from uuid import uuid4

from PIL import Image

from .core import digest, load, publish, require, run

VERSIONS = {"hyperframes": "0.10.83", "gsap": "3.14.2", "puppeteer-core": "25.19.0"}
BRIDGE = Path(__file__).with_name("graphics.mjs")


def dependencies(cfg):
    tools = cfg.root/"tools"/"hyperframes"
    node = shutil.which("node")
    for package, version in VERSIONS.items():
        manifest = tools/"node_modules"/package/"package.json"
        require(node and manifest.is_file() and load(manifest)["version"] == version,
                "Missing or incompatible local animation tools.", "See docs/GRAPHICS.md for setup.")
    browsers = [os.getenv("HYPERFRAMES_BROWSER_PATH")]
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if base := os.getenv(key):
            browsers.extend([Path(base)/"Google/Chrome/Application/chrome.exe",
                             Path(base)/"Microsoft/Edge/Application/msedge.exe"])
    browser = next((Path(p) for p in browsers if p and Path(p).is_file()), None)
    require(browser, "Set HYPERFRAMES_BROWSER_PATH to a local Chrome or Edge executable.")
    return node, tools, browser


def validate(folder, size, frames):
    require(len(list(folder.glob("*.png"))) == frames, "Incomplete animation frame count.")
    for i in range(frames):
        path = folder/f"{i:04d}.png"
        require(path.is_file() and path.resolve().parent == folder, "Missing or unsafe animation frame.")
        with Image.open(path) as im:
            require(im.format == "PNG" and im.mode == "RGBA" and im.size == size,
                    "Expected transparent RGBA PNG frames at the requested size.")
            im.verify()


def render(cfg, project, html, aspect, frames, hd=False):
    from .film import HD, SIZES
    require(1 <= frames <= 10000, "Use 1 to 10000 frames at 30 fps.")
    source = (cfg.root/html).resolve()
    require(source.is_relative_to(cfg.root) and source.suffix.lower() == ".html" and source.is_file(),
            "Use a trusted HTML file inside the data root.")
    size = (HD if hd else SIZES)[aspect]
    text = source.read_text(encoding="utf-8-sig")
    key = digest(text, size, frames, VERSIONS, BRIDGE.read_text(encoding="utf-8"))
    parent = (cfg.analysis_dir(project)/"graphics").resolve()
    dest = parent/key
    require(parent.is_relative_to(cfg.root) and dest.resolve() == dest, "Invalid graphics folder.")
    result = dict(art=dest.relative_to(cfg.root).as_posix(), frames=frames, fps=30,
                  size=list(size), seconds=frames/30, versions=VERSIONS)
    if dest.exists():
        validate(dest, size, frames)
        return dict(result, reused=True)
    node, tools, browser = dependencies(cfg)
    parent.mkdir(parents=True, exist_ok=True)
    folder = parent/(uuid4().hex+".partial")
    folder.mkdir()
    try:
        (folder/"source.html").write_text(text, encoding="utf-8")
        run([node, BRIDGE, tools, browser, folder, *size, frames], timeout=60+frames*4, cwd=tools)
        validate(folder, size, frames)
        publish(folder/"graphics.json", result)
        folder.rename(dest)
    finally:
        if folder.exists():
            shutil.rmtree(folder)
    return dict(result, reused=False)
