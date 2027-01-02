"""Opt-in inventory, pilot analysis capture and isolated frame helpers."""
from collections.abc import Mapping
from fractions import Fraction
from importlib import import_module
from pathlib import Path

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from .core import ScoutError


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
        pair = ((first, original), (second, proxy))
        revision = getattr(native, "pixel_revision", 0)
        metadata_24 = (type(revision) is int and revision >= 14
                       and all(Fraction(stream.get("frame_rate", "0")) == 24
                               and Fraction(stream.get("nominal_rate", "0")) == 24
                               for _, stream in pair))
        if metadata_24 and ((first.width, first.height) != (3840, 3840)
                            or (second.width, second.height) != (1664, 832)):
            raise ValueError
        for info, stream in pair:
            # Exact 24 fps gets inventory and alignment only. Analysis qualifies
            # the sensor clock and requires a separately confirmed lens profile.
            if not metadata_24:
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


def inspect_max(path, videos, rate):
    """Match the native sensor clock to both FFprobe strips using exact rationals."""
    native = load()
    try:
        info = native.inspect(Path(path), motion=True)
    except TypeError:
        raise ScoutError("SISU360_VERSION", "GoPro MAX requires motion inspection.",
                         "Install a Sisu360 wheel with motion coverage or select legacy.") from None
    except (OSError, RuntimeError, ValueError):
        raise ScoutError("SISU360_INPUT", "Sisu360 could not verify the GoPro MAX sensor timeline.",
                         "Check the original and its sensor records or select legacy.") from None
    try:
        if (info.model != "GoPro MAX" or info.layout != "max_eac" or info.tracks != 2
                or info.proxy is not False or info.imu is not True
                or type(info.start_pts) is not int or info.start_pts != 0):
            raise ValueError
        frames, step = info.motion_frames, info.motion_step_pts
        if not all(type(v) is int and v > 0 for v in (frames, step, info.num, info.den)):
            raise ValueError
        clock = Fraction(info.num, info.den)
        if clock * step * rate != 1 or len(videos) != 2:
            raise ValueError
        counts = []
        for strip in videos:
            if (type(strip["start_pts"]) is not int or strip["start_pts"] != 0
                    or Fraction(strip["time_base"]) != clock):
                raise ValueError
            count = strip["nb_frames"]
            if type(count) is not int and not (isinstance(count, str) and count.isdecimal()):
                raise ValueError
            counts.append(int(count))
        tail = min(counts) - frames
        if abs(counts[0] - counts[1]) > 1 or tail not in (0, 1):
            raise ValueError
    except (AttributeError, KeyError, TypeError, ValueError, ZeroDivisionError, OverflowError):
        raise ScoutError("SISU360_MAX_TIMING", "Sisu360 could not verify the oriented GoPro MAX frame count.",
                         "Check both video clocks and use a wheel with motion coverage or select legacy.") from None
    return frames, tail


def load_renderer():
    """Check only the optional frame API. This does not qualify a camera or choose a renderer."""
    native = load()
    source = getattr(native, "Source", None)
    frame = getattr(native, "Frame", None)
    methods = ((native, "open"), (native, "View"), (source, "seek_pts"), (source, "next"),
               (frame, "render"), (frame, "render_views"))
    if not all(callable(getattr(owner, name, None)) for owner, name in methods):
        raise ScoutError("SISU360_VERSION", "Incompatible Sisu360 frame API.",
                         "Install a compatible Sisu360 >=0.1,<0.2 wheel or select legacy.", 1)
    return native


def load_analysis():
    native = load()
    revision = getattr(native, "pixel_revision", None)
    if not callable(getattr(native, "VideoCapture", None)) or type(revision) is not int or revision < 14:
        raise ScoutError("SISU360_VERSION", "Sisu360 analysis needs the reference capture API.",
                         "Install a CUDA-enabled wheel with pixel revision 14 or later.", 1)
    return native


def shot_spec(native, definition, bits):
    """Use the same recording clock and native camera curves at both precisions."""
    spec = native.ShotSpec()
    spec.width, spec.height = definition["width"], definition["height"]
    spec.bits = bits
    spec.duration_frames = definition["duration_frames"]
    spec.fps_num = definition["frame_rate"]["frames"]
    spec.fps_den = definition["frame_rate"]["seconds"]
    spec.stabilization, spec.projection = definition["reference_frame"], definition["projection"]
    for name in ("source_time_s", "yaw_deg", "pitch_deg", "roll_deg",
                 "horizontal_fov_deg", "virtual_shutter_angle_deg"):
        setattr(spec, name, [native.ShotKey(**key) for key in definition[name]])
    return spec


