"""Local GPS tracks. Native samples use video time and external tracks keep UTC."""
from datetime import datetime, timezone
import math
from pathlib import Path
import re
import struct
from xml.etree import ElementTree

from . import gpmf
from .core import ScoutError, fingerprint, require

VERSION = 1
GPX_LIMIT = 32 * 1024 * 1024


def utc_offset(text):
    """Local time minus UTC, in milliseconds. A missing zone is never guessed."""
    if text == "auto":
        return None
    require(re.fullmatch(r"[+-](?:0\d|1[0-4]):[0-5]\d", text), "Use a UTC offset such as +09:00 or auto.")
    minutes = int(text[1:3]) * 60 + int(text[4:])
    require(minutes <= 14*60, "UTC offset exceeds 14 hours.")
    return minutes * (60000 if text[0] == "+" else -60000)


def _number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (TypeError, ValueError):
        return None


def _utc(text):
    try:
        stamp = datetime.fromisoformat(text.strip())
        if stamp.tzinfo:
            return round(stamp.timestamp() * 1000)
    except (ValueError, OverflowError, OSError):
        pass


def _distance(a, b, lat, lon):
    """Great-circle distance in metres, including crossings of the date line."""
    h = (math.sin(math.radians(lat-a)/2)**2
         + math.cos(math.radians(a)) * math.cos(math.radians(lat)) * math.sin(math.radians(lon-b)/2)**2)
    return 12742000 * math.asin(min(1., math.sqrt(h)))


def gpx(data):
    """Read timed GPX 1.0/1.1 track segments. Never join separate rides or bridge gaps."""
    require(len(data) <= GPX_LIMIT, "GPX file exceeds 32 MiB.")
    require(b"<!DOCTYPE" not in data.replace(b"\0", b""), "GPX document types are unsupported.")
    root = ElementTree.fromstring(data)
    require(root.tag.split("}")[-1] == "gpx", "Expected a GPX document.")
    points, skipped = [], 0
    for track, trk in enumerate(root.findall("{*}trk")):
        segment = 0
        for part in trk.findall("{*}trkseg"):
            segment += 1
            previous = None
            for node in part.findall("{*}trkpt"):
                lat, lon = _number(node.get("lat")), _number(node.get("lon"))
                stamp = _utc(node.findtext("{*}time", ""))
                fix = node.findtext("{*}fix", "").strip().lower()
                if (stamp is None or lat is None or lon is None or not -90 <= lat <= 90
                        or not -180 <= lon <= 180 or fix == "none" or (previous and stamp <= previous[0])):
                    skipped += 1
                    segment += 1
                    previous = None
                    continue
                height = _number(node.findtext("{*}ele")) if fix != "2d" else None
                speed = _number(node.findtext("{*}speed"))
                if previous:
                    dt = stamp - previous[0]
                    if dt > 30000:
                        segment += 1
                    elif speed is None:
                        speed = _distance(previous[1], previous[2], lat, lon) * 1000 / dt
                points.append((stamp, track, segment, stamp, lat, lon, height,
                               speed if speed is not None and speed >= 0 else None, None,
                               {"2d": 2, "3d": 3}.get(fix), _number(node.findtext("{*}pdop"))))
                previous = stamp, lat, lon
    require(points, "No usable timed GPX track points. Check track timestamps and UTC offsets.")
    return points, skipped


def _gps_date(value):
    try:
        stamp = datetime.strptime(bytes(value).decode("ascii").rstrip("\0"), "%y%m%d%H%M%S.%f")
        return round(stamp.replace(tzinfo=timezone.utc).timestamp()*1000)
    except ValueError:
        return None


