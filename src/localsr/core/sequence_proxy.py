"""Low-resolution playback proxy generation for image sequences (Contract C16).

Turns a numbered PNG or TIFF sequence into a disposable MP4 or WebM playback copy written into
the cache directory via an atomic rename, emitting per-frame progress and cleaning up partial
files on cancellation or failure.
"""

from __future__ import annotations

import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from PIL import Image

from .child_processes import native_environment
from .child_processes import start as start_child
from .child_processes import stop as stop_child
from .external_ffmpeg import (
    ExternalFFmpeg,
    load_external_ffmpeg,
    local_inputs_only,
)
from .image_formats import oriented_pillow_size
from .image_sequence import ImageSequence, _frame_key, open_sequence, read_frame, rgb8
from .media_codecs import encode_spec, encoder_available
from .pixel_budget import require_pixel_budget

PROXY_MAX_DIMENSION = 960
PROXY_DEFAULT_CRF = 23


@dataclass(frozen=True, slots=True)
class SequenceProxyResult:
    """Metadata of a generated sequence playback proxy."""

    output_path: str
    width: int
    height: int
    frame_count: int
    fps: float
    duration_seconds: float


def _check_cancelled(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Sequence playback proxy cancelled.")


def _creation_flags() -> int:
    return 0x0800_0000 if os.name == "nt" else 0


def _target_dimensions(first_frame: Path, max_dimension: int) -> tuple[int, int]:
    with Image.open(first_frame) as image:
        require_pixel_budget(*image.size)
        orientation = int(image.getexif().get(274, 1) or 1)
        width, height = oriented_pillow_size(image, orientation)
    scale = min(1.0, float(max_dimension) / float(max(width, height)))
    target_w = max(2, int(width * scale) // 2 * 2)
    target_h = max(2, int(height * scale) // 2 * 2)
    return target_w, target_h


def _has_non_default_orientation(frame: Path) -> bool:
    with Image.open(frame) as image:
        require_pixel_budget(*image.size)
        orientation = int(image.getexif().get(274, 1) or 1)
    return orientation in range(2, 9)


def _webkitgtk_playback() -> bool:
    """Linux plays the copy in WebKitGTK: its GStreamer has no H.264 decoder in the AppImage
    (and none in a .deb without gst-libav), so the copy there is always LocalSR's VP9 WebM."""
    return sys.platform.startswith("linux")


def _resolve_h264_ffmpeg(external_ffmpeg: str | None) -> tuple[ExternalFFmpeg, str] | None:
    if not external_ffmpeg:
        return None
    loaded = load_external_ffmpeg(external_ffmpeg)
    if loaded is None:
        return None
    encoder = "libx264" if "libx264" in loaded.encoders else loaded.encoder_for("h264")
    return loaded, encoder


def _image2_pattern(
    sequence: ImageSequence,
    stack: ExitStack,
    scratch_parent: Path,
    *,
    cancel_event: threading.Event | None = None,
) -> tuple[str, int] | None:
    """Return ``(pattern, start_number)`` for FFmpeg's ``image2`` demuxer, or ``None`` for PyAV."""
    _check_cancelled(cancel_event)
    files = sequence.files
    first_key = _frame_key(files[0])
    assert first_key is not None
    (prefix, ext), first_digits = first_key
    start_number = int(first_digits)
    width = len(first_digits)
    folder = files[0].parent.resolve()

    # FFmpeg's image2 demuxer expands '%' anywhere in the input pattern, so any parent folder
    # or filename prefix containing '%' is unsafe and routes directly to PyAV.
    if "%" in str(folder) or "%" in prefix:
        return None

    # Check fixed-width zero-padded naming (e.g. shot_0001.png .. shot_0006.png).
    padded_ok = all(
        file.name == f"{prefix}{start_number + idx:0{width}d}{ext}"
        for idx, file in enumerate(files)
    )
    if padded_ok:
        pattern = f"{prefix}%0{width}d{ext}" if width > 1 else f"{prefix}%d{ext}"
        return str(folder / pattern), start_number
    # Check unpadded naming (e.g. shot_1.png .. shot_12.png).
    plain_ok = all(
        file.name == f"{prefix}{start_number + idx}{ext}" for idx, file in enumerate(files)
    )
    if plain_ok:
        return str(folder / f"{prefix}%d{ext}"), start_number

    # Non-pattern numbering (e.g. mixed padding): stage symlinks when safe and permitted;
    # otherwise remove any partial staging directory and fall back to PyAV.
    scratch_dir = scratch_parent.resolve()
    if "%" in str(scratch_dir):
        return None

    try:
        staging = tempfile.TemporaryDirectory(prefix=".localsr-seq-", dir=scratch_dir)
    except OSError:
        _check_cancelled(cancel_event)
        return None
    link_dir = Path(staging.name)
    try:
        if "%" in str(link_dir):
            staging.cleanup()
            return None
        for idx, file in enumerate(files, 1):
            _check_cancelled(cancel_event)
            (link_dir / f"frame_{idx:06d}{ext}").symlink_to(file.resolve())
    except (OSError, NotImplementedError):
        staging.cleanup()
        _check_cancelled(cancel_event)
        return None
    except BaseException:
        staging.cleanup()
        raise

    stack.callback(staging.cleanup)
    return str(link_dir / f"frame_%06d{ext}"), 1


def _encode_via_ffmpeg_image2(
    ffmpeg: ExternalFFmpeg,
    encoder: str,
    sequence: ImageSequence,
    tmp_output: Path,
    *,
    width: int,
    height: int,
    crf: int,
    progress: Callable[[int, int, float], None] | None,
    cancel_event: threading.Event | None,
) -> bool:
    total = len(sequence.files)
    with ExitStack() as stack:
        resolved_pattern = _image2_pattern(
            sequence, stack, tmp_output.parent, cancel_event=cancel_event
        )
        if resolved_pattern is None:
            return False
        pattern, start_number = resolved_pattern
        codec_args = (
            ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(int(crf))]
            if encoder == "libx264"
            else ["-c:v", encoder]
        )
        command = [
            ffmpeg.path,
            "-nostdin",
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-progress",
            "pipe:1",
            "-nostats",
            "-f",
            "image2",
            "-framerate",
            str(sequence.rate),
            "-start_number",
            str(start_number),
            "-i",
            pattern,
            "-frames:v",
            str(total),
            "-vf",
            f"scale={width}:{height}:flags=lanczos,format=yuv420p",
            *codec_args,
            "-pix_fmt",
            "yuv420p",
            "-movflags",
            "+faststart",
            "-an",
            "-f",
            "mp4",
            str(tmp_output),
        ]
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errors:
            process = start_child(
                local_inputs_only(command),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=errors,
                text=True,
                creationflags=_creation_flags(),
                env=native_environment(),
            )
            stdout = process.stdout
            assert stdout is not None

            def watch_cancel() -> None:
                while process.poll() is None:
                    if cancel_event is not None and cancel_event.is_set():
                        stop_child(process, grace=2.0)
                        return
                    time.sleep(0.03)

            watcher = threading.Thread(target=watch_cancel, daemon=True)
            try:
                watcher.start()
                for line in stdout:
                    if progress is not None and line.startswith("frame="):
                        try:
                            done = min(total, max(0, int(line.split("=", 1)[1].strip())))
                        except ValueError:
                            continue
                        progress(done, total, min(1.0, done / float(total)))
                code = process.wait(timeout=30.0)
            finally:
                stop_child(process, grace=2.0)
            watcher.join(timeout=1.0)
            _check_cancelled(cancel_event)
            if code != 0:
                errors.seek(0)
                detail = " ".join(errors.read().strip().splitlines()[-6:])
                raise RuntimeError(f"FFmpeg sequence proxy failed: {detail or f'exit {code}'}")
    return True


def _variable_time_base(intervals: tuple[Fraction, ...], codec_name: str) -> Fraction:
    # libvpx derives an internal frame duration from the nominal rate. A coarse
    # time base (e.g. 1/8 at 24 fps) rounds that duration to zero and fails encoding.
    if codec_name == "libvpx-vp9":
        return Fraction(1, 1_000_000)
    # MPEG-4 Part 2 limits vop_time_increment_resolution to 16 bits (<= 65535).
    max_denominator = 65_535 if codec_name == "mpeg4" else 1_000_000
    denominator = 1
    for interval in intervals:
        denominator = math.lcm(denominator, interval.denominator)
        if denominator > max_denominator:
            return Fraction(1, max_denominator)
    return Fraction(1, denominator)


def _encode_via_pyav(
    sequence: ImageSequence,
    tmp_output: Path,
    *,
    width: int,
    height: int,
    crf: int,
    progress: Callable[[int, int, float], None] | None,
    cancel_event: threading.Event | None,
) -> str:
    import av
    import numpy as np

    total = len(sequence.files)
    codec_name = next(
        (
            name
            for name in (
                ("libvpx-vp9",)
                if _webkitgtk_playback()
                else ("libx264", "h264", "mpeg4", "libvpx-vp9")
            )
            if name in av.codecs_available and encoder_available(name)
        ),
        None,
    )
    if codec_name is None:
        raise RuntimeError("No H.264 or MP4 video encoder is available for sequence playback.")

    variable_timing = bool(sequence.intervals)
    time_base = _variable_time_base(sequence.intervals, codec_name) if variable_timing else None
    options = {"crf": str(int(crf)), "preset": "veryfast"} if codec_name == "libx264" else {}
    if codec_name == "libvpx-vp9":
        # The bundled media runtime includes VP9. Use the same fast encoder settings
        # as other playback copies and keep one visible packet per recorded frame.
        options = encode_spec("vp9", crf=crf, fast=True).options
        options.update({"lag-in-frames": "0", "auto-alt-ref": "0"})
    if variable_timing and codec_name == "libx264":
        # Keep packets in presentation order so MP4 stts assigns the final recorded duration
        # to the last displayed frame rather than the last B-frame in decode order.
        options["bf"] = "0"
    # WebKit on macOS can fail to decode small VP9 MP4s. Its WebM playback path
    # supports these sizes, as used by the other bundled video playback copies.
    container_format = "webm" if codec_name == "libvpx-vp9" else "mp4"
    mux_options = {"movflags": "faststart"} if container_format == "mp4" else {}
    stream_rate = sequence.rate
    if container_format == "webm" and variable_timing:
        # WebKit estimates the playback end from the last PTS plus the WebM track's
        # default duration. Set that default to the last recorded interval (WebM
        # uses millisecond ticks); the packet timestamps/durations still carry
        # all of the individual intervals.
        stream_rate = Fraction(1000, max(1, round(sequence.intervals[-1] * 1000)))
    with av.open(str(tmp_output), mode="w", format=container_format, options=mux_options) as out:
        stream = out.add_stream(codec_name, rate=stream_rate)
        if time_base is not None:
            stream.time_base = time_base
            stream.codec_context.time_base = time_base
            stream.codec_context.max_b_frames = 0
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        if options:
            stream.options = options
        durations: dict[Fraction, Fraction] = {}
        cumulative = Fraction(0)
        previous_pts: int | None = None

        def mux(packet) -> None:
            if variable_timing and packet.pts is not None and packet.time_base is not None:
                duration = durations.pop(packet.pts * packet.time_base, None)
                if duration is not None:
                    packet.duration = max(1, round(duration / packet.time_base))
            out.mux(packet)

        for idx, frame_path in enumerate(sequence.files, 1):
            _check_cancelled(cancel_event)
            pixels = rgb8(read_frame(frame_path))
            if (pixels.shape[1], pixels.shape[0]) != (width, height):
                pixels = np.ascontiguousarray(
                    Image.fromarray(pixels)
                    .resize((width, height), Image.Resampling.LANCZOS)
                    .convert("RGB"),
                    dtype=np.uint8,
                )
            else:
                pixels = np.ascontiguousarray(pixels, dtype=np.uint8)
            video_frame = av.VideoFrame.from_ndarray(pixels, format="rgb24")
            if time_base is not None:
                interval = sequence.intervals[idx - 1]
                pts = round(cumulative / time_base)
                if previous_pts is not None and pts <= previous_pts:
                    pts = previous_pts + 1
                previous_pts = pts
                video_frame.pts = pts
                video_frame.time_base = time_base
                durations[pts * time_base] = interval
                cumulative += interval
            for packet in stream.encode(video_frame):
                mux(packet)
            if progress is not None:
                progress(idx, total, min(1.0, idx / float(total)))
        _check_cancelled(cancel_event)
        for packet in stream.encode(None):
            mux(packet)
    return container_format


def make_sequence_proxy(
    source_path: str | Path,
    output_path: str | Path,
    *,
    fps: float | None = None,
    max_dimension: int = PROXY_MAX_DIMENSION,
    crf: int = PROXY_DEFAULT_CRF,
    external_ffmpeg: str | None = None,
    progress: Callable[[int, int, float], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> SequenceProxyResult:
    """Build a low-res playback copy, using a WebM sibling for bundled VP9."""
    _check_cancelled(cancel_event)
    sequence = open_sequence(str(source_path), sequence_fps=fps)
    total = len(sequence.files)
    if total < 2:
        raise ValueError("An image sequence needs at least 2 frames for a playback copy.")
    width, height = _target_dimensions(sequence.files[0], int(max_dimension))
    destination = Path(output_path)
    resolved_dest = destination.resolve()
    for frame_file in sequence.files:
        if frame_file.resolve() == resolved_dest:
            raise ValueError("Playback copy must not overwrite a sequence frame.")
    _check_cancelled(cancel_event)

    destination.parent.mkdir(parents=True, exist_ok=True)
    tmp_output = destination.with_name(
        f".{destination.name}.{os.getpid()}.{threading.get_ident()}.tmp.mp4"
    )
    try:
        # External FFmpeg's image2 demuxer is constant-rate and ignores EXIF orientation on
        # older versions (e.g. FFmpeg 6 on TIFFs, and PNG eXIf generally). Route recorded
        # variable intervals and oriented sequences through PyAV so timing and pixels match.
        # Linux never takes the user's FFmpeg here: it writes H.264, which WebKitGTK cannot play.
        resolved_ffmpeg = None
        if (
            not _webkitgtk_playback()
            and not sequence.intervals
            and not _has_non_default_orientation(sequence.files[0])
        ):
            resolved_ffmpeg = _resolve_h264_ffmpeg(external_ffmpeg)
            if resolved_ffmpeg is not None:
                for frame_path in sequence.files[1:]:
                    _check_cancelled(cancel_event)
                    if _has_non_default_orientation(frame_path):
                        resolved_ffmpeg = None
                        break
        encoded = False
        if resolved_ffmpeg is not None:
            ffmpeg, encoder = resolved_ffmpeg
            encoded = _encode_via_ffmpeg_image2(
                ffmpeg,
                encoder,
                sequence,
                tmp_output,
                width=width,
                height=height,
                crf=crf,
                progress=progress,
                cancel_event=cancel_event,
            )
        if not encoded:
            container_format = _encode_via_pyav(
                sequence,
                tmp_output,
                width=width,
                height=height,
                crf=crf,
                progress=progress,
                cancel_event=cancel_event,
            )
            if container_format == "webm":
                destination = destination.with_suffix(".webm")
        _check_cancelled(cancel_event)
        os.replace(tmp_output, destination)
    finally:
        tmp_output.unlink(missing_ok=True)

    rate = float(sequence.rate)
    duration = float(sum(sequence.intervals)) if sequence.intervals else (total / rate)
    if progress is not None:
        progress(total, total, 1.0)
    return SequenceProxyResult(
        output_path=str(destination),
        width=width,
        height=height,
        frame_count=total,
        fps=rate,
        duration_seconds=round(duration, 4),
    )