class X4Capture:
    """Verify one original and proxy for in-process X4 analysis and previews."""

    def __init__(self, asset):
        self.native = load_analysis()
        try:
            proxy = asset["proxy"]
            if asset["kind"] != "x4" or not asset["mapping"]["verified"]:
                raise ValueError("unverified X4 pair")
            self.original = Path(asset["path"])
            self.options = dict(lens="bare", proxy=Path(proxy["path"]), motion=True,
                                orientation="reframe", seam="reframe", seam_history="selected")
            info = self.native.inspect(self.original, **self.options)
            time_base = Fraction(info.num, info.den)
            if (info.model != "Insta360 X4" or info.layout != "insta" or info.mode != "standard"
                    or info.lens != "bare" or not info.proxy or info.tracks != 1
                    or info.start_pts != asset["start_pts"] or info.start_pts != proxy["start_pts"]
                    or time_base != Fraction(asset["time_base"]) or time_base != Fraction(proxy["time_base"])
                    or info.motion_frames <= 0 or info.motion_step_pts <= 0
                    or 1 / (time_base * info.motion_step_pts) not in (24, Fraction(30000, 1001))
                    or info.matrix not in ("bt709", "unknown") or info.transfer not in ("bt709", "unknown")):
                raise ValueError("unqualified X4 analysis profile")
            self.info = info
            self.identity = (self.native.__version__, self.native.pixel_revision,
                             asset["sha256"], proxy["sha256"], info.calibration_id, info.num,
                             info.den, info.start_pts, info.motion_step_pts, info.primaries,
                             info.transfer, info.matrix, info.range, "bare", "cuda")
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError, KeyError, ZeroDivisionError):
            raise ScoutError("SISU360_ANALYSIS_INPUT", "Sisu360 could not verify the selected X4 pair.",
                             "Check the original and the aligned bare-lens X4 proxy.") from None

    def render(self, positions, views, size):
        """Yield the named views of each exact source picture in request order."""
        width, height = size
        try:
            args = [self.native.View(width=width, height=height, projection="stereographic",
                                     stabilization="world", interpolation="reframe", **_angles(view))
                    for view in views]
            divisor = self.native.reframe_divisor(self.info.height, args)
            with self.native.VideoCapture(self.original, backend="cuda", view=args[0],
                                          reframe_divisor=divisor, **self.options) as capture:
                if capture.info.backend != "cuda":
                    raise ValueError("missing CUDA renderer")
                for pts in positions:
                    if not capture.seek_pts(_pts(pts)) or capture.pts != pts:
                        raise ValueError("missing exact source picture")
                    images = capture.render_views(args, fine=True)
                    if len(images) != len(args):
                        raise ValueError("incomplete analysis views")
                    yield images
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
            raise ScoutError("SISU360_ANALYSIS_RENDER", "Sisu360 could not render the X4 analysis batch.",
                             "Verify CUDA, the proxy and the source clock in the current environment.") from None

    def open_preview(self, definition):
        """Use the same shot keys and playback timing as the proxy preview."""
        try:
            spec = shot_spec(self.native, definition, 8)
            shot = self.native.open_shot(self.original, spec, "cuda", "bare", self.options["proxy"], preview=True)
            if shot.frame_count != spec.duration_frames or not shot.info.proxy or shot.info.backend != "cuda":
                raise ValueError("unexpected X4 preview source or clock")
            return shot, float(Fraction(spec.fps_num, spec.fps_den))
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError):
            raise ScoutError("SISU360_PREVIEW_RENDER", "Sisu360 could not open the X4 proxy preview.",
                             "Verify CUDA, proxy alignment and the shot settings.") from None


def _pts(value):
    # INT64_MIN means unknown to FFmpeg. Never silently round a float.
    if type(value) is not int or not -(2**63) < value < 2**63:
        raise ValueError("Expected an absolute integer PTS")
    return value


def _angles(pose):
    if not isinstance(pose, Mapping):
        raise ValueError("Expected a camera pose")
    return {name: pose[name] for name in ("yaw", "pitch", "roll", "fov") if name in pose}


def from_y_up(pose):
    """Adapt only stitched equirect.aim keys. Native X4 and MAX keys already use image roll."""
    angles = _angles(pose)
    if "roll" in angles:
        angles["roll"] = -angles["roll"]
    return angles


def views_at(source, camera_module, pts, angles, size, projection="stereographic", hold="camera"):
    """Sample BGR views with one seek. Between pictures, seek_pts selects the previous picture."""
    width, height = size
    if any(type(n) is not int or n <= 0 for n in (width, height)):
        raise ValueError("Expected positive integer dimensions")
    views = [camera_module.View(width=width, height=height, projection=projection,
                                stabilization=hold, **_angles(pose)) for pose in angles]
    if not views:
        raise ValueError("Expected at least one view")
    frame = source.seek_pts(_pts(pts))
    if frame is None:
        raise ValueError("Outside recording")
    images = frame.render_views(views)
    if len(images) != len(views):
        raise ValueError("Incomplete set of views")
    return images


def frames_at(source, positions):
    """Yield the exact PTS from the selected input stream's presentation table.

    Use a fresh iterator per cut and a single reader per source. Repeated PTS
    explicitly hold a frame. Forward skips decode intervening pictures. A
    backwards jump seeks again. No gap or final hold is inferred from FPS.
    """
    frame = None
    for target in positions:
        pts = _pts(target)
        if frame is None or pts < frame.pts:
            frame = source.seek_pts(pts)
        else:
            while frame.pts < pts:
                previous = frame.pts
                frame = source.next()
                if frame is None:
                    break
                if _pts(frame.pts) <= previous:
                    raise ValueError("Non-increasing decoder PTS")
        if frame is None or _pts(frame.pts) != pts:
            raise ValueError("Missing picture at requested PTS")
        yield frame
