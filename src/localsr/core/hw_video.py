"""Royalty-free hardware video encode/decode selection and bounded pipeline overlap.

LocalSR's bundled FFmpeg stays LGPL-2.1-or-later and royalty-free (see
``packaging/ffmpeg/codec-policy.json``). When built with permissive hardware codec
headers (``nv-codec-headers`` MIT, AMD ``AMF`` MIT, Intel ``libvpl`` MIT, and system
``VA-API`` / ``D3D11VA``), this module probes and selects hardware **AV1** encoders
(``av1_qsv``, ``av1_nvenc``, ``av1_amf``, ``av1_vaapi``) and royalty-free hardware
decoders (AV1/VP9/VP8/MPEG-2/MJPEG), with automatic fallback to ``libsvtav1`` and
software decode.

All new hardware paths stay behind explicit coordinator switches until verified on
target hardware and PyTorch 2.15:
- ``LOCALSR_HW_AV1_ENCODE``: ``off`` (default), ``auto``, or a backend name
  (``qsv``, ``nvenc``, ``amf``, ``vaapi``).
- ``LOCALSR_HW_DECODE``: ``off`` (default), ``auto``, or a backend name
  (``d3d11va``, ``vaapi``, ``cuda``, ``qsv``, ``videotoolbox``).
- ``LOCALSR_HW_DEVICE``: optional device path/index override (for example
  ``/dev/dri/renderD128`` on a dual-GPU Linux host).
"""

from __future__ import annotations

import io
import logging
import os
import queue
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import TypeVar

from .media_codecs import VideoEncodeSpec, encode_spec, encoder_available

logger = logging.getLogger(__name__)

HW_AV1_ENCODE_ENV = "LOCALSR_HW_AV1_ENCODE"
HW_DECODE_ENV = "LOCALSR_HW_DECODE"
HW_DEVICE_ENV = "LOCALSR_HW_DEVICE"
ENCODE_QUEUE_DEPTH_ENV = "LOCALSR_VIDEO_ENCODE_QUEUE_DEPTH"

# Only formats LocalSR's bundled runtime already decodes may use bundled hwaccel.
ROYALTY_FREE_HW_DECODE_CODECS = frozenset({"av1", "vp9", "vp8", "mpeg2video", "mjpeg"})

_PCI_VENDORS = {
    "0x8086": "intel",
    "0x1002": "amd",
    "0x10de": "nvidia",
}

_BACKEND_ENCODERS = {
    "qsv": "av1_qsv",
    "nvenc": "av1_nvenc",
    "amf": "av1_amf",
    "vaapi": "av1_vaapi",
}

_T = TypeVar("_T")


@dataclass(frozen=True)
class LinuxDrmDevice:
    """One Linux ``/dev/dri/renderD*`` node and its PCI vendor."""

    path: str
    vendor: str
    vendor_id: str


@dataclass(frozen=True)
class HwAv1Candidate:
    """One runtime hardware AV1 encoder candidate and optional device binding."""

    encoder: str
    backend: str
    device: str | None = None
    vendor: str = ""
    hwaccel_type: str | None = None


_probe_lock = threading.Lock()
_probe_cache: dict[tuple[str, str, str | None, int, int, float], bool] = {}


def clear_hw_probe_cache() -> None:
    """Reset the process-wide hardware encoder probe cache."""
    with _probe_lock:
        _probe_cache.clear()


