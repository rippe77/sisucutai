"""GoPro GPMF fields and motion samples from verified MAX 5.6K originals."""
from fractions import Fraction
import struct

import numpy as np

from .core import require


def fields(data, *, partial=False):
    """Walk one level of four-byte-aligned records. GPS lookup can read a prefix."""
    data = memoryview(data)
    pos = 0
    while pos + 8 <= len(data):
        key, kind, size, count = struct.unpack_from(">4scBH", data, pos)
        pos += 8
        end = pos + size * count
        if partial and end > len(data):
            return
        require(end <= len(data), "Truncated GoPro GPMF field.")
        yield key, kind, size, count, data[pos:end]
        pos = (end + 3) & ~3
    require(partial or pos == len(data), "Truncated GoPro GPMF record.")


def streams(data):
    for key, kind, _, _, device in fields(data):
        if key != b"DEVC" or kind != b"\0":
            continue
        for key, kind, _, _, stream in fields(device):
            if key == b"STRM" and kind == b"\0":
                yield fields(stream)


def _packets(data):
    """Keep only the video clock and the two raw inertial channels."""
    channels = {b"CORI": [], b"ACCL": [], b"GYRO": []}
    for stream in streams(data):
        packet, sensor = {}, None
        for tag, typ, size, count, value in stream:
            if tag in channels:
                require(sensor is None, "Ambiguous GoPro motion stream.")
                sensor = tag
            if tag in channels or tag in (b"STMP", b"TSMP", b"SCAL", b"MTRX", b"SIUN"):
                packet[tag] = (typ, size, count, value)
        if sensor:
            channels[sensor].append(packet)
    require(all(channels.values()), "GoPro MAX requires CORI, ACCL and GYRO in the original .360 file.")
    return channels


def _number(packet, tag, kind, size):
    require(tag in packet and packet[tag][:3] == (kind, size, 1),
            f"Missing or invalid GoPro {tag.decode()}.")
    return int.from_bytes(packet[tag][3], "big", signed=kind == b"s")


def _vectors(packet, tag):
    kind, size, count, raw = packet[tag]
    require(kind == b"s" and size == 6 and count, "Invalid MAX motion sample layout.")
    scale = _number(packet, b"SCAL", b"s", 2)
    require(scale > 0, "Invalid MAX motion scale.")
    if b"SIUN" in packet:
        unit = bytes(packet[b"SIUN"][3]).rstrip(b"\0 ")
        expected = (b"m/s\xb2", b"m/s\xc2\xb2", b"m/s2", b"m/s^2") if tag == b"ACCL" else (b"rad/s",)
        require(unit in expected, "Unsupported MAX motion units.")
    mapping = packet.get(b"MTRX")
    require(mapping and mapping[0] == b"f" and len(mapping[3]) == 36, "Missing MAX motion calibration.")
    matrix = np.frombuffer(mapping[3], ">f4").reshape(3, 3).astype(np.float32)
    require(np.isfinite(matrix).all() and np.max(np.abs(matrix)) <= 1.05
            and np.allclose(matrix @ matrix.T, np.eye(3), atol=.05)
            and abs(np.linalg.det(matrix) - 1) < .05, "Invalid MAX motion calibration.")
    # MTRX rows give body axes. Match reframe360's right, down, forward camera frame.
    axes = -matrix[[1, 0, 2]] / scale
    return np.frombuffer(raw, ">i2").reshape(count, 3) @ axes.T


def _channel(packets, tag, origin, period, last_frame):
    stamps = [_number(p, b"STMP", b"J", 8) for p in packets]
    require(abs(stamps[0] - origin) / 1000 <= period, "MAX motion starts outside the video clock.")
    nominal = 1e6 / (200 if tag == b"ACCL" else 800)
    step, previous = nominal, None
    times, values = [], []
    for i, packet in enumerate(packets):
        vectors = _vectors(packet, tag)
        total = _number(packet, b"TSMP", b"L", 4) if b"TSMP" in packet else None
        if total is not None and previous is not None:
            require(total - previous == len(vectors), "Gap in MAX motion samples.")
        previous = total
        # STMP dates the first row. Reuse the last measured rate for the final packet.
        if i + 1 < len(packets):
            step = (stamps[i+1] - stamps[i]) / len(vectors)
            require(.5 * nominal <= step <= 2 * nominal, "Invalid MAX motion sample rate.")
        # Match the 10 ms MAX picture lag in reframe360. CORI is already on the video clock.
        times.append((stamps[i] - origin - 10_000 + np.arange(len(vectors)) * step) / 1000)
        values.append(vectors)
    require(times[-1][-1] + period >= last_frame, "MAX motion ends before the video.")
    return np.concatenate(times), np.concatenate(values)


def max_data(cfg, asset):
    """Extract the GPMF stream from the original, independent of the preview companion."""
    require(cfg is not None, "MAX telemetry needs the configured FFmpeg tool.")
    track = asset.get("gravity_track")
    require(type(track) is int and track >= 0, "Missing MAX GPMF track. Re-index the original .360 file.")
    limit = 64 * 1024 * 1024
    raw = cfg.ff("-i", asset["path"], "-map", f"0:{track}", "-c", "copy", "-fs", limit + 1,
                 "-f", "data", "-")
    require(0 < len(raw) <= limit, "Empty or oversized MAX telemetry track.")
    return raw


def max_motion(cfg, asset):
    """Return one sample per millisecond in m/s² and rad/s on the usable video clock."""
    packets = _packets(max_data(cfg, asset))
    origin = _number(packets[b"CORI"][0], b"STMP", b"J", 8)
    period = 1000 / float(Fraction(asset["nominal_rate"]))
    last_frame = (asset["paired_frames"] - 1) * period
    accel_t, accel = _channel(packets[b"ACCL"], b"ACCL", origin, period, last_frame)
    gyro_t, gyro = _channel(packets[b"GYRO"], b"GYRO", origin, period, last_frame)
    # Neither the pre-roll nor an unpaired final frame can contribute to an event.
    start = max(0, np.ceil(accel_t[0]), np.ceil(gyro_t[0]))
    stop = min(asset["duration_ms"], accel_t[-1], gyro_t[-1])
    require(stop > start, "No MAX motion samples on the video clock.")
    grid = np.arange(start, stop)

    def interpolate(t, vectors):
        return np.column_stack([np.interp(grid, t, v) for v in vectors.T]).astype(np.float32)

    return grid, interpolate(accel_t, accel), interpolate(gyro_t, gyro)
