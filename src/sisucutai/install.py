"""Install locked tool bundles beside earlier versions in the private workspace."""
import argparse
from contextlib import contextmanager
import hashlib
import sys
import urllib.request
from pathlib import Path
import shutil
import subprocess
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from . import audio, graphics
from .components import NATIVE, TOOLS
from .core import Config, ScoutError, promote_folder, publish, renderer_support, require, run


@contextmanager
def staging(base):
    # TemporaryDirectory creates a private ACL on Windows. The promoted files
    # must inherit the same permissions as the rest of the workspace.
    folder = base/(uuid4().hex+".partial")
    folder.mkdir()
    try:
        yield folder
    finally:
        if folder.is_dir() and folder.resolve().parent == base.resolve():
            shutil.rmtree(folder)


def graphics_install(cfg, offline=False):
    base = cfg.root/"tools"/"hyperframes"/"managed"
    target = base/graphics.lock_id()
    if target.exists():
        require(graphics.installed(target) == graphics.PACKAGES,
                "Incomplete managed graphics install.", f"Move {target} aside and retry setup.")
        return "current"
    node, npm = graphics.node_tools(cfg)
    require(npm and node, "Install Node.js with npm and run setup again.")
    base.mkdir(parents=True, exist_ok=True)
    with staging(base) as tmp:
        stage = tmp/"packages"
        stage.mkdir()
        for name in ("package.json", "package-lock.json"):
            shutil.copyfile(graphics.MANIFEST/name, stage/name)
        args = [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"]
        if offline:
            args.append("--offline")
        subprocess.run(args, cwd=stage, check=True)
        require(graphics.installed(stage) == graphics.PACKAGES, "Unexpected graphics package versions.")
        promote_folder(stage, target)
    return "installed"


def unpack(archive, stage):
    """Only accept the exact outer Actions archive reviewed with the renderer pin."""
    with archive.open("rb") as f:
        require(hashlib.file_digest(f, "sha256").hexdigest() == NATIVE["sha256"],
                "Unexpected reframe360 archive. Use the complete Actions download for the pinned run.")
        f.seek(0)
        with ZipFile(f) as outer:
            with outer.open("reframe360-windows-x86_64.zip") as src, (stage/"bundle.zip").open("xb") as out:
                shutil.copyfileobj(src, out)
    folder = stage/"windows"
    with ZipFile(stage/"bundle.zip") as inner:
        for entry in inner.infolist():
            require((folder/entry.filename).resolve().is_relative_to(folder.resolve()), "Invalid archive path.")
        inner.extractall(folder)
    return folder


def check_bundle(folder):
    exe = folder/"reframe360.exe"
    support = renderer_support(exe)
    require(support.shots and support.gopro_max, "The renderer must support X4 and MAX.")
    require(run([exe, "--version"], 15).decode().strip() == NATIVE["tested_version"],
            "Unexpected native renderer version.")
    for tool in ("ffmpeg.exe", "ffprobe.exe"):
        run([folder/tool, "-version"], 15)


def native_install(cfg, archive=None, offline=False):
    if cfg.custom_renderer:
        require(not archive, "Remove the explicit reframe360 path before selecting managed installation.")
        return "external"
    base = cfg.root/"tools"/"reframe360"
    commit = NATIVE["tested_commit"]
    target = base/commit
    if cfg.managed_renderer == commit and not archive:
        check_bundle(target)
        return "current"
    if not target.exists():
        gh = shutil.which("gh")
        require(archive or (gh and not offline),
                "A signed-in GitHub CLI or a local reframe360 Actions ZIP is required.",
                f"Download reframe360-windows-x86_64 from https://github.com/{NATIVE['repository']}/actions/runs/"
                f"{NATIVE['run']} and run setup.ps1 -ReframeArchive PATH.")
        base.mkdir(parents=True, exist_ok=True)
        with staging(base) as stage:
            if not archive:
                archive = stage/"actions.zip"
                endpoint = f"repos/{NATIVE['repository']}/actions/artifacts/{NATIVE['artifact']}/zip"
                with archive.open("xb") as out:
                    subprocess.run([gh, "api", "--hostname", "github.com", endpoint], stdout=out, check=True,
                                   timeout=300)
            folder = unpack(Path(archive), stage)
            check_bundle(folder)
            promote_folder(folder, target)
    else:
        check_bundle(target)
    publish(base/"active.json", dict(commit=commit))
    return "installed"


def model_matches(folder, model):
    if not all((folder/name).is_file() for name in model["files"]):
        return False
    with (folder/model["files"][-1]).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest() == model["sha256"]


def audio_install(cfg, offline=False):
    for name, old in zip(("whisper-small", "yamnet"), audio.locations(cfg)):
        model = TOOLS["models"][name]
        if model_matches(old, model):
            continue
        dest = audio.model_folder(cfg, name)
        require(not dest.exists(), f"Verify or move the incomplete {name} folder before retrying setup.")
        require(not offline, f"Missing audio model {name} in offline mode.")
        dest.parent.mkdir(exist_ok=True, parents=True)
        with staging(dest.parent) as tmp:
            stage = tmp/"model"
            stage.mkdir()
            for filename in model["files"]:
                url = f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{filename}"
                with urllib.request.urlopen(url, timeout=180) as src, (stage/filename).open("xb") as file:
                    shutil.copyfileobj(src, file)
            require(model_matches(stage, model), f"Model checksum mismatch for {name}.")
            promote_folder(stage, dest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config")
    parser.add_argument("--masks", action="store_true", help="Install the optional SAM 2.1 Large environment")
    parser.add_argument("--archive", type=Path)
    for name in ("audio", "graphics", "native", "offline", "all"):
        parser.add_argument("--"+name, action="store_true")
    args = parser.parse_args()
    cfg = Config(args.config)
    failed = False
    installs = [("audio", audio_install), ("graphics", graphics_install), ("native", native_install)]
    if args.masks:
        from . import mask_runtime
        installs.append(("masks", mask_runtime.install))
    for name, install in installs:
        if not (args.all or getattr(args, name)):
            continue
        try:
            extra = dict(archive=args.archive) if name == "native" else {}
            result = install(cfg, offline=args.offline, **extra)
            print(f"{name}: {result or 'verified'}", flush=True)
        except (ScoutError, OSError, ValueError, KeyError, BadZipFile, subprocess.SubprocessError) as exc:
            optional = (args.all and not args.archive and name == "native" and
                        not cfg.managed_renderer and not shutil.which("gh") and
                        cfg.tools["ffmpeg"] and cfg.tools["ffprobe"])
            print(f"{name}: {exc} {getattr(exc, 'hint', '')}", file=sys.stderr)
            if name == "native":
                print(f"Check https://github.com/{NATIVE['repository']}/actions/runs/{NATIVE['run']}", file=sys.stderr)
            if not optional:
                failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
