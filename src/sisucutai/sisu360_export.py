"""Original-only X4 clip delivery for the experimental film renderer."""
from fractions import Fraction
import hashlib
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np
from packaging.version import Version

from . import sisu360_adapter as adapter
from .core import ScoutError, digest


def load_av():
    """Only an explicitly selected original needs the optional encoder binding."""
    try:
        av = import_module("av")
        if (Version(av.__version__).release[:2] != (19, 1)
                or Version(av.ffmpeg_version_info).release[:2] != (9, 1)):
            raise ValueError
        return av
    except (ImportError, OSError, AttributeError, ValueError):
        raise ScoutError("SISU360_EXPORT_AV", "X4 export needs PyAV 19.1 with FFmpeg 9.1.",
                         "Install av==19.1.0 or remove the X4 export selection.", 1) from None


def write_video(av, path, rate, count, size, render, *, hardware, device=False, cq=16):
    """Match the fork's BGR48 to limited BT.709 conversion and video-only delivery."""
    width, height = size
    clock = 1 / rate
    peak = width * height * float(rate)
    graph = None
    if not device:
        graph = av.filter.Graph()
        graph.link_nodes(
            graph.add_buffer(width=width, height=height, format="bgr48le", time_base=clock),
            graph.add("scale", "out_color_matrix=bt709:out_range=tv:flags=accurate_rnd+full_chroma_int"),
            graph.add("setparams", "colorspace=bt709:range=tv:color_primaries=bt709:color_trc=bt709"),
            graph.add("format", "pix_fmts=yuv420p"), graph.add("buffersink"))
        graph.configure()
    opts = {"movflags": "+faststart", "movie_timescale": str(rate.numerator)}
    with av.open(str(path), "w", format="mp4", options=opts) as output:
        stream = output.add_stream("h264_nvenc" if hardware else "libx264", rate=rate)
        enc = stream.cctx
        enc.width, enc.height = width, height
        enc.pix_fmt = "cuda" if device else "yuv420p"
        if device:
            enc.sw_format = "nv12"
        enc.time_base = clock
        # The FFmpeg enums for MPEG range and BT.709 matrix, transfer and primaries all use 1.
        enc.color_range = enc.colorspace = enc.color_trc = enc.color_primaries = 1
        if hardware:
            enc.bit_rate = 0
            enc.options = dict(preset="p6", tune="hq", rc="vbr", cq=str(cq), maxrate=str(int(peak * .48)))
        else:
            # PyAV's slice threading changes the x264 bitstream from the first picture.
            enc.thread_type = "FRAME"
            enc.options = dict(preset="fast", crf="18", maxrate=str(int(peak * .35)), bufsize=str(int(peak * .7)))
        if graph is not None:
            output.start_encoding()
            if enc.options:
                raise ValueError("unapplied encoder options")
        for index in range(count):
            pixels = render(index)
            if graph is None:
                frame = pixels
                if frame.format.name != "cuda" or frame.sw_format.name != "nv12":
                    raise ValueError("expected a CUDA NV12 frame")
                frame.color_range = frame.colorspace = frame.color_trc = frame.color_primaries = 1
            else:
                frame = av.VideoFrame.from_numpy_buffer(pixels, format="bgr48le")
            frame.pts, frame.time_base = index, clock
            if graph is not None:
                # The filter returns independent YUV before the next draw reuses BGR.
                graph.push(frame)
                frame = graph.pull()
                if frame.pts != index or frame.time_base != clock:
                    raise ValueError("unexpected conversion timestamp")
            # With CUDA input, the first frame supplies the frames context at codec open.
            packets = stream.encode(frame)
            if graph is None and not index and enc.options:
                raise ValueError("unapplied encoder options")
            for packet in packets:
                output.mux(packet)
        for packet in stream.encode():
            output.mux(packet)


def verify_video(av, path, rate, count, size):
    """Check all presentation positions, including reordered packets and the last duration."""
    with av.open(str(path)) as clip:
        if len(clip.streams) != 1 or len(clip.streams.video) != 1:
            raise ValueError("expected video only")
        video = clip.streams.video[0]
        codec = video.cctx
        if (codec.name != "h264" or codec.pix_fmt != "yuv420p" or (codec.width, codec.height) != size
                or video.average_rate != rate or video.frames != count or video.start_time != 0
                or video.duration * video.time_base != count / rate
                or (codec.color_range, codec.colorspace, codec.color_primaries, codec.color_trc) != (1, 1, 1, 1)):
            raise ValueError("unexpected X4 output format")
        seen = bytearray(count)
        last_dts = None
        for packet in clip.demux(video):
            if not packet.size:
                continue
            position = packet.pts * video.time_base * rate
            if (not 0 <= position < count or int(position) != position or seen[int(position)]
                    or packet.duration * video.time_base != 1 / rate or packet.dts is None
                    or (last_dts is not None and packet.dts <= last_dts)):
                raise ValueError("wrong X4 presentation clock")
            last_dts = packet.dts
            seen[int(position)] = 1
        if not all(seen):
            raise ValueError("incomplete X4 output")