def discover_linux_vaapi_devices(
    *,
    sysfs_root: Path = Path("/sys/class/drm"),
    dev_root: Path = Path("/dev/dri"),
) -> tuple[LinuxDrmDevice, ...]:
    """Enumerate Linux DRM render nodes (``renderD*``) and identify Intel/AMD/NVIDIA vendors."""
    if not sysfs_root.is_dir():
        return ()
    devices: list[LinuxDrmDevice] = []
    for entry in sorted(sysfs_root.iterdir(), key=lambda p: p.name):
        if not entry.name.startswith("renderD"):
            continue
        vendor_file = entry / "device" / "vendor"
        try:
            raw_vendor = vendor_file.read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        vendor = _PCI_VENDORS.get(raw_vendor, "unknown")
        devices.append(
            LinuxDrmDevice(
                path=str(dev_root / entry.name),
                vendor=vendor,
                vendor_id=raw_vendor,
            )
        )
    return tuple(devices)


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def hw_av1_encode_options(
    encoder: str,
    *,
    crf: int = 18,
    fast: bool = False,
    vaapi_rc_mode: str = "ICQ",
) -> dict[str, str]:
    """Map LocalSR's 0-51 CRF scale onto constant-quality options for a hardware AV1 encoder.

    Hardware AV1 encoders use distinct quantizer scales:
    - ``av1_qsv``: ``global_quality`` (ICQ, 1..51). On Intel Arrow Lake (90f 4K), ICQ 20/30
      bracketed ``libsvtav1`` preset 8 CRF 30 (LocalSR CRF 18), placing parity around 24.
    - ``av1_nvenc``: VBR constant-quality ``rc=vbr``, ``cq`` (1..51), ``b=0``.
    - ``av1_amf``: CQP ``qp_i``/``qp_p`` in AV1's 0..255 qindex space.
    - ``av1_vaapi``: explicit ``rc_mode`` (``ICQ`` or ``CQP``) + ``global_quality`` in 0..255.
      FFmpeg's ``av1_vaapi`` ignores bare ``-qp`` without ``rc_mode``/``global_quality``.
    """
    q = _clamp(int(crf), 0, 51)
    if encoder == "av1_qsv":
        icq = _clamp(round(q * 1.05 + 5), 1, 51)
        return {
            "global_quality": str(icq),
            "preset": "6" if fast else "4",
            "look_ahead": "0",
        }
    if encoder == "av1_nvenc":
        cq = _clamp(round(q * 1.15 + 5), 1, 51)
        return {
            "rc": "vbr",
            "cq": str(cq),
            "b": "0",
            "preset": "p2" if fast else "p4",
        }
    if encoder == "av1_amf":
        qindex = _clamp(round((q * 1.2 + 8) * 3.6), 16, 240)
        return {
            "rc": "cqp",
            "qp_i": str(qindex),
            "qp_p": str(qindex),
            "quality": "speed" if fast else "balanced",
        }
    if encoder == "av1_vaapi":
        qindex = _clamp(round((q * 1.2 + 8) * 3.6), 16, 240)
        mode = vaapi_rc_mode.upper() if vaapi_rc_mode.upper() in {"ICQ", "CQP"} else "CQP"
        return {
            "rc_mode": mode,
            "global_quality": str(qindex),
        }
    raise ValueError(f"Unsupported hardware AV1 encoder: {encoder!r}")


def _infer_compute_vendor(compute_device: str, compute_vendor: str) -> str:
    if compute_vendor:
        return compute_vendor.strip().lower()
    lower = compute_device.strip().lower()
    if lower.startswith(("rocm", "hip")):
        return "amd"
    if lower.startswith("cuda"):
        return "nvidia"
    if lower.startswith(("xpu", "openvino")):
        return "intel"
    if lower.startswith(("mps", "coreml", "mlx")):
        return "apple"
    return ""


