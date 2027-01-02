"""Local configuration, subprocess boundary and persistent catalogue."""
from functools import cached_property, lru_cache
from typing import NamedTuple
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import time
import tomllib
import uuid
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parents[2]
SPHERICAL_KINDS = ("x4", "equirect", "gopro_max")
REFERENCE_FRAMES = ("world", "camera_heading", "fpv", "camera")


class ScoutError(Exception):
    def __init__(self, code, message, hint="Check the inputs and retry.", status=2):
        super().__init__(message)
        self.code, self.hint, self.status = code, hint, status


def require(value, message, hint="Check the inputs and retry.", code="INVALID_INPUT"):
    if not value:
        raise ScoutError(code, message, hint)


def identifier(name):
    require(isinstance(name, str) and re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", name)
            and not re.fullmatch(r"(?i)con|prn|aux|nul|com\d|lpt\d", name),
            "Use a short identifier with letters, digits, underscores or hyphens.")
    return name


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)


def digest(*values):
    return hashlib.sha256(encode(values).encode()).hexdigest()


def promote_folder(stage, dest):
    """Retry a brief Windows sharing denial without replacing an existing folder."""
    for pause in (.05, .15, .4, None):
        try:
            stage.rename(dest)
            return
        except PermissionError as exc:
            if pause is None or getattr(exc, "winerror", None) not in (5, 32) or dest.exists():
                raise
            time.sleep(pause)


