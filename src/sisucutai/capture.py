"""Read local recording metadata, independent of the public inventory and the video clock."""
from datetime import datetime
import math
import re
import struct

from .core import ScoutError, fingerprint

VERSION = 1
SCHEMA = """
CREATE TABLE IF NOT EXISTS recording_metadata (
    content TEXT PRIMARY KEY, version INTEGER NOT NULL,
    creation_time TEXT, camera_time TEXT, time_source TEXT, camera_model TEXT,
    latitude REAL CHECK(latitude BETWEEN -90 AND 90),
    longitude REAL CHECK(longitude BETWEEN -180 AND 180),
    altitude_m REAL, location_source TEXT,
    CHECK((latitude IS NULL) = (longitude IS NULL))
);
INSERT OR IGNORE INTO schema_versions VALUES(3, unixepoch());
"""


def timestamp(value):
    """Preserve an explicit offset. Camera wall times without a zone stay naive."""
    try:
        text = re.sub(r"^(\d{4}):(\d\d):(\d\d)", r"\1-\2-\3", str(value).strip())
        text = re.sub(r"([+-]\d\d)(\d\d)$", r"\1:\2", text)
        dt = datetime.fromisoformat(text)
        if dt.year > 1904:
            return dt.isoformat()
    except ValueError:
        pass


def point(lat, lon, alt, source):
    if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon):
        return lat, lon, alt if alt is not None and math.isfinite(alt) else None, source


def iso6709(value):
    match = re.fullmatch(r"([+-]\d{2}(?:\.\d+)?)([+-]\d{3}(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?/?",
                         str(value).strip())
    if match:
        lat, lon, alt = match.groups()
        return point(float(lat), float(lon), float(alt) if alt else None, "ISO 6709")


def insta(path):
    """Read only the camera info and GPS entries in the X4 trailer index."""
    from .motion import INSTA360, _fields
    model = None
    with path.open("rb") as f:
        end = f.seek(0, 2)
        if end < 78:
            return None, None
        f.seek(-78, 2)
        tail = f.read(78)
        size, = struct.unpack_from("<I", tail, 2)
        total, = struct.unpack_from("<I", tail, 38)
        if tail[46:] != INSTA360 or size % 10 or size > 2560 or not 78+size <= total <= end:
            return None, None
        f.seek(-78-size, 2)
        table = f.read(size)
        location = None
        for kind, _, n, off in struct.iter_unpack("<BBII", table):
            if not n or kind not in (1, 7) or off+n > total-78-size:
                continue
            f.seek(end-total+off)
            if kind == 1 and n <= 1024*1024:
                name = _fields(f.read(n)).get(2)
                if isinstance(name, bytes):
                    model = name.decode("utf8", "replace")[:80]
            if kind == 7 and n % 53 == 0:
                for _ in range(min(n//53, 100000)):
                    _, _, fix, lat, ns, lon, ew, _, _, alt = struct.unpack("<QHcdcdcddd", f.read(53))
                    if fix == b"A" and ns in (b"N", b"S") and ew in (b"E", b"W"):
                        location = point(abs(lat)*(-1 if ns == b"S" else 1), abs(lon)*(-1 if ew == b"W" else 1),
                                         alt, "Insta360 GPS")
                        if location:
                            break
        return model, location


def gopro(data):
    """Find the first scaled GPS5 or GPS9 fix inside GPMF device streams."""
    def entries(chunk, depth):
        i, scale, fix = 0, (), 0
        while i+8 <= len(chunk):
            key, typ, size, count = struct.unpack_from(">4scBH", chunk, i)
            i += 8
            n = size*count
            if i+n > len(chunk):
                return
            body = chunk[i:i+n]
            i += (n+3) & ~3
            if key in (b"DEVC", b"STRM") and depth < 3:
                yield from entries(body, depth+1)
            elif key == b"GPSF" and n in (1, 2, 4):
                fix = int.from_bytes(body, "big")
            elif key == b"SCAL" and size in (1, 2, 4) and count <= 32:
                scale = [int.from_bytes(body[j:j+size], "big", signed=typ.islower()) for j in range(0, n, size)]
            elif (key, size) in ((b"GPS5", 20), (b"GPS9", 36)) and len(scale) >= 3 and all(scale[:3]):
                for j in range(0, n, size):
                    lock = struct.unpack_from(">i", body, j+32)[0] if size == 36 else fix
                    if lock in (2, 3):
                        lat, lon, alt = struct.unpack_from(">iii", body, j)
                        yield point(lat/scale[0], lon/scale[1], alt/scale[2] if lock == 3 else None, "GoPro GPS")
    return next((p for p in entries(memoryview(data), 0) if p), None)


def read(cfg, path, info):
    tags = {}
    for stream in info.get("streams", []):
        if stream.get("codec_type") == "video":
            tags.update(stream.get("tags", {}))
    tags.update(info.get("format", {}).get("tags", {}))
    tags = {k.lower(): v for k, v in tags.items()}
    created = timestamp(tags.get("creation_time"))
    wall = timestamp(tags.get("com.apple.quicktime.creationdate"))
    origin = "QuickTime" if wall else None
    if not wall and path.suffix.lower() == ".insv":
        match = re.match(r"VID_(\d{8})_(\d{6})_", path.name, re.I)
        if match:
            wall = timestamp("T".join(match.groups()))
            origin = "X4 filename" if wall else None
    model = tags.get("com.apple.quicktime.model") or tags.get("model")
    location = None
    for name in ("com.apple.quicktime.location.iso6709", "location", "location-eng"):
        location = iso6709(tags.get(name))
        if location:
            break
    if path.suffix.lower() == ".insv":
        try:
            camera, gps = insta(path)
            model, location = camera or model, gps or location
        except (ValueError, KeyError, IndexError, struct.error, ScoutError, OSError):
            pass
    if not location:
        for stream in info.get("streams", []):
            if stream.get("codec_tag_string") == "gpmd":
                try:
                    raw = cfg.ff("-i", path, "-map", f"0:{stream['index']}", "-c", "copy", "-fs", "16777216",
                                 "-f", "data", "-")
                    location = gopro(raw)
                except (KeyError, ScoutError, OSError, struct.error):
                    pass
                break
    return (created, wall, origin, model, *(location or (None, None, None, None)))


def store(cat, content, values):
    cat.db.execute("INSERT OR REPLACE INTO recording_metadata VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (content, VERSION, *values))


def known(cat, content):
    return cat.db.execute("SELECT 1 FROM recording_metadata WHERE content=? AND version=?",
                          (content, VERSION)).fetchone()


def refresh(cat, content, path):
    """A missing probe must leave the metadata eligible for a later retry."""
    try:
        before = fingerprint(path)
        values = read(cat.cfg, path, cat.cfg.probe(path))
        if fingerprint(path) != before:
            return False
    except (OSError, ScoutError, ValueError, KeyError):
        return False
    store(cat, content, values)
    return True