def candidate_hw_av1_encoders(
    *,
    compute_device: str = "",
    compute_vendor: str = "",
    platform_name: str | None = None,
    drm_devices: tuple[LinuxDrmDevice, ...] | None = None,
    preferred_backend: str = "",
    device_override: str | None = None,
) -> tuple[HwAv1Candidate, ...]:
    """Return hardware AV1 encoder candidates in preference order for this host and job.

    When upscaling runs on an AMD GPU and an Intel Quick Sync iGPU is also present,
    Intel Quick Sync is tried first so encode runs on a separate silicon block without
    competing with the AMD GPU's compute or memory bandwidth.
    """
    plat = (platform_name or sys.platform).lower()
    if plat == "darwin":
        # Apple Silicon has no hardware AV1 encoder; H.264/HEVC/ProRes use localsr-media.
        return ()

    vendor = _infer_compute_vendor(compute_device, compute_vendor)
    override = (
        device_override if device_override is not None else os.environ.get(HW_DEVICE_ENV, "")
    ).strip() or None
    backend_filter = preferred_backend.strip().lower()

    candidates: list[HwAv1Candidate] = []
    if plat.startswith("win"):
        if vendor == "nvidia":
            order = ("av1_nvenc", "av1_qsv", "av1_amf")
        elif vendor == "amd":
            # Prefer Intel Quick Sync if present alongside an AMD dGPU, else AMD VCN AMF.
            order = ("av1_qsv", "av1_amf", "av1_nvenc")
        elif vendor == "intel":
            order = ("av1_qsv", "av1_nvenc", "av1_amf")
        else:
            order = ("av1_qsv", "av1_nvenc", "av1_amf")
        for enc in order:
            backend = enc.split("_", 1)[1]
            candidates.append(
                HwAv1Candidate(
                    encoder=enc,
                    backend=backend,
                    device=override,
                    vendor={"qsv": "intel", "nvenc": "nvidia", "amf": "amd"}[backend],
                    hwaccel_type="qsv" if backend == "qsv" else None,
                )
            )
    elif plat.startswith("linux"):
        nodes = discover_linux_vaapi_devices() if drm_devices is None else drm_devices
        intel_nodes = [d for d in nodes if d.vendor == "intel"]
        amd_nodes = [d for d in nodes if d.vendor == "amd"]
        other_nodes = [d for d in nodes if d.vendor not in {"intel", "amd", "nvidia"}]

        def add_intel() -> None:
            if intel_nodes:
                for node in intel_nodes:
                    dev = override or node.path
                    candidates.append(HwAv1Candidate("av1_qsv", "qsv", dev, "intel", "qsv"))
                    candidates.append(HwAv1Candidate("av1_vaapi", "vaapi", dev, "intel", "vaapi"))
            else:
                candidates.append(HwAv1Candidate("av1_qsv", "qsv", override, "intel", "qsv"))

        def add_amd() -> None:
            for node in amd_nodes:
                dev = override or node.path
                candidates.append(HwAv1Candidate("av1_vaapi", "vaapi", dev, "amd", "vaapi"))
            candidates.append(HwAv1Candidate("av1_amf", "amf", override, "amd", None))

        def add_nvidia() -> None:
            candidates.append(HwAv1Candidate("av1_nvenc", "nvenc", override, "nvidia", None))

        if vendor == "nvidia":
            add_nvidia()
            add_intel()
            add_amd()
        elif vendor == "amd":
            add_intel()
            add_amd()
            add_nvidia()
        else:
            add_intel()
            add_nvidia()
            add_amd()
        for node in other_nodes:
            candidates.append(
                HwAv1Candidate("av1_vaapi", "vaapi", override or node.path, node.vendor, "vaapi")
            )

    if backend_filter and backend_filter not in {"auto", "1", "true", "yes", "on"}:
        wanted = _BACKEND_ENCODERS.get(backend_filter, backend_filter)
        candidates = [c for c in candidates if c.backend == backend_filter or c.encoder == wanted]

    deduped: list[HwAv1Candidate] = []
    seen: set[tuple[str, str | None]] = set()
    for cand in candidates:
        key = (cand.encoder, cand.device)
        if key not in seen:
            seen.add(key)
            deduped.append(cand)
    return tuple(deduped)


def hw_av1_mode() -> str:
    """Return normalized value of ``LOCALSR_HW_AV1_ENCODE`` (default ``off``)."""
    raw = os.environ.get(HW_AV1_ENCODE_ENV, "off").strip().lower()
    if raw in {"", "0", "false", "no", "off"}:
        return "off"
    if raw in {"1", "true", "yes", "on", "auto"}:
        return "auto"
    return raw


def should_prefer_hw_av1(
    *,
    estimated_model_fps: float | None = None,
    sw_encode_fps: float | None = None,
    fast_export: bool = False,
) -> bool:
    """Whether hardware AV1 should be preferred over software SVT-AV1 for this job.

    When a slow diffusion/temporal model (for example SeedVR2 at <0.1 fps) runs,
    SVT-AV1 finishes inside the bounded encode queue with zero wall-time cost and
    better compression per bit. Hardware AV1 wins when the model is fast relative
    to software SVT-AV1 (or when ``fast_export`` is explicitly requested).
    """
    mode = hw_av1_mode()
    if mode == "off":
        return False
    if mode in _BACKEND_ENCODERS or mode in _BACKEND_ENCODERS.values():
        return True
    if fast_export:
        return True
    if estimated_model_fps is None or sw_encode_fps is None or sw_encode_fps <= 0:
        return True
    # Prefer hardware AV1 when the model reaches at least 25% of software SVT-AV1 speed
    # (so software encoding becomes a noticeable share of total job wall time or CPU heat).
    return estimated_model_fps >= 0.25 * sw_encode_fps