def publish(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".partial")
    tmp.write_text(value if isinstance(value, str) else json.dumps(
        value, indent=2, allow_nan=False, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def retain_review(path, report, checksum):
    """Keep editorial fields only for the same bytes. Archive unbound or old reports."""
    if not path.is_file():
        return
    old = load(path)
    previous = old.get("video_sha256") or old.get("draft_sha256") or old.get("delivery_sha256")
    if previous != checksum:
        archive = path.with_name("qa-history") / (digest(old) + ".json")
        if not archive.exists():
            publish(archive, old)
        return
    for key in ("visual_review", "human_approval", "notes", "delivery", "delivery_sha256",
                "listening", "reviewer", "approved_at", "pending", "editor_feedback"):
        if key in old:
            report[key] = old[key]


def run(args, timeout=300, *, cwd=None, data=None):
    try:
        p = subprocess.run(list(map(str, args)), shell=False, input=data,
                           stdin=subprocess.DEVNULL if data is None else None,
                           capture_output=True, timeout=timeout, cwd=cwd)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ScoutError("TOOL_UNAVAILABLE", f"{Path(args[0]).name} could not finish.",
                         "Check doctor, tool paths and available resources.", 1) from exc
    if p.returncode:
        # Keep arbitrary tool output and paths out of the CLI and the model session.
        raise ScoutError("TOOL_ERROR", f"{Path(args[0]).name} exited with {p.returncode}.",
                         "Verify stream layout, input readability and the installed build.", 1)
    return p.stdout


class Codecs(NamedTuple):
    nvenc: bool = False
    nvdec: bool = False


class Renderer(NamedTuple):
    shots: bool = False
    gopro_max: bool = False
    nvenc: bool = False
    nvdec: bool = False
    original_preview: bool = False
    preview_nvdec: bool = False
    reference_frames: tuple[str, ...] = ()


def renderer_support(exe):
    """Probe the actual command interface. Builds with the same version can differ."""
    if not exe:
        return Renderer()
    try:
        run([exe, "recording", "inspect", "--help"], 10)
        init = run([exe, "shot", "init", "--help"], 10)
        preview = run([exe, "shot", "preview", "--help"], 10)
        export = run([exe, "clip", "export", "--help"], 10)
    except ScoutError:
        return Renderer()
    # Read the allowed values on the flag. The word "camera" elsewhere
    # in the help text does not establish support for raw camera motion.
    option = init.partition(b"--reference-frame")[2].partition(b"--")[0]
    modes = re.search(rb"possible\s+values:\s*([^\]]+)\]", option)
    names = {m.strip().replace(b"-", b"_") for m in modes[1].split(b",")} if modes else set()
    frames = tuple(m for m in REFERENCE_FRAMES if m == "world" or m.encode() in names)
    return Renderer(shots=True, gopro_max=b"GoPro MAX" in init, reference_frames=frames,
                    nvenc=all(b"--encoder" in h and b"nvenc" in h for h in (preview, export)),
                    nvdec=b"--decoder" in export and b"nvdec" in export,
                    original_preview=b"--original" in preview,
                    preview_nvdec=b"--decoder" in preview and b"nvdec" in preview)


@lru_cache(maxsize=8)
def ffmpeg_codecs(exe):
    """Test one in-memory frame. A compiled encoder can lack a usable GPU or driver."""
    if not exe:
        return Codecs()
    args = [exe, "-hide_banner", "-loglevel", "error", "-xerror"]
    pixels = bytes(320 * 180 * 3 // 2)
    try:
        packet = run([*args, "-f", "rawvideo", "-pix_fmt", "yuv420p", "-s", "320x180",
                      "-i", "pipe:0", "-frames:v", 1, "-c:v", "h264_nvenc", "-preset", "p6",
                      "-tune", "hq", "-f", "h264", "pipe:1"], 10, data=pixels)
    except ScoutError:
        return Codecs()
    if not packet:
        return Codecs()
    try:
        frame = run([*args, "-hwaccel", "cuda", "-hwaccel_output_format", "cuda",
                     "-f", "h264", "-i", "pipe:0", "-frames:v", 1, "-vf", "hwdownload,format=nv12",
                     "-f", "rawvideo", "pipe:1"], 10, data=packet)
    except ScoutError:
        return Codecs(nvenc=True)
    return Codecs(nvenc=True, nvdec=len(frame) == len(pixels))


class Config:
    def __init__(self, path=None):
        example = ROOT / "settings.example.toml"
        self.path = Path(path or os.getenv("SISUCUTAI_CONFIG") or ROOT / "settings.local.toml").resolve()
        if self.path == ROOT / "settings.local.toml" and not self.path.exists():
            with self.path.open("xb") as f:
                f.write(example.read_bytes())
        require(self.path.is_file(), "Configuration file missing.", "Use --config PATH or run scripts/setup.ps1.")
        local = tomllib.loads(self.path.read_text(encoding="utf-8-sig"))
        if "config_file" in local:
            require(len(local) == 1 and isinstance(local["config_file"], str) and local["config_file"],
                    "A settings pointer must contain only a nonempty config_file path.")
            self.path = (self.path.parent / local["config_file"]).resolve()
            require(self.path.is_file(), "External configuration file missing.", "Check config_file.")
            local = tomllib.loads(self.path.read_text(encoding="utf-8-sig"))
            require("config_file" not in local, "Configuration pointers cannot be chained.")
        base = self.path.parent
        self.settings = tomllib.loads(example.read_text(encoding="utf-8-sig"))
        for k, v in local.items():
            if isinstance(v, dict):
                self.settings.setdefault(k, {}).update(v)
            else:
                self.settings[k] = v
        self.root = (base / self.settings["data_root"]).resolve()
        self.native_inspector = self.settings.get("native_inspector", "legacy")
        require(self.native_inspector in ("legacy", "sisu360"),
                "Unknown native_inspector. Choose legacy or sisu360.")
        for field in ("sisu360_bare_x4_analysis", "sisu360_bare_x4_preview", "sisu360_bare_x4_export"):
            asset_ids = self.settings.get(field, [])
            require(isinstance(asset_ids, list) and all(isinstance(asset, str) and asset for asset in asset_ids),
                    f"{field} must list confirmed bare X4 asset IDs.")
            setattr(self, field, frozenset(asset_ids))
        self.sisu360_export_backend = self.settings.get("sisu360_export_backend", "cuda")
        require(self.sisu360_export_backend in ("cpu", "cuda", "cuda_nv12"),
                "sisu360_export_backend must be cpu, cuda or cuda_nv12.")
        self.sisu360_export_cq = self.settings.get("sisu360_export_cq", 16)
        require(type(self.sisu360_export_cq) is int and 1 <= self.sisu360_export_cq <= 51,
                "sisu360_export_cq must be an integer from 1 to 51.")
        self.sisu360_preview_cache = self.settings.get("sisu360_preview_cache", False)
        require(type(self.sisu360_preview_cache) is bool, "sisu360_preview_cache must be true or false.")
        layout = self.settings.get("storage_layout", "classic")
        require(layout in ("classic", "split"), "Unknown storage_layout. Choose classic or split.")
        self.split = layout == "split"
        self.profiles = (base / self.settings["profiles_dir"]).resolve()
        self.vision = self.settings["vision"]
        require(self.vision["backend"] in ("mock", "ollama", "codex", "claude", "auto"), "Unsupported vision backend.")
        if self.vision["backend"] in ("codex", "claude", "auto"):
            require(self.vision["backend"] != "codex" or self.vision["model"] == "gpt-6-luna",
                    "The Codex backend uses gpt-6-luna.")
            require(type(self.vision["astra_context"]) is bool, "Use true or false for vision.astra_context.")
            require(type(self.vision["workers"]) is int and 1 <= self.vision["workers"] <= 4,
                    "Choose between one and four analysis workers.")
        names = ("ffmpeg", "ffprobe", "reframe360")
        custom = {k: (base / v).resolve() for k, v in self.settings["tools"].items() if k in names and v}
        self.custom_renderer = "reframe360" in custom
        bundle = self.root / "tools" / "reframe360"
        active = bundle / "active.json"
        self.managed_renderer = None
        if not self.custom_renderer and active.is_file():
            revision = load(active)["commit"]
            require(re.fullmatch("[0-9a-f]{40}", revision), "Invalid managed renderer revision.")
            self.managed_renderer = revision
            custom = {**{k: bundle / revision / (k + ".exe") for k in names}, **custom}
        configured = {k: custom.get(k, (base / "../reframe360/dist" / (k + ".exe")).resolve()) for k in names}
        if self.custom_renderer:
            for name in ("ffmpeg", "ffprobe"):
                if name not in custom:
                    configured[name] = custom["reframe360"].with_name(name + ".exe")
        self.tools = {}
        for name in names:
            if name == "reframe360" and name in custom:
                # Never substitute a different build for an explicitly selected renderer.
                found = configured[name] if configured[name].is_file() else None
            else:
                paths = [configured.get(name), *(p.with_name(name + ".exe") for p in configured.values())]
                found = next((p for p in paths if p and p.is_file()), None) or shutil.which(name)
            self.tools[name] = str(found) if found else None

    @cached_property
    def renderer(self):
        return renderer_support(self.tools["reframe360"])

    def native_tool(self, kind):
        exe = self.tool("reframe360")
        require(self.renderer.shots, "Incompatible reframe360. Install a build with recording, shot and clip commands.")
        if kind == "gopro_max":
            require(self.renderer.gopro_max, "This reframe360 build lacks native GoPro MAX .360 support.",
                    "Install a MAX-capable build and run doctor.", "MAX_UNSUPPORTED")
        return exe

    @cached_property
    def codecs(self):
        return ffmpeg_codecs(self.tools["ffmpeg"])

    @cached_property
    def native_ffmpeg(self):
        # Mirror reframe360's lookup, which can differ from SisuCutAI's FFmpeg.
        override = os.getenv("FFMPEG")
        if override:
            return shutil.which(override)
        if os.name == "nt" and self.tools["reframe360"]:
            sibling = Path(self.tools["reframe360"]).with_name("ffmpeg.exe")
            if sibling.is_file():
                return str(sibling)
        return shutil.which("ffmpeg")

    @cached_property
    def native_codecs(self):
        support = self.renderer
        if not (support.nvenc or support.nvdec):
            return Codecs()
        codecs = ffmpeg_codecs(self.native_ffmpeg)
        return Codecs(support.nvenc and codecs.nvenc, support.nvdec and codecs.nvdec)

    def native_nvdec(self, original):
        """Older builds only accept a decoder on clip export."""
        if original:
            return self.native_codecs.nvdec
        return self.renderer.preview_nvdec and ffmpeg_codecs(self.native_ffmpeg).nvdec

    @property
    def database_dir(self):
        return self.root / "database" if self.split else self.root

    def analysis_dir(self, project):
        folder = self.root / "projects" / identifier(project)
        return folder / "analysis" if self.split else folder

    def allows_source(self, source):
        """Check resolved paths. Split workspaces reserve sources exclusively for inputs."""
        if source.is_relative_to(self.root):
            inputs = self.root / "sources"
            return self.split and inputs.resolve() == inputs and source.is_relative_to(inputs)
        return not self.root.is_relative_to(source)

    def decode_args(self):
        return ["-hwaccel", "cuda"] if self.codecs.nvdec else []

    def encode_args(self, quality=16):
        if self.codecs.nvenc:
            return ["-c:v", "h264_nvenc", "-preset", "p6", "-tune", "hq",
                    "-rc", "vbr", "-cq", quality, "-b:v", 0]
        return ["-c:v", "libx264", "-preset", "veryfast", "-crf", quality]

    def renderer_id(self, kind):
        return fingerprint(Path(self.native_tool(kind)))

    def render_id(self, kind):
        """Keep software and hardware pixels separate, including native software renders."""
        if kind in ("x4", "gopro_max"):
            exe = self.renderer_id(kind)
            ff = fingerprint(Path(self.native_ffmpeg)) if self.native_ffmpeg else None
            return digest("native-shot-v1", kind, exe, ff, self.native_codecs)
        if not self.codecs.nvenc and not self.codecs.nvdec:
            return "software"
        return digest(self.decode_args(), self.encode_args(), fingerprint(Path(self.tool("ffmpeg"))))

    def tool(self, name):
        if not self.tools[name]:
            raise ScoutError("TOOL_MISSING", f"{name} unavailable.", "Check settings.local.toml and doctor.", 1)
        return self.tools[name]

    def ff(self, *args, timeout=300, cwd=None):
        return run([self.tool("ffmpeg"), "-nostdin", "-v", "error", "-xerror", *args], timeout, cwd=cwd)

    def probe(self, path, *args):
        return json.loads(run([self.tool("ffprobe"), "-v", "error", "-of", "json",
                               *(args or ("-show_format", "-show_streams")), path]))


class Catalog:
    """Atomic document checkpoints. Observations and extractions are shared across edits."""
    def __init__(self, cfg, *, readonly=False, initialize=True):
        self.cfg = cfg
        other = cfg.root if cfg.split else cfg.root / "database"
        require(not (other / "scout.sqlite").exists(), "Found a catalogue in another layout.",
                "Check storage_layout before opening or migrating the catalogue.")
        path = cfg.database_dir / "scout.sqlite"
        if readonly or not initialize:
            require(path.is_file(), "No catalogue found. Check the settings and data root.")
            mode = "ro" if readonly else "rw"
            self.db = sqlite3.connect(path.resolve().as_uri()+"?mode="+mode, uri=True, isolation_level=None)
            return
        cfg.database_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, isolation_level=None)
        self.db.execute("PRAGMA journal_mode=WAL")
        self.schema()

    def schema(self, *, upgrade=False):
        from .capture import SCHEMA
        self.db.executescript(("BEGIN IMMEDIATE;" if upgrade else "") + """
            CREATE TABLE IF NOT EXISTS records (
                category TEXT, id TEXT, body TEXT NOT NULL, PRIMARY KEY(category,id)
            );
            CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, project TEXT, command TEXT, started REAL, elapsed REAL, result TEXT
            );
            CREATE TABLE IF NOT EXISTS errors (
                at REAL, sample TEXT, code TEXT, detail TEXT
            );
            CREATE TABLE IF NOT EXISTS library_items (
                project TEXT NOT NULL, asset TEXT NOT NULL, cache_key TEXT NOT NULL,
                state TEXT NOT NULL, expected INTEGER NOT NULL, completed INTEGER NOT NULL,
                issue TEXT, PRIMARY KEY(project,asset)
            );
            CREATE TABLE IF NOT EXISTS schema_versions (
                version INTEGER PRIMARY KEY, applied REAL NOT NULL
            );
            INSERT OR IGNORE INTO schema_versions VALUES(1, unixepoch());

            -- One row per local detector run on one recording. This is where each moment comes from.
            CREATE TABLE IF NOT EXISTS detections (
                id INTEGER PRIMARY KEY,
                content TEXT NOT NULL,      -- SHA-256 of the recording, shared by every project
                detector TEXT NOT NULL,     -- motion or voices
                version TEXT NOT NULL,
                input TEXT NOT NULL,        -- the measured signal, such as the insta360 motion sensor
                model TEXT NOT NULL,        -- optional sound model and its file hash, otherwise empty
                settings TEXT NOT NULL,     -- thresholds as JSON
                start_ms INTEGER NOT NULL,  -- analysed part of the recording
                end_ms INTEGER NOT NULL,
                computed REAL NOT NULL
            );
            CREATE INDEX IF NOT EXISTS detections_by_content ON detections(content, detector);
            CREATE TABLE IF NOT EXISTS moments (
                id INTEGER PRIMARY KEY,
                detection INTEGER NOT NULL REFERENCES detections(id),
                kind TEXT NOT NULL,
                start_ms INTEGER NOT NULL,  -- original video clock
                end_ms INTEGER NOT NULL,
                score REAL NOT NULL,        -- 1 is the detection threshold of this kind
                details TEXT NOT NULL       -- measurements of this kind as JSON
            );
            CREATE INDEX IF NOT EXISTS moments_by_detection ON moments(detection, start_ms);
            CREATE INDEX IF NOT EXISTS moments_by_kind ON moments(kind, score);
            INSERT OR IGNORE INTO schema_versions VALUES(2, unixepoch());
        """ + SCHEMA)

    def get(self, category, key, default=None):
        row = self.db.execute("SELECT body FROM records WHERE category=? AND id=?", (category, key)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, category, key, obj):
        self.db.execute("INSERT OR REPLACE INTO records VALUES (?,?,?)", (category, key, encode(obj)))

    def error(self, sample, code, detail):
        self.db.execute("INSERT INTO errors VALUES (?,?,?,?)", (time.time(), sample, code, detail))

    def backup(self):
        """Snapshot the entire catalogue, including committed WAL pages."""
        folder = self.cfg.root / "backups"
        folder.mkdir(exist_ok=True)
        name = time.strftime("scout-%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:8]
        path = folder / (name + ".sqlite")
        temp = path.with_suffix(".partial")
        dest = sqlite3.connect(temp)
        try:
            self.db.backup(dest)
            require(dest.execute("PRAGMA integrity_check").fetchall() == [("ok",)],
                    "Catalogue backup integrity check failed.")
        finally:
            dest.close()
        temp.replace(path)
        return path

    @contextmanager
    def exclusive(self):
        # A separate database holds the process lock so each sample can commit independently.
        lock = sqlite3.connect(self.cfg.database_dir / "worker.sqlite", timeout=0)
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            lock.close()
            raise ScoutError("BUSY", "A job is already running.", "Retry after it finishes.", 1) from exc
        try:
            yield
        finally:
            lock.close()

    @contextmanager
    def job(self, project, name):
        with self.exclusive(), self._run(project, name) as result:
            yield result

    @contextmanager
    def _run(self, project, name):
        token, start, result = uuid.uuid4().hex, time.monotonic(), {}
        try:
            # With exclusive access, an unfinished row can only be from an earlier process.
            self.db.execute("UPDATE runs SET result=? WHERE result IS NULL",
                            (encode({"error": "INTERRUPTED"}),))
            self.db.execute("INSERT INTO runs VALUES (?,?,?,?,NULL,NULL)", (token, project, name, time.time()))
            yield result
        except BaseException as exc:
            result["error"] = getattr(exc, "code", type(exc).__name__)
            raise
        finally:
            self.db.execute("UPDATE runs SET elapsed=?,result=? WHERE id=?",
                            (time.monotonic() - start, encode(result), token))

    def source(self, project):
        folder = self.get("source", project)
        require(folder, "Unknown project.", "Register it with init --project ID --source DIR.", "PROJECT_NOT_FOUND")
        return Path(folder)

    def edit_dir(self, project, edit):
        return self.cfg.root / "projects" / project / "edits" / edit

    def inventory(self, project):
        inv = self.get("manifest", project)
        require(inv, "No inventory.", "Run scan first.")
        self.check_media(project, inv["assets"].values())
        return inv

    def check_media(self, project, assets):
        roots = [Path(p) for p in self.get("roots", project, [str(self.source(project))])]
        for a in assets:
            for media in [a, a.get("proxy")]:
                if media:
                    p = Path(media["path"])
                    require(any(root.resolve() == root and p.resolve().is_relative_to(root) for root in roots) and p.is_file()
                            and fingerprint(p) == media["quick"], "Source changed or offline.", "Run scan again.")


def fingerprint(path):
    stat = path.stat()
    with path.open("rb") as f:
        start = f.read(65536)
        f.seek(max(0, stat.st_size - 65536))
        end = f.read()
    return [stat.st_size, stat.st_mtime_ns, hashlib.sha256(start + end).hexdigest()]
