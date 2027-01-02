"""Run a bounded SELECT on a dedicated read-only connection to the local catalogue."""
from functools import lru_cache
import math
from pathlib import Path
import sqlite3
import time

from . import adaptive, audio, feedback, providers, published, recap, scout
from .core import Catalog, ScoutError, encode, require

SCHEMA = Path(__file__).with_name("sql") / "archive.sql"
MAX_SQL = 65536
MAX_OUTPUT = 4*1024*1024


def install_views(db):
    if not db.execute("SELECT 1 FROM sqlite_temp_master WHERE name='archive_sources'").fetchone():
        db.executescript(SCHEMA.read_text(encoding="utf-8"))


def views(cat):
    db = cat.db
    require(db.execute("SELECT 1 FROM sqlite_master WHERE name='recording_metadata'").fetchone(),
            "Run upgrade to add the recording metadata table.")
    db.create_function("sound_key", 3, lambda h, a, b: audio.index_key(dict(sha256=h, range=[a, b])))
    db.create_function("active_feedback", 1, lambda p: encode(feedback.active(cat, p)))
    install_views(db)
    db.execute("BEGIN")
    # Initialise the SQLite JSON table module before installing the read-only authorizer.
    db.execute("SELECT 1 FROM json_each('[]')").close()

    @lru_cache(maxsize=1)
    def used():
        return published.ranges(cat)

    def overlap(content, aid, lo, hi):
        return bool(published.matching(used(), dict(sha256=content, asset_id=aid), lo, hi))

    @lru_cache(maxsize=1)
    def manifest(p):
        return cat.get("manifest", p)

    @lru_cache(maxsize=1)
    def pilot(p):
        inv = manifest(p)
        engines = providers.engines(cat) if providers.service(cat.cfg) else [scout.engine(cat)]
        return [k for v in engines for k in cat.get("samples", scout.active_sample_index_key(cat, p, inv, v), {})]

    def visual(p, aid):
        # Resolve one recording at a time using the same corrections as recap.
        inv = manifest(p)
        if not inv or aid not in inv["assets"]:
            return "[]"
        a = inv["assets"][aid]
        out = []
        if cat.get("roots", p):
            for item in adaptive.items(cat, a):
                out.append(dict(item, analysis="adaptive"))
            signals = cat.get("recap_signal", recap.signal_key(a))
            if signals:
                from .viewpoint import stable_mounts
                legacy = []
                for times in recap.sample_groups(signals, a["range"][1]):
                    batch = recap.saved_batch(cat, a, times)
                    if batch:
                        legacy.extend(batch["items"])
                out.extend(dict(item, analysis="legacy") for item in stable_mounts(legacy))
            row = db.execute("SELECT cache_key FROM library_items WHERE project=? AND asset=?", (p, aid)).fetchone()
            keys = cat.get("analysis", row[0], {}).get("samples", []) if row else []
            mode = "dense"
        else:
            keys, mode = pilot(p), "pilot"
        for key in keys:
            sample = cat.get("observations", key)
            if sample and sample["asset_id"] == aid:
                out.append(dict(sample["observation"], analysis=mode, t=sample["t"]))
        return encode(out)

    db.create_function("visual_samples", 2, visual)
    db.create_function("was_published", 4, overlap)


def query(cfg, sql, limit=100):
    require(sql.strip() and len(sql.encode()) <= MAX_SQL, "Supply one query of at most 64 KiB.")
    require(1 <= limit <= 1000, "Choose a result limit from 1 to 1000.")
    cat = Catalog(cfg, readonly=True)
    db = cat.db
    try:
        views(cat)
        db.execute("PRAGMA query_only=ON")
        db.setlimit(sqlite3.SQLITE_LIMIT_ATTACHED, 0)
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16*1024*1024)
        db.setlimit(sqlite3.SQLITE_LIMIT_COLUMN, 100)
        db.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH, 80)
        db.setlimit(sqlite3.SQLITE_LIMIT_COMPOUND_SELECT, 12)
        db.setlimit(sqlite3.SQLITE_LIMIT_VDBE_OP, 50000)

        def authorize(action, obj, arg, database, via):
            if action in (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ):
                return sqlite3.SQLITE_OK
            if action == sqlite3.SQLITE_FUNCTION and arg.lower() not in ("load_extension", "writefile", "readfile"):
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_DENY

        db.set_authorizer(authorize)
        deadline = time.monotonic()+10
        db.set_progress_handler(lambda: time.monotonic() > deadline, 2000)
        cursor = db.execute(sql)
        require(cursor.description, "Expected a SELECT query.")
        columns = [c[0] for c in cursor.description]
        require(len(columns) == len(set(columns)), "Use distinct column aliases.")
        rows, size, truncated = [], 0, False
        for row in cursor:
            if len(rows) == limit:
                truncated = True
                break
            require(all(not isinstance(v, bytes) and (not isinstance(v, float) or math.isfinite(v)) for v in row),
                    "Return only finite numbers, text and NULL.")
            item = dict(zip(columns, row))
            size += len(encode(item).encode())
            require(size <= MAX_OUTPUT, "Result exceeds 4 MiB. Select fewer fields or rows.")
            rows.append(item)
        return dict(columns=columns, items=rows, truncated=truncated)
    except (sqlite3.Error, MemoryError, UnicodeError, OverflowError) as exc:
        raise ScoutError("INVALID_QUERY", f"Query rejected: {exc}", "See docs/DATABASE.md for the query schema.") from exc
    finally:
        db.close()