def _probe_encoder_frames(
    candidate: HwAv1Candidate,
    *,
    pixel_format: str = "nv12",
    width: int = 256,
    height: int = 144,
    frames: int = 4,
    fps: float = 30.0,
) -> bool:
    """Encode ``frames`` synthetic frames in memory to verify the hardware encoder really works."""
    import av
    import numpy as np

    if not encoder_available(candidate.encoder):
        return False
    buffer = io.BytesIO()
    try:
        hwaccel = None
        if candidate.hwaccel_type in {"vaapi", "qsv"} and hasattr(av.codec, "hwaccel"):
            hwaccel = make_encode_hwaccel(candidate.encoder, device=candidate.device)
            if hwaccel is None:
                return False
        with av.open(buffer, mode="w", format="mp4") as container:
            rate = Fraction(str(fps)).limit_denominator(100_000)
            stream_kwargs = {"rate": rate}
            if hwaccel is not None:
                stream_kwargs["hwaccel"] = hwaccel
            stream = container.add_stream(candidate.encoder, **stream_kwargs)
            stream.width = width
            stream.height = height
            stream.pix_fmt = pixel_format
            stream.time_base = 1 / rate
            stream.options = hw_av1_encode_options(
                candidate.encoder,
                crf=24,
                fast=True,
                vaapi_rc_mode="CQP" if candidate.vendor == "amd" else "ICQ",
            )
            if candidate.encoder == "av1_nvenc" and candidate.device and candidate.device.isdigit():
                stream.options = {**stream.options, "gpu": candidate.device}
            packet_bytes = 0
            for idx in range(frames):
                rgb = np.full((height, width, 3), 64 + idx * 16, dtype=np.uint8)
                frame = av.VideoFrame.from_ndarray(rgb, format="rgb24").reformat(
                    format=pixel_format
                )
                frame.pts = idx
                frame.time_base = 1 / rate
                for pkt in stream.encode(frame):
                    packet_bytes += pkt.size
                    container.mux(pkt)
            for pkt in stream.encode(None):
                packet_bytes += pkt.size
                container.mux(pkt)
        return packet_bytes > 0
    except Exception as exc:  # noqa: BLE001 - any driver/device failure falls back to SVT-AV1
        logger.debug(
            "Hardware AV1 probe failed for %s (%s): %s", candidate.encoder, candidate.device, exc
        )
        return False


def probe_hw_av1_encoder(
    candidate: HwAv1Candidate,
    *,
    pixel_format: str = "nv12",
    width: int = 256,
    height: int = 144,
    fps: float = 30.0,
) -> bool:
    """Cached real-frame probe for one hardware AV1 encoder candidate."""
    key = (candidate.encoder, pixel_format, candidate.device, width, height, fps)
    with _probe_lock:
        if key in _probe_cache:
            return _probe_cache[key]
    ok = _probe_encoder_frames(
        candidate, pixel_format=pixel_format, width=width, height=height, fps=fps
    )
    with _probe_lock:
        _probe_cache[key] = ok
    return ok


