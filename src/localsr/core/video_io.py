"""PyAV-based video decode and encode for the worker.

All ffmpeg work happens here so the worker never shells out to a binary.
The encoder uses an open temp file and an atomic rename at the end so a
crashed or cancelled job never leaves a half-written output at the final
path.
"""

from __future__ import annotations

import glob
import heapq
import io
import itertools
import logging
import os
import shutil
import tempfile
import threading
import warnings
from collections.abc import Callable
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path
from typing import TYPE_CHECKING

import av
import numpy as np
from av.video.reformatter import VideoReformatter
from PIL import Image

from .hdr import tone_map_to_sdr
from .hw_video import (
    HardwareDecodedInput,
    configured_encode_queue_depth,
    make_decode_hwaccel,
    make_encode_hwaccel,
    overlap_iterator,
    resolve_av1_encode_spec,
)
from .image_sequence import ImageSequence, export_sequence, open_sequence, read_frame, rgb8, rgb16
from .media_codecs import (
    EXTERNAL_FFMPEG_HINT,
    EXTERNAL_OUTPUT_CODECS,
    SYSTEM_OUTPUT_CODECS,
    UNDECODABLE_VIDEO_MESSAGE,
    UndecodableVideoError,
    add_copied_stream,
    add_mov_text_stream,
    add_parameter_copy,
    add_subrip_stream,
    add_webvtt_stream,
    audio_stream_usable,
    copy_stream_tags,
    encode_spec,
    encoder_available,
    is_mov_text,
    mov_text_sample,
    mov_text_to_subrip,
    muxer_format,
    needs_subtitle_transcode,
    needs_webm_subtitle_transcode,
    normalize_container,
    require_bundled_encoder,
    require_even_dimensions,
    stream_copy_supported,
    stream_decodable,
    subtitle_dialogue,
    subtitle_is_bitmap,
    subtitle_is_text,
    subtitle_omitted_note,
    validate_output,
)
from .media_route import note_route
from .output_publish import (
    DiscardOnStop,
    OutputExistsError,
    fit_output_stem,
    owned_temporary,
    publish_output,
)
from .pixel_budget import MAX_INPUT_PIXELS, require_pixel_budget
from .video_audio import add_converted_audio_stream, needs_audio_transcode, opus_packets
from .video_normalization import (
    SCAN_CHECK_FRAMES,
    Deinterlace,
    ScanCheck,
    check_scan,
    display_frames,
    flagged_field_order,
    square_pixel_width,
    stream_field_order,
)

if TYPE_CHECKING:
    from .sdr_to_hdr import HdrMetadata
    from .system_codecs import SystemCodecs

logger = logging.getLogger(__name__)


_SWSCALE_MATRIX = {
    1: "ITU709",
    4: "FCC",
    5: "ITU601",
    6: "SMPTE170M",
    7: "SMPTE240M",
    9: "BT2020",
}
_PRIMARIES_NAMES = {
    1: "bt709",
    4: "bt470m",
    5: "bt470bg",
    6: "smpte170m",
    7: "smpte240m",
    9: "bt2020",
    12: "smpte432",
}
_TRANSFER_NAMES = {
    1: "bt709",
    4: "gamma22",
    5: "gamma28",
    6: "smpte170m",
    7: "smpte240m",
    8: "linear",
    11: "iec61966-2-4",
    13: "iec61966-2-1",
}
_MATRIX_NAMES = {
    1: "bt709",
    4: "fcc",
    5: "bt470bg",
    6: "smpte170m",
    7: "smpte240m",
    9: "bt2020nc",
}
_RANGE_NAMES = {1: "tv", 2: "pc"}


@dataclass(frozen=True)
class VideoColor:
    """Resolved SDR colour metadata (AVCOL_* integers) carried from decode to encode."""

    primaries: int
    transfer: int
    matrix: int
    range: int

    def color_names(self) -> dict[str, str]:
        return {
            "primaries": _PRIMARIES_NAMES.get(self.primaries, "bt709"),
            "transfer": _TRANSFER_NAMES.get(self.transfer, "bt709"),
            "matrix": _MATRIX_NAMES.get(self.matrix, "bt709"),
        }

    def ffmpeg_names(self) -> tuple[str, str, str, str]:
        names = self.color_names()
        return (
            names["primaries"],
            names["transfer"],
            names["matrix"],
            _RANGE_NAMES.get(self.range, "tv"),
        )


SDR_BT709 = VideoColor(1, 1, 1, 1)


def resolve_sdr_color(
    primaries: int,
    transfer: int,
    matrix: int,
    color_range: int,
    *,
    width: int,
    height: int,
    pix_fmt: str = "",
) -> VideoColor:
    """Resolve an SDR stream's colour tags, defaulting untagged HD to BT.709 and SD to BT.601."""
    is_hd = width >= 1280 or height >= 720
    default_code = 1 if is_hd else 6
    known_pri = primaries if primaries in _PRIMARIES_NAMES else 0
    known_trc = transfer if transfer in _TRANSFER_NAMES else 0
    known_mat = matrix if matrix in _SWSCALE_MATRIX else 0

    if known_mat:
        mat = known_mat
    elif known_pri in _SWSCALE_MATRIX:
        mat = known_pri
    else:
        mat = default_code

    if known_pri:
        pri = known_pri
    elif mat in _PRIMARIES_NAMES:
        pri = mat
    else:
        pri = default_code

    if known_trc:
        trc = known_trc
    elif mat == 1:
        trc = 1
    elif mat in (5, 6):
        trc = 6
    elif mat == 7:
        trc = 7
    else:
        trc = default_code

    if color_range in (1, 2):
        rng = color_range
    elif pix_fmt.startswith("yuvj"):
        rng = 2
    else:
        rng = 1
    return VideoColor(pri, trc, mat, rng)


def _is_yuv_format(frame: av.VideoFrame) -> bool:
    fmt = frame.format
    if getattr(fmt, "is_rgb", False):
        return False
    name = str(getattr(fmt, "name", "") or "")
    return name.startswith(
        ("yuv", "nv12", "nv21", "p010", "p016", "p210", "p216", "p410", "p416", "uyvy", "yuyv")
    )


def _capture_stream_color(stream) -> tuple[int, int, int, int]:
    """Read container/stream colour tags before decoding can overwrite them with unspecified."""
    ctx = getattr(stream, "codec_context", None)
    return (
        int(getattr(ctx, "color_primaries", 0) or 0),
        int(getattr(ctx, "color_trc", 0) or 0),
        int(getattr(ctx, "colorspace", 0) or 0),
        int(getattr(ctx, "color_range", 0) or 0),
    )


def _pick_tag(frame_val: int, stream_val: int, container_val: int, *, unspecified=(0, 2)) -> int:
    for value in (frame_val, stream_val, container_val):
        if value not in unspecified:
            return value
    return 0


def _effective_color_tags(
    stream,
    frame: av.VideoFrame | None,
    stream_tags: tuple[int, int, int, int] | None = None,
) -> tuple[int, int, int, int]:
    """Resolve primaries, transfer, matrix and range from frame, stream, and pre-decode container."""
    ctx = getattr(stream, "codec_context", None)
    c_pri, c_trc, c_mat, c_rng = stream_tags or (0, 0, 0, 0)
    primaries = _pick_tag(
        int(getattr(frame, "color_primaries", 0) or 0),
        int(getattr(ctx, "color_primaries", 0) or 0),
        c_pri,
    )
    transfer = _pick_tag(
        int(getattr(frame, "color_trc", 0) or 0),
        int(getattr(ctx, "color_trc", 0) or 0),
        c_trc,
    )
    matrix = _pick_tag(
        int(getattr(frame, "colorspace", 0) or 0),
        int(getattr(ctx, "colorspace", 0) or 0),
        c_mat,
    )
    color_range = _pick_tag(
        int(getattr(frame, "color_range", 0) or 0),
        int(getattr(ctx, "color_range", 0) or 0),
        c_rng,
        unspecified=(0,),
    )
    return primaries, transfer, matrix, color_range


def frame_sdr_color(
    stream,
    frame: av.VideoFrame,
    stream_tags: tuple[int, int, int, int] | None = None,
) -> VideoColor:
    """Resolve the effective SDR colour space of a decoded PyAV frame and its stream."""
    ctx = stream.codec_context
    primaries, transfer, matrix, color_range = _effective_color_tags(stream, frame, stream_tags)
    pix_fmt = str(getattr(frame.format, "name", "") or getattr(ctx, "pix_fmt", "") or "")
    width = square_pixel_width(stream, frame.width)
    return resolve_sdr_color(
        primaries,
        transfer,
        matrix,
        color_range,
        width=width,
        height=frame.height,
        pix_fmt=pix_fmt,
    )


def _resolve_encode_sdr_color(
    *,
    sdr_bt709: bool,
    sdr_color: VideoColor | None,
    first,
    width: int,
    height: int,
) -> VideoColor:
    if sdr_bt709:
        return SDR_BT709
    if sdr_color is not None:
        return sdr_color
    if isinstance(first, TimedVideoFrame) and first.color is not None:
        return first.color
    return resolve_sdr_color(2, 2, 2, 0, width=int(width), height=int(height))


@dataclass(frozen=True)
class VideoProbe:
    width: int
    height: int
    fps: float
    frame_count: int
    codec: str
    duration_seconds: float
    hdr_format: str = ""
    audio_warning: str = ""
    has_audio: bool = True
    field_order: str = "unknown"
    hdr_metadata: HdrMetadata | None = None
    color: VideoColor | None = None
    # ``frame_count`` is duration x average rate, not a count the container stores
    # (Matroska and WebM): a variable-rate source has fewer frames than that.
    frame_count_estimated: bool = False


@dataclass(frozen=True)
class TimedVideoFrame:
    """Pixels and their source presentation interval, independent of inference."""

    index: int
    rgb: np.ndarray
    timestamp: Fraction
    duration: Fraction
    time_base: Fraction
    # Decoding already ran the job's deinterlace step on this frame.
    deinterlaced_by_step: bool = False
    color: VideoColor | None = None

    def with_pixels(self, rgb: np.ndarray) -> TimedVideoFrame:
        return replace(self, rgb=rgb)


@dataclass(frozen=True)
class StreamedVideo:
    """A source the system codecs decode while a job reads it, in place of a lossless copy.

    ``reference`` is the one-frame lossless intermediate of ``path`` (with its soundtrack):
    its stream holds the frame rate, pixel shape and frame timing a full copy would have,
    so :func:`decode_timed_frames` yields the frames that copy would decode to. ``probe``
    is what probing that copy gives, with its frame count and duration estimated from the
    source; ``decoder`` is the :class:`SystemCodecs` helper.
    """

    path: str
    reference: str
    probe: VideoProbe
    decoder: SystemCodecs


def _display_transform(frame: av.VideoFrame) -> tuple[int, bool]:
    """Return a right-angle rotation and horizontal reflection from FFmpeg's matrix.

    Pixels are normalized on decode so inference, thumbnails and exports agree.
    Track translations only position the rotated image on a presentation canvas;
    our standalone output is rebased to that image's bounds. Keep rejecting
    perspective, scaling and arbitrary rotations instead of changing geometry.
    """
    # Look up by name for compatibility across supported PyAV versions.
    side_data = frame.side_data.get("DISPLAYMATRIX")
    if side_data is None:
        return 0, False
    matrix = np.frombuffer(side_data, dtype=np.int32).reshape(3, 3)
    # FFmpeg/ISO BMFF stores [a b u; c d v; x y w]. The bottom-row
    # x/y values are 16.16 translations, commonly used by iPhone MOVs to
    # keep a rotated portrait in positive coordinates. They are not
    # perspective terms (u/v), and do not change its normalized pixels.
    if matrix[0, 2] or matrix[1, 2] or matrix[2, 2] != 1 << 30:
        raise ValueError("Video display transform includes unsupported perspective or scale.")
    return display_turns(matrix[:2, :2].astype(float) / 65536)


def display_turns(basis: np.ndarray) -> tuple[int, bool]:
    """Right-angle turns for ``np.rot90`` and a mirror flag from a 2×2 display basis.

    The basis is ``[[a, b], [c, d]]`` of an ISO BMFF track matrix; AVFoundation's
    preferred transform uses the same layout.
    """
    rotations = (
        np.array([[1, 0], [0, 1]]),
        np.array([[0, -1], [1, 0]]),
        np.array([[-1, 0], [0, -1]]),
        np.array([[0, 1], [-1, 0]]),
    )
    for turns, rotation in enumerate(rotations):
        for flipped in (False, True):
            candidate = rotation @ np.diag([-1, 1]) if flipped else rotation
            if np.allclose(basis, candidate, atol=1e-4):
                return turns, flipped
    raise ValueError("Video display transform must use a right-angle rotation or mirror.")


def _check_sdr(stream, frame, stream_tags: tuple[int, int, int, int] | None = None) -> None:
    _, transfer, _, _ = _effective_color_tags(stream, frame, stream_tags)
    if transfer in (16, 18):
        raise ValueError(
            "Choose HDR preservation with HAT (Labs), or explicit HDR-to-SDR conversion "
            "before enhancing PQ/HLG video."
        )


def selected_frame_count(count: int, start: int | None, end: int | None) -> int:
    first = max(0, int(start or 0))
    if end is not None and int(end) < first:
        raise ValueError("Video end frame must be at or after its start frame.")
    last = min(count - 1, end) if count > 0 and end is not None else end
    return max(0, (last + 1 if last is not None else count) - first)


class VideoStageError(RuntimeError):
    """An actionable encode/remux failure with the actual subsystem named."""

    def __init__(self, stage: str, message: str):
        self.stage = stage
        super().__init__(f"Video {stage} stage failed: {message}")


class SourceDecodeError(VideoStageError):
    """The system codecs stopped decoding a streamed source part-way through a job."""


class ClipStageFallback(Exception):
    """Signal to abort an in-progress clip encode and restart with a uniform fallback."""

    def __init__(
        self,
        *,
        stage_index: int | None,
        stage: object | None,
        error: Exception,
        is_primary: bool = False,
    ) -> None:
        super().__init__(str(error))
        self.stage_index = stage_index
        self.stage = stage
        self.error = error
        self.is_primary = is_primary


def no_video_stream_message(path: str | Path, container: av.container.InputContainer) -> str:
    """Plain sentence when a media container has no video stream, using only its file name."""
    name = Path(path).name or str(path)
    if any(stream.type == "audio" for stream in container.streams):
        return f"{name} has no picture, only sound."
    return f"{name} has no video."


# 5% tolerance keeps SAR-corrected and cropped 4K/1080p outputs (e.g. 3838x2160, 1918x1080)
# in their memory tier without pulling lower tiers (1440p, 900p, 720p) down.
_4K_THREAD_CAP_PIXELS = int(3840 * 2160 * 0.95)
_1080P_THREAD_CAP_PIXELS = int(1920 * 1080 * 0.95)


def _effective_codec_threads(requested: int, width: int, height: int) -> int:
    """Cap FFmpeg frame-threading so 4K codecs do not spawn 10-16+ full-frame thread buffers."""
    if requested > 0:
        return min(8, int(requested))
    pixels = max(0, int(width)) * max(0, int(height))
    limit = (
        4 if pixels >= _4K_THREAD_CAP_PIXELS else (6 if pixels >= _1080P_THREAD_CAP_PIXELS else 8)
    )
    return max(1, min(limit, os.cpu_count() or limit))


