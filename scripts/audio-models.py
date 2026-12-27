"""Fetch pinned public model files. This command never reads project media."""
from pathlib import Path
import hashlib
import shutil
import urllib.request

from sisucutai.core import Config

MODELS = [
    ("whisper-small", "Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120",
     ["config.json", "tokenizer.json", "vocabulary.txt", "model.bin"],
     "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
    ("yamnet", "mydubber-org/yamnet-onnx", "fc1697c7001385c7aead5a7411cf0474a4812a5d",
     ["LICENSE", "yamnet_class_map.csv", "yamnet.onnx"],
     "844ee869ca5426d12c6aa1876280c40099487bda74827da1ccbeeaffbe7143dd"),
]


def fetch(root):
    for folder, repo, revision, files, expected in MODELS:
        dest = root/"models"/folder
        dest.mkdir(exist_ok=True, parents=True)
        for name in files:
            path = dest/name
            tmp = path.with_suffix(path.suffix+".partial")
            if not path.is_file():
                print("Downloading", repo, name, flush=True)
                url = f"https://huggingface.co/{repo}/resolve/{revision}/{name}"
                with urllib.request.urlopen(url, timeout=180) as src, tmp.open("wb") as file:
                    shutil.copyfileobj(src, file)
            candidate = path if path.is_file() else tmp
            if name == files[-1]:
                with candidate.open("rb") as f:
                    if hashlib.file_digest(f, "sha256").hexdigest() != expected:
                        raise ValueError(f"Model checksum mismatch for {candidate}")
            if candidate == tmp:
                tmp.rename(path)


if __name__ == "__main__":
    fetch(Config().root)
