"""Install InQik's free Rec.709 LUTs from a local ZIP into the SisuCutAI data directory."""
import argparse
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile

from sisucutai import looks
from sisucutai.core import Config, ScoutError


def install(archive, root):
    dest = root / "looks" / "InQik"
    if not dest.resolve().is_relative_to(root.resolve()):
        raise ValueError("The destination must be inside the data directory.")
    # Only use validated basenames. Never extract paths or other content from the ZIP.
    with ZipFile(archive) as pack:
        entries = [info for info in pack.infolist() if info.filename.lower().endswith(".cube")]
        if len(entries) != 26:
            raise ValueError("Expected 26 LUTs in the InQik ZIP.")
        cubes = {}
        for info in entries:
            if not re.fullmatch(r"InQik-free-LUTs/InQik-[A-Za-z0-9-]+\.cube", info.filename):
                raise ValueError("Unexpected LUT filename in the ZIP.")
            name = Path(info.filename).name
            if name.casefold() in cubes or info.file_size > 4 * 1024**2:
                raise ValueError("Duplicate or oversized LUT.")
            raw = pack.read(info)
            size, _ = looks.parse(raw)
            if size != 33:
                raise ValueError("Expected a 33-point InQik LUT.")
            cubes[name.casefold()] = (name, raw)

    if dest.exists():
        if all((dest / name).is_file() and (dest / name).resolve().parent == dest.resolve()
               and (dest / name).read_bytes() == raw for name, raw in cubes.values()):
            return False
        raise ValueError("The existing InQik folder differs from the ZIP. Keep or move it before installing.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=dest.parent) as tmp:
        folder = Path(tmp) / "InQik"
        folder.mkdir()
        for name, raw in cubes.values():
            (folder / name).write_bytes(raw)
        folder.rename(dest)
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path, help="InQik-free-LUTs.zip from https://inqik.com/tools/free-luts/")
    parser.add_argument("--config", type=Path, help="SisuCutAI settings file")
    args = parser.parse_args()
    try:
        changed = install(args.archive, Config(args.config).root)
    except (OSError, ValueError, BadZipFile, ScoutError, RuntimeError) as exc:
        parser.exit(1, f"Could not install LUTs: {exc}\n")
    print("Installed 26 LUTs in looks/InQik." if changed else "All 26 LUTs are already installed in looks/InQik.")


if __name__ == "__main__":
    main()
