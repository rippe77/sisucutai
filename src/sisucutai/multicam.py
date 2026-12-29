"""Camera identity, corrected time intersections and explicit pair decisions."""
from datetime import date
import sqlite3

from . import archive, sync
from .core import require


def rows(db, sql, *params):
    cursor = db.cursor()
    cursor.row_factory = sqlite3.Row
    return [dict(row) for row in cursor.execute(sql, params)]


def cameras(db, project):
    return rows(db, """
        SELECT camera_id, camera_label, camera_model, count(*) recordings
        FROM archive_camera_clips WHERE project=? GROUP BY camera_id,camera_label,camera_model
        ORDER BY camera_id,camera_model""", project)


def configure(db, args, assets):
    p, camera = args.project, args.camera
    if args.action == "assign":
        require(args.asset and bool(camera) != args.clear, "Supply --asset and either --camera or --clear.")
        require(all(a in assets for a in args.asset), "Unknown recording.")
        if camera:
            db.execute("INSERT OR IGNORE INTO camera_units(camera_id,source) VALUES(?,'manual')", (camera,))
        db.executemany("INSERT INTO camera_assignments(content,manual_id) VALUES(?,?) "
                       "ON CONFLICT(content) DO UPDATE SET manual_id=excluded.manual_id",
                       [(assets[a]["sha256"], camera) for a in args.asset])
        return
    require(camera and any(c["camera_id"] == camera for c in cameras(db, p)), "Choose a camera in this project.")
    if args.action == "label":
        require((args.label is not None) != args.clear, "Supply --label or --clear.")
        if not args.clear:
            require(1 <= len(args.label.strip()) <= 80 and args.label.isprintable(), "Use a short camera name.")
        db.execute("UPDATE camera_units SET label=? WHERE camera_id=?", (args.label, camera))
        return
    require((args.offset_ms is not None) != args.clear, "Supply --offset-ms or --clear.")
    day = args.day or ""
    if args.day is not None:
        require(day and date.fromisoformat(day).isoformat() == day, "Use a camera date in YYYY-MM-DD format.")
    if args.clear:
        db.execute("DELETE FROM camera_clocks WHERE project=? AND camera_id=? AND day=?", (p, camera, day))
    else:
        require(abs(args.offset_ms) <= 10**14, "Clock correction is out of range.")
        db.execute("INSERT OR REPLACE INTO camera_clocks VALUES(?,?,?,?)", (p, camera, day, args.offset_ms))


def oriented(pair, first):
    """Report the lag and the source ranges in the caller's order."""
    if pair["asset_a"] != first:
        for a, b in (("asset_a", "asset_b"), ("camera_a", "camera_b"), ("offset_a_ms", "offset_b_ms"),
                     ("a_start_ms", "b_start_ms"), ("a_end_ms", "b_end_ms")):
            pair[a], pair[b] = pair[b], pair[a]
        for field in ("lag_ms", "clock_lag_ms"):
            if pair[field] is not None:
                pair[field] *= -1
    if (pair["status"] == "confirmed" and pair["method"] != "clock" and pair["clock_lag_ms"] is not None
            and pair["camera_b"] and pair["overlap_ms"]):
        pair["suggested_offset_b_ms"] = pair["offset_b_ms"] + pair["clock_lag_ms"] - pair["lag_ms"]
    return pair


def change_pair(cat, args, assets):
    db, p, action = cat.db, args.project, args.action
    require(args.pair and all(i in assets for i in args.pair), "Choose two recording IDs with --pair A B.")
    first, second = args.pair
    a, b = assets[first], assets[second]
    x, y = a["sha256"], b["sha256"]
    require(x != y, "Choose different recordings.")
    key = (p, min(x, y), max(x, y))
    if args.at_ms:
        require(all(s["range"][0] <= t < s["range"][1] for s, t in zip((a, b), args.at_ms)),
                "Both anchors must be within the permitted source ranges.")

    def current():
        found = rows(db, "SELECT * FROM archive_multicam WHERE project=? AND asset_a=? AND asset_b=?",
                     p, *([first, second] if x < y else [second, first]))
        return oriented(found[0], first) if found else None

    if action == "reset":
        db.execute("DELETE FROM multicam_pairs WHERE project=? AND content_a=? AND content_b=?", key)
        return dict(pair=current())
    old = current()
    if action == "list":
        return dict(pair=old)
    if action != "reject":
        units = rows(db, "SELECT camera_id FROM archive_camera_clips WHERE project=? AND asset_id IN (?,?)",
                     p, first, second)
        require(not units[0]["camera_id"] or units[0]["camera_id"] != units[1]["camera_id"],
                "Both recordings belong to one camera.", "Check camera assignments first.")
        require(not old or old["status"] != "rejected", "Reset the rejected pair first.")

    status, method, lag, score = "confirmed", None, None, None
    if action == "reject":
        status = "rejected"
    elif action == "sync":
        require(not old or old["method"] != "manual", "Reset manual alignment before replacing it.")
        cat.check_media(p, [{k: v for k, v in s.items() if k != "proxy"} for s in (a, b)])
        hint = args.at_ms
        if not hint and old and old["overlap_ms"]:
            hint = [(old[k+"_start_ms"]+old[k+"_end_ms"])//2 for k in ("a", "b")]
        result = sync.measure(cat.cfg, a, b, hint)
        if not result:
            return dict(pair=old, matched=False, reason="No distinct shared audio. Check a visible instant manually.")
        lag, score = result
        method = "audio"
        if not old or old["status"] != "confirmed":
            status = "proposed"
    elif args.at_ms:
        lag, method = args.at_ms[1]-args.at_ms[0], "manual"
    else:
        require(old and old["overlap_ms"], "No shared interval. Use sync or confirm with --at-ms A B.")
        if old["method"] != "clock":
            method, lag, score = old["method"], old["lag_ms"], old["score"]

    db.execute("INSERT OR REPLACE INTO multicam_pairs VALUES(?,?,?,?,?,?,?)",
               (*key, status, method, -lag if x > y and lag is not None else lag, score))
    pair = current()
    require(action == "reject" or pair and pair["overlap_ms"], "No shared interval within the selected ranges.")
    return dict(pair=pair, matched=True) if action == "sync" else dict(pair=pair)


def command(cat, args):
    p, action, db = args.project, args.action, cat.db
    allowed = dict(list={"pair"}, assign={"asset", "camera", "clear"}, label={"camera", "label", "clear"},
                   clock={"camera", "day", "offset_ms", "clear"}, sync={"pair", "at_ms"},
                   confirm={"pair", "at_ms"}, reject={"pair"}, reset={"pair"})
    for name in set.union(*allowed.values()) - allowed[action]:
        value = getattr(args, name)
        require(value is None or value is False, f"Unexpected --{name.replace('_','-')} for {action}.")
    manifest = cat.get("manifest", p)
    require(manifest, "Index or scan the project first.")
    archive.install_views(db)
    with db:
        db.execute("BEGIN")
        if action in ("assign", "label", "clock"):
            configure(db, args, manifest["assets"])
        elif action != "list" or args.pair:
            return change_pair(cat, args, manifest["assets"])
        pairs = rows(db, "SELECT * FROM archive_multicam WHERE project=? AND status <> 'rejected' "
                     "ORDER BY overlap_ms DESC,asset_a,asset_b LIMIT 101", p)
        clocks = rows(db, "SELECT camera_id,day,offset_ms FROM camera_clocks WHERE project=? ORDER BY camera_id,day", p)
        return dict(cameras=cameras(db, p), clocks=clocks, items=pairs[:100], truncated=len(pairs) > 100)