def native(data, duration_ms):
    """Locate GPS5/GPS9 rows on the CORI clock. GPSU may jump during initial lock."""
    packets, origin = [], None
    for stream in gpmf.streams(data):
        p = {tag: value for tag, _, _, _, value in stream}
        if b"CORI" in p and origin is None and len(p.get(b"STMP", b"")) == 8:
            origin = int.from_bytes(p[b"STMP"], "big")
        if b"GPS9" in p or b"GPS5" in p:
            packets.append(p)
    if not packets:
        return [], 0
    require(origin is not None and all(len(p.get(b"STMP", b"")) == 8 for p in packets),
            "Missing GoPro GPS or video timestamp.")
    stamps = [int.from_bytes(p[b"STMP"], "big") - origin for p in packets]
    points, skipped, segment = [], 0, 0
    step = None
    for i, p in enumerate(packets):
        nine = b"GPS9" in p
        raw = p[b"GPS9" if nine else b"GPS5"]
        width = 9 if nine else 5
        row = struct.Struct(">" + "i"*width)
        require(raw and len(raw) % row.size == 0 and len(p.get(b"SCAL", b"")) == row.size,
                "Invalid GoPro GPS layout.")
        scale = row.unpack(p[b"SCAL"])
        require(min(scale) > 0, "Invalid GoPro GPS scale.")
        nominal = 1_000_000 / (10 if nine else 18)
        if i+1 < len(packets):
            delta = stamps[i+1] - stamps[i]
            require(delta > 0, "GoPro GPS clock moved backwards.")
            step = delta / (len(raw) // row.size)
        if step is None or not nominal/2 <= step <= nominal*2:
            step = nominal
        base = _gps_date(p.get(b"GPSU", b""))
        quality = int.from_bytes(p[b"GPSP"], "big") / 100 if b"GPSP" in p else None
        lock = int.from_bytes(p.get(b"GPSF", b""), "big")
        for j, values in enumerate(row.iter_unpack(raw)):
            ms = round((stamps[i] + j*step)/1000)
            lat, lon, alt, speed, speed3, *extra = (n/s for n, s in zip(values, scale))
            if nine:
                days, seconds, quality, lock = extra
                utc = round((946684800 + days*86400 + seconds)*1000)
            else:
                utc = base + round(j*step/1000) if base is not None else None
            if (not 0 <= ms < duration_ms or lock not in (2, 3) or not (lat or lon)
                    or not -90 <= lat <= 90 or not -180 <= lon <= 180):
                skipped += 1
                segment += 1
                continue
            if points:
                require(ms > points[-1][0], "Overlapping GoPro GPS packets.")
                if ms - points[-1][0] > 1000:
                    segment += 1
            points.append((ms, 0, segment, utc, lat, lon, alt if lock == 3 else None,
                           speed if speed >= 0 else None, speed3 if lock == 3 and speed3 >= 0 else None,
                           int(lock), quality))
    return points, skipped


def _store(cat, content, path, asset, verify):
    source = "gopro_max" if asset else "gpx"
    db = cat.db
    old = db.execute("SELECT points,skipped FROM gps_files WHERE content=? AND source=? AND version=?",
                     (content, source, VERSION)).fetchone()
    if old and not verify:
        return *old, True
    before = fingerprint(path)
    if asset:
        require(before == asset["quick"], "MAX original changed during import.")
        points, skipped = native(gpmf.max_data(cat.cfg, asset), asset["duration_ms"])
    else:
        require(before[0] <= GPX_LIMIT, "GPX file exceeds 32 MiB.")
        points, skipped = gpx(path.read_bytes())
    require(fingerprint(path) == before, "GPS source changed during import.")
    with db:
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM gps_points WHERE content=?", (content,))
        db.execute("INSERT OR REPLACE INTO gps_files VALUES(?,?,?,?,?)",
                   (content, source, VERSION, len(points), skipped))
        db.executemany("INSERT INTO gps_points VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                       ((content, *values) for values in points))
    return len(points), skipped, False


def collect(cat, manifest, paths, identify, verify, tick):
    """Cache each track once. Only the current set of GPX hashes belongs to this project."""
    assets = [a for a in manifest["assets"].values() if a["kind"] == "gopro_max"]
    if not paths and not assets:
        return
    files, failed = [], []
    sources = [(Path(a["path"]), a) for a in assets] + [(p, None) for p in paths]
    reused = total = skipped = 0
    for path, asset in sources:
        if tick:
            tick()
        try:
            content = asset["sha256"] if asset else identify(path)
            if content in files:
                continue
            count, missing, cached = _store(cat, content, path, asset, verify)
            if not asset:
                files.append(content)
            total += count
            skipped += missing
            reused += int(cached)
        except (ScoutError, OSError, ElementTree.ParseError, ValueError, LookupError, struct.error) as exc:
            failed.append(dict(ref=asset["asset_id"] if asset else "gpx-"+str(paths.index(path)+1),
                               reason=str(exc) if isinstance(exc, ScoutError) else "Cannot read GPS data."))
    manifest["gpx"] = files
    manifest["summary"]["gps"] = dict(gpx_files=len(files), points=total, skipped=skipped, reused=reused, failed=failed)


def coverage(cat, project):
    """Return recording-relative coverage without exposing coordinates or source paths."""
    from .archive import install_views
    install_views(cat.db)
    rows = cat.db.execute("""
        SELECT v.asset_id, v.gpx_clock, m.source, m.points, m.first_ms, m.last_ms, m.candidates
        FROM archive_gps_clocks v LEFT JOIN archive_gps_matches m
          ON m.project=v.project AND m.asset_id=v.asset_id
        WHERE v.project=? ORDER BY v.asset_id""", (project,))
    manifest = cat.get("manifest", project)
    external = bool(manifest.get("gpx"))
    result = {}
    for aid, basis, source, count, first, last, candidates in rows:
        if candidates == 1:
            result[aid] = dict(source=source, points=count, first_ms=first, last_ms=last)
        elif candidates:
            result[aid] = dict(issue="ambiguous", candidates=candidates)
        elif external:
            result[aid] = dict(issue=basis if basis in ("missing_time", "needs_utc_offset") else "no_overlap")
        else:
            result[aid] = dict(issue="no_usable_fix")
        if external and source != "gopro_max":
            result[aid]["gpx_clock"] = basis
    return result
