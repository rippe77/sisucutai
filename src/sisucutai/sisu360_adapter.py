"""Opt-in native inventory checks. Rendering remains on the existing renderer."""
from fractions import Fraction
from importlib import import_module
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from .core import ScoutError, require


SUPPORTED = SpecifierSet(">=0.1,<0.2")


def _version(installed_version):
    if not isinstance(installed_version, str) or not SUPPORTED.contains(Version(installed_version), prereleases=False):
        raise ValueError("Unsupported Sisu360 version")


def choose(requested, installed_version, capabilities, hold):
    """The inventory experiment only qualifies the camera reference frame."""
    if requested == "legacy":
        return requested
    if requested != "sisu360":
        raise ValueError("Unknown inspector")
    _version(installed_version)
    if hold != "camera" or hold not in capabilities:
        raise ValueError("Unqualified Sisu360 reference frame")
    return requested


def load():
    """Load the compiled package without opening a decoder or probing a GPU."""
    try:
        native = import_module("sisu360")
    except (ImportError, OSError) as exc:
        if isinstance(exc, ModuleNotFoundError) and exc.name == "sisu360":
            raise ScoutError("SISU360_MISSING", "Sisu360 is not installed.",
                             "Install a trusted Sisu360 0.1 wheel in this environment or select legacy.", 1) from None
        raise ScoutError("SISU360_LOAD", "Sisu360 could not load its native dependencies.",
                         "Check the Python ABI, FFmpeg shared libraries and FFMPEG_ROOT on Windows.", 1) from None
    try:
        _version(getattr(native, "__version__", None))
        if not callable(getattr(native, "inspect", None)):
            raise ValueError
    except ValueError:
        raise ScoutError("SISU360_VERSION", "Incompatible Sisu360 inspection API.",
                         "Install a compatible Sisu360 >=0.1,<0.2 wheel or select legacy.", 1) from None
    return native


def diagnostics(cfg):
    status = dict(selected=cfg.native_inspector, renderer="legacy")
    if cfg.native_inspector == "sisu360":
        status.update(scope="inspection_only", decoder="not_started", projector="not_started", device_output=False, fallback=None)
        try:
            native = load()
        except ScoutError as exc:
            status.update(available=False, error=exc.code, message=str(exc), hint=exc.hint)
        else:
            status.update(available=True, version=Version(native.__version__).public)
    return status


def _inspect(native, path, **options):
    try:
        return native.inspect(Path(path), **options)
    except (OSError, RuntimeError, TypeError, ValueError):
        # The native exception may contain a private path or recording metadata.
        raise ScoutError("SISU360_INPUT", "Sisu360 could not verify the recording or companion.",
                         "Check the original, companion and camera profile or select legacy.") from None


def inspect_pair(native, original, proxy):
    """Keep the original authoritative even when a proxy will be used."""
    first = _inspect(native, original["path"])
    second = _inspect(native, original["path"], proxy=Path(proxy["path"]))
    try:
        for info, stream in ((first, original), (second, proxy)):
            choose("sisu360", native.__version__, info.capabilities, "camera")
            # The consumer's existing x4 identifier, lens question and render path are X4-specific.
            if (info.layout != "insta" or info.model != "Insta360 X4" or info.mode != "standard"
                    or info.lens != "bare" or info.start_pts != stream["start_pts"]
                    or Fraction(info.num, info.den) != Fraction(stream["time_base"])):
                raise ValueError
        if (first.proxy or not second.proxy or first.tracks != 2 or second.tracks != 1
                or not first.calibration_id or first.calibration_id != second.calibration_id
                or (first.num, first.den, first.start_pts) != (second.num, second.den, second.start_pts)):
            raise ValueError
    except (AttributeError, TypeError, ValueError, ZeroDivisionError):
        raise ScoutError("SISU360_PROFILE", "Sisu360 could not qualify this X4 pair. Check the profile and timing.",
                         "Select legacy for inputs outside the experimental camera profile.") from None
    return first.model


def inspect_max(path):
    info = _inspect(load(), path)
    require(getattr(info, "model", None) == "GoPro MAX" and getattr(info, "layout", None) == "max_eac"
            and getattr(info, "tracks", None) == 2, "Sisu360 could not verify the GoPro MAX layout.")
    # Info.duration alone cannot establish the last frame covered by orientation data.
    raise ScoutError("SISU360_MAX_TIMING", "Sisu360 cannot verify the oriented GoPro MAX frame count. Use legacy.",
                     "Set native_inspector to legacy and rescan.")
