"""Apply historical context corrections without changing the saved observations."""


def apply(base,turns):
    by_time={s["t"]:s for b in base for s in b["items"]}
    for b in turns:
        for change in b.get("corrections",[]):
            s=by_time[change["t"]]
            s.update(change["update"])
            s["correction"]=dict(turn=b["turn"],reason=change["reason"],evidence_ms=change["evidence_ms"])
    return base
