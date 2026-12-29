"""Exercise the local ZIP installer with synthetic tables only."""
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile

import pytest

from sisucutai.core import ROOT


TABLE = b"LUT_3D_SIZE 33\n" + b"0 0 0\n" * 33**3


def run_install(tmp_path, *, last="InQik-26.cube", content=TABLE):
    archive = tmp_path / "test archive.zip"
    config = tmp_path / "settings.toml"
    config.write_text('data_root = "private data"\n', encoding="utf-8")
    with ZipFile(archive, "w", ZIP_DEFLATED) as pack:
        pack.writestr("InQik-free-LUTs/READ-ME.txt", "Example only")
        for i in range(1, 26):
            pack.writestr(f"InQik-free-LUTs/InQik-{i}.cube", TABLE)
        if last:
            pack.writestr(f"InQik-free-LUTs/{last}", content)
    return subprocess.run(
        [sys.executable, ROOT / "scripts/install-inqik-luts.py", archive, "--config", config],
        cwd=tmp_path, capture_output=True, text=True,
    )


def test_local_install_is_repeatable_and_preserves_edits(tmp_path):
    result = run_install(tmp_path)
    assert result.returncode == 0, result.stderr
    folder = tmp_path / "private data/looks/InQik"
    assert len(list(folder.iterdir())) == 26
    lut = folder / "InQik-1.cube"
    assert lut.read_bytes() == TABLE
    assert "already installed" in run_install(tmp_path).stdout
    lut.write_bytes(b"edited")
    result = run_install(tmp_path)
    assert result.returncode != 0 and "differs" in result.stderr
    assert lut.read_bytes() == b"edited"


@pytest.mark.parametrize("last,content", [
    (None, TABLE),
    ("../InQik-escape.cube", TABLE),
    ("InQik-26.cube", b"LUT_3D_SIZE 33\n0 0 0\n"),
])
def test_bad_archive_leaves_no_installed_files(tmp_path, last, content):
    result = run_install(tmp_path, last=last, content=content)
    assert result.returncode != 0 and "Could not install LUTs" in result.stderr
    assert not list(tmp_path.rglob("*.cube"))
