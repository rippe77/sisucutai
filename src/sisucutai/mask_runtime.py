"""Isolated optional SAM 2.1 runtime. Rendering only reads verified local files."""
from pathlib import Path
import shutil
import subprocess
import urllib.request

from .core import digest, promote_folder, require
from .inventory import file_hash

MODEL = "facebook/sam2.1-hiera-large"
REVISION = "665f8e2ad61cf5f53d65644ff27c8ee525124610"
FILES = {
    "config.json": "00446988cf4d617118d2d347eabe2c46aebed744628facdd540508be30b69ec3",
    "model.safetensors": "dc407dce21301fd94abb395c5099b4f2c455fdc8a8f261ac3d0ea6d4cd197230",
    "preprocessor_config.json": "6ebf229ee259368ce4a8d4f2fe893a72b053023710853e257253939e601f583d",
    "processor_config.json": "f8a68e865cfad115c1c2763f3d93eca7b1c622da06da2a9273eb437fb2389b6d",
    "video_preprocessor_config.json": "9fccfe5f464ec38c2f236d0e6a68e95511c80c22132fc2fa4b9f7b65f24fad95",
}
PACKAGES = ["transformers==4.57.6", "numpy==2.3.5", "pillow==13.0.0", "opencv-python-headless==5.1.0.95"]
TORCH = ["torch==2.9.1", "torchvision==0.24.1"]
WORKER = Path(__file__).with_name("sam_worker.py")
SETUP = r"Run .\scripts\setup.ps1 -Masks with your workspace config."


def locations(root):
    base = root/"tools"/"sam2"
    return base/REVISION, base/digest("py313", TORCH, PACKAGES)[:20]/"Scripts"/"python.exe"


def verify(folder):
    require(all((folder/name).is_file() and file_hash(folder/name) == checksum
                for name, checksum in FILES.items()), "Missing or invalid SAM 2.1 Large files.", SETUP)


def install(cfg, offline=False):
    from .install import staging
    model, python = locations(cfg.root)
    model.parent.mkdir(exist_ok=True, parents=True)
    if not model.exists():
        require(not offline, "Missing SAM 2.1 Large files in offline mode.")
        with staging(model.parent) as stage:
            for name in FILES:
                url = f"https://huggingface.co/{MODEL}/resolve/{REVISION}/{name}"
                with urllib.request.urlopen(url, timeout=300) as src, (stage/name).open("xb") as dst:
                    shutil.copyfileobj(src, dst)
            verify(stage)
            promote_folder(stage, model)
    verify(model)
    uv = ["uv"] + (["--offline"] if offline else [])
    if not python.exists():
        subprocess.run([*uv, "venv", "--python", "3.13", python.parents[1]], check=True)
    pip = [*uv, "pip", "install", "--python", python, "--only-binary", ":all:"]
    if shutil.which("nvidia-smi"):
        subprocess.run([*pip, "--no-deps", "--index-url", "https://download.pytorch.org/whl/cu126",
                        *(pkg+"+cu126" for pkg in TORCH)], check=True)
        # Resolve the wheel dependencies from PyPI, not the CUDA wheel index.
        deps = ["filelock", "typing-extensions", "sympy", "fsspec", "networkx", "jinja2", "setuptools"]
    else:
        deps = TORCH
    subprocess.run([*pip, *PACKAGES, *deps], check=True)
    subprocess.run([*uv, "pip", "check", "--python", python], check=True)
