"""Numbered SDR image sequences and their portable timing sidecar."""

from __future__ import annotations

import io
import json
import os
import re
import tempfile
import wave
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import av
import numpy as np
from PIL import Image, ImageOps

from .image_formats import needs_raw_grey_tiff_decode
from .image_io_16bit import (
    apply_exif_orientation,
    read_png_16,
    read_tiff_16,
    write_png_16,
    write_tiff_16,
)
from .media_codecs import stream_decodable

# Engine features (worker `engine_info`): a numbered PNG or TIFF sequence written as the result
# of a video job (container "sequence"), and one opened as the input of a video job.
from .media_features import SEQUENCE_INPUT_FEATURE as SEQUENCE_INPUT_FEATURE
from .media_features import SEQUENCE_OUTPUT_FEATURE as SEQUENCE_OUTPUT_FEATURE
from .output_publish import OutputExistsError, _rename_without_replacing
from .pixel_budget import require_pixel_budget
from .video_audio import OPUS_RATE, add_converted_audio_stream, opus_packets

SEQUENCE_CODECS = {"png16": "png", "tiff16": "tiff"}
_EXTENSIONS = {".png", ".tif", ".tiff"}
_NUMBERED = re.compile(r"(.*?)([0-9]+)$")
_COLOR = {"primaries": "bt709", "transfer": "bt709", "matrix": "rgb", "range": "full"}


@dataclass(frozen=True)
class ImageSequence:
    files: tuple[Path, ...]
    rate: Fraction
    intervals: tuple[Fraction, ...] = ()


def _frame_key(path: Path) -> tuple[tuple[str, str], str] | None:
    match = _NUMBERED.fullmatch(path.stem)
    if path.suffix.lower() in _EXTENSIONS and match is not None:
        return (match[1], path.suffix.lower()), match[2]
    return None


def _rate(value) -> Fraction:
    try:
        rate = Fraction(str(value))
        if not 0 < float(rate) <= 1000:
            raise ValueError
        return rate.limit_denominator(100_000) or rate
    except (ValueError, ZeroDivisionError, OverflowError):
        raise ValueError(
            "Image sequence frame rate must be greater than 0 and at most 1000."
        ) from None


