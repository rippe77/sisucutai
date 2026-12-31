"""Generate optional title or credit frame sequences from trusted inline HTML."""
import os
from pathlib import Path
import shutil
from uuid import uuid4

from PIL import Image

from .core import ROOT, ScoutError, digest, fingerprint, load, publish, require, run

MANIFEST = ROOT/"tools"/"hyperframes"
PACKAGES = load(MANIFEST/"package.json")["dependencies"]
VERSIONS = {k: v for k, v in PACKAGES.items() if k not in ("three", "esbuild")}
BRIDGE = Path(__file__).with_name("graphics.mjs")


def lock_id():
    return digest(PACKAGES, load(MANIFEST/"package-lock.json"))[:20]


def location(cfg):
    legacy = cfg.root/"tools"/"hyperframes"
    managed = legacy/"managed"/lock_id()
    return managed if managed.is_dir() else legacy


def installed(folder):
    result = {}
    for package in PACKAGES:
        try:
            result[package] = load(folder/"node_modules"/package/"package.json")["version"]
        except (OSError, ValueError, TypeError, KeyError):
            result[package] = None
    return result


def browser_path():
    browsers = [os.getenv("HYPERFRAMES_BROWSER_PATH")]
    for key in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if base := os.getenv(key):
            browsers.extend([Path(base)/"Google/Chrome/Application/chrome.exe",
                             Path(base)/"Microsoft/Edge/Application/msedge.exe"])
    return next((Path(p) for p in browsers if p and Path(p).is_file()), None)


def node_tools(cfg):
    """Use a configured Windows Node distribution and its matching npm together."""
    if path := cfg.settings["tools"].get("node"):
        node = (cfg.path.parent/path).resolve()
        npm = node.with_name("npm.cmd")
        return (str(node) if node.is_file() else None, str(npm) if npm.is_file() else None)
    return shutil.which("node"), shutil.which("npm.cmd") or shutil.which("npm")


def dependencies(cfg, versions=VERSIONS):
    tools = location(cfg)
    node, _ = node_tools(cfg)
    found = installed(tools)
    require(node and all(found[k] == v for k, v in versions.items()),
            "Missing or incompatible local animation tools.", r"Run .\scripts\setup.ps1 -Graphics.")
    browser = browser_path()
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


def tracking_input(root, video, start, boxes, count):
    if not video:
        require(not boxes and not start, "Use --track-video with --track-box or --track-start.")
        return None, {}
    path = (root/video).resolve()
    require(path.is_relative_to(root) and path.is_file() and path.suffix.lower() in (".mp4", ".mov", ".mkv"),
            "Choose a local flat MP4, MOV or MKV inside the data root.")
    require(start >= 0 and boxes, "Choose a non-negative --track-start and at least one --track-box.")
    seeds = {}
    for frame, left, top, right, bottom in boxes:
        require(0 <= frame < count and frame not in seeds and 0 <= left < right <= 1000
                and 0 <= top < bottom <= 1000, "Use distinct overlay frames and ordered boxes in thousandths.")
        seeds[frame] = [left, top, right, bottom]
    return path, seeds


def _track(folder, path, key, start, frames, seeds, size):
    from . import overlay_tracking
    cache = (folder/"tracks"/(key+".json")).resolve()
    require(cache.is_relative_to(folder), "Invalid tracking cache location.")
    if cache.exists():
        return load(cache)
    rows = overlay_tracking.trace(path, start, frames, seeds, size)
    publish(cache, rows)
    return rows


def render(cfg, project, html, aspect, frames, hd=False, *, three=False, video=None, start=0, boxes=None):
    from .film import HD, SIZES
    require(1 <= frames <= 10000, "Use 1 to 10000 frames at 30 fps.")
    source = (cfg.root/html).resolve()
    require(source.is_relative_to(cfg.root) and source.suffix.lower() == ".html" and source.is_file(),
            "Use a trusted HTML file inside the data root.")
    size = (HD if hd else SIZES)[aspect]
    text = source.read_text(encoding="utf-8-sig")
    versions = PACKAGES if three else VERSIONS
    path, seeds = tracking_input(cfg.root, video, start, boxes, frames)
    track_key = digest("overlay-1", fingerprint(path), start, frames, seeds, aspect) if path else None
    key = digest(text, size, frames, versions, lock_id(), track_key, BRIDGE.read_text(encoding="utf-8"))
    parent = (cfg.analysis_dir(project)/"graphics").resolve()
    dest = parent/key
    require(parent.is_relative_to(cfg.root) and dest.resolve() == dest, "Invalid graphics folder.")
    result = dict(art=dest.relative_to(cfg.root).as_posix(), frames=frames, fps=30,
                  size=list(size), seconds=frames/30, versions=versions)
    if dest.exists():
        validate(dest, size, frames)
        return dict(load(dest/"graphics.json"), reused=True)
    node, tools, browser = dependencies(cfg, versions)
    targets = _track(parent, path, track_key, start, frames, seeds, size) if path else None
    if targets:
        first = min(seeds)
        result["tracking"] = dict(visible=sum(t is not None for t in targets), start=start,
                                  boxes={str(i): box for i, box in seeds.items()},
                                  first_missing=next((i for i in range(first, frames) if targets[i] is None), None))
    parent.mkdir(parents=True, exist_ok=True)
    folder = parent/(uuid4().hex+".partial")
    folder.mkdir()
    try:
        (folder/"source.html").write_text(text, encoding="utf-8")
        publish(folder/"options.json", dict(three=three, targets=targets))
        try:
            run([node, BRIDGE, tools, browser, folder, *size, frames], timeout=60+frames*4, cwd=tools)
        except ScoutError:
            if three and (folder/"webgl.json").is_file() and load(folder/"webgl.json") is None:
                raise ScoutError("TOOL_UNAVAILABLE", "WebGL 2 is unavailable in the selected browser.",
                                 "Choose a WebGL 2 capable browser or render without --three.") from None
            raise
        validate(folder, size, frames)
        if three:
            result["webgl"] = load(folder/"webgl.json")
        publish(folder/"graphics.json", result)
        folder.rename(dest)
    finally:
        if folder.exists():
            shutil.rmtree(folder)
    return dict(result, reused=False)