@contextmanager
def _video_decoder(
    path: str, *, frame_threads: bool = False, thread_count: int = 0, allow_hwaccel: bool = True
):
    open_options = {"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
    with av.open(path, options=open_options) as container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        if stream is None:
            raise ValueError(no_video_stream_message(path, container))
        if not stream_decodable(stream):
            raise UndecodableVideoError(UNDECODABLE_VIDEO_MESSAGE)
        require_pixel_budget(int(stream.width or 0), int(stream.height or 0))
        stream.codec_context.options = {
            **stream.codec_context.options,
            "max_pixels": str(MAX_INPUT_PIXELS),
        }
        stream.codec_context.thread_count = _effective_codec_threads(
            thread_count, int(stream.width or 0), int(stream.height or 0)
        )
        if frame_threads:
            try:
                stream.thread_type = "FRAME"
            except (KeyError, ValueError):
                pass
        hwaccel = None
        if allow_hwaccel:
            try:
                hwaccel = make_decode_hwaccel(str(stream.codec_context.name or ""))
            except (av.FFmpegError, ValueError, RuntimeError, NotImplementedError):
                pass
        try:
            yield (
                HardwareDecodedInput(container, path, hwaccel, open_options)
                if hwaccel is not None
                else container,
                stream,
            )
        finally:
            # Early trim, cancellation and rejected frames leave buffered work
            # in FFmpeg's decoder threads. Flush while PyAV releases the GIL,
            # before its codec-context destructor joins those threads.
            stream.codec_context.flush_buffers()


def _video_probe(
    container,
    stream,
    first: av.VideoFrame | None,
    converter: str = "",
    flagged: str = "",
    stream_tags: tuple[int, int, int, int] | None = None,
) -> VideoProbe:
    """``flagged`` is the order the first decoded frame is flagged with, "" for none. It
    outweighs the stream's value: the ffmpeg tool stores top-first frames as ``tb``,
    which FFmpeg documents as bottom first."""
    fps = float(stream.average_rate) if stream.average_rate else 0.0
    duration = float(container.duration) / 1_000_000.0 if container.duration else 0.0
    count = int(stream.frames or 0) or (int(round(duration * fps)) if fps else 0)
    turns, _ = _display_transform(first) if first is not None else (0, False)
    width, height = int(stream.width or 0), int(stream.height or 0)
    width = square_pixel_width(stream, width)
    _, transfer, _, _ = _effective_color_tags(stream, first, stream_tags)
    if turns % 2:
        width, height = height, width
    hdr_format = {16: "PQ", 18: "HLG"}.get(transfer, "")
    hdr_metadata = None
    if hdr_format == "PQ" and first is not None:
        from .sdr_to_hdr import hdr_metadata_from_frame

        hdr_metadata = hdr_metadata_from_frame(first)
    color = (
        frame_sdr_color(stream, first, stream_tags)
        if not hdr_format and first is not None
        else None
    )
    return VideoProbe(
        width,
        height,
        fps,
        count,
        str(stream.codec_context.name or "unknown"),
        duration,
        hdr_format,
        _audio_compatibility_warning(container, converter=converter),
        any(item.type == "audio" for item in container.streams),
        flagged or stream_field_order(stream),
        hdr_metadata=hdr_metadata,
        color=color,
        frame_count_estimated=not stream.frames,
    )


def _first_display_frame(container, stream) -> tuple[av.VideoFrame | None, str]:
    """The first frame as decoding shows it, and the field order it was flagged with."""
    decoded = container.decode(stream)
    first = next(decoded, None)
    if first is None:
        return None, ""
    flagged = flagged_field_order(first)
    frames = display_frames(container, stream, decoded=itertools.chain((first,), decoded))
    return next(frames, None), flagged


def _audio_compatibility_warning(
    container, container_format: str = "mp4", *, converter: str = "", copy_audio: bool = True
) -> str:
    """Describe audio changes; ``converter`` names the program that converts unusable tracks.
    Without ``copy_audio`` the route decodes the soundtrack, so only decodable tracks stay."""
    audio = [stream for stream in container.streams if stream.type == "audio"]
    omitted = _omitted_audio_warning(
        audio, container_format if copy_audio else None, converter=converter
    )
    if omitted:
        return omitted
    if any(needs_audio_transcode(stream, container_format) for stream in audio):
        target = "16-bit PCM" if normalize_container(container_format) == "mov" else "Opus"
        return (
            f"For {container_format.upper()} output, audio that the container cannot carry "
            f"unchanged is converted to {target}. The source audio stays unchanged."
        )
    return ""


def _omitted_audio_warning(audio, copy_container: str | None, *, converter: str = "") -> str:
    """Name the tracks an export cannot keep (see :func:`audio_stream_usable`)."""
    unusable = [stream for stream in audio if not audio_stream_usable(stream, copy_container)]
    if unusable and converter:
        return f"Audio in a format LocalSR does not include is converted by {converter}."
    if unusable:
        if len(unusable) == len(audio):
            return (
                "This video's audio uses a format LocalSR does not include, so the enhanced "
                "video will have no sound. " + EXTERNAL_FFMPEG_HINT
            )
        return (
            "An additional audio track uses a format LocalSR does not include and will be "
            "omitted. " + EXTERNAL_FFMPEG_HINT
        )
    return ""


class DamagedVideoError(ValueError):
    """The file is no video container at all: a user's FFmpeg would not open it either."""

    reason = "damaged_video"


# The first bytes of the containers a video can come in (ISO BMFF boxes at byte 4; EBML for
# Matroska and WebM; RIFF for AVI; ASF; FLV; Ogg; RealMedia; MXF; MPEG program and transport
# streams; Annex B and IVF elementary streams; Y4M and NUT).
_CONTAINER_BOXES = (b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"pnot", b"uuid")
_CONTAINER_MAGIC = (
    b"\x1a\x45\xdf\xa3",
    b"RIFF",
    bytes.fromhex("3026b275"),
    b"FLV",
    b"OggS",
    b".RMF",
    bytes.fromhex("060e2b34"),
    b"\x00\x00\x01\xba",
    b"\x00\x00\x01\xb3",
    b"\x00\x00\x00\x01",
    b"\x00\x00\x01",
    b"DKIF",
    b"YUV4MPEG2",
    b"nut/multimedia",
)


def _looks_like_container(path: str) -> bool:
    try:
        with open(path, "rb") as file:
            head = file.read(400)
    except OSError:
        return True
    if len(head) >= 8 and head[4:8] in _CONTAINER_BOXES:
        return True
    if any(head.startswith(magic) for magic in _CONTAINER_MAGIC):
        return True
    # MPEG transport streams: a sync byte every 188 bytes (192 in a Blu-ray M2TS).
    return any(
        len(head) > first + 2 * size and all(head[first + n * size] == 0x47 for n in range(3))
        for size, first in ((188, 0), (192, 4))
    )


def _source_decodable(path: str) -> bool:
    try:
        container = av.open(
            path, options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
        )
    except av.FFmpegError:
        if Path(path).is_file():
            if not _looks_like_container(path):
                # R2-03: random bytes named .mp4 are not a format FFmpeg would open.
                raise DamagedVideoError(
                    f"{Path(path).name} is damaged or is not a video format LocalSR can read."
                ) from None
            return False
        raise
    with container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        return stream is None or stream_decodable(stream)


VIDEO_ALPHA_NOTE = (
    "LocalSR saves videos without transparency: the transparent parts of this video are now opaque."
)


def source_has_alpha(path: str, *, image_sequence: bool = False) -> bool:
    """Whether a video or an image sequence carries transparency that its output will lose:
    an alpha plane in the pixel format, WebM's alpha side channel (VP8/VP9 decode it apart,
    so the main stream shows none), or a first frame with transparency."""
    try:
        if image_sequence or Path(path).is_dir():
            from PIL import Image

            sequence = open_sequence(path)
            with Image.open(sequence.files[0]) as first:
                return bool(first.has_transparency_data)
        with av.open(
            path, metadata_errors="ignore", options={"protocol_whitelist": "file"}
        ) as container:
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is None:
                return False
            tags = {str(key).lower(): str(value) for key, value in stream.metadata.items()}
            if tags.get("alpha_mode") == "1":
                return True
            pix_fmt = stream.codec_context.pix_fmt
            return bool(pix_fmt) and any(c.is_alpha for c in av.VideoFormat(pix_fmt).components)
    except Exception:  # noqa: BLE001 - a note is never worth failing the job over
        return False


def probe_video(
    path: str | StreamedVideo | ImageSequence,
    external_ffmpeg=None,
    temporary_directory: str | None = None,
    *,
    image_sequence: bool = False,
    sequence_fps: float | None = None,
) -> VideoProbe:
    """Probe metadata and one frame to resolve its display orientation."""
    if isinstance(path, StreamedVideo):
        return path.probe
    if isinstance(path, ImageSequence) or image_sequence or Path(path).is_dir():
        sequence = path if isinstance(path, ImageSequence) else open_sequence(path, sequence_fps)
        return _sequence_probe(sequence, read_frame(sequence.files[0]))
    if external_ffmpeg is not None and not _source_decodable(path):
        return probe_video_preview(path, 64, None, external_ffmpeg, temporary_directory)[0]
    with _video_decoder(path) as (container, stream):
        stream_tags = _capture_stream_color(stream)
        first, flagged = _first_display_frame(container, stream)
        return _video_probe(container, stream, first, flagged=flagged, stream_tags=stream_tags)


def _converted_array(
    frame: av.VideoFrame, reformatter: VideoReformatter | None, **conversion
) -> np.ndarray:
    """``frame.to_ndarray(**conversion)``, through ``reformatter`` when one is given.

    A frame's own ``to_ndarray`` and ``reformat`` build a new swscale context for that
    frame, and with it a new pool of one thread per CPU, so a stream that converts every
    frame that way starts and stops dozens of threads per frame. One reformatter kept for
    the whole stream keeps its context and threads; the pixels are the same.
    """
    if reformatter is None or not conversion:
        return frame.to_ndarray(**conversion)
    return reformatter.reformat(frame, **conversion).to_ndarray()


def _frame_rgb(
    stream,
    frame: av.VideoFrame,
    hdr_mode: str,
    high_depth: bool = False,
    stream_tags: tuple[int, int, int, int] | None = None,
    display_transform: tuple[int, bool] | None = None,
    reformatter: VideoReformatter | None = None,
) -> np.ndarray:
    turns, flipped = _display_transform(frame) if display_transform is None else display_transform
    width = square_pixel_width(stream, frame.width)
    require_pixel_budget(frame.width, frame.height)
    require_pixel_budget(width, frame.height)
    scale = (
        {"width": width, "height": frame.height, "interpolation": "BICUBIC"}
        if width != frame.width
        else {}
    )
    primaries, transfer, matrix, color_range = _effective_color_tags(stream, frame, stream_tags)
    if transfer in (16, 18) and hdr_mode in {"tone_map", "preserve"}:
        # Swscale expands the source's YUV matrix/range without dropping the
        # 10-bit signal to 8-bit before the transfer/gamut conversion.
        if primaries != 9 or matrix != 9:
            raise ValueError(
                "HDR import requires BT.2020 HLG/PQ with a BT.2020 non-constant luminance matrix."
            )
        rgb = _converted_array(
            frame,
            reformatter,
            format="gbrpf32le",
            src_colorspace="BT2020",
            dst_colorspace="BT2020",
            src_color_range=color_range or frame.color_range,
            dst_color_range=2,
            **scale,
        )
        if hdr_mode == "tone_map":
            rgb = tone_map_to_sdr(rgb, transfer, primaries, float_output=high_depth)
    else:
        _check_sdr(stream, frame, stream_tags)
        if _is_yuv_format(frame):
            color = frame_sdr_color(stream, frame, stream_tags)
            matrix = _SWSCALE_MATRIX[color.matrix]
            rgb = _converted_array(
                frame,
                reformatter,
                format="gbrpf32le" if high_depth else "rgb24",
                src_colorspace=matrix,
                src_color_range=color.range,
                dst_color_range=2,
                **scale,
            )
        else:
            rgb = _converted_array(
                frame, reformatter, format="gbrpf32le" if high_depth else "rgb24", **scale
            )
    rgb = np.rot90(rgb, turns)
    if flipped:
        rgb = np.fliplr(rgb)
    return np.ascontiguousarray(rgb)


def _converter_label(bridge, path: str, *, audio_only: bool = False) -> str:
    """Name the system codecs or the user's FFmpeg, whichever will convert ``path``."""
    if bridge is None:
        return ""
    from .media_bridge import as_bridge

    wrapped = as_bridge(bridge)
    return wrapped.converter_label(path, audio_only=audio_only) if wrapped is not None else ""


def _source_timing(
    path: str, converter: str = "your FFmpeg"
) -> tuple[float, int, float, str, bool]:
    """Timing from the container and stream headers, which need no decoder."""
    with av.open(
        path, options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
    ) as container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        if stream is None:
            raise ValueError(no_video_stream_message(path, container))
        try:
            rate = stream.average_rate or stream.guessed_rate
        except AttributeError:
            rate = None
        fps = float(rate) if rate else 0.0
        duration = float(container.duration) / 1_000_000.0 if container.duration else 0.0
        return (
            fps,
            int(stream.frames or 0),
            duration,
            _audio_compatibility_warning(container, converter=converter),
            any(item.type == "audio" for item in container.streams),
        )


def _sequence_probe(sequence: ImageSequence, rgb: np.ndarray) -> VideoProbe:
    count = len(sequence.files)
    duration = sum(sequence.intervals) if sequence.intervals else count / sequence.rate
    return VideoProbe(
        rgb.shape[1],
        rgb.shape[0],
        float(sequence.rate),
        count,
        "image_sequence",
        float(duration),
        has_audio=False,
        field_order="progressive",
    )


def _sequence_frames(
    sequence, start, end, cancel_event, high_depth, note_callback, time_window=None
):
    step = 1 / sequence.rate
    timestamp = sum(sequence.intervals[:start], Fraction(0)) if sequence.intervals else start * step
    lower = None
    upper = None
    if time_window is not None:
        start_time, length = time_window
        tolerance = min(0.002, 0.25 / float(sequence.rate))
        lower = start_time - tolerance
        upper = start_time + length - tolerance
    first = None
    stop = len(sequence.files) if end is None else min(end + 1, len(sequence.files))
    for index in range(start, stop):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        duration = sequence.intervals[index] if sequence.intervals else step
        ts_seconds = float(timestamp)
        if upper is not None and ts_seconds >= upper:
            break
        if lower is not None and ts_seconds < lower:
            timestamp += duration
            continue
        file = sequence.files[index]
        if first is None:
            first = read_frame(sequence.files[0], note=note_callback)
            rgb = first if index == 0 else read_frame(file, note=note_callback)
        else:
            rgb = read_frame(file, note=note_callback)
        if rgb.shape != first.shape:
            raise ValueError(
                f"Sequence frame {file.name} has different dimensions from the first frame."
            )
        if high_depth:
            rgb = rgb.astype(np.float32) / np.iinfo(rgb.dtype).max
        else:
            rgb = rgb8(rgb)
        yield TimedVideoFrame(
            index,
            rgb,
            timestamp,
            duration,
            step if not sequence.intervals else Fraction(1, 1_000_000),
        )
        timestamp += duration


def probe_video_preview(
    path: str,
    max_dimension: int = 1600,
    progress: Callable[[str], None] | None = None,
    external_ffmpeg=None,
    temporary_directory: str | None = None,
    *,
    image_sequence: bool = False,
    sequence_fps: float | None = None,
) -> tuple[VideoProbe, bytes]:
    """Read one frame once; propagate failures instead of returning a blank preview.

    A video whose format LocalSR does not include is probed through a one-frame
    lossless intermediate made by the user's own FFmpeg, when one is selected.
    """
    report = progress or (lambda _stage: None)
    report("opening")
    if image_sequence or Path(path).is_dir():
        sequence = open_sequence(path, sequence_fps)
        report("decoding_video")
        rgb = read_frame(sequence.files[0])
        report("preparing_preview")
        return _sequence_probe(sequence, rgb), thumbnail_jpeg(
            rgb8(rgb), max_dimension=max(64, min(2048, max_dimension)), quality=82
        )
    if not _source_decodable(path):
        from .media_bridge import (
            external_has_audio,
            external_timing,
            first_frame_source,
            undecodable_message,
        )

        if external_ffmpeg is None:
            raise UndecodableVideoError(undecodable_message(None))
        try:
            fps, count, duration, audio_warning, has_audio = _source_timing(
                path, _converter_label(external_ffmpeg, path) or "your FFmpeg"
            )
        except av.FFmpegError:
            (fps, duration), count = external_timing(external_ffmpeg, path), 0
            audio_warning = ""
            has_audio = external_has_audio(external_ffmpeg, path)
        report("decoding_video")
        with first_frame_source(
            path, ffmpeg=external_ffmpeg, temporary_directory=temporary_directory
        ) as frame_path:
            probe, preview = probe_video_preview(frame_path, max_dimension, None)
        fps = fps or probe.fps
        count = count or (int(round(duration * fps)) if fps else 0)
        return (
            replace(
                probe,
                fps=fps,
                frame_count=count,
                duration_seconds=duration,
                codec="external",
                audio_warning=audio_warning,
                has_audio=has_audio,
            ),
            preview,
        )
    with _video_decoder(path) as (container, stream):
        report("decoding_video")
        stream_tags = _capture_stream_color(stream)
        first, flagged = _first_display_frame(container, stream)
        if first is None:
            raise ValueError("This video contains no decodable picture frames.")
        probe = _video_probe(
            container,
            stream,
            first,
            _converter_label(external_ffmpeg, path, audio_only=True),
            flagged,
            stream_tags=stream_tags,
        )
        if probe.hdr_format:
            report("converting_hdr")
        rgb = _frame_rgb(stream, first, "tone_map", stream_tags=stream_tags)
        report("preparing_preview")
        return probe, thumbnail_jpeg(
            rgb, max_dimension=max(64, min(2048, max_dimension)), quality=82
        )


def decode_timed_frames(
    path: str | StreamedVideo | ImageSequence,
    start_frame: int | None = None,
    end_frame: int | None = None,
    cancel_event: threading.Event | None = None,
    *,
    hdr_mode: str = "reject",
    decoder_threads: int = 0,
    deinterlace: Deinterlace | None = None,
    high_depth: bool = False,
    image_sequence: bool = False,
    sequence_fps: float | None = None,
    note_callback: Callable[[str], None] | None = None,
    time_window: tuple[float, float] | None = None,
):
    """Decode oriented SDR frames with exact source times and one-frame lookahead.

    ``deinterlace`` runs a job's deinterlace step on the decoder's frames. In field mode
    both frames of a source frame keep its index, so trims still count source frames.
    A :class:`StreamedVideo` is read from the system codecs as they decode it.
    ``time_window`` selects a bounded absolute PTS interval from a seekable file.
    """
    if hdr_mode not in {"reject", "tone_map", "preserve"}:
        raise ValueError("HDR mode must be reject, tone_map or preserve.")
    start = max(0, int(start_frame or 0))
    selected_frame_count(0, start, end_frame)
    if isinstance(path, StreamedVideo):
        with av.open(path.reference, options={"protocol_whitelist": "file"}) as container:
            stream = container.streams.video[0]
            stream_tags = _capture_stream_color(stream)
            template = next(container.decode(stream), None)
            if template is None:
                raise ValueError("This video contains no decodable picture frames.")
            # The frame after the last one gives the last one's duration.
            limit = int(end_frame) + 2 if end_frame is not None else 0
            note_route("decode", f"{path.decoder.name}, streamed")
            # The helper's frames carry no interlace flag, as the intermediate's never did:
            # without a job's deinterlace step they pass display_frames unchanged, and with
            # one its parity comes from the intermediate's header, as on a full copy.
            with closing(
                path.decoder.decoded_frames(
                    path.path, template, cancel_event=cancel_event, limit=limit
                )
            ) as frames:
                yield from _timed_frames(
                    display_frames(container, stream, cancel_event, deinterlace, decoded=frames),
                    stream,
                    start,
                    end_frame,
                    cancel_event,
                    hdr_mode,
                    deinterlace,
                    high_depth,
                    stream_tags=stream_tags,
                )
        return
    if isinstance(path, ImageSequence) or image_sequence or Path(path).is_dir():
        sequence = path if isinstance(path, ImageSequence) else open_sequence(path, sequence_fps)
        yield from _sequence_frames(
            sequence,
            start,
            end_frame,
            cancel_event,
            high_depth,
            note_callback,
            time_window=time_window,
        )
        return
    with _video_decoder(
        path,
        frame_threads=True,
        thread_count=decoder_threads,
        allow_hwaccel=time_window is None,
    ) as (
        container,
        stream,
    ):
        stream_tags = _capture_stream_color(stream)
        if not isinstance(container, HardwareDecodedInput):
            # A hardware decoder names its route once its first frame passed the probe.
            note_route("decode", f"{stream.codec_context.name}, software")
        decoded = None
        if time_window is not None:
            start_time, length = time_window
            rate = stream.average_rate or stream.guessed_rate or Fraction(25)
            tolerance = min(0.002, 0.25 / float(rate))
            lower = start_time - tolerance
            upper = start_time + length - tolerance
            # Seek to a keyframe before the requested interval. Decode only the
            # GOP preroll and the window; never walk a long clip from frame zero.
            if stream.time_base and lower > 0:
                container.seek(int(lower / float(stream.time_base)), stream=stream)

            def window_frames():
                for frame in container.decode(stream):
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    if frame.pts is None or frame.time_base is None:
                        continue
                    timestamp = float(frame.pts * frame.time_base)
                    if timestamp >= upper:
                        break
                    if timestamp >= lower:
                        yield frame

            decoded = window_frames()
        yield from _timed_frames(
            display_frames(container, stream, cancel_event, deinterlace, decoded=decoded),
            stream,
            start,
            end_frame,
            cancel_event,
            hdr_mode,
            deinterlace,
            high_depth,
            stream_tags=stream_tags,
        )


def check_video_scan(
    path: str | StreamedVideo, cancel_event: threading.Event | None = None
) -> ScanCheck:
    """The scan check (``check_scan``) on the first frames of a video, as decoded."""
    if isinstance(path, StreamedVideo):
        with av.open(path.reference, options={"protocol_whitelist": "file"}) as container:
            template = next(container.decode(container.streams.video[0]), None)
            if template is None:
                raise ValueError("This video contains no decodable picture frames.")
            with closing(
                path.decoder.decoded_frames(
                    path.path, template, cancel_event=cancel_event, limit=SCAN_CHECK_FRAMES
                )
            ) as frames:
                return check_scan(itertools.islice(frames, SCAN_CHECK_FRAMES), cancel_event)
    with _video_decoder(path) as (container, stream):
        return check_scan(
            itertools.islice(container.decode(stream), SCAN_CHECK_FRAMES), cancel_event
        )


def frame_rate_from_timestamps(path: str | StreamedVideo, packets: int = 64) -> float | None:
    """Frames per second from the first packets' own timestamps, or None when they do not
    tell (a streamed source, too few packets). A stream's nominal rate can say 29.97 while
    its frames come at 23.976, as soft-telecined files do."""
    if isinstance(path, StreamedVideo):
        return None
    stamps = []
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        stream = container.streams.video[0]
        for packet in container.demux(stream):
            if packet.pts is not None and packet.time_base is not None:
                stamps.append(packet.pts * packet.time_base)
            if len(stamps) >= packets:
                break
    stamps = sorted(set(stamps))
    # Frames stored ahead of their place (B-frames) leave gaps among the last packets read:
    # keep the first three quarters, which are complete.
    stamps = stamps[: len(stamps) * 3 // 4]
    if len(stamps) < 9:
        return None
    # Over the whole span, so a container's millisecond rounding does not move the rate.
    return (len(stamps) - 1) / float(stamps[-1] - stamps[0])


def _timed_frames(
    frames,
    stream,
    start: int,
    end_frame,
    cancel_event,
    hdr_mode: str,
    deinterlace: Deinterlace | None,
    high_depth: bool = False,
    stream_tags: tuple[int, int, int, int] | None = None,
):
    """Timed RGB frames of displayed ``frames`` from ``stream``; see decode_timed_frames."""
    pending: TimedVideoFrame | None = None
    origin: Fraction | None = None
    base_time_base: Fraction | None = None
    display_transform: tuple[int, bool] | None = None
    retimed_count = 0
    per_source = deinterlace.frames_per_source_frame if deinterlace is not None else 1
    reformatter = VideoReformatter()
    try:
        for number, frame in enumerate(frames):
            index = int(number / per_source)
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if index < start:
                continue
            if frame.pts is None or frame.time_base is None:
                raise ValueError(
                    "Video frame has no presentation timestamp; remux the source first."
                )
            timestamp = frame.pts * frame.time_base
            if origin is None:
                origin = timestamp
                base_time_base = frame.time_base
            if end_frame is not None and index > end_frame:
                if pending is not None:
                    interval = timestamp - pending.timestamp
                    yield replace(pending, duration=interval) if interval > 0 else pending
                return
            if pending is not None:
                assert origin is not None and base_time_base is not None
                if timestamp <= pending.timestamp or round(
                    (timestamp - origin) / base_time_base
                ) <= round((pending.timestamp - origin) / base_time_base):
                    # Bump by one source time-base tick rather than a full frame
                    # interval so subsequent valid frames keep their source PTS and
                    # audio stays in sync.
                    timestamp = pending.timestamp + base_time_base
                    retimed_count += 1
                interval = timestamp - pending.timestamp
                yield replace(pending, duration=interval)
                pending = None
            if display_transform is None:
                # Read DISPLAYMATRIX once per stream: PyAV's VideoFrame.side_data caches a
                # SideDataContainer referencing the frame, creating a reference cycle that
                # pins every decoded 4K AVFrame in RAM until a full cyclic GC runs.
                display_transform = _display_transform(frame)
            rgb = _frame_rgb(
                stream,
                frame,
                hdr_mode,
                high_depth,
                stream_tags=stream_tags,
                display_transform=display_transform,
                reformatter=reformatter,
            )
            _, transfer, _, _ = _effective_color_tags(stream, frame, stream_tags)
            if transfer in (16, 18):
                frame_color = SDR_BT709 if hdr_mode == "tone_map" else None
            else:
                frame_color = frame_sdr_color(stream, frame, stream_tags)
            duration = getattr(frame, "duration", 0) or 0
            interval = (
                duration * frame.time_base
                if duration > 0
                else 1 / (stream.average_rate or 25) / per_source
            )
            pending = TimedVideoFrame(
                index,
                rgb,
                timestamp,
                Fraction(interval),
                frame.time_base,
                deinterlaced_by_step=deinterlace is not None,
                color=frame_color,
            )
        if pending is not None:
            yield pending
    finally:
        if retimed_count:
            logger.info(
                "Retimed %d frame(s) with non-increasing presentation timestamps.",
                retimed_count,
            )


def validate_hdr_encoder(
    video_codec: str = "av1", external_ffmpeg=None, container: str | None = None
) -> None:
    """Fail before inference if this export cannot carry 10-bit HDR."""
    try:
        validate_output(
            video_codec, container or ("mkv" if video_codec == "ffv1" else "mp4"), hdr=True
        )
        if video_codec in EXTERNAL_OUTPUT_CODECS:
            if external_ffmpeg is None:
                raise ValueError("HEVC HDR export requires a selected external FFmpeg.")
            external_ffmpeg.encoder_for(video_codec, hdr=True)
            require_bundled_encoder(encode_spec("ffv1", hdr=True))
        else:
            require_bundled_encoder(encode_spec(video_codec, hdr=True))
    except (av.FFmpegError, ValueError, RuntimeError) as error:
        raise VideoStageError("HDR encode", str(error)) from error


def count_video_frames(path: str) -> int:
    """The frames of a written video: its stream's own count, else its packets, read
    without decoding. A kept part of two frames has no frame rate a probe could use."""
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        if not container.streams.video:
            return 0
        stream = container.streams.video[0]
        if stream.frames:
            return int(stream.frames)
        return sum(1 for packet in container.demux(stream) if packet.size)


def written_seconds(path: str) -> float:
    """The length of a written video's picture, read without decoding: LocalSR's runtime
    cannot decode the H.264, HEVC or ProRes the system encoder writes. Copied audio may end
    inside a packet after the video, so the container's own duration can be longer."""
    with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
        if not container.streams.video:
            return 0.0
        stream = container.streams.video[0]
        if stream.duration and stream.time_base:
            return float(stream.duration * stream.time_base)
        # Matroska stores no per-stream duration; the packets carry it.
        start = end = None
        for packet in container.demux(stream):
            if packet.pts is None:
                continue
            packet_end = packet.pts + (packet.duration or 0)
            start = packet.pts if start is None else min(start, packet.pts)
            end = packet_end if end is None else max(end, packet_end)
        if start is None or not stream.time_base:
            return float(container.duration) / 1_000_000 if container.duration else 0.0
        return float((end - start) * stream.time_base)


def is_partial_output(written, requested) -> bool:
    """Whether the encoder wrote a kept ``_partial_`` file instead of ``requested``. Paths
    are compared as paths: the encoders return a normalised one (``//`` and, on Windows,
    mixed separators and case spell the same file)."""
    return bool(written) and Path(written) != Path(requested)


def partial_destination(destination: Path, seconds: float) -> Path:
    """`<name>_partial_<m>m<ss>s.<ext>` beside the requested output, numbered when that
    name is taken: a kept part is never lost to an earlier one of the same length."""
    whole = int(seconds)
    tag = f"_partial_{whole // 60}m{whole % 60:02d}s"
    suffix = destination.suffix
    ending = f"{tag}{suffix}"
    stem = fit_output_stem(destination.parent, destination.stem, ending)
    candidate = destination.with_name(f"{stem}{ending}")
    number = 2
    while os.path.lexists(candidate):
        ending = f"{tag}-{number}{suffix}"
        stem = fit_output_stem(destination.parent, destination.stem, ending)
        candidate = destination.with_name(f"{stem}{ending}")
        number += 1
    return candidate


def _should_keep_partial(keep_partial: bool | Callable[[], bool]) -> bool:
    return bool(keep_partial()) if callable(keep_partial) else bool(keep_partial)


def _has_subtitle_streams(path: Path) -> bool:
    """Whether ``path`` carries at least one subtitle stream."""
    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
            return any(stream.type == "subtitle" for stream in container.streams)
    except (av.FFmpegError, OSError):
        return False


def _has_audio_streams(path: Path | None) -> bool:
    """Whether ``path`` carries at least one audio stream."""
    if path is None or not Path(path).is_file():
        return False
    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
            return any(stream.type == "audio" for stream in container.streams)
    except (av.FFmpegError, OSError):
        return False


def resolve_job_subtitles(
    original_source,
    effective_audio_source: str | None,
    raw_audio_source: str | None,
    *,
    keep_streams: bool,
    reencode_audio: bool,
    external_ffmpeg,
    container: str,
    note_callback: Callable[[str], None] | None = None,
    warning_callback: Callable[[str], None] | None = None,
) -> str | None:
    """Resolve the subtitle source for a video job, preserving subtitles from the original
    file when audio conversion or cleanup wrote a subtitle-free intermediate, and noting
    system-only closed-caption tracks that PyAV cannot demux."""
    if not keep_streams:
        return None
    if (
        reencode_audio
        and raw_audio_source
        and Path(str(raw_audio_source)).is_file()
        and _has_subtitle_streams(Path(str(raw_audio_source)))
    ):
        return str(raw_audio_source)
    if (
        effective_audio_source
        and Path(str(effective_audio_source)).is_file()
        and _has_subtitle_streams(Path(str(effective_audio_source)))
    ):
        return None
    original_path = (
        Path(original_source)
        if isinstance(original_source, (str, Path)) and Path(original_source).is_file()
        else None
    )
    if original_path is not None and str(original_path) != str(effective_audio_source or ""):
        if _has_subtitle_streams(original_path):
            return str(original_path)
    if original_path is not None and external_ffmpeg is not None:
        from .media_bridge import as_bridge
        from .system_codecs import SystemCodecsError

        bridge = as_bridge(external_ffmpeg)
        system = getattr(bridge, "system", None)
        if system is not None:
            try:
                system_subs = int(system.probe(str(original_path)).get("subtitle_tracks") or 0)
            except (SystemCodecsError, ValueError, TypeError):
                system_subs = 0
            if system_subs > 0:
                message = subtitle_omitted_note(container, system_unreadable=True)
                if note_callback is not None:
                    note_callback(message)
                if warning_callback is not None:
                    warning_callback(message)
    return str(raw_audio_source) if reencode_audio and raw_audio_source else None


# Surround the system helper routes copy unchanged instead of having the helper re-encode
# it: compressed formats every MP4/MOV player decodes. A lossless FLAC/PCM track (also
# what LocalSR keeps of a sound only the helper decodes) goes to the helper's AAC encoder.
_SURROUND_COPY_CODECS = frozenset({"aac", "ac3"})


def _copies_surround(path: Path | None, container_format: str) -> bool:
    """Whether a helper route copies ``path``'s soundtrack into ``container_format``
    rather than encoding it: it has surround, and every track is AAC or AC-3 the container
    takes unchanged (T26: copy where possible)."""
    if path is None or not Path(path).is_file():
        return False
    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            audio = list(source.streams.audio)
            return (
                bool(audio)
                and all(
                    stream_decodable(stream)
                    and stream.codec_context.name in _SURROUND_COPY_CODECS
                    and stream_copy_supported(stream, container_format)
                    for stream in audio
                )
                and any(stream.codec_context.channels > 2 for stream in audio)
            )
    except (av.FFmpegError, OSError):
        return False


def _all_native_player_audio_copyable(path: Path | None, container_format: str) -> bool:
    """Whether every audio track in ``path`` can travel unchanged into ``container_format``
    and play in native MP4/MOV players."""
    if path is None or not Path(path).is_file():
        return False
    from .media_codecs import native_player_audio_copy_supported

    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            audio = list(source.streams.audio)
            return bool(audio) and all(
                native_player_audio_copy_supported(stream, container_format) for stream in audio
            )
    except (av.FFmpegError, OSError):
        return False


def _has_native_player_audio(path: Path | None, container_format: str) -> bool:
    """Whether ``path`` has at least one audio track that travels unchanged into
    ``container_format`` and plays natively there."""
    if path is None or not Path(path).is_file():
        return False
    from .media_codecs import native_player_audio_copy_supported

    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            return any(
                native_player_audio_copy_supported(stream, container_format)
                for stream in source.streams.audio
            )
    except (av.FFmpegError, OSError):
        return False


def _has_native_player_audio_for_mkv(path: Path | None, container_format: str) -> bool:
    """Whether ``path`` has at least one audio track that travels unchanged via MKV into
    ``container_format`` and plays natively there."""
    if path is None or not Path(path).is_file():
        return False
    from .media_codecs import native_player_audio_copy_supported

    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            return any(
                native_player_audio_copy_supported(stream, container_format)
                and stream_copy_supported(stream, "mkv")
                for stream in source.streams.audio
            )
    except (av.FFmpegError, OSError):
        return False


def _mov_pcm_preserves_more_channels(path: Path | None, system, container_format: str) -> bool:
    """Whether ``.mov`` PCM conversion preserves surround channels (such as 7.1) that the
    system helper's AAC encoder would otherwise downmix."""
    if (
        normalize_container(container_format) != "mov"
        or path is None
        or not Path(path).is_file()
        or not encoder_available("pcm_s16le")
    ):
        return False
    from .media_codecs import native_player_audio_copy_supported
    from .system_codecs import WAV_LAYOUT_CHANNELS

    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            audio = list(source.streams.audio)
            if not audio:
                return False
            gains_channels = False
            for stream in audio:
                if native_player_audio_copy_supported(stream, "mov"):
                    continue
                if not stream_decodable(stream):
                    return False
                channels = int(stream.codec_context.layout.nb_channels or 2)
                if channels > 2:
                    helper_channels = (
                        WAV_LAYOUT_CHANNELS[system.wav_layout(int(stream.rate or 48000), channels)]
                        if system is not None and hasattr(system, "wav_layout")
                        else 2
                    )
                    if helper_channels < channels:
                        gains_channels = True
            return gains_channels
    except (av.FFmpegError, OSError):
        return False


def _mux_soundtracks_with_stereo_fallback(
    system,
    picture: Path,
    source: Path,
    *,
    scratch: Path,
    suffix: str,
    container_format: str,
    cancel_event,
    note_callback=None,
    start_seconds: Fraction | float | None = None,
    max_seconds: float | None = None,
    stream_indices: set[int] | None = None,
    output_path: Path | None = None,
) -> tuple[Path | None, dict[int, int | None]]:
    """Decode ``stream_indices`` (or all decodable tracks) of ``source`` to WAV and mux them
    onto ``picture`` via ``system.mux_soundtracks``, falling back to stereo WAV + note only
    if the system AAC encoder genuinely rejects a multichannel surround layout at runtime."""
    from .disk_space import disk_full_from
    from .mp4_language import set_audio_languages
    from .system_codecs import SystemCodecsError, decoded_audio_languages, downmix_note

    windows = getattr(system, "label", None) == "Windows"
    wav_base = scratch / "audio.wav"

    def decode_with(layout_fn, stem_tag: str = ""):
        base = wav_base if not stem_tag else scratch / f"audio-{stem_tag}.wav"
        if hasattr(system, "_master_audios_with_languages"):
            decoded = system._master_audios_with_languages(
                source,
                base,
                cancel_event,
                windows=windows,
                layout=layout_fn,
                start_seconds=start_seconds,
                max_seconds=max_seconds,
                stream_indices=stream_indices,
            )
            return decoded, [p for _, p, _ in decoded], [lang for _, _, lang in decoded]
        kwargs = {}
        if start_seconds is not None:
            kwargs["start_seconds"] = start_seconds
        if max_seconds is not None:
            kwargs["max_seconds"] = max_seconds
        if stream_indices is not None:
            kwargs["stream_indices"] = stream_indices
        wavs_only = system._master_audios(
            source,
            base,
            cancel_event,
            windows=windows,
            layout=layout_fn,
            **kwargs,
        )
        langs = decoded_audio_languages(source)
        return (
            [(idx, p, langs[idx] if idx < len(langs) else None) for idx, p in enumerate(wavs_only)],
            wavs_only,
            langs[: len(wavs_only)],
        )

    replaced_map: dict[int, int | None] = (
        {idx: None for idx in stream_indices} if stream_indices is not None else {}
    )
    preferred_layout = getattr(system, "wav_layout", None)
    decoded_tracks, wavs, mux_languages = decode_with(preferred_layout)
    if not wavs:
        return None, replaced_map
    target = output_path if output_path is not None else (scratch / f"helper-aac{suffix}")
    try:
        system.mux_soundtracks(
            picture,
            wavs,
            target,
            container=container_format,
            cancel_event=cancel_event,
        )
        note_system = system
    except SystemCodecsError as error:
        stereo_note = downmix_note(source, None, stream_indices=stream_indices)
        preferred_note = downmix_note(source, system, stream_indices=stream_indices)
        if (
            disk_full_from(error, target.parent) is not None
            or (cancel_event is not None and cancel_event.is_set())
            or stereo_note is None
            or stereo_note == preferred_note
        ):
            raise
        target.unlink(missing_ok=True)
        decoded_tracks, wavs, mux_languages = decode_with(
            lambda _rate, ch: "mono" if ch == 1 else "stereo",
            stem_tag="stereo",
        )
        if not wavs:
            return None, replaced_map
        system.mux_soundtracks(
            picture,
            wavs,
            target,
            container=container_format,
            cancel_event=cancel_event,
        )
        note_system = None
    set_audio_languages(target, mux_languages)
    if note_callback is not None and (
        note := downmix_note(source, note_system, stream_indices=stream_indices)
    ):
        note_callback(note)
    for ordinal, (src_idx, _, _) in enumerate(decoded_tracks):
        replaced_map[src_idx] = ordinal
    return target, replaced_map


def _helper_muxes_stream_audio(
    path: Path | None,
    system,
    container_format: str,
    *,
    reencode_audio: bool = False,
    plan_out: list[tuple[set[int], set[int]]] | None = None,
) -> bool:
    """Whether ``_system_stream_export`` should encode one or more of ``path``'s soundtracks
    to AAC via ``system.mux_soundtracks`` instead of remuxing everything with PyAV.

    When ``plan_out`` is given and this returns ``True``, appends ``(copy_indices,
    helper_indices)`` so native-player copyable sibling tracks travel unchanged while
    non-native decodable tracks are encoded by the helper.
    """
    if path is None or not Path(path).is_file() or not getattr(system, "muxes_soundtracks", False):
        return False
    if not reencode_audio and (
        _copies_surround(path, container_format)
        or _mov_pcm_preserves_more_channels(path, system, container_format)
    ):
        return False
    from .media_codecs import native_player_audio_copy_supported
    from .system_codecs import WAV_LAYOUT_CHANNELS

    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            audio = list(source.streams.audio)
            if not audio:
                return False
            copy_indices: set[int] = set()
            helper_streams = []
            for stream in audio:
                if not reencode_audio and native_player_audio_copy_supported(
                    stream, container_format
                ):
                    copy_indices.add(stream.index)
                elif stream_decodable(stream):
                    helper_streams.append(stream)
            if not helper_streams:
                return False
            for stream in helper_streams:
                rate = int(stream.rate or 48000)
                channels = int(stream.codec_context.layout.nb_channels or 2)
                layout = system.wav_layout(rate, channels)
                if not system.can_encode_audio(rate, WAV_LAYOUT_CHANNELS[layout]):
                    return False
            if plan_out is not None:
                plan_out.append((copy_indices, {stream.index for stream in helper_streams}))
            return True
    except (av.FFmpegError, OSError):
        return False


def _stream_remuxes_sound(
    audio_source: str | Path | None,
    system,
    container_format: str,
    *,
    keep_partial: bool | Callable[[], bool],
    reencode_audio: bool,
) -> bool:
    """Whether ``_system_stream_export`` attaches sound after encoding the picture (by PyAV
    remux and/or ``system.mux_soundtracks``) rather than feeding WAVs to ``encode_frames``."""
    if bool(keep_partial):
        return True
    if audio_source is None or reencode_audio:
        return False
    audio_path = Path(audio_source)
    if (
        _copies_surround(audio_path, container_format)
        or _all_native_player_audio_copyable(audio_path, container_format)
        or _mov_pcm_preserves_more_channels(audio_path, system, container_format)
    ):
        return True
    plan: list[tuple[set[int], set[int]]] = []
    return _helper_muxes_stream_audio(
        audio_path, system, container_format, reencode_audio=False, plan_out=plan
    ) and bool(plan[0][0])


def _system_stream_export(
    frames,
    destination: Path,
    *,
    system,
    video_codec: str,
    container_format: str,
    crf: int,
    fps: float,
    audio_source: str | None,
    cancel_event: threading.Event | None,
    temporary_directory: str | None,
    keep_partial: bool | Callable[[], bool] = False,
    stage_callback=None,
    subtitle_source: str | None = None,
    reencode_audio: bool = False,
    warning_callback=None,
    note_callback=None,
    sdr_bt709: bool = False,
    sdr_color: VideoColor | None = None,
    user_ffmpeg=None,
) -> str:
    """Pipe restored frames to the system encoder while the next ones are restored."""
    final = _owned_output_temporary(destination, "external", temporary_directory)
    can_keep_partial = bool(keep_partial)
    remux_sound = _stream_remuxes_sound(
        audio_source,
        system,
        container_format,
        keep_partial=keep_partial,
        reencode_audio=reencode_audio,
    )
    stopped = False
    last_end = 0.0
    origin = None
    first_origin = None
    if audio_source and not remux_sound:
        frame_iter = iter(frames)
        first_frame = next(frame_iter, None)
        if first_frame is None:
            frames = iter(())
        else:
            if hasattr(first_frame, "timestamp"):
                first_origin = first_frame.timestamp
            frames = itertools.chain((first_frame,), frame_iter)
            first_frame = None

    def available_frames():
        nonlocal stopped, last_end, origin
        try:
            for frame in frames:
                if (
                    cancel_event is not None
                    and cancel_event.is_set()
                    and not _should_keep_partial(keep_partial)
                ):
                    raise InterruptedError("video job cancelled")
                if origin is None:
                    origin = frame.timestamp
                last_end = float(frame.timestamp - origin + frame.duration)
                yield frame
        except InterruptedError:
            if not _should_keep_partial(keep_partial) or origin is None:
                raise
            stopped = True
            if stage_callback is not None:
                stage_callback("partial_finalizing")

    def tracked_frames():
        nonlocal origin
        for frame in frames:
            if origin is None and hasattr(frame, "timestamp"):
                origin = frame.timestamp
            yield frame

    source_video_seconds: float | None = None
    if audio_source and not remux_sound:
        # The helper takes the soundtrack as PCM: a track without a decoder is left out.
        with av.open(str(audio_source), options={"protocol_whitelist": "file"}) as source:
            omitted = _omitted_audio_warning(source.streams.audio, None)
            if source.streams.video:
                vid_s = source.streams.video[0]
                if vid_s.duration and vid_s.time_base:
                    source_video_seconds = float(vid_s.duration * vid_s.time_base)
                elif source.duration:
                    source_video_seconds = float(source.duration) / 1_000_000
        if omitted:
            if warning_callback:
                warning_callback(omitted)
            else:
                warnings.warn(omitted, stacklevel=2)
    muxed = _owned_output_temporary(destination, "mux", temporary_directory)
    try:
        wav_languages: list[str | None] | None = None
        with tempfile.TemporaryDirectory(
            prefix="localsr-media-", dir=temporary_directory or destination.parent
        ) as scratch:
            if audio_source and not remux_sound:
                if hasattr(system, "_master_audios_with_languages"):
                    decoded_tracks = system._master_audios_with_languages(
                        Path(audio_source),
                        Path(scratch) / "audio.wav",
                        cancel_event,
                        windows=getattr(system, "label", None) == "Windows",
                        layout=getattr(system, "wav_layout", None),
                        start_seconds=first_origin,
                        max_seconds=source_video_seconds
                        if source_video_seconds and source_video_seconds > 0
                        else None,
                    )
                    wav_paths = [path for _, path, _ in decoded_tracks]
                    wav_languages = [language for _, _, language in decoded_tracks]
                    wav = (
                        wav_paths[0] if len(wav_paths) == 1 else (wav_paths if wav_paths else None)
                    )
                else:
                    wav = system.source_audio(
                        Path(audio_source), Path(scratch) / "audio.wav", cancel_event
                    )
            else:
                wav = None
            if wav and note_callback is not None:
                from .system_codecs import downmix_note

                if note := downmix_note(Path(audio_source), system):
                    note_callback(note)
            forced_color = SDR_BT709 if sdr_bt709 else sdr_color
            color_kwargs = (
                {"color": forced_color.color_names(), "full_range": forced_color.range == 2}
                if forced_color is not None
                else {}
            )
            system.encode_frames(
                available_frames() if can_keep_partial else tracked_frames(),
                final,
                video_codec=video_codec,
                container=container_format,
                crf=crf,
                fps=fps,
                audio=wav,
                cancel_event=None if can_keep_partial else cancel_event,
                **color_kwargs,
            )
        if wav:
            from .mp4_language import set_audio_languages
            from .system_codecs import decoded_audio_languages

            set_audio_languages(
                final,
                wav_languages
                if wav_languages is not None
                else decoded_audio_languages(Path(audio_source)),
            )
        if stopped:
            destination = partial_destination(destination, float(last_end))
        final_cancel_event = (
            None
            if stopped or cancel_event is None
            else DiscardOnStop(cancel_event, lambda: _should_keep_partial(keep_partial))
        )
        source = Path(audio_source) if audio_source else None
        subtitles = Path(subtitle_source) if subtitle_source else None
        remux_subtitles_only = not remux_sound
        keep_priming = normalize_container(container_format) in {"mp4", "mov"}
        force_transcode = stopped
        from .disk_space import disk_full_from
        from .system_codecs import SystemCodecsError

        try:
            if remux_sound:
                mux_plan: list[tuple[set[int], set[int]]] = []
                if _helper_muxes_stream_audio(
                    source,
                    system,
                    container_format,
                    reencode_audio=reencode_audio,
                    plan_out=mux_plan,
                ):
                    assert source is not None
                    copy_indices, helper_indices = mux_plan[0]
                    with av.open(str(source), options={"protocol_whitelist": "file"}) as audio_src:
                        omitted = _omitted_audio_warning(
                            audio_src.streams.audio,
                            container_format if copy_indices else None,
                        )
                    if omitted:
                        if warning_callback:
                            warning_callback(omitted)
                        else:
                            warnings.warn(omitted, stacklevel=2)
                        if note_callback:
                            note_callback(omitted)
                    video_seconds = written_seconds(str(final))
                    with tempfile.TemporaryDirectory(
                        prefix="localsr-media-", dir=temporary_directory or destination.parent
                    ) as scratch:
                        if not copy_indices:
                            muxed_out, _ = _mux_soundtracks_with_stereo_fallback(
                                system,
                                final,
                                source,
                                scratch=Path(scratch),
                                suffix=muxed.suffix,
                                container_format=container_format,
                                cancel_event=final_cancel_event,
                                note_callback=note_callback,
                                start_seconds=origin,
                                max_seconds=video_seconds if video_seconds > 0 else None,
                                stream_indices=helper_indices,
                                output_path=muxed,
                            )
                            if muxed_out is not None:
                                final, muxed = muxed, final
                            remux_subtitles_only = True
                        else:
                            aac_temp, replaced_map = _mux_soundtracks_with_stereo_fallback(
                                system,
                                final,
                                source,
                                scratch=Path(scratch),
                                suffix=muxed.suffix,
                                container_format=container_format,
                                cancel_event=final_cancel_event,
                                note_callback=note_callback,
                                start_seconds=origin,
                                max_seconds=video_seconds if video_seconds > 0 else None,
                                stream_indices=helper_indices,
                            )
                            copied = _remux_source_streams(
                                final,
                                source,
                                muxed,
                                container_format=container_format,
                                subtitle_source=subtitles if subtitles != source else None,
                                reencode_audio=reencode_audio,
                                warning_callback=warning_callback,
                                note_callback=note_callback,
                                source_start_seconds=float(origin or 0),
                                force_audio_transcode=force_transcode,
                                cut_packet_durations=stopped,
                                keep_priming=keep_priming,
                                replacement_audio=(aac_temp, replaced_map),
                                cancel_event=final_cancel_event,
                            )
                            if copied:
                                final, muxed = muxed, final
                            remux_subtitles_only = False
                elif (
                    source is not None
                    and source.is_file()
                    and not getattr(system, "muxes_soundtracks", False)
                    and normalize_container(container_format) == "mp4"
                    and user_ffmpeg is not None
                    and "aac" in getattr(user_ffmpeg, "encoders", ())
                    and not _all_native_player_audio_copyable(source, container_format)
                    and not _copies_surround(source, container_format)
                ):
                    from . import external_ffmpeg as ext_ff

                    ext_ff.mux_streamed_auxiliary(
                        user_ffmpeg,
                        final,
                        source,
                        muxed,
                        container=container_format,
                        reencode_audio=reencode_audio,
                        cancel_event=final_cancel_event,
                        note_callback=note_callback,
                        warning_callback=warning_callback,
                    )
                    final, muxed = muxed, final
                    remux_subtitles_only = bool(
                        subtitles is not None and subtitles != source and subtitles.is_file()
                    )
                elif (source is not None and source.is_file()) or (
                    subtitles is not None and subtitles.is_file()
                ):
                    copied = _remux_source_streams(
                        final,
                        source if source is not None and source.is_file() else subtitles,
                        muxed,
                        container_format=container_format,
                        subtitle_source=subtitles if subtitles != source else None,
                        reencode_audio=reencode_audio,
                        warning_callback=warning_callback,
                        note_callback=note_callback,
                        source_start_seconds=float(origin or 0),
                        force_audio_transcode=force_transcode,
                        cut_packet_durations=stopped,
                        keep_priming=keep_priming,
                        cancel_event=final_cancel_event,
                    )
                    if copied:
                        final, muxed = muxed, final
            if remux_subtitles_only:
                subtitle_origin = (
                    subtitles
                    if subtitles is not None and subtitles.is_file()
                    else (source if source is not None and source.is_file() else None)
                )
                if subtitle_origin is not None and _has_subtitle_streams(subtitle_origin):
                    copied = _remux_source_streams(
                        final,
                        subtitle_origin,
                        muxed,
                        container_format=container_format,
                        include_source_audio=False,
                        warning_callback=warning_callback,
                        note_callback=note_callback,
                        source_start_seconds=float(origin or 0),
                        cut_packet_durations=stopped,
                        cancel_event=final_cancel_event,
                    )
                    if copied:
                        final, muxed = muxed, final
        except (VideoStageError, SystemCodecsError, OSError) as error:
            if disk_full_from(error, muxed.parent) is None:
                raise
            muxed.unlink(missing_ok=True)
            note = muxed_tracks_left_out_note(final.stat().st_size)
            if note_callback:
                note_callback(note)
            if warning_callback:
                warning_callback(note)
        publish_output(final, destination, final_cancel_event)
        return str(destination)
    finally:
        try:
            final.unlink()
        except FileNotFoundError:
            pass
        muxed.unlink(missing_ok=True)
        _remove_system_sidecars(final)
        _remove_system_sidecars(muxed)


def _remove_system_sidecars(final: Path) -> None:
    """Remove the copy macOS keeps beside a file the system encoder wrote.

    It is named `<name>.sb-...` and, for ProRes, is a full extra copy. Only the ones
    of this job's own file go.
    """
    for sidecar in final.parent.glob(glob.escape(final.name) + ".sb-*"):
        try:
            sidecar.unlink()
        except OSError:
            pass


def _user_stream_provider(
    external_ffmpeg,
    video_codec,
    container,
    hdr_format,
    video_bit_depth,
    width,
    height,
    whole_clip,
    *,
    fps=0.0,
    hdr_metadata=None,
):
    """Select the user encoder using the same depth and provider priority as the master."""
    from .external_ffmpeg import ExternalFFmpeg, ExternalFFmpegError, _encoder_works
    from .media_bridge import as_bridge

    if (
        external_ffmpeg is None
        or video_codec not in EXTERNAL_OUTPUT_CODECS + ("prores_hq",)
        or width <= 0
        or height <= 0
        or (video_codec == "hevc" and (width < 64 or height < 64))
        or width % 2
        or height % 2
    ):
        return None
    high_depth = bool(hdr_format) or video_bit_depth == 10 or video_codec == "prores_hq"
    if high_depth:
        try:
            if not av.format.ContainerFormat("nut", "w").is_output:
                return None
        except ValueError:
            return None
    bridge = as_bridge(external_ffmpeg)
    try:
        provider = bridge.export_provider(
            video_codec,
            hdr=bool(hdr_format),
            video_bit_depth=video_bit_depth,
            container=normalize_container(container),
            size=(width, height),
            fps=fps,
        )
    except ExternalFFmpegError:
        return None
    if not isinstance(provider, ExternalFFmpeg):
        return None
    if high_depth and video_codec == "hevc":
        if (
            hdr_metadata is not None
            and hdr_metadata.x265_params()
            and "libx265" not in provider.encoders
        ):
            return None
        ten_bit = provider.encoder_candidates(
            video_codec, hdr=bool(hdr_format), video_bit_depth=video_bit_depth
        )
        if not any(_encoder_works(provider, name, True) for name in ten_bit):
            return None
        if not hdr_format and "libx265" not in ten_bit:
            # Without a 10-bit x265, a 10-bit hardware encoder that fails while exporting
            # has no streamed fallback; the master route saves it as 8-bit HEVC instead.
            return None
    return provider


def streams_to_user(
    external_ffmpeg,
    video_codec,
    container,
    hdr_format,
    video_bit_depth,
    width,
    height,
    whole_clip,
    *,
    fps=0.0,
    hdr_metadata=None,
) -> bool:
    return (
        _user_stream_provider(
            external_ffmpeg,
            video_codec,
            container,
            hdr_format,
            video_bit_depth,
            width,
            height,
            whole_clip,
            fps=fps,
            hdr_metadata=hdr_metadata,
        )
        is not None
    )


def _stream_auxiliary_tracks(
    stack,
    audio_source,
    subtitle_source,
    container_format,
    encoders,
    warning_callback,
    note_callback,
):
    """Open each copied track independently so a long subtitle cannot hold up the soundtrack."""
    tracks = []
    omitted_bitmap = omitted_encoder = omitted_other = False
    if audio_source is not None and not Path(audio_source).is_file():
        audio_source = None
    if subtitle_source is not None and not Path(subtitle_source).is_file():
        subtitle_source = None
    for path, kind in (
        (audio_source or subtitle_source, "audio"),
        (subtitle_source or audio_source, "subtitle"),
    ):
        if path is None or not Path(path).is_file():
            continue
        probe = stack.enter_context(av.open(str(path), options={"protocol_whitelist": "file"}))
        if kind == "audio":
            warning = _audio_compatibility_warning(probe, "mkv")
            if warning:
                if warning_callback:
                    warning_callback(warning)
                else:
                    warnings.warn(warning, stacklevel=2)
        for stream in probe.streams:
            if stream.type != kind:
                continue
            if kind == "audio" and not audio_stream_usable(stream, "mkv"):
                continue
            if kind == "subtitle":
                can_pipe = is_mov_text(stream) or stream_copy_supported(stream, "mkv")
                if (
                    container_format in {"mp4", "mov"}
                    and subtitle_is_text(stream)
                    and "mov_text" not in encoders
                    and can_pipe
                ):
                    omitted_encoder = True
                    continue
                if (
                    container_format in {"mp4", "mov"} and not subtitle_is_text(stream)
                ) or not can_pipe:
                    if subtitle_is_bitmap(stream):
                        omitted_bitmap = True
                    else:
                        omitted_other = True
                    continue
            source = stack.enter_context(av.open(str(path), options={"protocol_whitelist": "file"}))
            tracks.append((source, source.streams[stream.index]))
    for kwargs, omitted in (
        ({"bitmap": True}, omitted_bitmap),
        ({"encoder_unsupported": True}, omitted_encoder),
        ({}, omitted_other),
    ):
        if omitted:
            message = subtitle_omitted_note(container_format, **kwargs)
            if note_callback:
                note_callback(message)
            if warning_callback:
                warning_callback(message)
    return tracks


def _matroska_milliseconds(seconds: Fraction) -> int:
    """FFmpeg's positive timestamp rescaling rounds half a millisecond upwards."""
    return int(seconds * 1000 + Fraction(1, 2))


def _raw_export_pixels(rgb, pixel_format, hdr_format, color, reformatter):
    """The planar samples the corresponding FFV1 master would carry."""
    if hdr_format:
        if rgb.dtype != np.float32 or not np.isfinite(rgb).all():
            raise ValueError(
                "HDR export requires finite float32 HDR RGB; 8-bit frames are refused."
            )
        rgb = np.clip(rgb, 0.0, 1.0)
        rgb_format = "gbrpf32le"
    elif pixel_format != "yuv420p":
        rgb = rgb16(rgb)
        rgb_format = "rgb48le"
    else:
        rgb = rgb8(rgb)
        rgb_format = "rgb24"
    matrix = "BT2020" if hdr_format else _SWSCALE_MATRIX[color.matrix]
    return reformatter.reformat(
        av.VideoFrame.from_ndarray(rgb, format=rgb_format),
        format=pixel_format,
        src_colorspace=matrix,
        dst_colorspace=matrix,
        src_color_range=2,
        dst_color_range=1 if hdr_format else color.range,
    )


def _write_raw_video_pipe(
    pipe,
    frames,
    *,
    timed,
    origin,
    time_base,
    fps,
    width,
    height,
    color,
    tracks,
    source_start_seconds,
    hdr_format="",
    pixel_format="yuv420p",
    auxiliary_path=None,
):
    """Mux raw planar packets and copy the source auxiliary streams.

    A YUV4MPEG header supplies the raw stream parameters without a raw encoder.
    Matroska accepts 8-bit YUV420, while NUT preserves the 10-bit format tags.
    NUT cannot carry all Matroska subtitles, so high-depth exports write only
    the small auxiliary streams to a separate Matroska file for packet remuxing.
    A separate input per auxiliary track keeps packet lookahead bounded.
    """
    fps_fraction = Fraction(str(float(fps))).limit_denominator(100_000) if fps else Fraction(25)
    start = float(origin) if timed else source_start_seconds
    chroma = {"yuv420p": "420", "yuv420p10le": "420p10", "yuv422p10le": "422p10"}[pixel_format]
    high_depth = pixel_format != "yuv420p"
    header = (
        f"YUV4MPEG2 W{width} H{height} F{fps_fraction.numerator}:{fps_fraction.denominator} "
        f"Ip A1:1 C{chroma}\n"
    ).encode()
    with (
        ExitStack() as stack,
        av.open(io.BytesIO(header), format="yuv4mpegpipe") as template,
        av.open(
            pipe,
            mode="w",
            format="nut" if high_depth else "matroska",
            options={"flush_packets": "1", "max_interleave_delta": "1"}
            if high_depth
            else {"live": "1", "flush_packets": "1", "max_interleave_delta": "1"},
        ) as output,
    ):
        video = add_parameter_copy(output, template.streams.video[0])
        video.time_base = Fraction(1, 1000) if high_depth else time_base
        aux_output = (
            stack.enter_context(av.open(str(auxiliary_path), "w", format="matroska"))
            if auxiliary_path is not None and tracks
            else output
        )
        auxiliary = []
        subtitle_end = 0.0
        auxiliary_written = False
        for source, stream in tracks:
            subrip = is_mov_text(stream)
            target = (
                add_subrip_stream(aux_output, stream)
                if subrip
                else add_copied_stream(aux_output, stream)
            )
            packets = iter(source.demux(stream))
            packet = _next_trimmed_packet(packets, start, float("inf"), keep_priming=False)
            auxiliary.append([target, packets, packet, subrip])

        def mux_auxiliary(end):
            nonlocal subtitle_end, auxiliary_written
            for entry in auxiliary:
                target, packets, packet, subrip = entry
                while packet is not None and _packet_time(packet) < end - 1e-9:
                    if subrip:
                        packet = _as_subrip_packet(packet)
                    if packet is not None:
                        if target.type == "subtitle":
                            subtitle_end = max(subtitle_end, _packet_end_time(packet))
                        packet.stream = target
                        aux_output.mux(packet)
                        auxiliary_written = True
                    packet = _next_trimmed_packet(packets, start, float("inf"), keep_priming=False)
                entry[2] = packet

        reformatter = VideoReformatter()
        last_pts = -1
        last_ms = -1
        end = 0.0
        for index, item in enumerate(frames):
            rgb = item.rgb if isinstance(item, TimedVideoFrame) else item
            if rgb.shape != (height, width, 3):
                raise ValueError(
                    f"frame {index} has shape {rgb.shape}; expected ({height}, {width}, 3)"
                )
            pixels = _raw_export_pixels(rgb, pixel_format, hdr_format, color, reformatter)
            pts = round((item.timestamp - origin if timed else index / fps_fraction) / time_base)
            duration = max(1, round((item.duration if timed else 1 / fps_fraction) / time_base))
            if pts <= last_pts:
                raise ValueError("Output presentation timestamps must increase.")
            sample_bytes = 2 if high_depth else 1
            packet = av.Packet(
                b"".join(
                    np.frombuffer(plane, dtype=np.uint8)[: plane.height * plane.line_size]
                    .reshape(plane.height, plane.line_size)[:, : plane.width * sample_bytes]
                    .tobytes()
                    for plane in pixels.planes
                )
            )
            packet.stream = video
            packet.pts = packet.dts = pts
            packet.time_base = time_base
            packet.duration = duration
            packet.is_keyframe = True
            if high_depth:
                ms = max(last_ms + 1, _matroska_milliseconds(pts * time_base))
                last_ms = ms
                packet.pts = packet.dts = ms
                packet.duration = max(1, _matroska_milliseconds(duration * time_base))
                packet.time_base = Fraction(1, 1000)
            output.mux(packet)
            last_pts = pts
            end = float((packet.pts + packet.duration) * packet.time_base)
            mux_auxiliary(end)
            item = rgb = pixels = packet = None
    # A subtitle can outlast an unexpectedly short clip. Emit it at its actual
    # timestamp (players read Matroska sequentially), then clip its duration in a
    # packet-only remux if necessary, once we know the end of the restored video.
    return end, (end if subtitle_end > end else None), auxiliary_written


def _restore_prores_last_duration(source_path, output_path, end, cancel_event):
    """NUT carries PTS, but infers duration from its nominal rate. For intra-frame
    ProRes, restore a different final frame duration by copying compressed packets."""
    with (
        av.open(str(source_path), options={"protocol_whitelist": "file"}) as source,
        av.open(str(output_path), "w", format="mov", options={"movflags": "+faststart"}) as output,
    ):
        video = source.streams.video[0]
        target = add_parameter_copy(output, video)
        output.metadata.update(source.metadata)
        target.metadata.update(video.metadata)
        last = None
        for packet in source.demux(video):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if packet.pts is None:
                continue
            if last is not None:
                last.stream = target
                output.mux(last)
            last = packet
        if last is not None:
            last.duration = max(1, round(end / last.time_base) - last.pts)
            last.stream = target
            output.mux(last)


def _clip_auxiliary_subtitles(
    source_path: Path, destination: Path, *, end: float, cancel_event
) -> None:
    """Clip overlong captions inside the auxiliary Matroska file before muxing with video."""
    with (
        av.open(str(source_path), options={"protocol_whitelist": "file"}) as source,
        av.open(str(destination), mode="w", format="matroska") as mux,
    ):
        streams = {stream.index: add_copied_stream(mux, stream) for stream in source.streams}
        packets = source.demux(*source.streams)
        while (packet := _next_trimmed_packet(packets, 0.0, end, cancel_event)) is not None:
            packet.stream = streams[packet.stream.index]
            mux.mux(packet)


def _clip_streamed_subtitles(
    ffmpeg, encoded: Path, destination: Path, *, end: float, container_format: str, cancel_event
) -> None:
    """Clip an overlong caption, keeping the already encoded picture and soundtrack intact."""
    from .external_ffmpeg import remux_subtitles

    auxiliary = _owned_output_temporary(destination, "subtitles", str(destination.parent))
    try:
        with (
            av.open(str(encoded), options={"protocol_whitelist": "file"}) as source,
            av.open(str(auxiliary), mode="w", format=muxer_format(container_format)) as mux,
        ):
            streams = {
                stream.index: add_copied_stream(mux, stream) for stream in source.streams.subtitles
            }
            if not streams:
                return
            packets = source.demux(*source.streams.subtitles)
            while (packet := _next_trimmed_packet(packets, 0.0, end, cancel_event)) is not None:
                packet.stream = streams[packet.stream.index]
                mux.mux(packet)
        remux_subtitles(
            ffmpeg,
            encoded,
            auxiliary,
            destination,
            container=container_format,
            cancel_event=cancel_event,
        )
    finally:
        auxiliary.unlink(missing_ok=True)


def _user_stream_export(
    frames,
    destination,
    *,
    ffmpeg,
    video_codec,
    container_format,
    crf,
    fps,
    width,
    height,
    audio_source,
    subtitle_source,
    temporary_directory,
    cancel_event,
    stage_callback,
    sdr_bt709,
    sdr_color,
    source_start_seconds,
    warning_callback,
    note_callback,
    hdr_format,
    hdr_metadata,
    video_bit_depth,
    preserve_timing,
    late_light=None,
    reencode_audio: bool = False,
):
    from . import external_ffmpeg as user_ffmpeg
    from .media_codecs import native_player_audio_copy_supported

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("video job cancelled")
    iterator = iter(frames)
    first = next(iterator, None)
    if first is None:
        raise VideoStageError("encode", "the inference pipeline produced no frames")
    color = _resolve_encode_sdr_color(
        sdr_bt709=sdr_bt709, sdr_color=sdr_color, first=first, width=width, height=height
    )
    timed = isinstance(first, TimedVideoFrame) and preserve_timing
    origin = first.timestamp if timed else Fraction(0)
    time_base = (
        first.time_base
        if timed
        else 1 / (Fraction(str(float(fps))).limit_denominator(100_000) if fps else Fraction(25))
    )
    replay = itertools.chain((first,), iterator)
    first = None
    final = _owned_output_temporary(destination, "external", temporary_directory)
    muxed = None
    auxiliary_path = None
    # ProRes HQ is always 10-bit 4:2:2 (the window keeps 8 as the stored value); the
    # encoder reads NUT for it, which cannot carry the source tracks.
    high_depth = bool(hdr_format) or video_bit_depth == 10 or video_codec == "prores_hq"
    pixel_format = (
        "yuv422p10le" if video_codec == "prores_hq" else "yuv420p10le" if high_depth else "yuv420p"
    )
    last_end = 0.0
    trim_subtitles_at = None
    auxiliary_written = False
    try:
        with (
            _audio_for_route(
                audio_source,
                "mkv",
                ffmpeg,
                temporary_directory=temporary_directory,
                cancel_event=cancel_event,
                delivery_container=container_format,
                reencode_audio=reencode_audio,
            ) as stream_audio_source,
            ExitStack() as stack,
        ):
            if (
                subtitle_source is None
                and audio_source is not None
                and stream_audio_source != audio_source
            ):
                subtitle_source = audio_source
            tracks = _stream_auxiliary_tracks(
                stack,
                stream_audio_source,
                subtitle_source,
                container_format,
                ffmpeg.encoders,
                warning_callback,
                note_callback,
            )

            if high_depth and tracks:
                auxiliary_path = _owned_output_temporary(
                    destination, "auxiliary", temporary_directory
                )

            def write(pipe, items):
                nonlocal last_end, trim_subtitles_at, auxiliary_written
                last_end, trim_subtitles_at, auxiliary_written = _write_raw_video_pipe(
                    pipe,
                    items,
                    timed=timed,
                    origin=origin,
                    time_base=time_base,
                    fps=fps,
                    width=width,
                    height=height,
                    color=color,
                    tracks=tracks,
                    source_start_seconds=source_start_seconds,
                    hdr_format=hdr_format,
                    pixel_format=pixel_format,
                    auxiliary_path=auxiliary_path,
                )

            # Late light levels are written into an MP4/MOV copy of the encode.
            stream_container = (
                "mov" if late_light is not None and container_format == "mkv" else container_format
            )
            audio_streams = [stream for _, stream in tracks if stream.type == "audio"]
            audio_copy_flags = (
                [
                    native_player_audio_copy_supported(stream, stream_container)
                    for stream in audio_streams
                ]
                if not reencode_audio and auxiliary_path is None and audio_streams
                else []
            )
            copy_audio = bool(audio_copy_flags) and all(audio_copy_flags)
            user_ffmpeg.stream_output(
                ffmpeg,
                final,
                replay,
                write,
                video_codec=video_codec,
                container=stream_container,
                copy_audio=copy_audio,
                audio_copy_flags=audio_copy_flags or None,
                hevc_tag="hev1" if late_light is not None and container_format == "mkv" else "hvc1",
                crf=crf,
                width=width,
                height=height,
                fps=fps,
                sdr_tags=color.ffmpeg_names(),
                hdr_format=hdr_format,
                hdr_metadata=hdr_metadata,
                video_bit_depth=video_bit_depth,
                cancel_event=cancel_event,
                note_callback=note_callback,
                warning_callback=warning_callback,
                on_draining=(lambda: stage_callback("external_encode")) if stage_callback else None,
            )
        if late_light is not None:
            muxed = _owned_output_temporary(destination, "mux", temporary_directory)
            user_ffmpeg.finalize_content_light(
                ffmpeg,
                final,
                muxed,
                late_light.light_levels(),
                container=container_format,
                temporary_directory=temporary_directory,
                cancel_event=cancel_event,
            )
            final, muxed = muxed, final
            muxed.unlink(missing_ok=True)
            muxed = None  # the name is free now; a later step reserves its own
        if video_codec == "prores_hq" and abs(written_seconds(str(final)) - last_end) > 0.0005:
            muxed = _owned_output_temporary(destination, "mux", temporary_directory)
            _restore_prores_last_duration(
                final, muxed, Fraction(round(last_end * 1000), 1000), cancel_event
            )
            final, muxed = muxed, final
        if auxiliary_path is not None and auxiliary_written:
            if trim_subtitles_at is not None:
                clipped_aux = _owned_output_temporary(destination, "subtitles", temporary_directory)
                try:
                    _clip_auxiliary_subtitles(
                        auxiliary_path,
                        clipped_aux,
                        end=trim_subtitles_at,
                        cancel_event=cancel_event,
                    )
                    os.replace(clipped_aux, auxiliary_path)
                finally:
                    clipped_aux.unlink(missing_ok=True)
                trim_subtitles_at = None
            if muxed is None:
                muxed = _owned_output_temporary(destination, "mux", temporary_directory)
            user_ffmpeg.mux_streamed_auxiliary(
                ffmpeg,
                final,
                auxiliary_path,
                muxed,
                container=container_format,
                reencode_audio=reencode_audio,
                cancel_event=cancel_event,
                note_callback=note_callback,
                warning_callback=warning_callback,
            )
            final, muxed = muxed, final
        if trim_subtitles_at is not None:
            if muxed is not None:
                muxed.unlink(missing_ok=True)
            muxed = _owned_output_temporary(destination, "mux", temporary_directory)
            _clip_streamed_subtitles(
                ffmpeg,
                final,
                muxed,
                end=trim_subtitles_at,
                container_format=container_format,
                cancel_event=cancel_event,
            )
            if muxed.stat().st_size:
                final, muxed = muxed, final
        # External masters discard a cancelled job even when the caller asks to keep a part.
        publish_output(final, destination, cancel_event)
        return str(destination)
    except user_ffmpeg.ExternalFFmpegError as error:
        raise VideoStageError("external encode", str(error)) from error
    except (InterruptedError, VideoStageError, OutputExistsError, ClipStageFallback):
        raise
    except Exception as error:
        raise VideoStageError("encode", str(error)) from error
    finally:
        final.unlink(missing_ok=True)
        if muxed is not None:
            muxed.unlink(missing_ok=True)
        if auxiliary_path is not None:
            auxiliary_path.unlink(missing_ok=True)


def _external_export(
    frames,
    destination: Path,
    *,
    video_codec: str,
    container_format: str,
    crf: int,
    external_ffmpeg,
    stage_callback,
    hdr_format: str,
    width: int,
    height: int,
    fps: float,
    cancel_event: threading.Event | None,
    temporary_directory: str | None,
    **master_options,
) -> str:
    """Choose a streaming encoder for compatible clips, or write a lossless master."""
    from .late_light import is_late, placeholder_metadata

    stream_to_system = master_options.pop("stream_to_system", False)
    whole_clip = master_options.pop("whole_clip", True)
    hdr_metadata = master_options.get("hdr_metadata")
    # MaxCLL/MaxFALL measured while rendering: the stream routes start the encoder with a
    # placeholder and write the measured values into the finished file.
    late_light = hdr_metadata if is_late(hdr_metadata, hdr_format) else None
    can_stream = stream_to_system and (
        hdr_metadata is None or hdr_metadata.light_known_upfront or late_light is not None
    )
    stream_metadata = placeholder_metadata(late_light) if late_light is not None else hdr_metadata
    keep_partial = master_options.pop("keep_partial", False)
    video_bit_depth = master_options.get("video_bit_depth", 8)
    require_even_dimensions(video_codec, width, height)
    if external_ffmpeg is None:
        raise VideoStageError(
            "encode",
            f"{video_codec.upper()} export uses the FFmpeg installed on this computer, "
            "which is not selected. " + EXTERNAL_FFMPEG_HINT,
        )
    system = getattr(external_ffmpeg, "system", None)
    streamed = streams_to_system(
        external_ffmpeg,
        video_codec,
        container_format,
        hdr_format,
        video_bit_depth,
        width,
        height,
        can_stream and whole_clip and master_options.get("preserve_timing", True),
    )
    original_audio_source = master_options.pop("audio_source", None)
    native_pictures = (
        can_stream
        and not streamed
        and _streams_to_system_pictures(
            external_ffmpeg,
            video_codec,
            container_format,
            hdr_format,
            video_bit_depth,
            width,
            height,
            audio_source=original_audio_source,
            subtitle_source=master_options.get("subtitle_source"),
            fps=fps,
            late_light=late_light is not None,
        )
    )

    def native_picture_export(soundtrack=None):
        from .media_bridge import as_bridge

        return _system_picture_stream_export(
            frames,
            destination,
            system=as_bridge(external_ffmpeg).system,
            video_codec=video_codec,
            container_format=container_format,
            crf=crf,
            fps=fps,
            width=width,
            height=height,
            hdr_format=hdr_format,
            hdr_metadata=stream_metadata,
            late_light=late_light,
            video_bit_depth=video_bit_depth,
            preserve_timing=master_options.get("preserve_timing", True),
            sdr_bt709=master_options.get("sdr_bt709", False),
            sdr_color=master_options.get("sdr_color"),
            cancel_event=cancel_event,
            temporary_directory=temporary_directory,
            stage_callback=stage_callback,
            soundtrack=soundtrack,
            keep_partial=keep_partial,
        )

    if native_pictures and not _has_auxiliary_tracks(
        original_audio_source, master_options.get("subtitle_source")
    ):
        note_route(
            "encode", f"{_system_route_name(external_ffmpeg)}, {video_codec} pictures streamed"
        )
        return native_picture_export()
    user = (
        None
        if streamed or not can_stream or native_pictures
        else _user_stream_provider(
            external_ffmpeg,
            video_codec,
            container_format,
            hdr_format,
            video_bit_depth,
            width,
            height,
            whole_clip,
            fps=fps,
            hdr_metadata=stream_metadata,
        )
    )
    # Where this route copies the source's audio unchanged; None where it decodes it.
    if streamed:
        # Remuxed soundtracks (keep_partial or whole-clip native copy) keep copyable tracks
        # intact; otherwise the helper takes PCM.
        copy_container = (
            container_format
            if _stream_remuxes_sound(
                original_audio_source,
                system,
                container_format,
                keep_partial=keep_partial,
                reencode_audio=bool(master_options.get("reencode_audio", False)),
            )
            else None
        )
    elif native_pictures:
        reencode_audio_flag = bool(master_options.get("reencode_audio", False))
        copy_container = (
            container_format
            if not original_audio_source
            or (
                not reencode_audio_flag
                and (
                    _has_native_player_audio(Path(original_audio_source), container_format)
                    or _mov_pcm_preserves_more_channels(
                        Path(original_audio_source), system, container_format
                    )
                )
            )
            else None
        )
    else:
        # The user's FFmpeg reads the master's audio as it is; the system encoder copies
        # compatible native tracks when not re-encoding, and decodes the rest as PCM.
        reencode_audio_flag = bool(master_options.get("reencode_audio", False))
        copy_container = (
            "mkv"
            if not original_audio_source
            or _master_audio_copied(
                external_ffmpeg,
                video_codec,
                container_format,
                hdr_format,
                video_bit_depth,
                (width, height),
                fps,
            )
            or (
                not reencode_audio_flag
                and _has_native_player_audio_for_mkv(Path(original_audio_source), container_format)
            )
            else None
        )
    with _audio_for_route(
        original_audio_source,
        copy_container,
        external_ffmpeg,
        temporary_directory=temporary_directory,
        cancel_event=cancel_event,
        delivery_container=container_format,
        reencode_audio=bool(master_options.get("reencode_audio", False)),
    ) as audio_source:
        subtitle_source = master_options.get("subtitle_source")
        if (
            subtitle_source is None
            and original_audio_source is not None
            and audio_source != original_audio_source
        ):
            subtitle_source = original_audio_source
            master_options["subtitle_source"] = subtitle_source
        if streamed:
            note_route(
                "encode", f"{_system_route_name(external_ffmpeg)}, {video_codec} frames streamed"
            )
            return _system_stream_export(
                frames,
                destination,
                system=system,
                video_codec=video_codec,
                container_format=container_format,
                crf=crf,
                fps=fps,
                audio_source=audio_source,
                cancel_event=cancel_event,
                temporary_directory=temporary_directory,
                keep_partial=keep_partial,
                stage_callback=stage_callback,
                subtitle_source=subtitle_source,
                reencode_audio=master_options.get("reencode_audio", False),
                warning_callback=master_options.get("warning_callback"),
                note_callback=master_options.get("note_callback"),
                sdr_bt709=master_options.get("sdr_bt709", False),
                sdr_color=master_options.get("sdr_color"),
                user_ffmpeg=getattr(external_ffmpeg, "user", None),
            )
        if native_pictures:
            note_route(
                "encode", f"{_system_route_name(external_ffmpeg)}, {video_codec} pictures streamed"
            )
            # The soundtrack window is known after the last frame: the master's audio
            # and caption handling runs then and the helper adds the sound to the picture.
            return native_picture_export(
                _MasterSoundtrack(
                    audio_source=audio_source,
                    subtitle_source=subtitle_source,
                    copy_audio=copy_container is not None,
                    reencode_audio=master_options.get("reencode_audio", False),
                    source_start_seconds=master_options.get("source_start_seconds", 0.0),
                    warning_callback=master_options.get("warning_callback"),
                    note_callback=master_options.get("note_callback"),
                )
            )
        if user is not None:
            note_route("encode", f"your FFmpeg, {video_codec} frames streamed")
            return _user_stream_export(
                frames,
                destination,
                ffmpeg=user,
                video_codec=video_codec,
                container_format=container_format,
                crf=crf,
                fps=fps,
                width=width,
                height=height,
                audio_source=audio_source,
                subtitle_source=subtitle_source,
                cancel_event=cancel_event,
                temporary_directory=temporary_directory,
                stage_callback=stage_callback,
                sdr_bt709=master_options.get("sdr_bt709", False),
                sdr_color=master_options.get("sdr_color"),
                source_start_seconds=master_options.get("source_start_seconds", 0.0),
                hdr_format=hdr_format,
                hdr_metadata=stream_metadata,
                late_light=late_light,
                reencode_audio=master_options.get("reencode_audio", False),
                video_bit_depth=video_bit_depth,
                preserve_timing=master_options.get("preserve_timing", True),
                warning_callback=master_options.get("warning_callback"),
                note_callback=master_options.get("note_callback"),
            )
        return _master_export(
            frames,
            destination,
            video_codec=video_codec,
            container_format=container_format,
            crf=crf,
            external_ffmpeg=external_ffmpeg,
            stage_callback=stage_callback,
            hdr_format=hdr_format,
            width=width,
            height=height,
            fps=fps,
            cancel_event=cancel_event,
            temporary_directory=temporary_directory,
            audio_source=audio_source,
            copy_audio=copy_container is not None,
            keep_partial=keep_partial,
            **master_options,
        )


def _system_route_name(external_ffmpeg) -> str:
    """``Windows system codecs`` or ``macOS system codecs``, for the job's route line."""
    system = getattr(external_ffmpeg, "system", None) or external_ffmpeg
    return str(getattr(system, "name", "system codecs"))


def _has_auxiliary_tracks(*sources) -> bool:
    for path in sources:
        if path is None or not Path(path).is_file():
            continue
        try:
            with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
                if source.streams.audio or source.streams.subtitles:
                    return True
        except av.FFmpegError:
            # An undecodable source may still carry sound via the system helper.
            return True
    return False


def _streams_to_system_pictures(
    external_ffmpeg,
    video_codec,
    container,
    hdr_format,
    video_bit_depth,
    width,
    height,
    *,
    audio_source,
    subtitle_source=None,
    fps=0.0,
    late_light=False,
):
    """The native master-equivalent pipe; a helper that cannot add the soundtrack
    afterwards takes it only without auxiliary tracks. With
    ``late_light`` (PQ light levels measured while rendering) the helper must also store
    them where they can be written after the last frame."""
    from .external_ffmpeg import ExternalFFmpegError
    from .media_bridge import as_bridge
    from .system_codecs import SystemCodecs

    bridge = as_bridge(external_ffmpeg)
    if (
        bridge is None
        or not isinstance(bridge.system, SystemCodecs)
        or width <= 0
        or height <= 0
        or width % 2
        or height % 2
        or (
            not bridge.system.muxes_soundtracks
            and _has_auxiliary_tracks(audio_source, subtitle_source)
        )
    ):
        return False
    try:
        provider = bridge.export_provider(
            video_codec,
            container=container,
            hdr=bool(hdr_format),
            video_bit_depth=video_bit_depth,
            size=(width, height),
            fps=fps,
        )
    except ExternalFFmpegError:
        return False
    return isinstance(provider, SystemCodecs) and (
        not late_light or provider.content_light_finalizable()
    )


def _system_picture_stream_export(
    frames,
    destination,
    *,
    system,
    video_codec,
    container_format,
    crf,
    fps,
    width,
    height,
    hdr_format,
    hdr_metadata,
    video_bit_depth,
    preserve_timing,
    sdr_bt709,
    sdr_color,
    cancel_event,
    temporary_directory,
    stage_callback,
    late_light=None,
    soundtrack=None,
    keep_partial=False,
):
    """Feed the native helper the same planar samples and millisecond schedule as its master.

    ``soundtrack`` (a :class:`_MasterSoundtrack`) adds the sound the master route would
    give the helper, once the last frame has fixed its window.

    ``late_light`` holds the PQ light levels measured while the frames were rendered;
    the helper started with a placeholder that is replaced once the last frame is in."""
    iterator = iter(frames)
    first = next(iterator, None)
    if first is None:
        raise VideoStageError("encode", "the inference pipeline produced no frames")
    timed = isinstance(first, TimedVideoFrame) and preserve_timing
    origin = first.timestamp if timed else Fraction(0)
    rate = Fraction(str(float(fps))).limit_denominator(100_000) if fps else Fraction(25)
    time_base = first.time_base if timed else 1 / rate
    color = _resolve_encode_sdr_color(
        sdr_bt709=sdr_bt709, sdr_color=sdr_color, first=first, width=width, height=height
    )
    pixel_format = (
        "yuv422p10le"
        if video_codec == "prores_hq"
        else "yuv420p10le"
        if hdr_format or video_bit_depth == 10
        else "yuv420p"
    )
    millisecond = Fraction(1, 1000)
    replay = itertools.chain((first,), iterator)
    first = None
    # The first and the last frame of the master's millisecond schedule.
    ends: list[tuple[int, int]] = []
    can_keep_partial = bool(keep_partial)
    stopped = False

    def scheduled():
        nonlocal stopped
        previous_pts = -1
        previous_ms = -1
        try:
            for index, item in enumerate(replay):
                if (
                    cancel_event is not None
                    and cancel_event.is_set()
                    and not _should_keep_partial(keep_partial)
                ):
                    raise InterruptedError("video job cancelled")
                rgb = item.rgb if isinstance(item, TimedVideoFrame) else item
                pts = round((item.timestamp - origin) / time_base) if timed else index
                duration = max(1, round((item.duration if timed else time_base) / time_base))
                if rgb.shape != (height, width, 3):
                    raise ValueError(
                        f"frame {index} has shape {rgb.shape}; expected ({height}, {width}, 3)"
                    )
                if pts <= previous_pts:
                    raise ValueError("Output presentation timestamps must increase.")
                previous_pts = pts
                stamp = max(previous_ms + 1, _matroska_milliseconds(pts * time_base))
                previous_ms = stamp
                length = max(1, _matroska_milliseconds(duration * time_base))
                ends[1 if ends else 0 :] = [(stamp, length)]
                yield TimedVideoFrame(
                    index,
                    rgb,
                    stamp * millisecond,
                    length * millisecond,
                    millisecond,
                    color=color,
                )
        except InterruptedError:
            if not _should_keep_partial(keep_partial) or not ends:
                raise
            stopped = True
            if stage_callback is not None:
                stage_callback("partial_finalizing")
            return
        if stage_callback is not None:
            stage_callback("external_encode")

    from .system_codecs import SystemCodecsError

    final = _owned_output_temporary(destination, "external", temporary_directory)
    muxed = None
    try:
        system.encode_frames(
            scheduled(),
            final,
            video_codec=video_codec,
            container=container_format,
            crf=crf,
            fps=fps,
            master_pixel_format=pixel_format,
            hdr_format=hdr_format,
            hdr_metadata=hdr_metadata,
            color=color.color_names(),
            full_range=color.range == 2,
            cancel_event=None if can_keep_partial else cancel_event,
        )
        if stopped:
            last_stamp, last_length = ends[-1]
            destination = partial_destination(destination, float((last_stamp + last_length) / 1000))
        final_cancel_event = (
            None
            if stopped or cancel_event is None
            else DiscardOnStop(cancel_event, lambda: _should_keep_partial(keep_partial))
        )
        if soundtrack is not None:
            muxed = _owned_output_temporary(destination, "mux", temporary_directory)
            if soundtrack.add_to(
                system,
                final,
                muxed,
                schedule=ends,
                start_seconds=float(origin) if timed else soundtrack.source_start_seconds,
                container_format=container_format,
                cancel_event=final_cancel_event,
                temporary_directory=temporary_directory,
            ):
                final, muxed = muxed, final
        if late_light is not None:
            from .late_light import patch_quicktime_content_light

            patch_quicktime_content_light(final, late_light.light_levels())
        publish_output(final, destination, final_cancel_event)
        return str(destination)
    except SystemCodecsError as error:
        raise VideoStageError("external encode", str(error)) from error
    except (InterruptedError, VideoStageError, OutputExistsError, ClipStageFallback):
        raise
    except Exception as error:
        raise VideoStageError("encode", str(error)) from error
    finally:
        for temporary in (final, muxed):
            if temporary is not None:
                temporary.unlink(missing_ok=True)
                _remove_system_sidecars(temporary)


@dataclass
class _MasterSoundtrack:
    """The audio and caption options the FFV1 master would have been written with.

    The native master route remuxes these into the master (:func:`_remux_source_streams`
    trims them to its picture), decodes its audio to WAV and has the helper encode the
    picture and that WAV together. :meth:`add_to` does the same against a stand-in with
    the master's timing, then has the helper add the WAV to the already encoded picture."""

    audio_source: str | None
    subtitle_source: str | None
    copy_audio: bool
    reencode_audio: bool
    source_start_seconds: float
    warning_callback: Callable[[str], None] | None
    note_callback: Callable[[str], None] | None = None

    def add_to(
        self,
        system,
        picture: Path,
        destination: Path,
        *,
        schedule: list[tuple[int, int]],
        start_seconds: float,
        container_format: str,
        cancel_event,
        temporary_directory: str | None,
    ) -> bool:
        """Write ``picture`` with the master route's soundtrack and captions to
        ``destination``; False when the master would have had neither."""
        source = Path(self.audio_source) if self.audio_source else None
        subtitles = Path(self.subtitle_source) if self.subtitle_source else None
        source_ok = source is not None and source.is_file()
        subtitles_ok = subtitles is not None and subtitles.is_file()
        if not source_ok and not subtitles_ok:
            return False
        notes = {"note_callback": self.note_callback, "warning_callback": self.warning_callback}
        keep_priming = normalize_container(container_format) in {"mp4", "mov"}
        separate_subs = subtitles if subtitles_ok and subtitles != source else None
        subtitle_origin = subtitles if subtitles_ok else (source if source_ok else None)
        schedule_seconds = (schedule[-1][0] + schedule[-1][1]) / 1000.0 if schedule else None
        if not source_ok or not _has_audio_streams(source):
            if subtitle_origin is None or not _has_subtitle_streams(subtitle_origin):
                return False
            return _remux_source_streams(
                picture,
                subtitle_origin,
                destination,
                container_format=container_format,
                include_source_audio=False,
                source_start_seconds=start_seconds,
                cancel_event=cancel_event,
                **notes,
            )
        assert source is not None
        if not self.reencode_audio and (
            _copies_surround(source, container_format)
            or _all_native_player_audio_copyable(source, container_format)
            or _mov_pcm_preserves_more_channels(source, system, container_format)
        ):
            # Compatible native tracks (AAC, ALAC, AC-3, E-AC-3, MP3, MOV PCM, plus 7.1 MOV PCM)
            # travel directly from the source without an intermediate Matroska hop, preserving
            # negative-PTS priming packets and sample-exact timestamps alongside captions.
            return _remux_source_streams(
                picture,
                source,
                destination,
                container_format=container_format,
                subtitle_source=separate_subs,
                source_start_seconds=start_seconds,
                keep_priming=keep_priming,
                cancel_event=cancel_event,
                **notes,
            )
        with tempfile.TemporaryDirectory(
            prefix="localsr-media-", dir=temporary_directory or destination.parent
        ) as scratch:
            mux_plan: list[tuple[set[int], set[int]]] = []
            if (
                not self.reencode_audio
                and _helper_muxes_stream_audio(
                    source, system, container_format, reencode_audio=False, plan_out=mux_plan
                )
                and bool(mux_plan[0][0])
            ):
                _, helper_indices = mux_plan[0]
                aac_temp, replaced_map = _mux_soundtracks_with_stereo_fallback(
                    system,
                    picture,
                    source,
                    scratch=Path(scratch),
                    suffix=destination.suffix,
                    container_format=container_format,
                    cancel_event=cancel_event,
                    note_callback=self.note_callback,
                    start_seconds=Fraction(str(start_seconds)),
                    max_seconds=schedule_seconds
                    if schedule_seconds and schedule_seconds > 0
                    else None,
                    stream_indices=helper_indices,
                )
                return _remux_source_streams(
                    picture,
                    source,
                    destination,
                    container_format=container_format,
                    subtitle_source=separate_subs,
                    source_start_seconds=start_seconds,
                    keep_priming=keep_priming,
                    replacement_audio=(aac_temp, replaced_map),
                    cancel_event=cancel_event,
                    **notes,
                )
            timing = Path(scratch) / "timing.mkv"
            _write_timing_stand_in(timing, schedule)
            tracks = Path(scratch) / "tracks.mkv"
            copied_audio = _remux_source_streams(
                timing,
                source,
                tracks,
                container_format="mkv",
                include_subtitles=False,
                reencode_audio=self.reencode_audio,
                source_start_seconds=start_seconds,
                cancel_event=cancel_event,
                warning_callback=self.warning_callback,
                copy_audio=self.copy_audio,
            )
            sounded = picture
            has_sound = False
            if copied_audio:
                sounded_out, _ = _mux_soundtracks_with_stereo_fallback(
                    system,
                    picture,
                    tracks,
                    scratch=Path(scratch),
                    suffix=destination.suffix,
                    container_format=container_format,
                    cancel_event=cancel_event,
                    note_callback=self.note_callback,
                    output_path=Path(scratch) / f"sound{destination.suffix}",
                )
                if sounded_out is not None:
                    sounded = sounded_out
                    has_sound = True
            # Subtitles are remuxed directly into the delivery container so captions and
            # container-specific notes never pass through Matroska first (T23).
            if subtitle_origin is not None and _has_subtitle_streams(subtitle_origin):
                if _remux_source_streams(
                    sounded,
                    subtitle_origin,
                    destination,
                    container_format=container_format,
                    include_source_audio=False,
                    source_start_seconds=start_seconds,
                    cancel_event=cancel_event,
                    **notes,
                ):
                    return True
            if not has_sound:
                return False
            shutil.move(sounded, destination)
        return True


def _write_timing_stand_in(path: Path, schedule: list[tuple[int, int]]) -> None:
    """A tiny Matroska picture with the first and last frame of a millisecond schedule:
    the start and duration the master's soundtrack is trimmed and aligned to."""
    header = b"YUV4MPEG2 W2 H2 F25:1 Ip A1:1 C420\n"
    with (
        av.open(io.BytesIO(header), format="yuv4mpegpipe") as template,
        av.open(str(path), mode="w", format="matroska") as output,
    ):
        video = add_parameter_copy(output, template.streams.video[0])
        video.time_base = Fraction(1, 1000)
        for stamp, length in schedule:
            packet = av.Packet(bytes(6))
            packet.stream = video
            packet.pts = packet.dts = stamp
            packet.duration = length
            packet.time_base = Fraction(1, 1000)
            packet.is_keyframe = True
            output.mux(packet)


def streams_to_system(
    external_ffmpeg,
    video_codec: str,
    container: str,
    hdr_format: str,
    video_bit_depth: int,
    width: int,
    height: int,
    whole_clip: bool,
) -> bool:
    """Whether an export skips the lossless FFV1 master and pipes straight to the system encoder."""
    container = normalize_container(container)
    if container == "sequence" or video_codec not in EXTERNAL_OUTPUT_CODECS + SYSTEM_OUTPUT_CODECS:
        return False
    effective_bit_depth = (
        10 if (video_bit_depth == 10 or video_codec == "prores_hq") else video_bit_depth
    )
    if external_ffmpeg is None:
        return False
    system = getattr(external_ffmpeg, "system", None)
    return (
        system is not None
        and not hdr_format
        and effective_bit_depth == 8
        and bool(whole_clip)
        and int(width) % 2 == 0
        and int(height) % 2 == 0
        and _system_encodes(system, video_codec, container)
        and (
            (getattr(system, "label", None) != "Windows" and getattr(system, "version", 1) < 3)
            or system.can_encode(video_codec, width, height)
        )
    )


def needs_lossless_master(
    external_ffmpeg,
    video_codec: str,
    container: str,
    hdr_format: str,
    video_bit_depth: int,
    width: int,
    height: int,
    whole_clip: bool,
    *,
    audio_source,
    fps: float,
    hdr_metadata=None,
    late_light: bool = False,
) -> bool:
    """Whether a streamed export (``stream_to_system``) still writes a lossless master first,
    so its disk room check must count one."""
    stream_args = (
        external_ffmpeg,
        video_codec,
        container,
        hdr_format,
        video_bit_depth,
        width,
        height,
        whole_clip,
    )
    return video_codec in (EXTERNAL_OUTPUT_CODECS + SYSTEM_OUTPUT_CODECS) and not (
        streams_to_system(*stream_args)
        or streams_to_user(*stream_args, fps=fps, hdr_metadata=hdr_metadata)
        or _streams_to_system_pictures(
            *stream_args[:-1],
            audio_source=audio_source,
            fps=fps,
            late_light=late_light,
        )
    )


def _system_encodes(system, video_codec: str, container_format: str) -> bool:
    from .system_codecs import SystemCodecsError

    try:
        system.encoder_for(video_codec, container=container_format)
    except SystemCodecsError:
        return False
    return True


def _master_audio_copied(
    external_ffmpeg,
    video_codec: str,
    container: str,
    hdr_format: str,
    video_bit_depth: int,
    size: tuple[int, int],
    fps: float,
) -> bool:
    """Whether the program that encodes the master reads its audio without decoding it."""
    from .external_ffmpeg import ExternalFFmpegError
    from .media_bridge import as_bridge
    from .system_codecs import SystemCodecs

    try:
        provider = as_bridge(external_ffmpeg).export_provider(
            video_codec,
            hdr=bool(hdr_format),
            container=container,
            video_bit_depth=video_bit_depth,
            size=size,
            fps=fps,
        )
    except ExternalFFmpegError:
        return False
    return not isinstance(provider, SystemCodecs)


@contextmanager
def _audio_for_route(
    audio_source: str | None,
    copy_container: str | None,
    external_ffmpeg,
    *,
    temporary_directory: str | None,
    cancel_event: threading.Event | None,
    delivery_container: str | None = None,
    reencode_audio: bool = False,
):
    """``audio_source``, or a lossless copy of its soundtrack when the export's route can
    neither decode a track nor copy it unchanged into ``copy_container`` (``None``: the
    route decodes every track). The system codecs or the user's FFmpeg convert it, as for
    a source they decode; without either, the route omits that track with a warning."""
    from . import external_ffmpeg as user_ffmpeg
    from .media_bridge import as_bridge, decodable_source

    bridge = as_bridge(external_ffmpeg)
    if audio_source is None or bridge is None or not Path(audio_source).is_file():
        yield audio_source
        return
    try:
        with av.open(str(audio_source), options={"protocol_whitelist": "file"}) as source:
            unusable = not all(
                audio_stream_usable(stream, copy_container)
                and (copy_container != "mkv" or stream_copy_supported(stream, "mkv"))
                for stream in source.streams.audio
            )
    except av.FFmpegError:
        unusable = False
    provider = bridge.source_provider(audio_source, audio_only=True) if unusable else None
    if not unusable or provider is None:
        yield audio_source
        return
    if copy_container == "mkv" and isinstance(provider, user_ffmpeg.ExternalFFmpeg):
        directory = tempfile.mkdtemp(prefix="localsr-external-", dir=temporary_directory)
        try:
            converted = Path(directory) / "audio.mkv"
            copy_flags = (
                user_ffmpeg._container_audio_copy_flags(
                    Path(audio_source), delivery_container or copy_container, via_mkv=True
                )
                if not reencode_audio
                else None
            )
            user_ffmpeg._run_with_fallbacks(
                provider,
                user_ffmpeg._intermediate_arguments(
                    str(audio_source),
                    converted,
                    video=False,
                    copy_audio=False,
                    audio_copy_flags=copy_flags,
                ),
                cancel_event=cancel_event,
                progress=None,
                stage="source conversion",
                output=converted,
            )
            yield str(converted)
        finally:
            shutil.rmtree(directory, ignore_errors=True)
        return
    with decodable_source(
        audio_source,
        ffmpeg=bridge,
        temporary_directory=temporary_directory,
        cancel_event=cancel_event,
        output_container=copy_container or "mkv",
        decode_audio=copy_container is None,
    ) as (_, converted):
        yield converted


def _master_export(
    frames,
    destination: Path,
    *,
    video_codec: str,
    container_format: str,
    crf: int,
    external_ffmpeg,
    stage_callback,
    hdr_format: str,
    width: int,
    height: int,
    fps: float,
    cancel_event: threading.Event | None,
    temporary_directory: str | None,
    keep_partial: bool | Callable[[], bool] = False,
    **master_options,
) -> str:
    """The lossless FFV1 master, encoded by the system codecs or the user's FFmpeg."""
    # Measured while the master is written, so the encoder that reads it gets MaxCLL too.
    hdr_metadata = master_options.pop("hdr_metadata", None)
    note_callback = master_options.pop("note_callback", None)
    warning_callback = master_options.get("warning_callback")
    video_bit_depth = master_options.get("video_bit_depth", 8)
    if video_bit_depth == 10:
        master_options["ffv1_pixel_format"] = (
            "yuv422p10le" if video_codec == "prores_hq" else "yuv420p10le"
        )
    master = _owned_output_temporary(destination, "master", temporary_directory)
    written_master = master
    final = _owned_output_temporary(destination, "external", temporary_directory)
    try:
        written_master = Path(
            encode_video(
                frames,
                str(master),
                fps=fps,
                container_format="mkv",
                video_codec="ffv1",
                crf=crf,
                width=width,
                height=height,
                cancel_event=cancel_event,
                hdr_format=hdr_format,
                temporary_directory=temporary_directory,
                replace_existing=True,
                keep_partial=keep_partial,
                stage_callback=stage_callback,
                **master_options,
            )
        )
        partial = is_partial_output(written_master, master)
        if partial:
            destination = partial_destination(destination, written_seconds(str(written_master)))
        final_cancel_event = (
            None
            if partial or cancel_event is None
            else DiscardOnStop(cancel_event, lambda: _should_keep_partial(keep_partial))
        )
        if not partial and stage_callback is not None:
            stage_callback("external_encode")
        from . import media_bridge
        from .external_ffmpeg import ExternalFFmpegError

        transcode = media_bridge.transcode_output
        target = external_ffmpeg
        reencode_audio_flag = bool(master_options.get("reencode_audio"))
        if (
            reencode_audio_flag
            and getattr(transcode, "__module__", "") == "localsr.core.media_bridge"
        ):
            from functools import partial as functools_partial

            from . import external_ffmpeg as user_ffmpeg

            bridge = media_bridge.as_bridge(external_ffmpeg)
            if bridge is not None:
                chosen = bridge.export_provider(
                    video_codec,
                    hdr=bool(hdr_format),
                    container=container_format,
                    video_bit_depth=video_bit_depth,
                    size=(width, height),
                    fps=fps,
                )
                if isinstance(chosen, user_ffmpeg.ExternalFFmpeg):
                    note_route("encode", f"your FFmpeg, {video_codec} from a lossless master")
                    target = chosen
                    transcode = functools_partial(user_ffmpeg.transcode_output, reencode_audio=True)

        transcode_kwargs = (
            {"reencode_audio": True}
            if reencode_audio_flag and transcode is media_bridge.transcode_output
            else {}
        )
        try:
            transcode(
                target,
                written_master,
                final,
                video_codec=video_codec,
                container=container_format,
                crf=crf,
                hdr_format=hdr_format,
                width=width,
                height=height,
                fps=fps,
                cancel_event=final_cancel_event,
                hdr_metadata=hdr_metadata,
                note_callback=note_callback,
                warning_callback=warning_callback,
                **transcode_kwargs,
                **({"video_bit_depth": video_bit_depth} if video_bit_depth != 8 else {}),
            )
        except ExternalFFmpegError as error:
            raise VideoStageError("external encode", str(error)) from error
        publish_output(final, destination, final_cancel_event)
        return str(destination)
    finally:
        for temporary in {master, written_master, final}:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
        _remove_system_sidecars(final)


def encode_video(
    frames,
    destination_path: str,
    *,
    video_codec: str = "av1",
    automatic_codec: bool = False,
    note_callback: Callable[[str], None] | None = None,
    **options,
) -> str:
    """Export video, retaining Automatic's HEVC → AV1 recovery intent."""
    from .media_bridge import automatic_video_codec
    from .video_codec_recovery import automatic_export, system_export_failure

    if video_codec == "auto":
        automatic_codec = True
        video_codec = automatic_video_codec(
            options.get("external_ffmpeg"),
            options.get("container_format", "mp4"),
            "preserve" if options.get("hdr_format") else "reject",
            options.get("video_bit_depth", 8),
        )
        if (
            video_codec == "hevc"
            and options.get("container_format", "mp4") == "mp4"
            and (int(options.get("width", 0)) % 2 != 0 or int(options.get("height", 0)) % 2 != 0)
        ):
            video_codec = "av1"
            automatic_codec = False
    if (
        automatic_codec
        and video_codec == "hevc"
        and options.get("container_format", "mp4") == "mp4"
    ):
        system = getattr(options.get("external_ffmpeg"), "system", None)
        return automatic_export(
            frames,
            destination_path,
            export=lambda replay, codec: _encode_video(
                replay, destination_path, video_codec=codec, note_callback=note_callback, **options
            ),
            cancel_event=options.get("cancel_event"),
            temporary_directory=options.get("temporary_directory"),
            note_callback=note_callback,
            warning_callback=options.get("warning_callback"),
            system_name="Windows" if getattr(system, "label", None) == "Windows" else "this Mac",
        )
    try:
        return _encode_video(
            frames,
            destination_path,
            video_codec=video_codec,
            note_callback=note_callback,
            **options,
        )
    except Exception as error:
        if video_codec in {"h264", "hevc"} and system_export_failure(error):
            from .system_codecs import SystemCodecsError

            message = f"{error}. Choose Automatic or AV1 under Output › Video format."
            if isinstance(error, SystemCodecsError):
                raise SystemCodecsError(message) from error
            raise VideoStageError("encode", message) from error
        raise


def _close_encoder(container, stream, mux):
    """Drain the encoder on its owning thread before closing its container."""
    try:
        if stream is not None:
            for packet in stream.encode():
                mux(packet)
    finally:
        container.close()


def _encode_video(
    frames,
    destination_path: str,
    *,
    fps: float,
    container_format: str = "mp4",
    video_codec: str = "av1",
    crf: int = 18,
    width: int,
    height: int,
    audio_source: str | None = None,
    subtitle_source: str | None = None,
    reencode_audio: bool = False,
    source_start_seconds: float = 0.0,
    preserve_timing: bool = True,
    cancel_event: threading.Event | None = None,
    warning_callback=None,
    note_callback: Callable[[str], None] | None = None,
    sdr_bt709: bool = False,
    sdr_color: VideoColor | None = None,
    hdr_format: str = "",
    temporary_directory: str | None = None,
    encoder_threads: int = 0,
    external_ffmpeg=None,
    fast: bool = False,
    stage_callback: Callable[[str], None] | None = None,
    stream_to_system: bool = False,
    whole_clip: bool = True,
    replace_existing: bool = False,
    keep_partial: bool | Callable[[], bool] = False,
    declare_frame_rate: bool = True,
    copy_audio: bool = True,
    hdr_metadata: HdrMetadata | None = None,
    video_bit_depth: int = 8,
    ffv1_pixel_format: str | None = None,
    av1_film_grain: int = 0,
    compute_device: str = "",
    compute_vendor: str = "",
    encode_queue_depth: int = 0,
) -> str:
    """Encode H×W×3 RGB frames into a video file or sequence.

    RGB samples can be bytes, 16-bit integers or normalized floats. The
    enhanced picture is encoded to an app-owned temporary container, then
    remuxed with source audio/subtitles. Compatible audio streams are copied;
    audio the container cannot carry is converted to Opus (PCM in MOV). H.264/HEVC exports
    are delegated to the system or user's FFmpeg. With ``stream_to_system``, a
    compatible encoder receives the frames directly; other exports use a lossless FFV1 master. The final destination appears
    only through one atomic publication that fails if the name is already taken;
    ``replace_existing`` is for an app-owned temporary destination that is
    expected to exist. Without ``copy_audio`` (a master the system encoder decodes the
    soundtrack of) audio LocalSR's runtime cannot decode is left out instead of copied.
    ``hdr_metadata`` (HDR10 static metadata of a PQ export) reaches SVT-AV1, and the HEVC
    encoders; VP9 and FFV1 carry the colour tags only.
    """
    container_format = normalize_container(container_format)
    if hdr_format:
        if hdr_format not in {"HLG", "PQ"} or sdr_bt709:
            raise ValueError("HDR output must be HLG or PQ, without SDR conversion.")
        validate_hdr_encoder(video_codec, external_ffmpeg, container_format)
        # HDR output is always 10-bit HDR; ignore any stale stored 10-bit SDR setting.
        video_bit_depth = 8
    validate_output(
        video_codec, container_format, hdr=bool(hdr_format), video_bit_depth=video_bit_depth
    )
    if container_format == "sequence":
        with _audio_for_route(
            audio_source,
            None,
            external_ffmpeg,
            temporary_directory=temporary_directory,
            cancel_event=cancel_event,
        ) as sequence_audio:
            return export_sequence(
                frames,
                Path(destination_path),
                codec=video_codec,
                fps=fps,
                width=width,
                height=height,
                preserve_timing=preserve_timing,
                audio_source=sequence_audio,
                source_start_seconds=source_start_seconds,
                cancel_event=cancel_event,
                warning_callback=warning_callback,
                temporary_directory=temporary_directory,
            )
    high_depth = video_bit_depth == 10 or video_codec == "prores_hq"
    sdr_bt709 = sdr_bt709 or (high_depth and not hdr_format)
    if video_codec in EXTERNAL_OUTPUT_CODECS + SYSTEM_OUTPUT_CODECS:
        return _external_export(
            frames,
            Path(destination_path),
            video_codec=video_codec,
            container_format=container_format,
            crf=crf,
            external_ffmpeg=external_ffmpeg,
            stage_callback=stage_callback,
            hdr_format=hdr_format,
            width=width,
            height=height,
            fps=fps,
            cancel_event=cancel_event,
            temporary_directory=temporary_directory,
            audio_source=audio_source,
            subtitle_source=subtitle_source,
            reencode_audio=reencode_audio,
            source_start_seconds=source_start_seconds,
            preserve_timing=preserve_timing,
            warning_callback=warning_callback,
            note_callback=note_callback,
            sdr_bt709=sdr_bt709,
            sdr_color=sdr_color,
            encoder_threads=encoder_threads,
            stream_to_system=stream_to_system,
            whole_clip=whole_clip,
            keep_partial=keep_partial,
            hdr_metadata=hdr_metadata,
            video_bit_depth=10 if high_depth else video_bit_depth,
        )
    effective_threads = _effective_codec_threads(encoder_threads, int(width), int(height))
    svt_threads = (
        effective_threads
        if (encoder_threads > 0 or int(width) * int(height) >= _1080P_THREAD_CAP_PIXELS)
        else 0
    )
    spec = encode_spec(
        video_codec,
        crf=crf,
        hdr=bool(hdr_format),
        threads=svt_threads,
        fast=fast,
        video_bit_depth=video_bit_depth,
        ffv1_pixel_format=ffv1_pixel_format,
        av1_film_grain=av1_film_grain if video_codec == "av1" else 0,
    )
    if video_codec == "av1":
        spec = resolve_av1_encode_spec(
            crf=crf,
            hdr=bool(hdr_format),
            threads=svt_threads,
            fast=fast,
            video_bit_depth=video_bit_depth,
            av1_film_grain=av1_film_grain,
            hdr_metadata=hdr_metadata,
            compute_device=compute_device,
            compute_vendor=compute_vendor,
            fast_export=fast,
            width=int(width),
            height=int(height),
            fps=float(fps or 25),
            software_spec=spec,
        )
    require_bundled_encoder(spec)
    pixel_format = spec.pixel_format
    destination = Path(destination_path)
    encoded_temporary = _owned_output_temporary(destination, "video", temporary_directory)
    mux_temporary = _owned_output_temporary(destination, "mux", temporary_directory)
    output_container = None
    stream = None
    mux = None
    frame = None
    overlap_depth = configured_encode_queue_depth(encode_queue_depth)
    source_frames = (
        overlap_iterator(iter(frames), max_items=overlap_depth, cancel_event=cancel_event)
        if overlap_depth > 0
        else frames
    )
    try:
        fps_fraction = (
            Fraction(str(float(fps))).limit_denominator(100_000) if fps else Fraction(25, 1)
        )
        iterator = iter(source_frames)
        first = next(iterator, None)
        if first is None:
            raise ValueError("the inference pipeline produced no frames")
        timed = isinstance(first, TimedVideoFrame) and preserve_timing
        origin = first.timestamp if timed else Fraction(0)
        time_base = first.time_base if timed else Fraction(1, 1) / fps_fraction
        if timed:
            source_start_seconds = float(origin)
        resolved_sdr_color = (
            _resolve_encode_sdr_color(
                sdr_bt709=sdr_bt709,
                sdr_color=sdr_color,
                first=first,
                width=int(width),
                height=int(height),
            )
            if not hdr_format
            else None
        )

        def open_encoder(spec):
            nonlocal output_container, stream, transfer
            output_container = av.open(
                str(encoded_temporary), mode="w", format=muxer_format(container_format)
            )
            encode_hwaccel = make_encode_hwaccel(spec.encoder, device=spec.device)
            stream_kwargs = {"rate": fps_fraction}
            if encode_hwaccel is not None:
                stream_kwargs["hwaccel"] = encode_hwaccel
            stream = output_container.add_stream(spec.encoder, **stream_kwargs)
            if not declare_frame_rate:
                # Without a nominal rate Matroska writes no DefaultDuration. GStreamer (Linux
                # WebKit) uses that duration for every frame of a variable-rate file, so a
                # seek lands on an earlier frame whose assumed duration overlaps the target.
                stream.codec_context.framerate = Fraction(0, 1)
            stream.codec_context.thread_count = effective_threads
            stream.time_base = time_base
            stream.codec_context.time_base = time_base
            stream.width = int(width)
            stream.height = int(height)
            stream.pix_fmt = spec.pixel_format
            if resolved_sdr_color is not None:
                stream.codec_context.color_primaries = resolved_sdr_color.primaries
                stream.codec_context.color_trc = resolved_sdr_color.transfer
                stream.codec_context.colorspace = resolved_sdr_color.matrix
                stream.codec_context.color_range = resolved_sdr_color.range
            stream.options = dict(spec.options)
            if hdr_metadata is not None and spec.encoder == "libsvtav1":
                # SVT-AV1 writes it as a metadata OBU with every key frame.
                svt_hdr = hdr_metadata.svtav1_params()
                if svt_hdr:
                    stream.options = {
                        **stream.options,
                        "svtav1-params": ":".join(
                            filter(None, (spec.options.get("svtav1-params"), svt_hdr))
                        ),
                    }
            if hdr_format:
                transfer = 18 if hdr_format == "HLG" else 16
                stream.codec_context.color_primaries = 9
                stream.codec_context.color_trc = transfer
                stream.codec_context.colorspace = 9
                stream.codec_context.color_range = 1
            if spec.encoder in {"av1_qsv", "av1_vaapi", "av1_nvenc", "av1_amf"}:
                # Configure the device, codec and muxer before submitting any frames.
                output_container.start_encoding()
                logging.getLogger(__name__).debug(
                    "Using hardware AV1 encoder %s on %s", spec.encoder, spec.device
                )

        transfer = 0
        hardware = spec.encoder in {"av1_qsv", "av1_vaapi", "av1_nvenc", "av1_amf"}
        try:
            open_encoder(spec)
            note_route(
                "encode",
                f"{spec.encoder}, hardware" + (f" ({spec.device})" if spec.device else "")
                if hardware
                else f"{spec.encoder}, software",
            )
        except (av.FFmpegError, ValueError, RuntimeError, NotImplementedError) as error:
            if video_codec != "av1" or spec.encoder == "libsvtav1":
                raise
            logging.getLogger(__name__).debug(
                "Hardware AV1 initialization failed, using SVT-AV1: %s", error
            )
            if output_container is not None:
                try:
                    output_container.close()
                except av.FFmpegError:
                    pass
                output_container = None
            spec = encode_spec(
                "av1",
                crf=crf,
                hdr=bool(hdr_format),
                threads=svt_threads,
                fast=fast,
                video_bit_depth=video_bit_depth,
                av1_film_grain=av1_film_grain,
            )
            open_encoder(spec)
            note_route("encode", f"{spec.encoder}, software (hardware AV1 failed: {error})")
            pixel_format = spec.pixel_format
        frame_count = 0
        durations = {}
        previous_pts = None
        last_end = Fraction(0)

        def mux(packet):
            duration = durations.pop(packet.pts * packet.time_base, None)
            if duration is not None:
                packet.duration = max(1, round(duration / packet.time_base))
            output_container.mux(packet)

        from itertools import chain

        stopped = False
        # One converter for every frame of the stream: see _converted_array.
        hdr_reformatter = VideoReformatter()
        sdr_reformatter = VideoReformatter()

        def available_frames():
            nonlocal stopped
            try:
                for item in chain((first,), iterator):
                    if (
                        cancel_event is not None
                        and cancel_event.is_set()
                        and not _should_keep_partial(keep_partial)
                    ):
                        stopped = True
                        return
                    yield item
            except InterruptedError:
                stopped = True

        for item in available_frames():
            rgb = item.rgb if isinstance(item, TimedVideoFrame) else item
            if hdr_format:
                if rgb.dtype != np.float32 or not np.isfinite(rgb).all():
                    raise ValueError(
                        "HDR export requires finite float32 HDR RGB; 8-bit frames are refused."
                    )
            elif not high_depth:
                rgb = rgb8(rgb)
            if rgb.shape != (int(height), int(width), 3):
                raise ValueError(
                    f"frame {frame_count} has shape {rgb.shape}; expected ({height}, {width}, 3)"
                )
            if hdr_format:
                clipped = np.clip(rgb, 0.0, 1.0)
                raw_frame = av.VideoFrame.from_ndarray(clipped, format="gbrpf32le")
                clipped = None
                frame = hdr_reformatter.reformat(
                    raw_frame,
                    format=pixel_format,
                    src_colorspace="BT2020",
                    dst_colorspace="BT2020",
                    src_color_range=2,
                    dst_color_range=1,
                )
                del raw_frame
                frame.color_primaries, frame.color_trc, frame.colorspace, frame.color_range = (
                    9,
                    transfer,
                    9,
                    1,
                )
            elif high_depth:
                frame = av.VideoFrame.from_ndarray(rgb16(rgb), format="rgb48le")
            else:
                frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            if resolved_sdr_color is not None:
                sws_matrix = _SWSCALE_MATRIX[resolved_sdr_color.matrix]
                frame = sdr_reformatter.reformat(
                    frame,
                    format=pixel_format,
                    src_colorspace=sws_matrix,
                    dst_colorspace=sws_matrix,
                    src_color_range=2,
                    dst_color_range=resolved_sdr_color.range,
                )
                frame.color_primaries = resolved_sdr_color.primaries
                frame.color_trc = resolved_sdr_color.transfer
                frame.colorspace = resolved_sdr_color.matrix
                frame.color_range = resolved_sdr_color.range
            frame.pts = round((item.timestamp - origin) / time_base) if timed else frame_count
            frame.time_base = time_base
            if previous_pts is not None and frame.pts <= previous_pts:
                raise ValueError("Output presentation timestamps must increase.")
            previous_pts = frame.pts
            durations[frame.pts * time_base] = item.duration if timed else time_base
            last_end = frame.pts * time_base + durations[frame.pts * time_base]
            for packet in stream.encode(frame):
                mux(packet)
            frame_count += 1
            # Release frame N before pulling frame N+1 from the pipeline.
            frame = None
            rgb = None
            item = None
        if stopped and (not _should_keep_partial(keep_partial) or not frame_count):
            raise InterruptedError("video job cancelled")
        if stopped and stage_callback is not None:
            stage_callback("partial_finalizing")
        frame = None  # drop the last frame before the encoder closes
        try:
            _close_encoder(output_container, stream, mux)
        finally:
            output_container = None

        if stopped:
            destination = partial_destination(destination, float(last_end))
        final_cancel_event = (
            None
            if stopped or cancel_event is None
            else DiscardOnStop(cancel_event, lambda: _should_keep_partial(keep_partial))
        )

        def publish(temporary: Path) -> None:
            if replace_existing:
                os.replace(temporary, destination)
            else:
                publish_output(temporary, destination, final_cancel_event)

        source = Path(audio_source) if audio_source else None
        sub_source = Path(subtitle_source) if subtitle_source else None
        if (source is not None and source.is_file()) or (
            sub_source is not None and sub_source.is_file()
        ):
            try:
                copied = _remux_source_streams(
                    encoded_temporary,
                    source if source is not None and source.is_file() else sub_source,
                    mux_temporary,
                    container_format=container_format,
                    subtitle_source=(
                        sub_source if sub_source is not None and sub_source != source else None
                    ),
                    reencode_audio=reencode_audio,
                    force_audio_transcode=stopped,
                    cut_packet_durations=stopped,
                    source_start_seconds=float(source_start_seconds),
                    cancel_event=final_cancel_event,
                    warning_callback=warning_callback,
                    note_callback=note_callback,
                    copy_audio=copy_audio,
                    keep_priming=normalize_container(container_format) in {"mp4", "mov"},
                )
            except VideoStageError as error:
                from .disk_space import disk_full_from

                if disk_full_from(error, mux_temporary.parent) is None:
                    raise
                # The mux writes a second copy of the encoded video. When the disk fills up
                # there, the encoded video is kept rather than the whole job thrown away
                # (GUI test R2 B2-06), and the note says what is missing.
                mux_temporary.unlink(missing_ok=True)
                note = muxed_tracks_left_out_note(encoded_temporary.stat().st_size)
                if note_callback:
                    note_callback(note)
                if warning_callback:
                    warning_callback(note)
                copied = False
            publish(mux_temporary if copied else encoded_temporary)
        else:
            publish(encoded_temporary)
        return str(destination)
    except (InterruptedError, VideoStageError, OutputExistsError, ClipStageFallback):
        raise
    except BaseException as error:
        raise VideoStageError("encode", str(error)) from error
    finally:
        frame = None  # drop any active frame before flushing and closing the encoder
        if overlap_depth > 0:
            close_source = getattr(source_frames, "close", None)
            if callable(close_source):
                close_source()
        if output_container is not None:
            try:
                _close_encoder(output_container, stream if mux is not None else None, mux)
            except Exception:
                pass
        for temporary in (encoded_temporary, mux_temporary):
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass


def muxed_tracks_left_out_note(encoded_bytes: int) -> str:
    """The note for a video kept without its sound and captions because the disk filled up."""
    from .disk_space import format_size

    return (
        "The disk ran out of room while the sound and captions were added, so the video was "
        "saved without them. Adding them needs about "
        f"{format_size(int(encoded_bytes) + (1 << 20))} more free space."
    )


def _owned_output_temporary(destination: Path, phase: str, directory: str | None = None) -> Path:
    """Reserve one unique LocalSR-owned sibling for an atomic final replace."""
    return owned_temporary(directory or destination.parent, phase)


def _as_subrip_packet(packet: av.Packet) -> av.Packet | None:
    """A ``mov_text`` packet's caption as a SubRip packet at the same time; None for the
    empty samples that clear the screen between captions."""
    text = mov_text_to_subrip(bytes(packet))
    if text is None:
        return None
    converted = av.Packet(text)
    converted.pts = packet.pts
    converted.dts = packet.dts
    converted.duration = packet.duration
    converted.time_base = packet.time_base
    return converted


def _packet_time(packet: av.Packet) -> float:
    timestamp = packet.dts if packet.dts is not None else packet.pts
    return (
        float(timestamp * packet.time_base) if timestamp is not None and packet.time_base else 0.0
    )


def _packet_end_time(packet: av.Packet) -> float:
    start = _packet_time(packet)
    if packet.duration is None or packet.time_base is None:
        return start
    return start + max(0.0, float(packet.duration * packet.time_base))


def _shift_packet_to_trimmed_timeline(packet: av.Packet, start_seconds: float) -> None:
    if start_seconds == 0.0 or packet.time_base is None:
        return
    offset = int(round(start_seconds / float(packet.time_base)))
    if packet.pts is not None:
        packet.pts = max(0, packet.pts - offset)
    if packet.dts is not None:
        packet.dts = max(0, packet.dts - offset)


def _next_trimmed_packet(
    iterator,
    start_seconds: float,
    end_seconds: float,
    cancel_event=None,
    cut_durations=False,
    *,
    keep_priming: bool = True,
):
    """Return the next packet overlapping the selected source time range."""
    for packet in iterator:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if packet.dts is None and packet.pts is None:
            continue
        packet_start = _packet_time(packet)
        packet_end = _packet_end_time(packet)
        # Keep encoder priming packets before zero on an untrimmed soundtrack.
        is_audio = packet.stream is not None and packet.stream.type == "audio"
        if (
            not keep_priming or start_seconds > 0.0 or not is_audio
        ) and packet_end <= start_seconds:
            continue
        if packet_start >= end_seconds - 1e-9:
            continue
        is_subtitle = packet.stream is not None and packet.stream.type == "subtitle"
        if (cut_durations or is_subtitle) and packet.time_base and packet.duration:
            if packet_start < start_seconds or packet_end > end_seconds:
                clipped = min(packet_end, end_seconds) - max(packet_start, start_seconds)
                packet.duration = max(0, round(clipped / float(packet.time_base)))
        _shift_packet_to_trimmed_timeline(packet, start_seconds)
        return packet
    return None


def _remux_source_streams(
    video_path: Path,
    source_path: Path,
    output_path: Path,
    *,
    container_format: str,
    subtitle_source: Path | None = None,
    reencode_audio: bool = False,
    force_audio_transcode: bool = False,
    cut_packet_durations: bool = False,
    source_start_seconds: float = 0.0,
    cancel_event: threading.Event | None = None,
    warning_callback=None,
    note_callback=None,
    copy_audio: bool = True,
    include_source_audio: bool = True,
    include_subtitles: bool = True,
    keep_priming: bool = False,
    replacement_audio: tuple[Path | None, dict[int, int | None]] | None = None,
) -> bool:
    """Interleave encoded video and compatible source audio/subtitles.

    ``copy_audio`` false: the next step decodes the audio, so a track without a decoder
    is left out (with a warning) instead of copied.
    ``include_source_audio`` false: ``video_path`` already carries the output audio (for
    example from the system encoder), so its audio tracks are preserved and only subtitle
    streams are remuxed from the source.
    ``replacement_audio``: optional ``(aac_path, {source_stream_index: aac_ordinal | None})``
    substituting helper-encoded AAC tracks in place of non-native source tracks while keeping
    native sibling tracks bit-exact in original order."""
    video_container = None
    source_container = None
    subtitle_container = None
    replacement_container = None
    output_container = None
    retry_without_subtitles = False
    try:
        video_container = av.open(str(video_path), options={"protocol_whitelist": "file"})
        source_container = av.open(str(source_path), options={"protocol_whitelist": "file"})
        if (
            subtitle_source is not None
            and subtitle_source != source_path
            and subtitle_source.is_file()
        ):
            subtitle_container = av.open(
                str(subtitle_source), options={"protocol_whitelist": "file"}
            )
        replaced_map: dict[int, int | None] = {}
        replacement_streams: list = []
        if replacement_audio is not None:
            replacement_path, replaced_map = replacement_audio
            if replacement_path is not None and replacement_path.is_file():
                replacement_container = av.open(
                    str(replacement_path), options={"protocol_whitelist": "file"}
                )
                replacement_streams = list(replacement_container.streams.audio)
        video_in = next(
            (stream for stream in video_container.streams if stream.type == "video"), None
        )
        if video_in is None:
            raise VideoStageError("remux", "the enhanced temporary file has no video stream")

        video_audio_inputs = (
            []
            if include_source_audio
            else [stream for stream in video_container.streams if stream.type == "audio"]
        )
        audio_inputs = (
            [stream for stream in source_container.streams if stream.type == "audio"]
            if include_source_audio
            else []
        )
        subtitle_inputs = (
            [
                stream
                for stream in (subtitle_container or source_container).streams
                if stream.type == "subtitle"
            ]
            if include_subtitles
            else []
        )
        if include_source_audio and replacement_audio is not None:
            audio_inputs = [
                stream
                for stream in audio_inputs
                if stream.index in replaced_map
                or audio_stream_usable(stream, container_format if copy_audio else None)
            ]
        elif include_source_audio and not reencode_audio:
            audio_warning = _audio_compatibility_warning(
                source_container, container_format, copy_audio=copy_audio
            )
            if audio_warning:
                if warning_callback:
                    warning_callback(audio_warning)
                else:
                    warnings.warn(audio_warning, stacklevel=2)
                kept = [
                    stream
                    for stream in audio_inputs
                    if audio_stream_usable(stream, container_format if copy_audio else None)
                ]
                # A soundtrack left out goes into the job's notes too, so the finished
                # job says it (GUI test R2 B2-03); a conversion stays a log line.
                if len(kept) < len(audio_inputs) and note_callback:
                    note_callback(audio_warning)
                audio_inputs = kept
        if not audio_inputs and not subtitle_inputs:
            return False

        output_container = av.open(
            str(output_path), mode="w", format=muxer_format(container_format)
        )
        # The system encoder's H.264, HEVC and ProRes have no decoder in LocalSR's runtime.
        # This video is always LocalSR's own encode in this container, so its tag fits.
        video_out = add_parameter_copy(output_container, video_in)
        source_video = next(iter(source_container.streams.video), None)
        if source_video is not None:
            copy_stream_tags(video_out, source_video)
        video_audio_outputs: dict[int, object] = {}
        for stream in video_audio_inputs:
            video_audio_outputs[stream.index] = add_copied_stream(output_container, stream)
        auxiliary_outputs: dict[int, object] = {}
        replacement_outputs: dict[int, object] = {}
        subtitle_outputs: dict[int, object] = {}
        converted_subtitles: dict[int, tuple[object, object]] = {}
        converted_audio: dict[int, object] = {}
        audio_notes: list[str] = []
        for stream in audio_inputs:
            if stream.index in replaced_map:
                ordinal = replaced_map[stream.index]
                if ordinal is None or ordinal >= len(replacement_streams):
                    continue
                rep_stream = replacement_streams[ordinal]
                rep_out = add_copied_stream(output_container, rep_stream)
                copy_stream_tags(rep_out, stream)
                replacement_outputs[rep_stream.index] = rep_out
                continue
            # A track without a decoder is copied; a stop cuts it in the packet the video
            # ends in instead of at the exact sample. Never force native MP4/MOV tracks
            # into libopus-in-MP4 on partial stop (PA-19).
            from .media_codecs import native_player_audio_copy_supported

            normalized_container = normalize_container(container_format)
            force_transcode = force_audio_transcode and not (
                normalized_container in {"mp4", "mov"}
                and native_player_audio_copy_supported(stream, container_format)
            )
            if stream_decodable(stream) and (
                force_transcode
                or needs_audio_transcode(stream, container_format)
                or (reencode_audio and normalized_container != "mkv")
            ):
                converted_audio[stream.index] = add_converted_audio_stream(
                    output_container,
                    stream,
                    container_format,
                    note_callback=audio_notes.append,
                )
                continue
            try:
                auxiliary_outputs[stream.index] = add_copied_stream(output_container, stream)
            except (av.FFmpegError, ValueError, OSError) as error:
                raise VideoStageError(
                    "audio remux",
                    f"{getattr(stream.codec_context, 'name', 'audio')} is incompatible with {container_format}: {error}",
                ) from error

        for message in dict.fromkeys(audio_notes):
            if note_callback:
                note_callback(message)
            if warning_callback:
                warning_callback(message)
            elif not note_callback:
                warnings.warn(message, stacklevel=2)

        normalized_sub_container = normalize_container(container_format)
        quicktime = normalized_sub_container in {"mp4", "mov"}
        matroska = normalized_sub_container == "mkv"
        webm = normalized_sub_container == "webm"
        omitted_bitmap = False
        omitted_other = False
        subrip_indices: set[int] = set()
        converted_webvtt: dict[int, tuple[object, object]] = {}
        for stream in subtitle_inputs:
            if matroska and is_mov_text(stream):
                # Matroska has no MP4 timed text: carry the captions as SubRip.
                target_map = (
                    subtitle_outputs if subtitle_container is not None else auxiliary_outputs
                )
                target_map[stream.index] = add_subrip_stream(output_container, stream)
                subrip_indices.add(stream.index)
                continue
            if needs_webm_subtitle_transcode(stream, container_format):
                if is_mov_text(stream):
                    target_map = (
                        subtitle_outputs if subtitle_container is not None else auxiliary_outputs
                    )
                    target_map[stream.index] = add_webvtt_stream(output_container, stream)
                    subrip_indices.add(stream.index)
                    continue
                try:
                    if not stream.codec_context.is_open:
                        stream.codec_context.open()
                    converted_webvtt[stream.index] = (
                        stream,
                        add_webvtt_stream(output_container, stream),
                    )
                    continue
                except (av.FFmpegError, ValueError, OSError):
                    omitted_other = True
                    continue
            if needs_subtitle_transcode(stream, container_format):
                # SRT, ASS and WebVTT become MP4 timed text, written sample by sample:
                # the runtime LocalSR ships has no subtitle encoder (T23).
                try:
                    if not stream.codec_context.is_open:
                        stream.codec_context.open()
                    converted_subtitles[stream.index] = (
                        stream,
                        add_mov_text_stream(output_container, stream),
                    )
                    continue
                except (av.FFmpegError, ValueError, OSError):
                    omitted_other = True
                    continue
            if (quicktime or webm) and subtitle_is_bitmap(stream):
                omitted_bitmap = True
                continue
            if not stream_copy_supported(stream, container_format):
                if subtitle_is_bitmap(stream):
                    omitted_bitmap = True
                else:
                    omitted_other = True
                continue
            try:
                target_map = (
                    subtitle_outputs if subtitle_container is not None else auxiliary_outputs
                )
                # A stream without a decoder (PGS on the shipped runtime) is copied from
                # its codec parameters, so Matroska keeps bitmap captions too.
                target_map[stream.index] = add_copied_stream(output_container, stream)
                copy_stream_tags(target_map[stream.index], stream)
            except (av.FFmpegError, ValueError, OSError):
                if subtitle_is_bitmap(stream):
                    omitted_bitmap = True
                else:
                    omitted_other = True
        for is_bitmap, occurred in ((True, omitted_bitmap), (False, omitted_other)):
            if not occurred:
                continue
            message = subtitle_omitted_note(container_format, bitmap=is_bitmap)
            if note_callback:
                note_callback(message)
            if warning_callback:
                warning_callback(message)
            elif not note_callback:
                warnings.warn(message, stacklevel=2)

        source_converted_subtitles = {} if subtitle_container is not None else converted_subtitles
        separate_converted_subtitles = converted_subtitles if subtitle_container is not None else {}
        source_converted_webvtt = {} if subtitle_container is not None else converted_webvtt
        separate_converted_webvtt = converted_webvtt if subtitle_container is not None else {}

        selected_aux = [
            stream
            for stream in (
                audio_inputs + ([] if subtitle_container is not None else subtitle_inputs)
            )
            if stream.index in auxiliary_outputs
            or stream.index in source_converted_subtitles
            or stream.index in source_converted_webvtt
        ]
        selected_subs = (
            [
                stream
                for stream in subtitle_inputs
                if stream.index in subtitle_outputs
                or stream.index in separate_converted_subtitles
                or stream.index in separate_converted_webvtt
            ]
            if subtitle_container is not None
            else []
        )
        selected_replacements = [
            stream for stream in replacement_streams if stream.index in replacement_outputs
        ]
        if (
            not selected_aux
            and not selected_subs
            and not converted_audio
            and not selected_replacements
        ):
            output_container.close()
            output_container = None
            try:
                output_path.unlink()
            except FileNotFoundError:
                pass
            return False

        duration = (
            float(video_in.duration * video_in.time_base)
            if video_in.duration is not None and video_in.time_base is not None
            # Matroska stores no per-stream duration; use the container's.
            else float(video_container.duration) / 1_000_000
            if video_container.duration
            else None
        )
        source_end_seconds = source_start_seconds + (duration or float("inf"))
        video_end = (video_in.start_time or 0) + video_in.duration if video_in.duration else None

        def video_packets():
            raw_iter = video_container.demux(video_in, *video_audio_inputs)
            head = []
            video_seen = 0
            max_neg_cts = 0
            # Peek the opening packets so short VideoToolbox HEVC B-frame clips whose
            # initial packets have pts < dts get a uniform DTS shift before muxing.
            for packet in raw_iter:
                if packet.dts is None and packet.pts is None:
                    continue
                head.append(packet)
                if packet.stream.index == video_in.index:
                    video_seen += 1
                    if (
                        packet.pts is not None
                        and packet.dts is not None
                        and packet.pts < packet.dts
                    ):
                        max_neg_cts = max(max_neg_cts, packet.dts - packet.pts)
                    if video_seen >= 32:
                        break
            for packet in itertools.chain(head, raw_iter):
                if packet.dts is None and packet.pts is None:
                    continue
                if packet.stream.index == video_in.index:
                    if max_neg_cts and packet.dts is not None:
                        packet.dts -= max_neg_cts
                    if (
                        video_end is not None
                        and packet.pts is not None
                        and packet.duration
                        and packet.pts < video_end < packet.pts + packet.duration
                    ):
                        # The system encoder ends a variable-rate clip's last frame with an
                        # edit list, which copied packets leave behind.
                        packet.duration = video_end - packet.pts
                    packet.stream = video_out
                else:
                    packet.stream = video_audio_outputs[packet.stream.index]
                yield packet

        def copied_packets(
            container,
            streams,
            outputs,
            sub_converters,
            webvtt_converters,
            *,
            start=source_start_seconds,
            end=source_end_seconds,
            cut=cut_packet_durations,
            priming=keep_priming,
        ):
            if not streams:
                return
            iterator = container.demux(*streams)
            while (
                packet := _next_trimmed_packet(
                    iterator,
                    start,
                    end,
                    cancel_event,
                    cut,
                    keep_priming=priming,
                )
            ) is not None:
                if packet.stream.index in subrip_indices and packet.stream.type == "subtitle":
                    target = outputs[packet.stream.index]
                    if (packet := _as_subrip_packet(packet)) is None:
                        continue
                    packet.stream = target
                    yield packet
                    continue
                if packet.stream.index in webvtt_converters:
                    in_stream, out_stream = webvtt_converters[packet.stream.index]
                    try:
                        text = subtitle_dialogue(in_stream, packet)
                    except av.FFmpegError:
                        continue
                    if text is None:
                        continue
                    encoded = av.Packet(text)
                    encoded.stream = out_stream
                    encoded.pts = packet.pts
                    encoded.dts = packet.dts
                    encoded.duration = packet.duration
                    encoded.time_base = packet.time_base
                    yield encoded
                    continue
                if packet.stream.index in sub_converters:
                    in_stream, out_stream = sub_converters[packet.stream.index]
                    try:
                        text = subtitle_dialogue(in_stream, packet)
                    except av.FFmpegError:
                        continue
                    if text is None:
                        continue
                    encoded = av.Packet(mov_text_sample(text))
                    encoded.stream = out_stream
                    encoded.pts = packet.pts
                    encoded.dts = packet.dts
                    encoded.duration = packet.duration
                    encoded.time_base = packet.time_base
                    yield encoded
                    continue
                packet.stream = outputs[packet.stream.index]
                yield packet

        iterators = [
            video_packets(),
            copied_packets(
                source_container,
                selected_aux,
                auxiliary_outputs,
                source_converted_subtitles,
                source_converted_webvtt,
            ),
            copied_packets(
                subtitle_container,
                selected_subs,
                subtitle_outputs,
                separate_converted_subtitles,
                separate_converted_webvtt,
            ),
            copied_packets(
                replacement_container,
                selected_replacements,
                replacement_outputs,
                {},
                {},
                start=0.0,
                end=float("inf"),
                cut=False,
                priming=True,
            ),
        ]
        iterators.extend(
            opus_packets(
                source_path, index, output, source_start_seconds, source_end_seconds, cancel_event
            )
            for index, output in converted_audio.items()
        )
        # One pending packet per stream, ordered by decode timestamp.
        pending = []
        try:
            for index, iterator in enumerate(iterators):
                if (packet := next(iterator, None)) is not None:
                    heapq.heappush(pending, (_packet_time(packet), index, packet))
            while pending:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("video job cancelled")
                _, index, packet = heapq.heappop(pending)
                output_container.mux(packet)
                if (packet := next(iterators[index], None)) is not None:
                    heapq.heappush(pending, (_packet_time(packet), index, packet))
        finally:
            for iterator in iterators:
                iterator.close()
        languages = [stream.metadata.get("language") for stream in output_container.streams]
        output_container.close()
        output_container = None
        if normalize_container(container_format) == "mov":
            from .mp4_language import set_track_languages

            set_track_languages(output_path, languages)
        return True
    except (VideoStageError, InterruptedError):
        raise
    except (av.FFmpegError, ValueError, OSError) as error:
        muxed_any_subtitles = include_subtitles and bool(
            selected_subs or any(s.type == "subtitle" for s in selected_aux)
        )
        if muxed_any_subtitles and isinstance(error, (av.FFmpegError, ValueError)):
            from .disk_space import disk_full_from

            if disk_full_from(error, output_path.parent) is None:
                retry_without_subtitles = True
        if not retry_without_subtitles:
            raise VideoStageError("audio/subtitle remux", str(error)) from error
    finally:
        for container in (
            output_container,
            replacement_container,
            subtitle_container,
            source_container,
            video_container,
        ):
            if container is not None:
                try:
                    container.close()
                except (av.FFmpegError, OSError):
                    pass
    if retry_without_subtitles:
        output_path.unlink(missing_ok=True)
        message = subtitle_omitted_note(container_format)
        if note_callback:
            note_callback(message)
        if warning_callback:
            warning_callback(message)
        elif not note_callback:
            warnings.warn(message, stacklevel=2)
        return _remux_source_streams(
            video_path,
            source_path,
            output_path,
            container_format=container_format,
            subtitle_source=subtitle_source,
            reencode_audio=reencode_audio,
            force_audio_transcode=force_audio_transcode,
            cut_packet_durations=cut_packet_durations,
            source_start_seconds=source_start_seconds,
            cancel_event=cancel_event,
            warning_callback=warning_callback,
            note_callback=note_callback,
            copy_audio=copy_audio,
            include_source_audio=include_source_audio,
            include_subtitles=False,
            keep_priming=keep_priming,
            replacement_audio=replacement_audio,
        )
    return False


def uint8_chw_to_rgb_hwc(array_chw: np.ndarray) -> np.ndarray:
    """Convert a (C, H, W) uint8 array to an HxWx3 uint8 RGB array.

    Single-channel inputs are repeated to 3 channels so the encoder always
    gets RGB.
    """
    if array_chw.ndim != 3:
        raise ValueError("Expected a (C, H, W) array.")
    channels, height, width = array_chw.shape
    if channels != 1 and channels < 3:
        raise ValueError("Expected at least one or three channels.")
    if array_chw.dtype == np.uint8 and height > 0 and width > 0:
        if channels == 1:
            band = Image.fromarray(np.ascontiguousarray(array_chw[0]), mode="L")
            return np.array(Image.merge("RGB", (band, band, band)), copy=True)
        bands = [Image.fromarray(np.ascontiguousarray(array_chw[c]), mode="L") for c in range(3)]
        return np.array(Image.merge("RGB", bands), copy=True)
    if channels == 1:
        array_chw = np.repeat(array_chw, 3, axis=0)
    return np.ascontiguousarray(array_chw[:3].transpose(1, 2, 0))


def thumbnail_jpeg(rgb: np.ndarray, max_dimension: int = 192, quality: int = 72) -> bytes:
    """Produce a small JPEG bytes blob for a frame thumbnail."""
    image = Image.fromarray(rgb8(rgb))
    image.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
    from io import BytesIO

    buffer = BytesIO()
    image.save(buffer, format="JPEG", quality=quality, optimize=True)
    return buffer.getvalue()
