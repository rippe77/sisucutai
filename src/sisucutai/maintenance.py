"""Read public release metadata. No catalogue, credentials or automatic upgrades."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from http.client import HTTPException
import json
import re
import urllib.request

from . import graphics
from .components import NATIVE, PYTHON, TOOLS
from .core import load, publish, run, ScoutError

INTERVAL = TOOLS["maintenance"]["interval_days"]


def reminder(cfg, now=None):
    """Cheap local check for the editor and directing agent."""
    now = now or datetime.now(timezone.utc)
    try:
        last = load(cfg.root/"tools"/"updates.json")
        checked = datetime.fromisoformat(last["checked"])
        days = 1 if last["unavailable"] else INTERVAL
        due = not timedelta(0) <= now-checked < timedelta(days=days)
        return dict(due=due, checked=last["checked"], available=last["available"], review=last.get("review", []),
                    unavailable=last["unavailable"])
    except (OSError, KeyError, TypeError, ValueError):
        return dict(due=True, checked=None, available=[], review=[], unavailable=[])


def fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "SisuCutAI-dependency-check"})
    with urllib.request.urlopen(request, timeout=7) as reply:
        return reply.read(8_000_000).decode("utf-8")


def numbers(value):
    if not isinstance(value, str) or not re.fullmatch(r"v?\d+(?:\.\d+){1,3}", value):
        raise ValueError("Expected a numeric release")
    return tuple(map(int, value.lstrip("v").split(".")))


def latest(name):
    if name == "reframe360":
        branch = "refs/heads/"+NATIVE["branch"]
        url = f"https://github.com/{NATIVE['repository']}.git"
        response = run(["git", "-c", "credential.interactive=false", "ls-remote", "--exit-code", url, branch], 12)
        sha, ref = response.decode().strip().split()
        if ref != branch:
            raise ValueError("Unexpected branch")
        return sha
    if name in TOOLS["models"]:
        repo = TOOLS["models"][name]["repository"]
        return json.loads(fetch(f"https://huggingface.co/api/models/{repo}"))["sha"]
    if name in graphics.PACKAGES:
        return json.loads(fetch(f"https://registry.npmjs.org/{name}/latest"))["version"]
    if name == "node":
        values = json.loads(fetch("https://nodejs.org/dist/index.json"))
        prefix = f"v{TOOLS['node']['tested_major']}."
        return max((v["version"] for v in values if v["version"].startswith(prefix)
                    and "-" not in v["version"]), key=numbers)
    if name == "ffmpeg":
        versions = re.findall(r"ffmpeg-(\d+(?:\.\d+)+)\.tar\.xz", fetch("https://ffmpeg.org/download.html"))
        return max(versions, key=numbers)
    return json.loads(fetch(f"https://pypi.org/pypi/{name}/json"))["info"]["version"]


def compare(pair):
    name, current = pair
    result = dict(installed=current, state="unavailable")
    try:
        value = latest(name)
        if name == "reframe360" or name in TOOLS["models"]:
            if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{40}", value):
                raise ValueError("Invalid commit")
            state = "current" if value == current else "different"
        else:
            remote = numbers(value)
            state = "newer" if current and remote > numbers(current) else "current"
            if current and remote < numbers(current):
                state = "ahead"
            if state == "newer" and name in PYTHON and value not in PYTHON[name]:
                state = "outside_range"
                result["requires"] = str(PYTHON[name])
            if state == "newer" and name in graphics.PACKAGES and remote[0] != numbers(current)[0]:
                state = "new_major"
        result.update(latest=value, state=state if current else "unknown")
    except (ScoutError, OSError, HTTPException, KeyError, ValueError, TypeError, IndexError):
        pass
    return name, result


def check(cfg, local, versions):
    components = local["packages"] | local["graphics"]["installed"]
    components["node"] = local["graphics"]["node"]
    ffmpeg = re.search(r"version n?(\d+(?:\.\d+)+)", versions.get("ffmpeg") or "")
    components["ffmpeg"] = ffmpeg[1] if ffmpeg else None
    components = {k: v for k, v in components.items() if v}
    components["reframe360"] = local["reframe360"]["installed_commit"]
    with ThreadPoolExecutor(max_workers=5) as pool:
        rows = dict(pool.map(compare, components.items()))
        models = dict(pool.map(compare, [(name, item["revision"]) for name, item in TOOLS["models"].items()]))
    for item in models.values():
        item["pinned"] = item.pop("installed")
    rows.update(models)
    native = rows["reframe360"]
    native["tested"] = NATIVE["tested_commit"]
    if "latest" in native:
        native["fork_changed_since_test"] = native["tested"] != native["latest"]
    result = dict(checked=datetime.now(timezone.utc).isoformat(timespec="seconds"), components=rows,
                  available=[k for k, v in rows.items() if v["state"] in ("newer", "different")],
                  review=[k for k, v in rows.items() if v["state"] in ("new_major", "outside_range")],
                  unavailable=[k for k, v in rows.items() if v["state"] == "unavailable"])
    publish(cfg.root/"tools"/"updates.json", result)
    return result
