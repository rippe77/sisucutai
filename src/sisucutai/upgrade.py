"""Upgrade existing catalogues without re-indexing or running inference."""
from pathlib import Path

from . import capture
from .core import Catalog, ScoutError, require


def upgrade(cfg):
    cat = Catalog(cfg, initialize=False)
    try:
        with cat.exclusive():
            db = cat.db
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            require("records" in tables, "Unrecognised catalogue.")
            version = 0
            if "schema_versions" in tables:
                version = db.execute("SELECT coalesce(max(version),0) FROM schema_versions").fetchone()[0]
            require(version <= capture.SCHEMA_VERSION, "This catalogue needs a newer installation.")
            backup = cat.backup()
            try:
                cat.schema(upgrade=True)
                sources = {}
                for project, in db.execute("SELECT id FROM records WHERE category='manifest' ORDER BY id"):
                    for a in cat.get("manifest", project)["assets"].values():
                        sources.setdefault(a["sha256"], []).append((project, a))
                skipped, updated, pending = 0, 0, []
                for content, copies in sources.items():
                    if capture.known(cat, content):
                        skipped += 1
                        continue
                    for project, a in copies:
                        try:
                            original = {k: v for k, v in a.items() if k != "proxy"}
                            cat.check_media(project, [original])
                        except (ScoutError, OSError):
                            continue
                        if capture.refresh(cat, content, Path(a["path"])):
                            updated += 1
                            break
                    else:
                        pending.append(copies[0][1]["asset_id"])
                require(db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
                        and not db.execute("PRAGMA foreign_key_check").fetchone(), "Catalogue integrity check failed.")
                db.commit()
            except BaseException:
                db.rollback()
                raise
            return dict(previous=version, version=capture.SCHEMA_VERSION, backup_path=str(backup), recordings=len(sources),
                        updated=updated, unchanged=skipped, pending=pending)
    finally:
        cat.db.close()
