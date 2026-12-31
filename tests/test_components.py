from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from zipfile import ZipFile

import pytest

from sisucutai import components, graphics, install, maintenance
from sisucutai.cli import parser
from sisucutai.core import Config, ScoutError, load, publish


def config(tmp_path):
    settings = tmp_path/"local.toml"
    settings.write_text("data_root = 'data'\n", encoding="utf-8")
    return Config(settings)


def test_pins_are_consistent_and_public():
    lock = load(graphics.MANIFEST/"package-lock.json")["packages"]
    assert lock[""]["dependencies"] == graphics.PACKAGES
    for name, version in graphics.PACKAGES.items():
        assert lock["node_modules/"+name]["version"] == version
    for name, item in lock.items():
        if name:
            assert item["resolved"].startswith("https://registry.npmjs.org/")
            assert item["integrity"].startswith("sha")
    args = parser().parse_args(["doctor", "--updates", "--deep"])
    assert args.deep and args.updates


def test_portable_node_and_npm_stay_paired(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    monkeypatch.setattr(graphics.shutil, "which", lambda name: "system-" + name)
    assert graphics.node_tools(cfg) == ("system-node", "system-npm.cmd")
    cfg.settings["tools"]["node"] = "portable/node.exe"
    assert graphics.node_tools(cfg) == (None, None)
    folder = tmp_path/"portable"
    folder.mkdir()
    node, npm = folder/"node.exe", folder/"npm.cmd"
    node.touch()
    assert graphics.node_tools(cfg) == (str(node), None)
    npm.touch()
    assert graphics.node_tools(cfg) == (str(node), str(npm))


def test_graphics_ci_side_by_side_and_failure(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    legacy = graphics.location(cfg)
    publish(legacy/"custom.txt", "keep")
    calls = []

    def ci(args, cwd, check):
        calls.append(args)
        assert args[1] == "ci" and "--ignore-scripts" in args and "--offline" in args
        for name, version in graphics.PACKAGES.items():
            publish(cwd/"node_modules"/name/"package.json", dict(version=version))
    monkeypatch.setattr(install.shutil, "which", lambda name: name)
    monkeypatch.setattr(install.subprocess, "run", ci)
    assert install.graphics_install(cfg, offline=True) == "installed"
    folder = graphics.location(cfg)
    assert folder != legacy and graphics.installed(folder) == graphics.PACKAGES
    assert install.graphics_install(cfg) == "current" and len(calls) == 1
    monkeypatch.setattr(graphics, "lock_id", lambda: "next")
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k: None)
    with pytest.raises(ScoutError, match="Unexpected"):
        install.graphics_install(cfg)
    assert not (folder.parent/"next").exists()
    assert (legacy/"custom.txt").read_text() == "keep" and folder.exists()


def native_zip(tmp_path, monkeypatch):
    data = io.BytesIO()
    with ZipFile(data, "w") as inner:
        for tool in ("reframe360", "ffmpeg", "ffprobe"):
            inner.writestr(tool+".exe", b"fixture")
    path = tmp_path/"artifact.zip"
    with ZipFile(path, "w") as outer:
        outer.writestr("reframe360-windows-x86_64.zip", data.getvalue())
    monkeypatch.setitem(components.NATIVE, "sha256", hashlib.sha256(path.read_bytes()).hexdigest())
    return path


def test_managed_native_upgrades_only_after_verification(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    path = native_zip(tmp_path, monkeypatch)
    monkeypatch.setattr(install, "check_bundle", lambda folder: None)
    assert install.native_install(cfg, path) == "installed"
    previous = Config(cfg.path)
    first = components.NATIVE["tested_commit"]
    assert previous.managed_renderer == first and all(first in p for p in previous.tools.values())
    monkeypatch.setitem(components.NATIVE, "tested_commit", "f"*40)
    monkeypatch.setattr(install, "check_bundle", lambda folder: (_ for _ in ()).throw(ValueError()))
    with pytest.raises(ValueError):
        install.native_install(previous, path)
    assert Config(cfg.path).managed_renderer == first
    monkeypatch.setattr(install, "check_bundle", lambda folder: None)
    monkeypatch.setattr(install.shutil, "which", lambda name: "gh")
    def download(cmd, stdout, **kwargs):
        assert cmd[:4] == ["gh", "api", "--hostname", "github.com"]
        stdout.write(path.read_bytes())
    monkeypatch.setattr(install.subprocess, "run", download)
    assert install.native_install(previous) == "installed"
    updated = Config(cfg.path)
    assert updated.managed_renderer == "f"*40
    assert (cfg.root/"tools"/"reframe360"/first/"reframe360.exe").is_file()
    monkeypatch.setitem(components.NATIVE, "tested_commit", "e"*40)
    path.write_bytes(b"corrupt")
    with pytest.raises(ScoutError, match="Unexpected"):
        install.native_install(updated, path)
    assert Config(cfg.path).managed_renderer == "f"*40


def test_external_build_always_wins(tmp_path):
    cfg = config(tmp_path)
    publish(cfg.root/"tools"/"reframe360"/"active.json", dict(commit="1"*40))
    cfg.path.write_text("data_root='data'\n[tools]\nreframe360='custom.exe'\n")
    (tmp_path/"custom.exe").touch()
    cfg = Config(cfg.path)
    assert install.native_install(cfg) == "external"
    assert components.renderer_revision(cfg) is None
    sha = "a"*40
    (tmp_path/"KAYTTO.txt").write_text("https://github.com/joshp123/reframe360/commit/"+"b"*40+
                                       "\nhttps://github.com/rippe77/reframe360/commit/"+sha)
    assert components.renderer_revision(cfg) == sha
    with pytest.raises(ScoutError, match="explicit"):
        install.native_install(cfg, tmp_path/"build.zip")


def test_limit_updates_to_public_metadata_and_remind_locally(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    assert maintenance.reminder(cfg)["due"]
    def fetch(url):
        if "npmjs" in url:
            return '{"version":"0.200.0"}'
        if "huggingface" in url:
            return json.dumps(dict(sha="b"*40))
        if "nodejs" in url:
            return '[{"version":"v27.0.0"},{"version":"v24.20.1"},{"version":"v24.21.0-rc.1"}]'
        if "ffmpeg" in url:
            return "ffmpeg-9.1.tar.xz"
        raise OSError("offline")
    monkeypatch.setattr(maintenance, "fetch", fetch)
    monkeypatch.setattr(maintenance, "run", lambda *a: b"f"*40+b"\trefs/heads/local-render-speed\n")
    local = dict(packages={"numpy": "1.1"}, graphics=dict(node="v24.20.0", installed={"three": "0.180.0"}),
                 reframe360=dict(installed_commit="f"*40))
    result = maintenance.check(cfg, local, dict(ffmpeg="ffmpeg version 9.1-essentials"))
    assert result["unavailable"] == ["numpy"]
    assert set(result["available"]) == {"three", "node", "whisper-small", "yamnet"}
    assert result["components"]["reframe360"]["fork_changed_since_test"]
    assert result["components"]["ffmpeg"]["state"] == "current"
    assert not maintenance.reminder(cfg)["due"]
    now = datetime.now(timezone.utc)
    assert maintenance.reminder(cfg, now+timedelta(days=2))["due"]
    local["packages"] = {}
    maintenance.check(cfg, local, {})
    assert not maintenance.reminder(cfg, now+timedelta(days=2))["due"]
    assert maintenance.reminder(cfg, now+timedelta(days=15))["due"]


def test_model_download_respects_offline(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    monkeypatch.setattr(install.urllib.request, "urlopen", lambda *args: pytest.fail("network"))
    with pytest.raises(ScoutError, match="offline"):
        install.audio_install(cfg, offline=True)


def test_outside_python_range_and_npm_major_need_review(monkeypatch):
    assert "5.1.0.95" in components.PYTHON["opencv-python-headless"]
    monkeypatch.setattr(maintenance, "latest", lambda name: "6.0.0")
    assert maintenance.compare(("opencv-python-headless", "5.1.0.95"))[1]["state"] == "outside_range"
    assert maintenance.compare(("gsap", "3.14.2"))[1]["state"] == "new_major"


def test_new_audio_revision_preserves_old_models_and_validates_before_use(tmp_path, monkeypatch):
    cfg = config(tmp_path)
    for name in components.TOOLS["models"]:
        model = dict(files=["weights"], repository="example/model", revision="1234",
                     sha256=hashlib.sha256(b"correct").hexdigest())
        monkeypatch.setitem(components.TOOLS["models"], name, model)
        publish(cfg.root/"models"/name/"weights", "old")
    monkeypatch.setattr(install.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"wrong"))
    with pytest.raises(ScoutError, match="checksum"):
        install.audio_install(cfg)
    assert all((p/"weights").read_text() == "old" for p in install.audio.locations(cfg))
    monkeypatch.setattr(install.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(b"correct"))
    install.audio_install(cfg)
    install.audio_install(cfg, offline=True)
    for path in install.audio.locations(cfg):
        assert (path/"weights").read_text() == "correct"
        assert (path.parent/"weights").read_text() == "old"
