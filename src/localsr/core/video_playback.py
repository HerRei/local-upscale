"""Create a disposable, SDR VP9/WebM playback copy without running an AI model.

VP9 is royalty-free and plays in every supported desktop web view. Sources in
formats LocalSR does not include are read through the system codecs or the
user's selected FFmpeg.
"""

import json
import os
import sys
import time
import wave
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from fractions import Fraction
from math import ceil
from pathlib import Path

import av
import numpy as np
from PIL import Image

from .media_bridge import as_bridge, decodable_source, load_media_bridge
from .media_codecs import audio_stream_usable, stream_decodable
from .pixel_budget import MAX_INPUT_PIXELS
from .system_codecs import SystemCodecsError
from .video_audio import add_opus_stream, decode_audio_from, opus_packets
from .video_io import (
    TimedVideoFrame,
    decode_timed_frames,
    encode_video,
    probe_video,
)

PLAYBACK_MAX_DIMENSION = 1280
COMPARE_GUTTER = 4
COMPARE_TIME_BASE = Fraction(1, 1000)
PREVIEW_WINDOW_SECONDS = 10
# Packets read past a section boundary, so that reordered (B-frame) timestamps sort into place.
SECTION_REORDER_PACKETS = 32


@dataclass(frozen=True)
class CompareSource:
    path: Path
    kept_frames: int | None = None
    audio_path: Path | None = None
    start_frame: int | None = None
    end_frame: int | None = None
    image_sequence: bool = False
    sequence_fps: float | None = None


@dataclass(frozen=True)
class CompareSlotRect:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class CompareLayout:
    width: int
    height: int
    slots: tuple[CompareSlotRect, ...]


def preview_stream_info(path: str | Path) -> dict:
    with av.open(
        str(path), options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
    ) as container:
        stream = container.streams.video[0]
        rate = stream.average_rate or stream.guessed_rate
        fps = float(rate) if rate else 0.0
        duration = (
            float(stream.duration * stream.time_base)
            if stream.duration is not None
            else (container.duration or 0) / 1_000_000
        )
        codec = getattr(getattr(stream.codec_context, "codec", None), "canonical_name", "")
        tag = getattr(stream.codec_context, "codec_tag", "")
        # Verify the demuxer as well as the extension (Matroska and WebM share one).
        formats = container.format.name.split(",")
        extension = Path(path).suffix.lower()
        family = (
            "mp4"
            if "mp4" in formats and extension in {".mp4", ".m4v"}
            else "mov"
            if "mov" in formats and extension == ".mov"
            else "webm"
            if "webm" in formats and extension == ".webm"
            else ""
        )
        return {
            "codec": f"{family}:{codec}" if family else "",
            "tag": tag,
            "fps": fps,
            "frames": int(stream.frames or round(duration * fps)),
            "duration": duration,
            "start_pts": float((stream.start_time or 0) * stream.time_base),
        }


def _open_compare_sequence(item: CompareSource):
    if not (item.image_sequence or item.path.is_dir()):
        return None
    from .image_sequence import open_sequence

    return open_sequence(str(item.path), item.sequence_fps)


def _sequence_stream_info(sequence) -> dict:
    frames = len(sequence.files)
    duration = float(
        sum(sequence.intervals) if sequence.intervals else Fraction(frames) / sequence.rate
    )
    return {
        "codec": "image_sequence",
        "tag": "",
        "fps": float(sequence.rate),
        "frames": frames,
        "duration": duration,
        "start_pts": 0.0,
    }


