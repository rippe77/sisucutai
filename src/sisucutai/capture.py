"""Read local recording metadata, independent of the public inventory and the video clock."""
from datetime import datetime
import math
import re
import struct
import uuid

from . import gpmf
from .core import ScoutError, digest, fingerprint

VERSION = 2
SCHEMA_VERSION = 5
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
CREATE TABLE IF NOT EXISTS camera_units (
    camera_id TEXT PRIMARY KEY, identity_hash TEXT UNIQUE, source TEXT NOT NULL, label TEXT
);
CREATE TABLE IF NOT EXISTS camera_assignments (
    content TEXT PRIMARY KEY, detected_id TEXT REFERENCES camera_units,
    manual_id TEXT REFERENCES camera_units
);
CREATE TABLE IF NOT EXISTS camera_clocks (
    project TEXT NOT NULL, camera_id TEXT NOT NULL REFERENCES camera_units,
    day TEXT NOT NULL, offset_ms INTEGER NOT NULL,
    PRIMARY KEY(project, camera_id, day)
);
CREATE TABLE IF NOT EXISTS multicam_pairs (
    project TEXT NOT NULL, content_a TEXT NOT NULL, content_b TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('proposed','confirmed','rejected')),
    method TEXT CHECK(method IN ('audio','manual')), lag_ms INTEGER, score REAL,
    PRIMARY KEY(project, content_a, content_b), CHECK(content_a < content_b),
    CHECK((method IS NULL) = (lag_ms IS NULL)),
    CHECK((method IS 'audio') = (score IS NOT NULL))
);
INSERT OR IGNORE INTO schema_versions VALUES(4, unixepoch());
CREATE TABLE IF NOT EXISTS gps_files (
    content TEXT PRIMARY KEY, source TEXT NOT NULL CHECK(source IN ('gopro_max','gpx')),
    version INTEGER NOT NULL, points INTEGER NOT NULL, skipped INTEGER NOT NULL
);
-- MAX at_ms is relative to the first video frame. GPX at_ms is UTC Unix time.
CREATE TABLE IF NOT EXISTS gps_points (
    content TEXT NOT NULL REFERENCES gps_files, at_ms INTEGER NOT NULL,
    track INTEGER NOT NULL, segment INTEGER NOT NULL, utc_ms INTEGER,
    latitude REAL NOT NULL CHECK(latitude BETWEEN -90 AND 90),
    longitude REAL NOT NULL CHECK(longitude BETWEEN -180 AND 180),
    altitude_m REAL, speed_m_s REAL, speed_3d_m_s REAL, fix INTEGER, dop REAL,
    PRIMARY KEY(content,at_ms,track,segment)
) WITHOUT ROWID;
INSERT OR IGNORE INTO schema_versions VALUES(5, unixepoch());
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


def identity(source, raw):
    """Keep only a vendor-specific fingerprint. A stream ID or model cannot identify a unit."""
    if isinstance(raw, bytes):
        serial = raw.rstrip(b"\0 ").strip().upper()
        if (re.fullmatch(rb"[A-Z0-9_-]{6,64}", serial) and len(set(serial)) > 1
                and serial not in (b"UNKNOWN", b"UNDEFINED", b"DEFAULT", b"1234567890")):
            return source, digest(source, serial.decode("ascii"))


def insta(path):
    """Read only the camera info and GPS entries in the X4 trailer index."""
    from .motion import INSTA360, _fields
    model = unit = None
    with path.open("rb") as f:
        end = f.seek(0, 2)
        if end < 78:
            return None, None, None
        f.seek(-78, 2)
        tail = f.read(78)
        size, = struct.unpack_from("<I", tail, 2)
        total, = struct.unpack_from("<I", tail, 38)
        if tail[46:] != INSTA360 or size % 10 or size > 2560 or not 78+size <= total <= end:
            return None, None, None
        f.seek(-78-size, 2)
        table = f.read(size)
        location = None
        for kind, _, n, off in struct.iter_unpack("<BBII", table):
            if not n or kind not in (1, 7) or off+n > total-78-size:
                continue
            f.seek(end-total+off)
            if kind == 1 and n <= 1024*1024:
                fields = _fields(f.read(n))
                unit = identity("insta360", fields.get(1))
                name = fields.get(2)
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
        return model, location, unit