def resolve_av1_encode_spec(
    *,
    crf: int = 18,
    hdr: bool = False,
    threads: int = 0,
    fast: bool = False,
    video_bit_depth: int = 8,
    av1_film_grain: int = 0,
    hdr_metadata=None,
    compute_device: str = "",
    compute_vendor: str = "",
    platform_name: str | None = None,
    estimated_model_fps: float | None = None,
    sw_encode_fps: float | None = None,
    fast_export: bool = False,
    width: int = 256,
    height: int = 144,
    fps: float = 30.0,
    software_spec: VideoEncodeSpec | None = None,
) -> VideoEncodeSpec:
    """Return a hardware AV1 :class:`VideoEncodeSpec` when opted in and verified, else SVT-AV1.

    Falls back automatically to ``libsvtav1`` whenever:
    - ``LOCALSR_HW_AV1_ENCODE`` is ``off`` (the default);
    - SVT-AV1 film-grain synthesis or static HDR10 metadata OBUs are requested;
    - the model is too slow for hardware encoding to save meaningful wall time; or
    - every hardware candidate fails the real runtime frame probe.
    """
    software = software_spec or encode_spec(
        "av1",
        crf=crf,
        hdr=hdr,
        threads=threads,
        fast=fast,
        video_bit_depth=video_bit_depth,
        av1_film_grain=av1_film_grain,
    )
    mode = hw_av1_mode()
    if mode == "off" or av1_film_grain > 0 or hdr_metadata is not None:
        return software
    if not should_prefer_hw_av1(
        estimated_model_fps=estimated_model_fps,
        sw_encode_fps=sw_encode_fps,
        fast_export=fast_export,
    ):
        return software

    high_depth = hdr or video_bit_depth == 10
    pix_fmt = "p010le" if high_depth else "nv12"
    candidates = candidate_hw_av1_encoders(
        compute_device=compute_device,
        compute_vendor=compute_vendor,
        platform_name=platform_name,
        preferred_backend=mode,
    )
    for cand in candidates:
        if not encoder_available(cand.encoder):
            continue
        if probe_hw_av1_encoder(cand, pixel_format=pix_fmt, width=width, height=height, fps=fps):
            options = hw_av1_encode_options(
                cand.encoder,
                crf=crf,
                fast=fast,
                vaapi_rc_mode="CQP" if cand.vendor == "amd" else "ICQ",
            )
            if cand.encoder == "av1_nvenc" and cand.device is not None and cand.device.isdigit():
                options["gpu"] = cand.device
            return VideoEncodeSpec("av1", cand.encoder, pix_fmt, options, device=cand.device)
    return software


def selected_hw_decode_backend(
    codec_name: str,
    *,
    platform_name: str | None = None,
) -> str | None:
    """Return the opted-in hardware decode backend for a royalty-free codec, or ``None``.

    Hardware decode defaults to ``off`` until per-platform colour/chroma parity is verified
    (the lane 153 CUDA kit observed a colour/swscale quality failure with raw FFmpeg NVDEC).
    """
    raw = os.environ.get(HW_DECODE_ENV, "off").strip().lower()
    if raw in {"", "0", "false", "no", "off"}:
        return None
    if codec_name.strip().lower() not in ROYALTY_FREE_HW_DECODE_CODECS | {"libdav1d"}:
        return None
    plat = (platform_name or sys.platform).lower()
    if raw not in {"1", "true", "yes", "on", "auto"}:
        return raw
    if plat.startswith("win"):
        return "d3d11va"
    if plat.startswith("linux"):
        return "vaapi"
    if plat == "darwin":
        return "videotoolbox"
    return None


def make_encode_hwaccel(encoder: str, *, device: str | None = None):
    """Build a PyAV ``HWAccel`` for hardware encoders that require a device context (VA-API / QSV)."""
    hw_type = {"av1_vaapi": "vaapi", "av1_qsv": "qsv"}.get(encoder)
    if hw_type is None:
        return None
    import av

    if not hasattr(av.codec, "hwaccel"):
        return None
    if hw_type not in set(av.codec.hwaccel.hwdevices_available()):
        return None
    resolved_device = (device or os.environ.get(HW_DEVICE_ENV, "")).strip() or None
    return av.codec.hwaccel.HWAccel(
        hw_type,
        device=None if hw_type == "qsv" else resolved_device,
        options={"child_device": resolved_device} if hw_type == "qsv" and resolved_device else None,
        allow_software_fallback=False,
    )


def make_decode_hwaccel(codec_name: str, *, platform_name: str | None = None):
    """Build a PyAV ``HWAccel`` (with CPU download and software fallback) when opted in."""
    backend = selected_hw_decode_backend(codec_name, platform_name=platform_name)
    if backend is None:
        return None
    import av

    if not hasattr(av.codec, "hwaccel"):
        return None
    available = set(av.codec.hwaccel.hwdevices_available())
    if backend not in available:
        return None
    device = os.environ.get(HW_DEVICE_ENV, "").strip() or None
    return av.codec.hwaccel.HWAccel(
        backend,
        device=None if backend == "qsv" else device,
        options={"child_device": device} if backend == "qsv" and device else None,
        allow_software_fallback=False,
        is_hw_owned=False,
    )