def _section_times(
    item: CompareSource, info: dict, cancel_event=None, *, sequence=None
) -> tuple[float, float]:
    """Resolve frame-index section bounds before seeking on the timestamp grid."""
    if item.start_frame is None and item.end_frame is None:
        return info["start_pts"], info["duration"]
    if sequence is not None:
        first = max(0, int(item.start_frame or 0))
        if first >= len(sequence.files):
            raise ValueError("The preview section contains no frames.")
        stop = (
            len(sequence.files)
            if item.end_frame is None
            else min(int(item.end_frame) + 1, len(sequence.files))
        )
        if stop <= first:
            raise ValueError("The preview section contains no frames.")
        step = Fraction(1) / sequence.rate
        start = sum(sequence.intervals[:first], Fraction(0)) if sequence.intervals else first * step
        end = sum(sequence.intervals[:stop], Fraction(0)) if sequence.intervals else stop * step
        return float(start), float(end - start)
    first = item.start_frame or 0
    last = item.end_frame
    with av.open(
        str(item.path), options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
    ) as container:
        stream = container.streams.video[0]
        if not stream_decodable(stream):
            # H.264, HEVC and ProRes MP4/MOV can expose their presentation
            # timestamps without a decoder. Sort PTS to undo B-frame order.
            stamps = []
            for packet in container.demux(stream):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("video job cancelled")
                if packet.pts is not None and packet.time_base is not None:
                    stamps.append(float(packet.pts * packet.time_base))
            stamps.sort()
            if first >= len(stamps):
                raise ValueError("The preview section contains no frames.")
            start = stamps[first]
            end = (
                stamps[last + 1]
                if last is not None and last + 1 < len(stamps)
                else info["start_pts"] + info["duration"]
            )
            return start, end - start
    try:
        found = _seek_section_times(item.path, first, last, info, cancel_event)
    except InterruptedError:
        raise
    except Exception:
        found = None
    if found is not None:
        return found
    # The decoder's indices include actual displayed frames (including VFR).
    # Only the boundary frames are converted to RGB; intervening pictures
    # are skipped before the window is encoded.
    with ExitStack() as stack:
        frames = decode_timed_frames(
            str(item.path),
            start_frame=first,
            end_frame=first,
            cancel_event=cancel_event,
            hdr_mode="tone_map",
        )
        stack.callback(frames.close)
        start = float(next(frames).timestamp)
        frames.close()
        if last is None:
            end = info["start_pts"] + info["duration"]
        else:
            frames = decode_timed_frames(
                str(item.path),
                start_frame=last,
                end_frame=last,
                cancel_event=cancel_event,
                hdr_mode="tone_map",
            )
            stack.callback(frames.close)
            final = next(frames)
            end = float(final.timestamp + final.duration)
    return start, end - start


def _seek_section_times(
    path: Path, first: int, last: int | None, info: dict, cancel_event=None
) -> tuple[float, float] | None:
    """Section bounds without decoding the pictures before the section.

    The packets' timestamps, read without decoding, give the time of each frame index. A
    keyframe seek and a decode forward from that keyframe then check them at each boundary:
    the decoder must show exactly those pictures at exactly those times. None when it does not
    (a packet that holds no picture, or two), and the caller counts decoded frames instead.
    """
    end_index = last + 1 if last is not None else None
    # Packets after the last needed one put reordered (B-frame) timestamps in place.
    needed = (end_index if end_index is not None else first) + 1 + SECTION_REORDER_PACKETS
    with av.open(
        str(path), options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
    ) as container:
        stream = container.streams.video[0]
        stamps: list[Fraction] = []
        for packet in container.demux(stream):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if packet.size == 0:
                continue
            if packet.pts is None or packet.time_base is None:
                return None
            stamps.append(packet.pts * packet.time_base)
            if len(stamps) >= needed:
                break
        stamps.sort()
        if first >= len(stamps):
            return None
        boundaries = [first]
        if end_index is not None and end_index < len(stamps):
            boundaries.append(end_index)
        for index in boundaries:
            if not _decoder_shows_packet_times(container, stream, stamps, index, cancel_event):
                return None
    start = stamps[first]
    end = (
        stamps[end_index]
        if end_index is not None and end_index < len(stamps)
        else Fraction(info["start_pts"]) + Fraction(info["duration"])
    )
    return float(start), float(end - start)


def _decoder_shows_packet_times(container, stream, stamps, index, cancel_event) -> bool:
    """Seek to the keyframe before frame ``index`` and decode forward to it: every picture
    from the keyframe on must carry the next packet timestamp."""
    target = stamps[index]
    container.seek(int(target / stream.time_base), stream=stream)
    position = None
    for frame in container.decode(stream):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if frame.pts is None or frame.time_base is None:
            return False
        time = frame.pts * frame.time_base
        if position is None:
            # Where the seek landed: a keyframe at or before the target.
            if time > target:
                return False
            position = bisect_left(stamps, time)
        if position >= len(stamps) or stamps[position] != time:
            return False
        if position == index:
            return True
        position += 1
    return False


def probe_main(arguments):
    try:
        destination, *paths = arguments
        Path(destination).write_text(
            json.dumps([preview_stream_info(path) for path in paths]), encoding="utf-8"
        )
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


def prepare_playback(
    source, destination, *, progress=None, cancel_event=None, external_ffmpeg=None
):
    source, destination = Path(source), Path(destination)
    if source.resolve() == destination.resolve():
        raise ValueError("Playback conversion must not replace the source.")
    report = progress or (lambda _data: None)
    with decodable_source(
        str(source),
        ffmpeg=external_ffmpeg,
        temporary_directory=str(destination.parent),
        cancel_event=cancel_event,
        output_container="webm",
        on_convert=lambda: report(
            {"stage": "Converting the source video", "frame": 0, "total": 0, "elapsed_seconds": 0}
        ),
    ) as (frame_source, audio_source):
        _prepare_playback(
            Path(frame_source),
            Path(audio_source),
            destination,
            report=report,
            cancel_event=cancel_event,
            external_ffmpeg=external_ffmpeg,
        )


