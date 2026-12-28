"""Remember which source ranges have appeared in published films. Reuse is always allowed."""
import json
import time

from .core import digest, load, require


def command(cat, args):
    p = args.project
    rows = cat.get("published", p, [])
    if not args.edit:
        require(args.revision is None and not args.remove, "Use --edit and --revision together.")
        return dict(items=[dict({k: v for k, v in r.items() if k != "shots"}, shots=len(r["shots"])) for r in rows])
    require(args.revision and args.revision > 0, "Use --edit and --revision together.")
    same = [r for r in rows if (r["edit"], r["revision"]) == (args.edit, args.revision)]
    others = [r for r in rows if r not in same]
    if args.remove:
        require(same, "This revision is not marked as published.")
        cat.put("published", p, others)
        return dict(removed=args.edit, revision=args.revision)
    data = load(cat.edit_dir(p, args.edit)/f"v{args.revision:03d}"/"plan.json")
    assets = cat.get("manifest", p)["assets"]
    shots = [dict(shot_id=s["shot_id"], asset_id=s["asset_id"], start_ms=s["source_in_ms"], end_ms=s["source_out_ms"],
                  # A content hash still matches after a move or in another project.
                  source_project=s.get("source_project", p),
                  sha256=s.get("sha256") or assets.get(s["asset_id"], {}).get("sha256")) for s in data["shots"]]
    row = dict(at=time.time(), edit=args.edit, revision=args.revision, date=args.date, note=args.note,
               name=args.name or data.get("script", {}).get("name", args.edit), plan=digest(data), shots=shots)
    cat.put("published", p, [*others, row])
    return dict(row, shots=len(shots), seconds=sum(s["end_ms"]-s["start_ms"] for s in shots)/1000)


def ranges(cat):
    """Collect every published source range on this machine."""
    return [dict(s, name=row["name"], edit=row["edit"], project=project)
            for project, body in cat.db.execute("SELECT id,body FROM records WHERE category='published' ORDER BY id")
            for row in json.loads(body) for s in row["shots"]]


def matching(used, a, lo, hi):
    return [r for r in used if (r["sha256"] == a["sha256"] if r["sha256"] else r["asset_id"] == a["asset_id"])
            and r["start_ms"] < hi and lo < r["end_ms"]]


def names(used, a, lo, hi):
    return sorted({r["name"] for r in matching(used, a, lo, hi)})


def reuse(cat, assets, shots, edit=None, project=None):
    """Report overlap with earlier published edits as information, never as an error."""
    used = [r for r in ranges(cat) if r["edit"] != edit or (project and r["project"] != project)]
    rows, total, repeated = [], 0, 0
    for s in shots:
        lo, hi = s["source_in_ms"], s["source_out_ms"]
        total += hi-lo
        hits = matching(used, assets[s["asset_id"]], lo, hi)
        if hits:
            covered, end = 0, lo
            for r in sorted(hits, key=lambda r: r["start_ms"]):
                covered += max(0, min(hi, r["end_ms"])-max(end, r["start_ms"]))
                end = max(end, min(hi, r["end_ms"]))
            repeated += covered
            rows.append(dict(shot_id=s["shot_id"], seconds=round(covered/1000, 2),
                             published_in=sorted({r["name"] for r in hits})))
    return dict(shots=rows, new_share=round(1-repeated/total, 3) if total else 1)