class HardwareDecodedInput:
    """Decode a royalty-free stream via a separate native codec context.

    Demuxing stays with the original input stream, including its display and colour
    metadata. The AV1 software decoder (libdav1d) has no hardware configurations,
    whereas FFmpeg's native AV1 decoder can use a hardware device.
    """

    def __init__(self, container, path: str, hwaccel, open_options: dict[str, str]) -> None:
        self.container = container
        self.path = path
        self.hwaccel = hwaccel
        self.open_options = open_options

    @property
    def streams(self):
        return self.container.streams

    @property
    def duration(self):
        return self.container.duration

    def decode(self, stream):
        import av
        import numpy as np
        from av.video.reformatter import VideoReformatter

        from localsr.core.media_route import note_route

        original = stream.codec_context
        name = "av1" if original.name == "libdav1d" else original.name
        backend = selected_hw_decode_backend(original.name)
        if backend == "qsv" and name in {"av1", "vp9"}:
            name += "_qsv"
        count = 0
        last_pts = None
        ctx = None
        reformatter = VideoReformatter()
        target_format = None
        try:
            ctx = av.CodecContext.create(name, "r", hwaccel=self.hwaccel)
            if not ctx.is_hwaccel:
                raise RuntimeError("no hardware decoder")
            if original.extradata:
                ctx.extradata = original.extradata
            ctx.width, ctx.height = stream.width, stream.height
            ctx.options = dict(original.options)
            for packet in self.container.demux(stream):
                for frame in ctx.decode(packet):
                    if count == 0:
                        # Check the actual source/driver pair, including colour planes and PTS,
                        # before exposing hardware output to inference. A software first frame
                        # also determines the exact pixel layout expected by the RGB converter.
                        with av.open(self.path, options=self.open_options) as probe:
                            source = probe.streams[stream.index]
                            source.codec_context.options = dict(original.options)
                            source.codec_context.thread_count = original.thread_count
                            reference = next(probe.decode(source), None)
                            if reference is None:
                                raise RuntimeError("software probe returned no frame")
                            target_format = reference.format.name
                            normalized = reformatter.reformat(frame, format=target_format)
                            if (
                                frame.pts != reference.pts
                                or frame.time_base != reference.time_base
                                or frame.interlaced_frame != reference.interlaced_frame
                                or frame.rotation != reference.rotation
                                or (frame.width, frame.height)
                                != (reference.width, reference.height)
                                or any(
                                    getattr(normalized, tag) != getattr(reference, tag)
                                    for tag in (
                                        "color_range",
                                        "colorspace",
                                        "color_primaries",
                                        "color_trc",
                                    )
                                )
                                or any(
                                    bytes(normalized.side_data.get(tag) or b"")
                                    != bytes(reference.side_data.get(tag) or b"")
                                    for tag in (
                                        "DISPLAYMATRIX",
                                        "MASTERING_DISPLAY_METADATA",
                                        "CONTENT_LIGHT_LEVEL",
                                    )
                                )
                                or not np.array_equal(
                                    normalized.to_ndarray(), reference.to_ndarray()
                                )
                            ):
                                raise RuntimeError(
                                    "hardware decoded pixels or timing differ from software"
                                )
                        del reference, normalized
                        logger.debug(
                            "Hardware %s decoder passed its source pixel/timing probe", name
                        )
                        note_route("decode", f"{name}, hardware ({backend or 'device'})")
                    frame = reformatter.reformat(frame, format=target_format)
                    count += 1
                    last_pts = frame.pts
                    yield frame
            if count:
                if stream.frames and count < stream.frames:
                    raise RuntimeError("hardware decoder ended before the stream's frame count")
                return
        except (av.FFmpegError, ValueError, RuntimeError, NotImplementedError) as error:
            logger.debug("Hardware decode failed for %s: %s", name, error)
            note_route(
                "decode",
                f"{original.name}, software (hardware {name}"
                f"{' on ' + backend if backend else ''} failed"
                f"{' after ' + str(count) + ' frames' if count else ''}: {error})",
            )
        finally:
            if ctx is not None and ctx.is_open:
                ctx.flush_buffers()

        # The consumed frames have already reached inference. Resume at the same
        # frame from the normal decoder, without repeating or dropping timestamps.
        with av.open(self.path, options=self.open_options) as software:
            source = software.streams[stream.index]
            source.codec_context.options = dict(original.options)
            source.codec_context.thread_count = original.thread_count
            source.thread_type = original.thread_type
            remaining = count
            timing_error = (
                "Hardware video decoding could not preserve the video's timing. "
                "Turn off hardware video decoding under Settings › Labs and run again."
            )
            for frame in software.decode(source):
                if remaining:
                    remaining -= 1
                    if remaining == 0 and frame.pts != last_pts:
                        raise ValueError(timing_error)
                    continue
                yield frame
            if remaining:
                raise ValueError(timing_error)