def _prepare_playback(
    source, audio_source, destination, *, report, cancel_event, external_ffmpeg=None
):
    probe = probe_video(str(source))
    if probe.width * probe.height > 80_000_000:
        raise ValueError("This video's dimensions exceed the playback conversion limit.")
    ratio = min(1, 1280 / max(probe.width, probe.height))
    width, height = (
        max(2, int(dimension * ratio) // 2 * 2) for dimension in (probe.width, probe.height)
    )
    started = time.monotonic()
    last_report = 0

    def frames():
        nonlocal last_report
        for frame in decode_timed_frames(
            str(source), cancel_event=cancel_event, hdr_mode="tone_map", decoder_threads=2
        ):
            rgb = np.asarray(
                Image.fromarray(frame.rgb).resize((width, height), Image.Resampling.LANCZOS)
            )
            now = time.monotonic()
            if now - last_report >= 0.25:
                report(
                    {
                        "stage": "Converting video for playback",
                        "frame": frame.index + 1,
                        "total": probe.frame_count,
                        "elapsed_seconds": now - started,
                    }
                )
                last_report = now
            yield frame.with_pixels(rgb)
        report(
            {
                "stage": "Preparing audio",
                "frame": probe.frame_count,
                "total": probe.frame_count,
                "elapsed_seconds": time.monotonic() - started,
            }
        )

    bridge = as_bridge(external_ffmpeg)
    system_codecs = bridge.system if bridge is not None else None
    if destination.suffix.lower() == ".mp4" and system_codecs is not None:
        hw_codec = "h264" if max(width, height) <= 2304 else "hevc"
        hw_color = {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"}
        tmp_mp4 = destination.with_name(f".{destination.name}.{os.getpid()}.tmp.mp4")
        tmp_wav = destination.with_name(f".{destination.name}.{os.getpid()}.tmp.wav")
        try:
            has_wav = False
            if probe.has_audio:
                try:
                    has_wav = _extract_audio_wav(
                        Path(audio_source),
                        tmp_wav,
                        start_seconds=0.0,
                        end_seconds=float("inf"),
                        cancel_event=cancel_event,
                    )
                except InterruptedError:
                    raise
                except (av.AVError, OSError, ValueError):
                    has_wav = False
            system_codecs.encode_frames(
                frames(),
                tmp_mp4,
                video_codec=hw_codec,
                container="mp4",
                crf=22,
                fps=probe.fps or 30.0,
                audio=tmp_wav if has_wav else None,
                color=hw_color,
                cancel_event=cancel_event,
            )
            os.replace(tmp_mp4, destination)
            report(
                {
                    "stage": "Playback copy ready",
                    "frame": probe.frame_count,
                    "total": probe.frame_count,
                    "elapsed_seconds": time.monotonic() - started,
                }
            )
            return
        except InterruptedError:
            raise
        except (SystemCodecsError, OSError) as error:
            print(
                f"LocalSR: hardware single-video encode failed, falling back to VP9 WebM: {error}",
                file=sys.stderr,
            )
        finally:
            tmp_mp4.unlink(missing_ok=True)
            tmp_wav.unlink(missing_ok=True)
            for sidecar in tmp_mp4.parent.glob(f"{tmp_mp4.name}.sb-*"):
                sidecar.unlink(missing_ok=True)

    encode_video(
        frames(),
        str(destination),
        fps=probe.fps,
        width=width,
        height=height,
        container_format="webm",
        video_codec="vp9",
        fast=True,
        audio_source=str(audio_source),
        cancel_event=cancel_event,
        crf=23,
        warning_callback=lambda _message: None,
        sdr_bt709=bool(probe.hdr_format),
        encoder_threads=min(6, os.cpu_count() or 2),
        # The disposable playback copy is app-owned; a retry may overwrite it.
        replace_existing=True,
        declare_frame_rate=False,
    )
    report(
        {
            "stage": "Playback copy ready",
            "frame": probe.frame_count,
            "total": probe.frame_count,
            "elapsed_seconds": time.monotonic() - started,
        }
    )


def _slot_playback_size(
    width: int, height: int, max_dimension: int = PLAYBACK_MAX_DIMENSION
) -> tuple[int, int]:
    ratio = min(1, max_dimension / max(width, height))
    return (
        max(2, int(width * ratio) // 2 * 2),
        max(2, int(height * ratio) // 2 * 2),
    )


def plan_compare_layout(
    sizes: Sequence[tuple[int, int]],
    *,
    max_dimension: int = PLAYBACK_MAX_DIMENSION,
    gutter: int = COMPARE_GUTTER,
) -> CompareLayout:
    if not 1 <= len(sizes) <= 4:
        raise ValueError("Compare playback requires 1 to 4 video sources.")
    if gutter < 0 or gutter % 2:
        raise ValueError("Compare gutter must be a non-negative even integer.")
    scaled = [_slot_playback_size(w, h, max_dimension) for w, h in sizes]
    count = len(scaled)
    if count == 1:
        cols, rows = 1, 1
    elif count == 2:
        portrait = all(h > w for w, h in scaled)
        cols, rows = (2, 1) if portrait else (1, 2)
    else:
        cols, rows = 2, 2
    col_widths = [
        max(scaled[r * cols + c][0] for r in range(rows) if r * cols + c < count)
        for c in range(cols)
    ]
    row_heights = [
        max(scaled[r * cols + c][1] for c in range(cols) if r * cols + c < count)
        for r in range(rows)
    ]
    rects = []
    for index, (w, h) in enumerate(scaled):
        r, c = divmod(index, cols)
        x = sum(col_widths[:c]) + gutter * c
        y = sum(row_heights[:r]) + gutter * r
        rects.append(CompareSlotRect(x=x, y=y, width=w, height=h))
    total_w = sum(col_widths) + gutter * (cols - 1)
    total_h = sum(row_heights) + gutter * (rows - 1)
    return CompareLayout(width=total_w, height=total_h, slots=tuple(rects))


def pair_compare_frames(
    streams: Sequence[Iterator[TimedVideoFrame]],
    *,
    kept_frames: Sequence[int | None] | None = None,
    time_base: Fraction = COMPARE_TIME_BASE,
) -> Iterator[tuple[Fraction, Fraction, tuple[TimedVideoFrame, ...]]]:
    """Yield combined-frame intervals at every millisecond tick where any side changes."""
    if not streams:
        return
    limits = list(kept_frames) if kept_frames is not None else [None] * len(streams)
    iters = [iter(stream) for stream in streams]
    cur: list[TimedVideoFrame] = []
    origins: list[Fraction] = []
    counts: list[int] = []
    limit_tick: int | None = None

    def note_kept_end(index: int, last_frame: TimedVideoFrame) -> None:
        nonlocal limit_tick
        end_t = (last_frame.timestamp - origins[index]) + last_frame.duration
        ticks = max(1, round(end_t / time_base))
        limit_tick = ticks if limit_tick is None else min(limit_tick, ticks)

    for index, iterator in enumerate(iters):
        first = next(iterator, None)
        if first is None:
            raise ValueError(f"Compare source {index + 1} contains no video frames.")
        cur.append(first)
        origins.append(first.timestamp)
        counts.append(1)

    def pull_next(index: int) -> TimedVideoFrame | None:
        kept = limits[index]
        if kept is not None and counts[index] >= kept:
            note_kept_end(index, cur[index])
            return None
        nxt_frame = next(iters[index], None)
        if nxt_frame is None:
            if kept is not None:
                note_kept_end(index, cur[index])
            return None
        counts[index] += 1
        return nxt_frame

    nxt = [pull_next(i) for i in range(len(iters))]
    cur_tick = 0

    while True:
        for i in range(len(iters)):
            while (
                nxt[i] is not None
                and round((nxt[i].timestamp - origins[i]) / time_base) <= cur_tick
            ):
                cur[i] = nxt[i]
                nxt[i] = pull_next(i)
        if limit_tick is not None and cur_tick >= limit_tick:
            break
        future_ticks = [
            round((nxt[i].timestamp - origins[i]) / time_base)
            for i in range(len(iters))
            if nxt[i] is not None
        ]
        next_tick = min(future_ticks) if future_ticks else None
        if limit_tick is not None and (next_tick is None or next_tick >= limit_tick):
            yield (cur_tick * time_base, (limit_tick - cur_tick) * time_base, tuple(cur))
            break
        if next_tick is None:
            end_tick = max(
                cur_tick + 1,
                *(
                    round(((cur[i].timestamp - origins[i]) + cur[i].duration) / time_base)
                    for i in range(len(iters))
                ),
            )
            yield (cur_tick * time_base, (end_tick - cur_tick) * time_base, tuple(cur))
            break
        yield (cur_tick * time_base, (next_tick - cur_tick) * time_base, tuple(cur))
        cur_tick = next_tick


def _paint_slot(
    canvas: np.ndarray, rgb: np.ndarray, rect: CompareSlotRect, pad: int = COMPARE_GUTTER // 2
) -> None:
    x, y, w, h = rect.x, rect.y, rect.width, rect.height
    canvas[y : y + h, x : x + w] = rgb
    if pad <= 0:
        return
    # Replicate edge pixels into the half-gutter so GPU bilinear scaling never bleeds.
    total_h, total_w = canvas.shape[:2]
    right_end = min(total_w, x + w + pad)
    if right_end > x + w:
        canvas[y : y + h, x + w : right_end] = rgb[:, -1:]
    left_start = max(0, x - pad)
    if left_start < x:
        canvas[y : y + h, left_start:x] = rgb[:, :1]
    bottom_end = min(total_h, y + h + pad)
    if bottom_end > y + h:
        canvas[y + h : bottom_end, x : x + w] = rgb[-1:, :]
    top_start = max(0, y - pad)
    if top_start < y:
        canvas[top_start:y, x : x + w] = rgb[:1, :]


def _extract_audio_wav(
    source: Path,
    destination: Path,
    *,
    start_seconds: float,
    end_seconds: float,
    cancel_event=None,
) -> bool:
    """Extract trimmed 16-bit PCM WAV for zero-contention native playback in macOS WKWebView."""
    start = Fraction(str(max(0.0, start_seconds)))
    end = Fraction(str(end_seconds)) if end_seconds != float("inf") else None
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp.wav")
    wrote_samples = False
    try:
        with av.open(str(source), options={"protocol_whitelist": "file"}) as container:
            audio = next(
                (s for s in container.streams if s.type == "audio" and stream_decodable(s)),
                None,
            )
            if audio is None:
                return False
            channels = 1 if audio.codec_context.layout.nb_channels == 1 else 2
            layout = "mono" if channels == 1 else "stereo"
            rate = int(audio.rate or 48000)
            resampler = av.AudioResampler(format="s16", layout=layout, rate=rate)
            next_input_time = None

            def write_chunk(wav_out, converted) -> None:
                nonlocal wrote_samples
                if converted.pts is None or converted.time_base is None:
                    return
                timestamp = converted.pts * converted.time_base
                left = max(0, ceil((start - timestamp) * rate))
                right = (
                    min(converted.samples, ceil((end - timestamp) * rate))
                    if end is not None
                    else converted.samples
                )
                if right <= left:
                    return
                raw = bytes(converted.planes[0])
                byte_start = left * channels * 2
                byte_end = right * channels * 2
                chunk = raw[byte_start:byte_end]
                if chunk:
                    wav_out.writeframes(chunk)
                    wrote_samples = True

            with wave.open(str(temporary), "wb") as wav_out:
                wav_out.setnchannels(channels)
                wav_out.setsampwidth(2)
                wav_out.setframerate(rate)
                first = True
                for frame in decode_audio_from(container, audio, start):
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    if frame.pts is None and next_input_time is not None:
                        frame.time_base = Fraction(1, frame.sample_rate)
                        frame.pts = round(next_input_time * frame.sample_rate)
                    if frame.pts is not None and frame.time_base is not None:
                        next_input_time = frame.pts * frame.time_base + Fraction(
                            frame.samples, frame.sample_rate
                        )
                    if (
                        end is not None
                        and frame.pts is not None
                        and frame.time_base is not None
                        and frame.pts * frame.time_base >= end
                    ):
                        break
                    for converted in resampler.resample(frame):
                        if first and converted.pts is not None and converted.time_base is not None:
                            first = False
                            gap = float(converted.pts * converted.time_base - start)
                            if gap > 0.001:
                                pad = bytes(int(gap * rate) * channels * 2)
                                if pad:
                                    wav_out.writeframes(pad)
                                    wrote_samples = True
                        write_chunk(wav_out, converted)
                for converted in resampler.resample(None):
                    write_chunk(wav_out, converted)
        if not wrote_samples:
            return False
        os.replace(temporary, destination)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def _extract_compare_audio(
    source: Path,
    destination: Path,
    *,
    start_seconds: float,
    end_seconds: float,
    cancel_event=None,
) -> bool:
    if destination.suffix.lower() == ".wav":
        return _extract_audio_wav(
            source,
            destination,
            start_seconds=start_seconds,
            end_seconds=end_seconds,
            cancel_event=cancel_event,
        )
    return _extract_audio_webm(
        source,
        destination,
        start_seconds=start_seconds,
        end_seconds=end_seconds,
        cancel_event=cancel_event,
    )


def _extract_audio_webm(
    source: Path,
    destination: Path,
    *,
    start_seconds: float,
    end_seconds: float,
    cancel_event=None,
) -> bool:
    with av.open(str(source), options={"protocol_whitelist": "file"}) as container:
        audio_stream = next(
            (s for s in container.streams if s.type == "audio" and audio_stream_usable(s, "webm")),
            None,
        )
        if audio_stream is None:
            return False
        stream_index = audio_stream.index
    temporary = destination.with_name(f".{destination.name}.{os.getpid()}.tmp")
    wrote_packets = False
    try:
        with av.open(str(temporary), mode="w", format="webm") as output:
            with av.open(str(source), options={"protocol_whitelist": "file"}) as probe_container:
                out_stream = add_opus_stream(output, probe_container.streams[stream_index])
            for packet in opus_packets(
                source,
                stream_index,
                out_stream,
                start_seconds,
                end_seconds,
                cancel_event,
                seek=True,
            ):
                output.mux(packet)
                wrote_packets = True
        if not wrote_packets:
            return False
        os.replace(temporary, destination)
        return True
    finally:
        temporary.unlink(missing_ok=True)


def prepare_compare_playback(
    sources: Sequence[CompareSource],
    destination: str | Path,
    *,
    fallback_destination: str | Path | None = None,
    window_start: float | None = None,
    progress=None,
    cancel_event=None,
    external_ffmpeg=None,
) -> dict:
    if not 1 <= len(sources) <= 4:
        raise ValueError("Compare playback requires 1 to 4 video sources.")
    destination = Path(destination)
    for item in sources:
        if Path(item.path).resolve() == destination.resolve():
            raise ValueError("Playback conversion must not replace a source.")
    report = progress or (lambda _data: None)
    started = time.monotonic()

    sequences = [_open_compare_sequence(item) for item in sources]
    windows = None
    full_duration = None
    if window_start is not None:
        if not 0 <= window_start < float("inf"):
            raise ValueError("Invalid preview window.")
        infos = [
            _sequence_stream_info(seq) if seq is not None else preview_stream_info(item.path)
            for item, seq in zip(sources, sequences, strict=True)
        ]
        durations = []
        section_origins = []
        own_lengths = []
        for info, item, seq in zip(infos, sources, sequences, strict=True):
            fps = info["fps"]
            if fps <= 0:
                raise ValueError("The preview source has no frame rate.")
            origin, available = _section_times(item, info, cancel_event, sequence=seq)
            section_origins.append(origin)
            own_lengths.append(available)
            if item.kept_frames:
                available = min(available, item.kept_frames / fps)
            durations.append(available)
        full_duration = min(durations)
        if full_duration <= 0:
            raise ValueError("The preview source contains no frames.")
        window_start = min(window_start, max(0, full_duration - min(1, full_duration)))
        length = min(PREVIEW_WINDOW_SECONDS, full_duration - window_start)
        windows = [
            (
                origin + window_start,
                length,
            )
            for origin in section_origins
        ]

    with ExitStack() as stack:
        opened: list[tuple[object, Path | None]] = []
        for index, (item, seq) in enumerate(zip(sources, sequences, strict=True)):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            frame_src, audio_src = stack.enter_context(
                decodable_source(
                    seq if seq is not None else str(item.path),
                    ffmpeg=external_ffmpeg,
                    temporary_directory=str(destination.parent),
                    cancel_event=cancel_event,
                    output_container="webm",
                    time_window=windows[index] if windows is not None else None,
                    on_convert=lambda: report(
                        {
                            "stage": "Converting the source video",
                            "frame": 0,
                            "total": 0,
                            "elapsed_seconds": time.monotonic() - started,
                        }
                    ),
                )
            )
            opened.append(
                (
                    frame_src if seq is not None else Path(frame_src),
                    Path(audio_src) if audio_src is not None else None,
                )
            )

        probes = [
            probe_video(frame_src if not isinstance(frame_src, Path) else str(frame_src))
            for frame_src, _ in opened
        ]
        for probe in probes:
            if probe.width * probe.height > 80_000_000:
                raise ValueError("This video's dimensions exceed the playback conversion limit.")
        layout = plan_compare_layout([(p.width, p.height) for p in probes])
        max_fps = max((p.fps for p in probes if p.fps > 0), default=30.0)
        kept_counts = [
            item.kept_frames if item.kept_frames and item.kept_frames > 0 else None
            for item in sources
        ]
        start_frames = [
            item.start_frame if item.start_frame is not None and item.start_frame > 0 else 0
            for item in sources
        ]
        end_frames = [
            item.end_frame if item.end_frame is not None and item.end_frame >= 0 else None
            for item in sources
        ]
        if windows is not None:
            # Frame bounds are expressed in the original files. The decoder now
            # selects the same bounded presentation interval in each stream.
            kept_counts = [max(1, round(length * info["fps"])) for info in infos]
            start_frames = [0] * len(sources)
            end_frames = [None] * len(sources)
        decode_threads = min(6, os.cpu_count() or 2)

        def effective_end(start: int, end: int | None, kept: int | None) -> int | None:
            kept_end = (start + kept - 1) if kept is not None else None
            if end is not None and kept_end is not None:
                return min(end, kept_end)
            return end if end is not None else kept_end

        pair_limits = [
            min(kept, max(1, end - start + 1))
            if end is not None and kept is not None
            else (max(1, end - start + 1) if end is not None else kept)
            for start, end, kept in zip(start_frames, end_frames, kept_counts, strict=True)
        ]

        total_estimate = max(
            1,
            *(
                (
                    min(p.frame_count, end + 1) - start
                    if end is not None and p.frame_count
                    else (end - start + 1)
                    if end is not None
                    else min(p.frame_count, k)
                    if (p.frame_count and k)
                    else (k or max(1, (p.frame_count or 1) - start))
                )
                for p, start, end, k in zip(
                    probes, start_frames, end_frames, kept_counts, strict=True
                )
            ),
        )
        has_limit = any(
            k is not None or e is not None for k, e in zip(kept_counts, end_frames, strict=True)
        )
        origins: list[Fraction | None] = [None] * len(sources)
        total_duration = Fraction(0)
        last_report = 0.0
        slot_counts = [0] * len(sources)

        def frames():
            nonlocal last_report, total_duration
            streams = [
                decode_timed_frames(
                    frame_src if not isinstance(frame_src, Path) else str(frame_src),
                    start_frame=start if start > 0 else None,
                    end_frame=effective_end(start, end, kept) if windows is None else None,
                    cancel_event=cancel_event,
                    hdr_mode="tone_map",
                    decoder_threads=decode_threads,
                    time_window=windows[index] if windows is not None else None,
                )
                for index, ((frame_src, _), start, end, kept) in enumerate(
                    zip(opened, start_frames, end_frames, kept_counts, strict=True)
                )
            ]
            try:
                canvas = np.zeros((layout.height, layout.width, 3), dtype=np.uint8)
                last_indices: list[int | None] = [None] * len(sources)
                out_index = 0
                if (
                    windows is not None
                    and len(streams) == 2
                    and abs(infos[0]["fps"] - infos[1]["fps"]) < 0.001
                ):
                    # Same-rate original/result: retain the frame index even when a
                    # container rounded its timestamps differently.
                    def aligned():
                        elapsed = Fraction(0)
                        for group in zip(*streams, strict=False):
                            duration = group[-1].duration
                            yield elapsed, duration, group
                            elapsed += duration

                    pairs = aligned()
                else:
                    pairs = pair_compare_frames(streams, kept_frames=pair_limits)
                for ts, dur, slot_frames in pairs:
                    for idx, (slot_frame, rect) in enumerate(
                        zip(slot_frames, layout.slots, strict=True)
                    ):
                        if origins[idx] is None:
                            origins[idx] = slot_frame.timestamp
                        if last_indices[idx] != slot_frame.index:
                            slot_counts[idx] += 1
                            if (
                                slot_frame.rgb.shape[1] != rect.width
                                or slot_frame.rgb.shape[0] != rect.height
                            ):
                                resized = np.asarray(
                                    Image.fromarray(slot_frame.rgb).resize(
                                        (rect.width, rect.height), Image.Resampling.LANCZOS
                                    )
                                )
                            else:
                                resized = slot_frame.rgb
                            _paint_slot(canvas, resized, rect)
                            last_indices[idx] = slot_frame.index
                    total_duration = ts + dur
                    now = time.monotonic()
                    if now - last_report >= 0.25:
                        report(
                            {
                                "stage": "Converting video for playback",
                                "frame": min(total_estimate, out_index + 1),
                                "total": total_estimate,
                                "elapsed_seconds": now - started,
                            }
                        )
                        last_report = now
                    yield TimedVideoFrame(out_index, canvas.copy(), ts, dur, COMPARE_TIME_BASE)
                    out_index += 1
            finally:
                for stream in streams:
                    stream.close()

        sdr_bt709 = any(bool(p.hdr_format) for p in probes)
        bridge = as_bridge(external_ffmpeg)
        system_codecs = bridge.system if bridge is not None else None
        final_video = destination
        encoded_hw = False
        if destination.suffix.lower() == ".mp4" and system_codecs is not None:
            hw_codec = "h264" if max(layout.width, layout.height) <= 2304 else "hevc"
            hw_color = {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"}
            tmp_mp4 = destination.with_name(f".{destination.name}.{os.getpid()}.tmp.mp4")
            try:
                system_codecs.encode_frames(
                    frames(),
                    tmp_mp4,
                    video_codec=hw_codec,
                    container="mp4",
                    crf=22,
                    fps=max_fps,
                    color=hw_color,
                    cancel_event=cancel_event,
                )
                os.replace(tmp_mp4, destination)
                encoded_hw = True
            except InterruptedError:
                raise
            except (SystemCodecsError, OSError) as error:
                print(
                    f"LocalSR: hardware compare encode failed, falling back to VP9 WebM: {error}",
                    file=sys.stderr,
                )
                origins = [None] * len(sources)
                slot_counts = [0] * len(sources)
                total_duration = Fraction(0)
            finally:
                tmp_mp4.unlink(missing_ok=True)
                # Remove any macOS AVAssetWriter temporary .sb-* sidecar left next to tmp_mp4.
                for sidecar in tmp_mp4.parent.glob(f"{tmp_mp4.name}.sb-*"):
                    sidecar.unlink(missing_ok=True)

        if not encoded_hw:
            if final_video.suffix.lower() == ".mp4":
                candidate = (
                    Path(fallback_destination)
                    if fallback_destination is not None
                    else destination.with_suffix(".webm")
                )
                final_video = (
                    candidate.with_suffix(".webm")
                    if candidate.suffix.lower() == ".mp4"
                    else candidate
                )
            for item in sources:
                if Path(item.path).resolve() == final_video.resolve():
                    raise ValueError("Playback conversion must not replace a source.")
            encode_video(
                frames(),
                str(final_video),
                fps=max_fps,
                width=layout.width,
                height=layout.height,
                container_format="webm",
                video_codec="vp9",
                fast=True,
                audio_source=None,
                cancel_event=cancel_event,
                crf=23,
                warning_callback=lambda _message: None,
                sdr_bt709=sdr_bt709,
                encoder_threads=decode_threads,
                replace_existing=True,
                declare_frame_rate=False,
            )

        report(
            {
                "stage": "Preparing audio",
                "frame": total_estimate,
                "total": total_estimate,
                "elapsed_seconds": time.monotonic() - started,
            }
        )
        end_limit = float(total_duration) if has_limit or windows is not None else float("inf")
        slots_manifest = []
        for idx, (item, (_, audio_src), probe, rect) in enumerate(
            zip(sources, opened, probes, layout.slots, strict=True)
        ):
            has_audio = False
            audio_file = None
            if item.audio_path is not None and audio_src is not None and probe.has_audio:
                origin_seconds = float(origins[idx] or 0)
                slot_end = origin_seconds + end_limit if end_limit != float("inf") else float("inf")
                try:
                    has_audio = _extract_compare_audio(
                        audio_src,
                        Path(item.audio_path),
                        start_seconds=origin_seconds,
                        end_seconds=slot_end,
                        cancel_event=cancel_event,
                    )
                except InterruptedError:
                    raise
                except Exception as error:
                    print(
                        f"LocalSR: skipping compare audio track for slot {idx}: {error}",
                        file=sys.stderr,
                    )
                    has_audio = False
                if has_audio:
                    audio_file = Path(item.audio_path).name
            slots_manifest.append(
                {
                    "x": rect.x,
                    "y": rect.y,
                    "width": rect.width,
                    "height": rect.height,
                    "fps": probe.fps,
                    # In a window, each side's own length on the timeline: Compare shows when
                    # an unfinished side ends the timeline before the longest one does.
                    "duration": own_lengths[idx] if windows is not None else probe.duration_seconds,
                    "frames": slot_counts[idx] if windows is not None else probe.frame_count,
                    "start_pts": float(origins[idx] or 0),
                    "has_audio": has_audio,
                    "audio_file": audio_file,
                }
            )
        report(
            {
                "stage": "Playback copy ready",
                "frame": total_estimate,
                "total": total_estimate,
                "elapsed_seconds": time.monotonic() - started,
            }
        )
        return {
            "video_file": final_video.name,
            "width": layout.width,
            "height": layout.height,
            "duration": float(total_duration),
            "slots": slots_manifest,
            "window_start": window_start,
            "full_duration": full_duration,
        }


def compare_main(arguments):
    import argparse

    parser = argparse.ArgumentParser(description="Create a combined Compare playback copy.")
    parser.add_argument("request_json")
    options = parser.parse_args(arguments)
    try:
        request = json.loads(Path(options.request_json).read_text(encoding="utf-8"))
        sources = [
            CompareSource(
                path=Path(entry["path"]),
                kept_frames=entry.get("kept_frames"),
                audio_path=Path(entry["audio_path"]) if entry.get("audio_path") else None,
                start_frame=entry.get("start_frame"),
                end_frame=entry.get("end_frame"),
                image_sequence=bool(entry.get("image_sequence")),
                sequence_fps=entry.get("sequence_fps"),
            )
            for entry in request["sources"]
        ]
        manifest = prepare_compare_playback(
            sources,
            request["output_video"],
            fallback_destination=request.get("fallback_video"),
            window_start=request.get("window_start"),
            progress=lambda value: print(json.dumps(value), flush=True),
            external_ffmpeg=load_media_bridge(None),
        )
        manifest_path = Path(request["output_manifest"])
        tmp = manifest_path.with_name(f".{manifest_path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(manifest), encoding="utf-8")
            os.replace(tmp, manifest_path)
        finally:
            tmp.unlink(missing_ok=True)
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


def main(arguments):
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source")
    parser.add_argument("destination")
    options = parser.parse_args(arguments)
    try:
        prepare_playback(
            options.source,
            options.destination,
            progress=lambda value: print(json.dumps(value), flush=True),
            external_ffmpeg=load_media_bridge(None),
        )
    except Exception as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0
