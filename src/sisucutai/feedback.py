"""Project-local editorial decisions. Preserve history and immutable earlier edits."""
import time

from .core import load, require

ACTIONS = ("prefer", "avoid", "keep", "reject", "wider", "reframe", "clear")


def active(cat, project):
    latest = {}
    for entry in cat.get("feedback", project, []):
        key = (entry["asset_id"], entry["start_ms"], entry["end_ms"], entry["tag"])
        if entry["action"] == "clear":
            latest.pop(key, None)
        else:
            group = latest.setdefault(key, {})
            field = "camera" if entry["action"] in ("wider", "reframe") else "selection"
            group[field] = entry
    return [item for group in latest.values() for item in group.values()]


def command(cat, args):
    p = args.project
    history = cat.get("feedback", p, [])
    if not args.action:
        return dict(items=history if args.history else active(cat,p))
    inv = cat.get("manifest", p)
    require(inv and not args.history, "Use an indexed project and omit --history when adding feedback.")
    aid, lo, hi, tag = args.asset, args.start_ms, args.end_ms, args.tag
    if args.shot or args.edit or args.revision is not None:
        require(args.edit and args.shot and args.revision and args.revision > 0 and
                not aid and lo is None and hi is None and not tag, "Use --edit, --revision and --shot together.")
        data = load(cat.edit_dir(p, args.edit)/f"v{args.revision:03d}"/"plan.json")
        shot = next((s for s in data["shots"] if s["shot_id"] == args.shot), None)
        require(shot, "Unknown shot.")
        aid, lo, hi = shot["asset_id"], shot["source_in_ms"], shot["source_out_ms"]
    if tag:
        require(not aid and lo is None and hi is None and args.action in ("prefer", "avoid", "clear"),
                "A tag preference accepts prefer, avoid or clear.")
        tag = tag.strip().lower().replace(" ", "_")
        require(0 < len(tag) <= 80, "Choose a short, non-empty tag.")
    else:
        require(aid in inv["assets"], "Choose a current recording.")
        a, b = inv["assets"][aid]["range"]
        require(lo is not None and hi is not None and a <= lo < hi <= b, "Use a bounded source interval in ms.")
    require(len(args.note) <= 1000, "Maximum note length is 1000 characters.")
    row = dict(id=len(history)+1, at=time.time(), asset_id=aid, start_ms=lo, end_ms=hi, tag=tag,
               action=args.action, note=args.note, edit=args.edit, revision=args.revision, shot=args.shot)
    cat.put("feedback", p, [*history, row])
    return row


def matches(entries, aid, lo, hi, tags=()):
    return [e for e in entries if (e["tag"] and e["tag"] in tags) or
            (e["asset_id"] == aid and e["start_ms"] < hi and lo < e["end_ms"])]


def adjust(entries, aid, t, tags, value):
    hits = matches(entries, aid, t, t+1, tags)
    actions = {e["action"] for e in hits}
    if "reject" in actions:
        return None, hits
    bonus = (.9 if "keep" in actions else .25 if "prefer" in actions else 0)
    return value+bonus-(.35 if "avoid" in actions else 0), hits


def constrain(entries, shots, edit):
    """Apply exclusions to the entire trim and protect explicitly kept source ranges."""
    for shot in shots:
        hits = matches(entries, shot["asset_id"], shot["source_in_ms"], shot["source_out_ms"])
        require(not any(e["action"] == "reject" for e in hits),
                f"{shot['shot_id']} overlaps a rejected range.", "Trim the shot or clear the feedback.")
        if shot.get("locked"):
            continue
        shot.pop("feedback_ids", None)
        shot.pop("framing_review", None)
        if hits:
            shot["feedback_ids"] = [e["id"] for e in hits]
            shot["framing_review"] = any(e["action"] in ("reframe", "wider") for e in hits)
    for e in entries:
        if e["action"] == "keep" and e["edit"] == edit:
            require(any(s["asset_id"] == e["asset_id"] and s["source_in_ms"] <= e["start_ms"]
                        and s["source_out_ms"] >= e["end_ms"] for s in shots),
                    f"Missing kept interval from decision {e['id']}.",
                    "Restore the protected source range or clear the decision.")
