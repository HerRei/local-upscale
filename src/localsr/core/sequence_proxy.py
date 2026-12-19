"""Low-resolution H.264/MP4 playback proxy generation for image sequences (Contract C16).

Turns a numbered PNG or TIFF sequence into a disposable MP4 playback copy written cleanly into
the cache directory via an atomic rename, emitting per-frame progress and cleaning up partial
files on cancellation or failure.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from .child_processes import native_environment
from .child_processes import start as start_child
from .child_processes import stop as stop_child
from .external_ffmpeg import (
    ExternalFFmpeg,
    ExternalFFmpegError,
    discover_candidates,
    load_external_ffmpeg,
)
from .image_formats import oriented_pillow_size
from .image_sequence import ImageSequence, _frame_key, open_sequence, read_frame, rgb8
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


def _has_non_default_orientation(first_frame: Path) -> bool:
    with Image.open(first_frame) as image:
        orientation = int(image.getexif().get(274, 1) or 1)
    return orientation in range(2, 9)


def _resolve_h264_ffmpeg(external_ffmpeg: str | None) -> tuple[ExternalFFmpeg, str] | None:
    candidates: list[str] = []
    if external_ffmpeg:
        candidates.append(external_ffmpeg)
    else:
        candidates.extend(discover_candidates())
    for candidate in candidates:
        try:
            loaded = load_external_ffmpeg(candidate)
            if loaded is None:
                continue
            encoder = loaded.encoder_for("h264")
            return loaded, encoder
        except ExternalFFmpegError:
            if external_ffmpeg:
                raise
            continue
    return None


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
                command,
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


def _encode_via_pyav(
    sequence: ImageSequence,
    tmp_output: Path,
    *,
    width: int,
    height: int,
    crf: int,
    progress: Callable[[int, int, float], None] | None,
    cancel_event: threading.Event | None,
) -> None:
    import av
    import numpy as np

    total = len(sequence.files)
    codec_name = next(
        (name for name in ("libx264", "h264", "mpeg4") if name in av.codecs_available),
        None,
    )
    if codec_name is None:
        raise RuntimeError("No H.264 or MP4 video encoder is available for sequence playback.")

    options = {"crf": str(int(crf)), "preset": "veryfast"} if codec_name == "libx264" else {}
    with av.open(str(tmp_output), mode="w", format="mp4", options={"movflags": "faststart"}) as out:
        stream = out.add_stream(codec_name, rate=sequence.rate)
        stream.width = width
        stream.height = height
        stream.pix_fmt = "yuv420p"
        if options:
            stream.options = options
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
            for packet in stream.encode(video_frame):
                out.mux(packet)
            if progress is not None:
                progress(idx, total, min(1.0, idx / float(total)))
        _check_cancelled(cancel_event)
        for packet in stream.encode(None):
            out.mux(packet)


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
    """Build a low-res H.264/MP4 playback copy of an image sequence into ``output_path``."""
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
        # External FFmpeg's image2 demuxer ignores EXIF orientation on older versions (e.g.
        # FFmpeg 6 on TIFFs, and PNG eXIf generally). Decode oriented sequences through
        # read_frame() via PyAV so proxy pixels always match the actual decoded frame.
        resolved_ffmpeg = (
            None
            if _has_non_default_orientation(sequence.files[0])
            else _resolve_h264_ffmpeg(external_ffmpeg)
        )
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
            _encode_via_pyav(
                sequence,
                tmp_output,
                width=width,
                height=height,
                crf=crf,
                progress=progress,
                cancel_event=cancel_event,
            )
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