def checksum(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class X4Clip:
    def __init__(self, asset, definition, backend, *, cq=16):
        self.native = adapter.load()
        self.original = Path(asset["path"])
        self.backend = backend
        self.device = backend == "cuda_nv12"
        self.decode_backend = "cuda" if self.device else backend
        self.cq = cq if self.decode_backend == "cuda" else None
        try:
            if (self.decode_backend not in ("cpu", "cuda") or self.native.pixel_revision < 16
                    or not callable(self.native.open_shot)
                    or asset["kind"] != "x4" or not asset["mapping"]["verified"]):
                raise ValueError
            info = self.native.inspect(self.original, lens="bare", motion=True, orientation="reframe",
                                       probe_streams=True)
            self.rate = Fraction(asset["nominal_rate"])
            if (info.model != "Insta360 X4" or info.mode != "standard" or info.layout != "insta"
                    or info.lens != "bare" or info.proxy or info.tracks != 2
                    or info.start_pts != asset["start_pts"] or Fraction(info.num, info.den) != Fraction(asset["time_base"])
                    or info.color != "standard" or info.output_color != "Rec.709"
                    or self.rate not in (24, Fraction(30000, 1001))
                    or self.rate != Fraction(info.den, info.num * info.motion_step_pts)):
                raise ValueError
            self.spec = adapter.shot_spec(self.native, definition, 16)
            if (Fraction(self.spec.fps_num, self.spec.fps_den) != self.rate or definition["sound"] != "none"
                    or self.spec.stabilization != "world" or self.spec.projection != "stereographic"
                    or definition["lens_profile"] != "bare" or Path(definition["recording"]) != self.original):
                raise ValueError
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError, KeyError, ZeroDivisionError):
            raise ScoutError("SISU360_EXPORT_INPUT", "The selected original does not match the X4 export profile.",
                             "Check the installed wheel, bare lenses, standard color and source clock.") from None
        if self.device and not callable(getattr(getattr(self.native, "Shot", None), "render_nv12_dlpack", None)):
            raise ScoutError("SISU360_EXPORT_NV12", "CUDA NV12 export requires a DLPack-enabled Sisu360 wheel.",
                             "Install a CUDA wheel with SISU360_DLPACK enabled or select the cuda backend.")
        self.av = load_av()
        self.key = digest("sisu360-original-v1", asset["sha256"], definition, info.calibration_id, info.color,
                          info.num, info.den, info.start_pts, info.motion_step_pts, info.primaries,
                          info.transfer, info.matrix, info.range, self.native.__version__, self.native.pixel_revision,
                          backend, self.av.__version__, self.av.ffmpeg_version_info)
        # Existing NVENC clips used CQ 18. Their verified cache remains reusable.
        if self.cq is not None and self.cq != 18:
            self.key = digest(self.key, self.cq)

    def encode(self, path):
        spec = self.spec
        shot = self.native.open_shot(self.original, spec, backend=self.decode_backend, lens="bare", prefetch=True)
        if (shot.info.proxy or shot.info.backend != self.decode_backend or shot.frame_count != spec.duration_frames
                or shot.info.output_color != "Rec.709"):
            raise ValueError("wrong X4 source, backend or output clock")

        if self.device:
            context = self.av.video.frame.CudaContext(device_id=0, primary_ctx=False, current_ctx=True)

            def receive(planes):
                return self.av.VideoFrame.from_dlpack(planes, format="nv12", cuda_context=context)

            def render(index):
                return shot.render_nv12_dlpack(index, consume=receive)
        else:
            buffer = np.empty((spec.height, spec.width, 3), dtype=np.uint16)

            def render(index):
                shot.render_into(index, buffer)
                return buffer

        size = spec.width, spec.height
        write_video(self.av, path, self.rate, shot.frame_count, size, render,
                    hardware=self.decode_backend == "cuda", device=self.device, cq=self.cq)
        verify_video(self.av, path, self.rate, shot.frame_count, size)

    def cached(self, cat, folder):
        path = folder / (self.key + ".mp4")
        try:
            previous = cat.get("clip_verification", self.key, {})
            if path.is_file() and previous.get("sha256") == checksum(path):
                return path
            with TemporaryDirectory(dir=folder) as temp:
                staged = Path(temp) / "clip.mp4"
                self.encode(staged)
                facts = dict(renderer="sisu360", pixel_revision=self.native.pixel_revision,
                             decoder="nvdec" if self.decode_backend == "cuda" else "software",
                             encoder="h264_nvenc" if self.decode_backend == "cuda" else "libx264",
                             input_delivery="cuda_nv12" if self.device else "host_bgr16",
                             cq=self.cq,
                             frames=self.spec.duration_frames, rate=str(self.rate), sha256=checksum(staged))
                staged.replace(path)
                cat.put("clip_verification", self.key, facts)
        except (OSError, RuntimeError, TypeError, ValueError, AttributeError, OverflowError, self.av.FFmpegError):
            raise ScoutError("SISU360_EXPORT_RENDER", "Sisu360 could not produce a verified X4 clip.",
                             "Check the selected backend, recording and available storage or remove the opt-in.") from None
        return path