def gopro_header(path):
    """Read global settings in moov/udta/GPMF without scanning video or audio payloads."""
    def boxes(start, end, parents):
        for _ in range(4096):
            if start+8 > end:
                return
            f.seek(start)
            size, key = struct.unpack(">I4s", f.read(8))
            if size == 1:
                size, = struct.unpack(">Q", f.read(8))
            elif size == 0:
                size = end-start
            body, start = f.tell(), start+size
            if not body <= start <= end:
                return
            if key == parents[0]:
                if len(parents) > 1:
                    yield from boxes(body, start, parents[1:])
                elif start-body <= 1024*1024:
                    yield f.read(start-body)

    def settings(data, depth=0):
        for key, typ, _, _, value in gpmf.fields(data, partial=True):
            if not value:
                return
            if key in (b"DEVC", b"STRM") and depth < 3:
                yield from settings(value, depth+1)
            elif typ == b"c" and key in (b"CASN", b"MINF"):
                yield key, bytes(value).rstrip(b"\0 ")

    with path.open("rb") as f:
        for data in boxes(0, f.seek(0, 2), (b"moov", b"udta", b"GPMF")):
            fields = list(settings(data))
            cameras = {value for key, value in fields if key == b"CASN" and value}
            model = next((v.decode("utf8", "replace")[:80] for k, v in fields if k == b"MINF"), None)
            return model, identity("gopro", cameras.pop()) if len(cameras) == 1 else None
    return None, None


def gopro(data):
    """Find the first scaled GPS5 or GPS9 fix inside GPMF device streams."""
    def entries(chunk, depth):
        scale, fix = (), 0
        for key, typ, size, count, body in gpmf.fields(chunk, partial=True):
            n = len(body)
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
    return next((p for p in entries(data, 0) if p), None)


def camera_info(path):
    try:
        if path.suffix.lower() == ".insv":
            return insta(path)
        if path.suffix.lower() in (".mp4", ".mov", ".360"):
            camera, unit = gopro_header(path)
            return camera, None, unit
    except (ValueError, KeyError, IndexError, struct.error, ScoutError):
        pass
    return None, None, None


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
    unit = None
    try:
        camera, gps, unit = camera_info(path)
        model, location = camera or model, gps or location
    except OSError:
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
    return (created, wall, origin, model, *(location or (None, None, None, None)), unit)


def store(cat, content, values):
    *metadata, unit = values
    db = cat.db
    if unit:
        source, key = unit
        db.execute("INSERT INTO camera_units(camera_id,identity_hash,source) VALUES(?,?,?) "
                   "ON CONFLICT(identity_hash) DO NOTHING", ("cam-"+uuid.uuid4().hex[:16], key, source))
        camera, = db.execute("SELECT camera_id FROM camera_units WHERE identity_hash=?", (key,)).fetchone()
        db.execute("INSERT INTO camera_assignments(content,detected_id) VALUES(?,?) "
                   "ON CONFLICT(content) DO UPDATE SET detected_id=excluded.detected_id", (content, camera))
    db.execute("INSERT OR REPLACE INTO recording_metadata VALUES(?,?,?,?,?,?,?,?,?,?)",
               (content, VERSION, *metadata))


def known(cat, content):
    return cat.db.execute("SELECT 1 FROM recording_metadata WHERE content=? AND version=?",
                          (content, VERSION)).fetchone()


def refresh(cat, content, path):
    """A missing probe must leave the metadata eligible for a later retry."""
    try:
        before = fingerprint(path)
        # A v3 catalogue already has dates and locations. Upgrade just the camera information.
        prior = cat.db.execute("SELECT creation_time,camera_time,time_source,camera_model,latitude,longitude,"
                               "altitude_m,location_source FROM recording_metadata WHERE content=? AND version=1",
                               (content,)).fetchone()
        if prior:
            model, _, unit = camera_info(path)
            values = (*prior[:3], model or prior[3], *prior[4:], unit)
        else:
            values = read(cat.cfg, path, cat.cfg.probe(path))
        if fingerprint(path) != before:
            return False
    except (OSError, ScoutError, ValueError, KeyError):
        return False
    store(cat, content, values)
    return True