def open_sequence(path: str, sequence_fps: float | None = None) -> ImageSequence:
    source = Path(path)
    is_folder = source.is_dir()
    folder = source if is_folder else source.parent
    selected = None if is_folder else _frame_key(source)
    if not is_folder and (selected is None or source.is_symlink() or not source.is_file()):
        raise ValueError("Select a sequence folder or a numbered PNG or TIFF frame.")
    groups: dict[tuple[str, str], list[tuple[int, str, Path]]] = {}
    for file in folder.iterdir():
        key = _frame_key(file)
        if key is not None and not file.is_symlink() and file.is_file():
            group, digits = key
            if selected is None or group == selected[0]:
                groups.setdefault(group, []).append((int(digits), digits, file))
    if not groups:
        raise ValueError("No numbered PNG or TIFF frames were found in this folder.")
    if len(groups) != 1:
        raise ValueError("This folder has multiple sequences. Select the first frame of one.")
    group, numbered = next(iter(groups.items()))
    entries = sorted(numbered)
    for (previous, digits, _), (number, _, file) in pairwise(entries):
        if number == previous:
            raise ValueError(f"Duplicate image sequence frame number in {file.name}.")
        if number != previous + 1:
            raise ValueError(
                f"Image sequence is missing frame {previous + 1:0{len(digits)}d} before {file.name}."
            )

    sidecar = folder / "sequence.json"
    metadata = {}
    if not sidecar.is_symlink() and sidecar.is_file():
        try:
            data = json.loads(sidecar.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                raise ValueError
            expected = data.get("first_frame", entries[0][2].name)
            if not isinstance(expected, str) or Path(expected).name != expected:
                raise ValueError
            if expected == entries[0][2].name:
                metadata = data
        except (OSError, ValueError) as error:
            raise ValueError(f"Cannot read image sequence metadata in {sidecar.name}.") from error
        first = _frame_key(Path(expected))
        if first is not None and first[0] == group and int(first[1]) < entries[0][0]:
            raise ValueError(f"Image sequence is missing the first frame ({expected}).")
    if selected is not None and entries[0][2] != source:
        raise ValueError(f"Select the first frame of this sequence ({entries[0][2].name}).")
    recorded_count = metadata.get("frame_count")
    if type(recorded_count) is int and recorded_count > len(entries):
        last, digits, _ = entries[-1]
        raise ValueError(f"Image sequence is missing frame {last + 1:0{len(digits)}d} at the end.")
    rate = _rate(sequence_fps if sequence_fps is not None else metadata.get("frame_rate", 24))
    intervals = ()
    if sequence_fps is None and "frame_durations" in metadata:
        try:
            values = metadata["frame_durations"]
            if not isinstance(values, list) or len(values) != len(entries):
                raise ValueError
            intervals = tuple(Fraction(str(value)) for value in values)
            if any(interval <= 0 for interval in intervals):
                raise ValueError
        except (ValueError, ZeroDivisionError) as error:
            raise ValueError("Invalid image sequence frame durations in sequence.json.") from error
    return ImageSequence(tuple(file for _, _, file in entries), rate, intervals)


def read_frame(path: Path, *, note: Callable[[str], None] | None = None) -> np.ndarray:
    try:
        with Image.open(path) as image:
            require_pixel_budget(*image.size)
            orientation = int(image.getexif().get(274, 1) or 1)
            pixels = None
            if image.format == "PNG":
                decoded = read_png_16(path)
                if decoded is not None:
                    pixels = decoded[0]
            elif image.format == "TIFF":
                bits = max(image.tag_v2.get(258, (8,)))
                if bits == 16:
                    pixels = read_tiff_16(path, note=note)
                elif bits == 8 and needs_raw_grey_tiff_decode(image, orientation):
                    pixels = (read_tiff_16(path) >> 8).astype(np.uint8)
                elif bits != 8:
                    raise ValueError("TIFF frames must use 8- or 16-bit integer samples.")
            else:
                raise ValueError("Expected a PNG or TIFF image.")
            if pixels is None:
                # Pillow's TIFF decoder applies tag 274 during load and clears it, so
                # exif_transpose orients PNGs once without double-rotating 8-bit TIFFs.
                oriented = ImageOps.exif_transpose(image)
                return np.asarray(oriented.convert("RGB"))
            if pixels.ndim == 2:
                pixels = np.repeat(pixels[..., None], 3, axis=2)
            elif pixels.shape[2] < 3:
                pixels = np.repeat(pixels[..., :1], 3, axis=2)
            return apply_exif_orientation(pixels[..., :3], orientation)
    except (OSError, ValueError) as error:
        raise ValueError(f"Cannot read sequence frame {path.name}: {error}") from error


def rgb16(rgb: np.ndarray) -> np.ndarray:
    if rgb.dtype == np.uint16:
        return rgb
    if rgb.dtype == np.uint8:
        return rgb.astype(np.uint16) * 257
    if not np.issubdtype(rgb.dtype, np.floating) or not np.isfinite(rgb).all():
        raise ValueError("Expected finite RGB frame samples.")
    return np.rint(np.clip(rgb, 0, 1) * 65535).astype(np.uint16)


def rgb8(rgb: np.ndarray) -> np.ndarray:
    if rgb.dtype == np.uint8:
        return rgb
    if rgb.dtype == np.uint16:
        return ((rgb.astype(np.uint32) + 128) // 257).astype(np.uint8)
    return np.rint(np.clip(rgb, 0, 1) * 255).astype(np.uint8)


def _write_audio(source, folder, start, duration, cancel_event, warning_callback):
    filenames = []
    if source is None or not Path(source).is_file():
        return filenames
    with av.open(str(source), options={"protocol_whitelist": "file"}) as container:
        for number, stream in enumerate(container.streams.audio, 1):
            if not stream_decodable(stream):
                message = "A soundtrack could not be decoded for WAV export."
                if warning_callback is None:
                    raise ValueError(message)
                warning_callback(message)
                continue
            name = "audio.wav" if number == 1 else f"audio_{number:03d}.wav"
            # Reuse the sample-accurate PCM conversion. WAV has no per-packet
            # timestamps, so fill any delay/gap with silence before writing samples.
            with (
                av.open(io.BytesIO(), "w", format="matroska") as template,
                wave.open(str(folder / name), "wb") as wav,
            ):
                output = add_converted_audio_stream(template, stream, "mov")
                channels = stream.codec_context.channels
                wav.setparams((channels, 2, OPUS_RATE, 0, "NONE", "not compressed"))
                position = 0
                limit = round(duration * OPUS_RATE)

                def silence(count, bytes_per_sample=channels * 2):
                    while count > 0:
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("video job cancelled")
                        step = min(count, OPUS_RATE)
                        wav.writeframesraw(bytes(step * bytes_per_sample))
                        count -= step

                for packet in opus_packets(
                    source, stream.index, output, start, start + duration, cancel_event
                ):
                    offset = min(limit, round(packet.pts * packet.time_base * OPUS_RATE))
                    silence(offset - position)
                    samples = bytes(packet)
                    left = max(0, position - offset)
                    right = min(len(samples) // (channels * 2), limit - offset)
                    if right > left:
                        wav.writeframesraw(samples[left * channels * 2 : right * channels * 2])
                    position = max(position, offset + right)
                silence(limit - position)
            filenames.append(name)
    return filenames


def export_sequence(
    frames,
    destination: Path,
    *,
    codec,
    fps,
    width,
    height,
    preserve_timing,
    audio_source,
    source_start_seconds,
    cancel_event,
    warning_callback,
    temporary_directory: str | os.PathLike[str] | None = None,
):
    from .video_io import TimedVideoFrame

    if destination.exists() or destination.is_symlink():
        raise OutputExistsError(destination)
    rate = _rate(fps)
    step = 1 / rate
    extension = SEQUENCE_CODECS[codec]
    write = write_png_16 if extension == "png" else write_tiff_16
    durations: list[Fraction] = []
    origin = previous = None
    stage_dir = Path(temporary_directory) if temporary_directory is not None else destination.parent
    with tempfile.TemporaryDirectory(prefix=".localsr-frames-", dir=stage_dir) as scratch:
        folder = Path(scratch)
        for number, item in enumerate(frames, 1):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            timed = preserve_timing and isinstance(item, TimedVideoFrame)
            rgb = item.rgb if isinstance(item, TimedVideoFrame) else item
            if rgb.shape != (height, width, 3):
                raise ValueError(f"Sequence frame {number} does not match {width}×{height} RGB.")
            if timed:
                if item.duration <= 0:
                    raise ValueError("Output frame durations must be positive.")
                if origin is None:
                    origin = item.timestamp
                if previous is not None:
                    interval = item.timestamp - previous
                    if interval <= 0:
                        raise ValueError("Output presentation timestamps must increase.")
                    durations[-1] = interval
                previous = item.timestamp
            durations.append(item.duration if timed else step)
            write(folder / f"frame_{number:06d}.{extension}", rgb16(rgb))
        if not durations:
            raise ValueError("The inference pipeline produced no frames.")
        metadata = {
            "version": 1,
            "first_frame": f"frame_000001.{extension}",
            "frame_rate": str(rate),
            "frame_count": len(durations),
            "color": _COLOR,
        }
        if any(duration != step for duration in durations):
            metadata["frame_durations"] = [str(duration) for duration in durations]
        audio = _write_audio(
            audio_source,
            folder,
            float(origin) if origin is not None else source_start_seconds,
            float(sum(durations)),
            cancel_event,
            warning_callback,
        )
        if audio:
            metadata["audio"] = audio
        (folder / "sequence.json").write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8"
        )
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if not _rename_without_replacing(folder, destination):
            raise OSError(
                "This filesystem cannot publish an image sequence folder without replacing an existing folder."
            )
    return str(destination)
