"""Freeze a local SDR 3D colour lookup table with the film revision."""
import hashlib
from pathlib import Path

import numpy as np

from .core import ScoutError, publish, require
from .inventory import file_hash

SNAPSHOT = "film-look.cube"


def parse(raw):
    """Read an RGB .cube in standard red-fastest order with a unit input domain."""
    size = None
    colours = []
    for line in raw.decode("utf-8-sig").splitlines():
        fields = line.partition("#")[0].split()
        if not fields or fields[0] == "TITLE":
            continue
        tag = fields[0]
        if tag == "LUT_3D_SIZE":
            require(size is None and len(fields) == 2, "Expected one LUT_3D_SIZE.")
            size = int(fields[1])
            require(2 <= size <= 65, "Use a 3D LUT with 2 to 65 points per axis.")
        elif tag in ("DOMAIN_MIN", "DOMAIN_MAX", "LUT_3D_INPUT_RANGE"):
            expected = {"DOMAIN_MIN":[0.]*3, "DOMAIN_MAX":[1.]*3, "LUT_3D_INPUT_RANGE":[0.,1.]}
            require(list(map(float, fields[1:])) == expected[tag], "Use a 0 to 1 LUT input domain.")
        else:
            require(size and len(fields) == 3 and len(colours) < size**3,
                    "Expected RGB rows in a single 3D .cube file.")
            colours.append(tuple(map(float, fields)))
    require(size and len(colours) == size**3, "Incomplete 3D LUT.")
    table = np.array(colours)
    require(np.isfinite(table).all(), "Invalid LUT output.")
    return size, table


def freeze(cfg, data, folder):
    script = data["script"]
    if "lut" not in script:
        return
    spec = script["lut"]
    require(isinstance(spec, dict) and spec.keys() <= {"file","strength"} and isinstance(spec.get("file"), str),
            "Use lut with a relative .cube file and optional strength.")
    strength = spec.get("strength", 1)
    require(type(strength) in (float,int) and 0 <= strength <= 1, "Use LUT strength from 0 to 1.")
    name = Path(spec["file"])
    path = (cfg.root/name).resolve()
    dest = folder/SNAPSHOT
    require(not name.anchor and path.is_relative_to(cfg.root.resolve()) and path.suffix.lower() == ".cube"
            and path.is_file() and path.stat().st_size <= 32*1024*1024 and path != dest.resolve(),
            "Choose a local .cube of at most 32 MiB inside the data root.")
    raw = path.read_bytes()
    try:
        size, table = parse(raw)
    except ValueError as exc:
        raise ScoutError("INVALID_INPUT", "Malformed 3D .cube file.") from exc
    # Interpolation is linear in the output values. Mix with the identity cube once.
    i = np.arange(size**3)
    neutral = np.column_stack((i%size, (i//size)%size, i//size**2))/(size-1)
    mixed = neutral*(1-strength)+table*strength
    lines = ["LUT_3D_SIZE "+str(size), *("%.9g %.9g %.9g" % tuple(row) for row in mixed)]
    publish(dest, "\n".join(lines)+"\n")
    data["lut"] = dict(size=size, strength=strength, source_sha256=hashlib.sha256(raw).hexdigest(),
                       snapshot_sha256=file_hash(dest))


def filter_for(data, folder):
    """Only a fixed basename enters FFmpeg. Use the private revision directory as cwd."""
    if "lut" not in data["script"]:
        return ""
    path = folder/SNAPSHOT
    spec = data.get("lut", {})
    require(path.is_file() and not path.is_symlink() and file_hash(path) == spec.get("snapshot_sha256"),
            "Missing or changed LUT snapshot. Restore the reviewed file or create a new revision.")
    if not spec["strength"]:
        return ""
    return f",format=gbrp,lut3d=file={SNAPSHOT}:interp=tetrahedral,format=yuv420p"