def configured_encode_queue_depth(default: int = 0) -> int:
    """Bounded encode-queue depth from ``LOCALSR_VIDEO_ENCODE_QUEUE_DEPTH`` or ``default``."""
    raw = os.environ.get(ENCODE_QUEUE_DEPTH_ENV, "").strip()
    if not raw:
        return max(0, int(default))
    try:
        return max(0, min(8, int(raw)))
    except ValueError:
        return max(0, int(default))


def overlap_iterator(
    items: Iterator[_T],
    *,
    max_items: int = 2,
    cancel_event: threading.Event | None = None,
    thread_name: str = "localsr-media-overlap",
) -> Iterator[_T]:
    """Run ``items`` on a background producer thread behind a bounded queue.

    Overlaps frame production (decode/inference/resize) with downstream encoding
    while capping in-flight memory to ``max_items`` queued frames. Preserves exact
    frame order, propagates producer exceptions, and stops the producer cleanly on
    early exit or cancellation.
    """
    depth = max(1, int(max_items))
    buffer: queue.Queue = queue.Queue(maxsize=depth)
    stopped = threading.Event()
    finished = object()

    def _put(entry) -> bool:
        while not stopped.is_set():
            if cancel_event is not None and cancel_event.is_set():
                return False
            try:
                buffer.put(entry, timeout=0.05)
                return True
            except queue.Full:
                continue
        return False

    def _produce() -> None:
        try:
            for item in items:
                if stopped.is_set() or (cancel_event is not None and cancel_event.is_set()):
                    return
                entry = (item, None)
                item = None
                if not _put(entry):
                    return
                entry = None
            _put((finished, None))
        except BaseException as error:  # noqa: BLE001 - forwarded to consumer
            while not stopped.is_set():
                try:
                    buffer.put((finished, error), timeout=0.05)
                    return
                except queue.Full:
                    try:
                        buffer.get_nowait()
                    except queue.Empty:
                        pass
        finally:
            if stopped.is_set() or (cancel_event is not None and cancel_event.is_set()):
                close = getattr(items, "close", None)
                if callable(close):
                    try:
                        close()
                    except ValueError:
                        pass

    worker = threading.Thread(target=_produce, name=thread_name, daemon=True)
    worker.start()
    try:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            try:
                item, error = buffer.get(timeout=0.05)
            except queue.Empty:
                if not worker.is_alive():
                    try:
                        item, error = buffer.get_nowait()
                    except queue.Empty:
                        return
                else:
                    continue
            if item is finished:
                if error is not None:
                    raise error
                return
            yield item
            item = None
    finally:
        stopped.set()
        while True:
            try:
                buffer.get_nowait()
            except queue.Empty:
                break
        worker.join(timeout=5.0)
        close = getattr(items, "close", None)
        # Closing a generator the producer is still inside raises "generator already
        # executing", which would replace a cancel; the producer stops at its next item.
        if callable(close) and not worker.is_alive():
            close()


__all__ = [
    "ENCODE_QUEUE_DEPTH_ENV",
    "HW_AV1_ENCODE_ENV",
    "HW_DECODE_ENV",
    "HW_DEVICE_ENV",
    "ROYALTY_FREE_HW_DECODE_CODECS",
    "HwAv1Candidate",
    "LinuxDrmDevice",
    "candidate_hw_av1_encoders",
    "clear_hw_probe_cache",
    "configured_encode_queue_depth",
    "discover_linux_vaapi_devices",
    "hw_av1_encode_options",
    "hw_av1_mode",
    "make_decode_hwaccel",
    "make_encode_hwaccel",
    "overlap_iterator",
    "probe_hw_av1_encoder",
    "resolve_av1_encode_spec",
    "selected_hw_decode_backend",
    "should_prefer_hw_av1",
]
