"""Local installation diagnostics. Network checks are opt-in and separate."""
from importlib import metadata
from pathlib import Path
import platform
import re
import shutil
import tempfile
import tomllib

from packaging.requirements import Requirement
from PIL import Image, ImageChops

from . import graphics
from .core import ROOT, ScoutError, publish, run, load, require

TOOLS = tomllib.loads((ROOT/"dependencies.toml").read_text(encoding="utf-8"))
NATIVE = TOOLS["reframe360"]
PROJECT = tomllib.loads((ROOT/"pyproject.toml").read_text(encoding="utf-8"))["project"]
PYTHON = {r.name: r.specifier for r in map(Requirement, PROJECT["dependencies"]
                                          + PROJECT["optional-dependencies"]["audio"])}


def renderer_revision(cfg):
    if cfg.managed_renderer:
        return cfg.managed_renderer
    exe = cfg.tools.get("reframe360")
    if not exe:
        return None
    # Build notes belong to the executable. A neighbouring checkout can move independently.
    folder = Path(exe).parent
    for name in ("reframe360.commit", "KAYTTO.txt"):
        try:
            text = (folder/name).read_text(encoding="utf-8-sig", errors="replace").strip()
        except OSError:
            continue
        if name == "reframe360.commit" and re.fullmatch("[a-fA-F0-9]{40}", text):
            return text.lower()
        repo = re.escape(NATIVE["repository"])
        matches = set(re.findall(rf"github\.com/{repo}/commit/([0-9a-f]{{40}})\b", text))
        if len(matches) == 1:
            return matches.pop()
    return None


def version(tool):
    exe = shutil.which(tool)
    if exe:
        try:
            return run([exe, "--version"], 8).decode(errors="replace").strip().splitlines()[0]
        except (ScoutError, IndexError):
            pass
    return None


def python_packages():
    found = {}
    for package in PYTHON:
        try:
            found[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            found[package] = None
    return found


def proof(cfg):
    """Exercise the real offline bridge, including transparency and timeline motion."""
    node, tools, browser = graphics.dependencies(cfg, graphics.PACKAGES)
    with tempfile.TemporaryDirectory() as name:
        dest = Path(name)
        publish(dest/"source.html", (ROOT/"examples"/"three-label.html").read_text(encoding="utf-8"))
        publish(dest/"options.json", dict(three=True, targets=None))
        run([node, graphics.BRIDGE, tools, browser, dest, 640, 360, 3], 45, cwd=tools)
        graphics.validate(dest, (640, 360), 3)
        with Image.open(dest/"0000.png") as a, Image.open(dest/"0002.png") as b:
            require(a.getchannel("A").getextrema() == (0, 255)
                    and ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox(),
                    "The 3D sample was blank, opaque or static.")
        return load(dest/"webgl.json")


def report(cfg, status, deep=False):
    browser = graphics.browser_path()
    installed = graphics.installed(graphics.location(cfg))
    node = version("node")
    revision = renderer_revision(cfg)
    renderer = dict(**NATIVE, installed_commit=revision,
                    mode="managed" if cfg.managed_renderer else "external" if cfg.tools["reframe360"] else "missing",
                    matches_tested=revision == NATIVE["tested_commit"] if revision else None)
    root = cfg.root/"looks"/"InQik"
    js = dict(node=node, tested_major=TOOLS["node"]["tested_major"], browser=browser.name if browser else None,
              installed=installed, required=graphics.PACKAGES, webgl="unchecked")
    issues = {}
    if not status["flat_available"]:
        issues["ffmpeg"] = "Install FFmpeg and FFprobe together or set both paths in [tools]."
    if not status["x4_available"] or not status["gopro_max_available"] or renderer["matches_tested"] is False:
        issues["reframe360"] = ("Update the external build and its commit note. See USAGE.md."
                                if cfg.custom_renderer else r"Run .\scripts\setup.ps1 -Native with GitHub CLI.")
    elif not revision:
        issues["reframe360"] = "Record the full installed commit in reframe360.commit beside the executable."
    if not all(status["audio"].values()):
        issues["audio"] = r"Run .\scripts\setup.ps1 -Audio."
    if not node or not node.startswith("v"+str(js["tested_major"])+"."):
        issues["node"] = f"Install or verify Node.js {js['tested_major']} with npm."
    if installed != graphics.PACKAGES:
        issues["graphics"] = r"Run .\scripts\setup.ps1 -Graphics."
    if not browser:
        issues["browser"] = "Install Chrome or Edge, or set HYPERFRAMES_BROWSER_PATH."
    if deep:
        try:
            js["webgl"] = proof(cfg)
        except (ScoutError, OSError, ValueError):
            js["webgl"] = "failed"
            issues["webgl"] = "Check WebGL 2 and the local browser, then run doctor --deep again."
    return dict(python=platform.python_version(), packages=python_packages(), reframe360=renderer,
                ffmpeg=TOOLS["ffmpeg"], graphics=js, inqik_luts=len(list(root.glob("*.cube"))), actions=issues)
