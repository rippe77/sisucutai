"""Check workspace routing without touching any installed catalogue or media."""

import pytest

from sisucutai import inventory, library
from sisucutai.core import Catalog, Config, ScoutError


def test_private_workspace(tmp_path):
    root = tmp_path / "private"
    root.mkdir()
    link = tmp_path / "settings.local.toml"
    link.write_text('config_file = "private/local.toml"')
    target = root / "local.toml"
    target.write_text('data_root = "."\nstorage_layout = "split"\nprofiles_dir = "profiles"')
    cfg = Config(link)
    assert cfg.path == target and cfg.root == root and cfg.profiles == root / "profiles"
    assert cfg.analysis_dir("example") == root / "projects/example/analysis"
    cat = Catalog(cfg)
    try:
        assert cat.edit_dir("example", "cut") == root / "projects/example/edits/cut"
        with cat.job("example", "test"):
            assert (root / "database/worker.sqlite").exists()
        assert (root / "database/scout.sqlite").exists()
        assert not (root / "scout.sqlite").exists()
        samples = root / "sources/sample"
        samples.mkdir(parents=True)
        inventory.register(cat, "example", samples)
        assert library.roots_for(cat, "other", [samples], False) == [samples]
        for path in (root, root.parent, root / "database", root / "projects", root / "sources2"):
            path.mkdir(exist_ok=True)
            with pytest.raises(ScoutError):
                inventory.register(cat, "unsafe", path)
            with pytest.raises(ScoutError):
                library.roots_for(cat, "unsafe", [path], False)
        cat.put("roots", "other", [str(samples)])
        worker = library.Queue(cat, "other")
        worker.update()
        with cat.job("other", "test"):
            assert library.status(cat, "other")["job"]["state"] == "running"
        assert library.status(cat, "other")["job"]["state"] == "interrupted"
        assert cat.backup().is_file()
    finally:
        cat.db.close()
    target.write_text('data_root = "."')
    with pytest.raises(ScoutError, match="another layout"):
        Catalog(Config(link))


def test_keep_classic_data(tmp_path):
    config = tmp_path / "local.toml"
    config.write_text('data_root = "."')
    cfg = Config(config)
    assert cfg.analysis_dir("test") == tmp_path / "projects/test"
    assert not cfg.allows_source(tmp_path / "sources")
    Catalog(cfg).db.close()
    config.write_text('data_root = "."\nstorage_layout = "split"')
    with pytest.raises(ScoutError, match="another layout"):
        Catalog(Config(config))


@pytest.mark.parametrize("text", ['config_file = "missing"', 'config_file = "local.toml"',
                                  'config_file = 3', 'config_file = ""',
                                  'config_file = "local.toml"\ndata_root = "."',
                                  'storage_layout = "unknown"'])
def test_invalid_config(tmp_path, text):
    config = tmp_path / "local.toml"
    config.write_text(text)
    with pytest.raises(ScoutError):
        Config(config)
