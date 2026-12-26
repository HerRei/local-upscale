"""The codecs that ship with the operating system, reached through a helper program.

LocalSR's own media runtime contains no H.264, HEVC or AAC code. macOS does,
under Apple's licences, behind AVFoundation. ``localsr-media`` (see
``packaging/macos/media-helper``) reads and writes such files with the system
frameworks and exchanges raw frames with the worker over pipes, so none of that
code is ever loaded into LocalSR. Frames go through the same lossless FFV1/FLAC
intermediates as the user-installed FFmpeg route, so the rest of the pipeline
does not care which program opened a file. A video job does not wait for such a
copy: it reads the frames that copy would hold straight from the helper
(:meth:`SystemCodecs.decoded_frames`).
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING

from .child_processes import start as start_child
from .external_ffmpeg import ExternalFFmpegError
from .media_codecs import MOV_CODECS, encode_spec, stream_decodable
from .pixel_budget import require_pixel_budget

if TYPE_CHECKING:
    import av

ENVIRONMENT_VARIABLE = "LOCALSR_MEDIA_HELPER"
HELPER_NAME = "localsr-media"
STREAM_TAG = "localsr-media/1"
FRAME_HEADER = struct.Struct("<qiI")
MAX_SYSTEM_AAC_RATE = 48000
# macOS helpers from this version write 5.1 and 7.1 AAC and decode surround as it is.
SURROUND_HELPER_VERSION = 5
# The layouts LocalSR hands the helpers as WAV, in FFmpeg's (= WAVE's) channel order.
WAV_LAYOUT_CHANNELS = {"mono": 1, "stereo": 2, "5.1": 6, "7.1": 8}
WAV_CHANNEL_MASKS = {"5.1": 0x3F, "7.1": 0x63F}
_PCM_SUBFORMAT = bytes.fromhex("0100000000001000800000aa00389b71")
SYSTEM_ENCODERS = {
    "h264": "h264_videotoolbox",
    "hevc": "hevc_videotoolbox",
    "prores": "prores_videotoolbox",
    "prores_hq": "prores_videotoolbox",
}
WINDOWS_SYSTEM_ENCODERS = {
    "h264": "h264_mf",
    "hevc": "hevc_mf",
}

# FFmpeg's names for colour tags, as the helper reports them, to AVCOL_* values.
_PRIMARIES = {
    "bt709": 1,
    "bt470m": 4,
    "bt470bg": 5,
    "smpte170m": 6,
    "smpte240m": 7,
    "film": 8,
    "bt2020": 9,
    "smpte428": 10,
    "smpte431": 11,
    "smpte432": 12,
}
_TRANSFERS = {
    "bt709": 1,
    "gamma22": 4,
    "gamma28": 5,
    "smpte170m": 6,
    "smpte240m": 7,
    "linear": 8,
    "iec61966-2-4": 11,
    "iec61966-2-1": 13,
    "bt2020-10": 14,
    "bt2020-12": 15,
    "smpte2084": 16,
    "smpte428": 17,
    "arib-std-b67": 18,
}
_MATRICES = {
    "rgb": 0,
    "bt709": 1,
    "fcc": 4,
    "bt470bg": 5,
    "smpte170m": 6,
    "smpte240m": 7,
    "ycgco": 8,
    "bt2020nc": 9,
    "bt2020c": 10,
}


class SystemCodecsError(ExternalFFmpegError):
    """A failed or unavailable system-codec conversion."""


def _helper_executable_name() -> str:
    return f"{HELPER_NAME}.exe" if sys.platform == "win32" else HELPER_NAME


def helper_candidates() -> list[Path]:
    """Where the helper lives: next to the frozen worker, or in a source checkout's build tree."""
    override = os.environ.get(ENVIRONMENT_VARIABLE, "").strip()
    if override:
        return [Path(override).expanduser()]
    binary_name = _helper_executable_name()
    candidates: list[Path] = []
    if getattr(sys, "frozen", False):
        candidates.append(Path(sys.executable).resolve().parent / binary_name)
    root = Path(__file__).resolve().parents[3]
    candidates.append(root / "build" / "media-helper" / binary_name)
    return candidates


def _helper_identity(path: Path) -> SystemCodecs | None:
    try:
        result = subprocess.run(
            [str(path), "version"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=15,
            check=False,
            creationflags=_creation_flags(),
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    try:
        info = json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None
    if (
        not isinstance(info, dict)
        or info.get("helper") != HELPER_NAME
        or info.get("stream") != STREAM_TAG
    ):
        return None
    try:
        version = int(info.get("version") or 0)
    except (TypeError, ValueError):
        return None
    if not version:
        return None
    default_label = "Windows" if sys.platform == "win32" else "macOS"
    label = str(info.get("platform") or default_label)
    system = SystemCodecs(str(path), version, label)
    if sys.platform == "win32":
        if label != "Windows":
            return None
        try:
            result = system._run(["selftest"], timeout=60)
            if result.get("ok") is not True:
                return None
            decoders = result.get("decoders") or {}
            if not isinstance(decoders, dict):
                return None
            return SystemCodecs(
                str(path),
                version,
                label,
                tuple(codec for codec in ("h264", "hevc", "aac") if decoders.get(codec) is True),
            )
        except SystemCodecsError:
            return None
    return system


_detected: dict[str, SystemCodecs | None] = {}
_detect_lock = threading.Lock()
_encode_probe: dict[tuple[str, str, int, int, float, str, bool, int], bool] = {}
_audio_encode_probe: dict[tuple[str, int, int], bool] = {}
_late_light_probe: dict[str, bool] = {}


def _aac_sample_rate(rate: int | None, *, windows: bool = False) -> int:
    """Sample rate for macOS system AAC: clamp rates above 48 kHz to 48 kHz."""
    actual = int(rate or MAX_SYSTEM_AAC_RATE)
    if (windows and actual not in {44100, 48000}) or actual <= 0 or actual > MAX_SYSTEM_AAC_RATE:
        return MAX_SYSTEM_AAC_RATE
    return actual


def detect_system_codecs(*, refresh: bool = False) -> SystemCodecs | None:
    """This platform's system-codec helper, or ``None``. Cached for the process."""
    if sys.platform not in {"darwin", "win32"} and not os.environ.get(ENVIRONMENT_VARIABLE):
        return None
    with _detect_lock:
        if not refresh and "helper" in _detected:
            return _detected["helper"]
        if refresh:
            _encode_probe.clear()
            _audio_encode_probe.clear()
        found = None
        for candidate in helper_candidates():
            if candidate.is_file() and (sys.platform == "win32" or os.access(candidate, os.X_OK)):
                found = _helper_identity(candidate)
                if found is not None:
                    break
        _detected["helper"] = found
        return found


def _quality(crf: int) -> float:
    """Map LocalSR's 0-51 CRF scale onto VideoToolbox's 0-1 constant-quality scale."""
    return max(0.05, min(1.0, 1.0 - max(0, min(51, int(crf))) / 51 * 0.9))


def _plane_geometry(width: int, height: int, pixel_format: str) -> list[tuple[int, int]]:
    """Tight (row_bytes, rows) of the two planes of an NV12, P010 or P210 frame."""
    bytes_per_sample = 1 if pixel_format == "nv12" else 2
    return [
        (width * bytes_per_sample, height),
        (
            ((width + 1) // 2) * 2 * bytes_per_sample,
            height if pixel_format == "p210le" else (height + 1) // 2,
        ),
    ]


def _fill_plane(plane, data: bytes, row_bytes: int, rows: int) -> None:
    if plane.line_size == row_bytes and plane.buffer_size == row_bytes * rows:
        plane.update(data)
        return
    import numpy as np

    padded = np.zeros(plane.buffer_size, dtype=np.uint8)
    view = padded[: plane.line_size * rows].reshape(rows, plane.line_size)
    view[:, :row_bytes] = np.frombuffer(data, dtype=np.uint8).reshape(rows, row_bytes)
    plane.update(padded.tobytes())


def _tight_plane(plane, row_bytes: int, rows: int) -> bytes:
    if plane.line_size == row_bytes:
        return bytes(plane)[: row_bytes * rows]
    import numpy as np

    view = np.frombuffer(plane, dtype=np.uint8)[: plane.line_size * rows]
    return view.reshape(rows, plane.line_size)[:, :row_bytes].tobytes()


def frame_from_payload(payload: bytes, width: int, height: int, pixel_format: str) -> av.VideoFrame:
    """Rebuild a PyAV frame from the helper's tightly packed planes."""
    import av

    geometry = _plane_geometry(width, height, pixel_format)
    expected = sum(row_bytes * rows for row_bytes, rows in geometry)
    if len(payload) != expected:
        raise SystemCodecsError(f"frame payload has {len(payload)} bytes, expected {expected}")
    frame = av.VideoFrame(width, height, pixel_format)
    offset = 0
    for plane, (row_bytes, rows) in zip(frame.planes, geometry, strict=True):
        _fill_plane(plane, payload[offset : offset + row_bytes * rows], row_bytes, rows)
        offset += row_bytes * rows
    return frame


def payload_from_frame(frame: av.VideoFrame, pixel_format: str) -> bytes:
    """Pack a frame's planes tightly for the helper; converts the pixel format first."""
    packed = frame if frame.format.name == pixel_format else frame.reformat(format=pixel_format)
    geometry = _plane_geometry(packed.width, packed.height, pixel_format)
    return b"".join(
        _tight_plane(plane, row_bytes, rows)
        for plane, (row_bytes, rows) in zip(packed.planes, geometry, strict=True)
    )


def rotate_planar(frame: av.VideoFrame, turns: int, flipped: bool) -> av.VideoFrame:
    """Apply a right-angle rotation and optional mirror to a planar YUV frame."""
    if not turns and not flipped:
        return frame
    import av
    import numpy as np

    dtype = np.uint16 if frame.format.name.endswith("10le") else np.uint8
    planes = []
    for plane in frame.planes:
        row_items = plane.line_size // np.dtype(dtype).itemsize
        view = np.frombuffer(plane, dtype=dtype)[: row_items * plane.height]
        view = view.reshape(plane.height, row_items)[:, : plane.width]
        rotated = np.rot90(view, turns)
        if flipped:
            rotated = rotated[:, ::-1]
        planes.append(np.ascontiguousarray(rotated))
    height, width = planes[0].shape
    result = av.VideoFrame(width, height, frame.format.name)
    for plane, data in zip(result.planes, planes, strict=True):
        _fill_plane(plane, data.tobytes(), data.shape[1] * data.itemsize, data.shape[0])
    for name in ("color_range", "colorspace", "color_primaries", "color_trc"):
        setattr(result, name, getattr(frame, name))
    return result


def _color_values(header: dict) -> tuple[int, int, int, int]:
    color = header.get("color") or {}
    return (
        _PRIMARIES.get(str(color.get("primaries") or ""), 2),
        _TRANSFERS.get(str(color.get("transfer") or ""), 2),
        _MATRICES.get(str(color.get("matrix") or ""), 2),
        2 if header.get("full_range") else 1,
    )


def _color_names(context) -> dict:
    def name(table: dict[str, int], value: int) -> str:
        return next((key for key, code in table.items() if code == value), "")

    return {
        "primaries": name(_PRIMARIES, int(context.color_primaries)),
        "transfer": name(_TRANSFERS, int(context.color_trc)),
        "matrix": name(_MATRICES, int(context.colorspace)),
    }


def _aspect_ratio(info: dict) -> Fraction:
    sar = info.get("sar")
    if isinstance(sar, (list, tuple)) and len(sar) == 2:
        num, den = int(sar[0]), int(sar[1])
        if num > 0 and den > 0:
            return Fraction(num, den)
    return Fraction(1)


class _Pictures:
    """The helper's frames as the lossless intermediate stores them: planar, in display
    orientation, with the source's colour tags and timestamps."""

    def __init__(self, header: dict) -> None:
        import numpy as np

        from .video_io import display_turns
        from .video_normalization import square_pixel_width

        self.width, self.height = int(header["width"]), int(header["height"])
        self.aspect = _aspect_ratio(header)
        self.scaled_width = square_pixel_width(
            SimpleNamespace(sample_aspect_ratio=self.aspect), self.width
        )
        self.timescale = int(header["timescale"])
        self.source_format = str(header["format"])
        transform = header.get("transform")
        basis = np.array(transform, dtype=float).reshape(2, 2) if transform else np.eye(2)
        self.turns, self.flipped = display_turns(basis)
        self.size = (
            (self.height, self.scaled_width) if self.turns % 2 else (self.scaled_width, self.height)
        )
        self.spec = encode_spec("ffv1", hdr=self.source_format == "p010le")
        self.tags = _color_values(header)

    def picture(self, pts: int, payload: bytes) -> av.VideoFrame:
        frame = frame_from_payload(payload, self.width, self.height, self.source_format)
        frame.color_primaries, frame.color_trc, frame.colorspace, frame.color_range = self.tags
        if self.scaled_width != self.width:
            planar = frame.reformat(
                width=self.scaled_width,
                height=self.height,
                format=self.spec.pixel_format,
                interpolation="BICUBIC",
            )
        else:
            planar = frame.reformat(format=self.spec.pixel_format)
        planar = rotate_planar(planar, self.turns, self.flipped)
        planar.pts = pts
        planar.time_base = Fraction(1, self.timescale)
        return planar


def _rescale(value: int, source: Fraction, target: Fraction) -> int:
    """``value`` from one time base to another, rounded as FFmpeg's ``av_rescale_q`` rounds
    (to nearest, halves away from zero) when a muxer stores a packet's timestamp."""
    numerator = source.numerator * target.denominator
    denominator = source.denominator * target.numerator
    magnitude = (abs(value) * numerator + denominator // 2) // denominator
    return magnitude if value >= 0 else -magnitude


_COLOR_FIELDS = ("color_range", "colorspace", "color_primaries", "color_trc")


class _IntermediateVideo:
    """FFV1 video of the lossless intermediate, in display orientation."""

    def __init__(self, container, header: dict) -> None:
        self.container = container
        self.pictures = _Pictures(header)
        self.timescale = self.pictures.timescale
        spec = self.pictures.spec
        fps = Fraction(str(header.get("nominal_fps") or 25)).limit_denominator(1000)
        self.stream = container.add_stream(spec.encoder, rate=fps if fps > 0 else 25)
        self.stream.width, self.stream.height = self.pictures.size
        self.stream.pix_fmt = spec.pixel_format
        self.stream.options = spec.options
        self.stream.codec_context.time_base = Fraction(1, self.timescale)
        context = self.stream.codec_context
        context.color_primaries, context.color_trc, context.colorspace, context.color_range = (
            self.pictures.tags
        )

    def write(self, pts: int, payload: bytes) -> None:
        for packet in self.stream.encode(self.pictures.picture(pts, payload)):
            self.container.mux(packet)

    def flush(self) -> None:
        for packet in self.stream.encode():
            self.container.mux(packet)


class _IntermediateAudio:
    """FLAC audio of the lossless intermediate, muxed in step with the video."""

    def __init__(self, container, audio: dict) -> None:
        import av

        self.container = container
        self.source = av.open(str(audio["path"]), options={"protocol_whitelist": "file"})
        source_stream = self.source.streams.audio[0]
        self.rate = int(audio.get("sample_rate") or source_stream.rate)
        self.stream = container.add_stream("flac", rate=self.rate)
        self.stream.codec_context.layout = source_stream.layout
        if audio.get("language"):
            self.stream.metadata["language"] = str(audio["language"])
        self.offset = int(round(float(audio.get("start") or 0) * self.rate))
        self.frames = self.source.decode(source_stream)
        self.pending: av.AudioFrame | None = None
        self.exhausted = False

    def _next(self) -> av.AudioFrame | None:
        if self.pending is not None:
            frame, self.pending = self.pending, None
            return frame
        if self.exhausted:
            return None
        try:
            frame = next(self.frames)
        except StopIteration:
            self.exhausted = True
            return None
        frame.pts = int(frame.pts or 0) + self.offset
        frame.time_base = Fraction(1, self.rate)
        return frame

    def mux_until(self, seconds: float | None) -> None:
        while (frame := self._next()) is not None:
            if seconds is not None and frame.pts / self.rate > seconds:
                self.pending = frame
                return
            for packet in self.stream.encode(frame):
                self.container.mux(packet)

    def flush(self) -> None:
        self.mux_until(None)
        for packet in self.stream.encode():
            self.container.mux(packet)
        self.close()

    def close(self) -> None:
        self.source.close()


def _creation_flags() -> int:
    return 0x0800_0000 if os.name == "nt" else 0


def _cancelled(cancel_event: threading.Event | None) -> bool:
    return cancel_event is not None and cancel_event.is_set()


def _stop_on_cancel(process: subprocess.Popen, cancel_event: threading.Event) -> threading.Thread:
    """End the helper as soon as the job is cancelled: also while the worker waits on its
    output (the soundtrack is decoded before the first frame arrives), and while a
    streamed source's reader is paused between frames and nothing reads the pipe."""

    def watch() -> None:
        while process.poll() is None:
            if cancel_event.wait(0.1):
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
                return

    thread = threading.Thread(target=watch, name="localsr-media-cancel", daemon=True)
    thread.start()
    return thread


@dataclass(frozen=True)
class SystemCodecs:
    """The helper program for this platform's licensed codecs."""

    path: str
    version: int
    label: str = "macOS"
    decoders: tuple[str, ...] = ("h264", "hevc", "aac")

    @property
    def name(self) -> str:
        return f"{self.label} system codecs"

    def _run(self, arguments: list[str], *, timeout: float) -> dict:
        try:
            result = subprocess.run(
                [self.path, *arguments],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
                creationflags=_creation_flags(),
            )
        except (OSError, subprocess.SubprocessError) as error:
            raise SystemCodecsError(f"Could not run the system codec helper: {error}") from error
        if result.returncode != 0:
            detail = result.stderr.strip().splitlines()[-1:] or [f"exit {result.returncode}"]
            raise SystemCodecsError(detail[0])
        try:
            response = json.loads(result.stdout.strip().splitlines()[-1])
            if not isinstance(response, dict):
                raise ValueError("expected a JSON object")
            return response
        except (ValueError, IndexError) as error:
            raise SystemCodecsError("The system codec helper returned no result.") from error

    def can_encode(
        self,
        video_codec: str,
        width: int = 1920,
        height: int = 1080,
        *,
        fps: float = 0.0,
        color: str = "",
        hdr: bool = False,
        video_bit_depth: int = 8,
    ) -> bool:
        """Whether this computer can write the codec at the requested size and format.

        The probe uses the export's fps, colour tags, and bit depth; results are cached
        for the process. Older macOS helpers only probe ProRes.
        """
        windows = self.label == "Windows"
        probes_video = windows or self.version >= 3
        if probes_video:
            if video_codec == "aac":
                return self.can_encode_audio(48000)
            if video_codec not in (WINDOWS_SYSTEM_ENCODERS if windows else SYSTEM_ENCODERS):
                return False
        elif video_codec not in {"prores", "prores_hq"}:
            return True
        if video_codec == "prores_hq" and self.version < 2:
            return False
        key = (
            self.path,
            video_codec,
            int(width),
            int(height),
            float(fps),
            color,
            hdr,
            video_bit_depth,
        )
        with _detect_lock:
            if key in _encode_probe:
                return _encode_probe[key]
        try:
            command = ["canencode", "--width", str(int(width)), "--height", str(int(height))]
            if probes_video or video_codec == "prores_hq":
                command += ["--codec", video_codec]
            if probes_video:
                if hdr:
                    command += ["--hdr", "PQ"]
                if video_bit_depth == 10:
                    command += ["--bit-depth", "10"]
            if fps > 0:
                command += ["--fps", repr(float(fps))]
            if color:
                command += ["--color", color]
            answer = bool(
                self._run(command, timeout=30).get(
                    video_codec if video_codec in {"h264", "hevc"} else "prores", not probes_video
                )
            )
        except SystemCodecsError:
            answer = not probes_video  # Older Mac helpers cannot say.
        with _detect_lock:
            _encode_probe[key] = answer
        return answer

    @property
    def muxes_soundtracks(self) -> bool:
        """Whether the helper can add PCM soundtracks to an already encoded picture
        (``mux``: the macOS helper from version 4, the Windows helper from version 3)."""
        return self.version >= {"macOS": 4, "Windows": 3}.get(self.label, sys.maxsize)

    def mux_soundtracks(
        self,
        video: Path,
        audio: Sequence[Path],
        destination: Path,
        *,
        container: str,
        cancel_event: threading.Event | None = None,
    ) -> None:
        """Copy ``video``'s compressed samples and encode the WAV soundtracks beside them,
        as ``encode_frames`` would have with the same WAVs."""
        arguments = [
            "mux",
            "--video",
            str(video),
            "--output",
            str(destination),
            "--container",
            container,
        ]
        for item in audio:
            arguments += ["--audio", str(item)]
        with self._process(arguments, cancel_event=cancel_event) as process:
            self._wait(process, cancel_event, "soundtrack mux")
            if process.returncode != 0:
                raise self._failure(process, "soundtrack mux")

    def content_light_finalizable(self) -> bool:
        """Whether a PQ export's MaxCLL/MaxFALL can be written after its last frame: the
        encoder must keep the content light level only in the movie's ``clli`` box (a
        tiny export with the placeholder checks it once per helper and process). The
        Windows helper takes part from the version whose ``mux`` keeps the picture's
        sample description, so a soundtrack added afterwards keeps that box."""
        if not (self.label == "macOS" or (self.label == "Windows" and self.version >= 3)):
            return False
        with _detect_lock:
            if self.path in _late_light_probe:
                return _late_light_probe[self.path]
        import numpy as np

        from .late_light import placeholder_metadata, quicktime_placeholder_only_in_clli
        from .sdr_to_hdr import ContentLight, HdrMetadata
        from .video_io import TimedVideoFrame

        frames = [
            TimedVideoFrame(
                index,
                np.full((64, 64, 3), 0.25 * (index + 1), np.float32),
                Fraction(index, 25),
                Fraction(1, 25),
                Fraction(1, 25),
            )
            for index in range(2)
        ]
        try:
            with tempfile.TemporaryDirectory(prefix="localsr-media-") as scratch:
                output = Path(scratch) / "light.mp4"
                self.encode_frames(
                    iter(frames),
                    output,
                    video_codec="hevc",
                    container="mp4",
                    crf=23,
                    fps=25,
                    master_pixel_format="yuv420p10le",
                    hdr_format="PQ",
                    hdr_metadata=placeholder_metadata(HdrMetadata(ContentLight())),
                    color={"primaries": "bt2020", "transfer": "smpte2084", "matrix": "bt2020nc"},
                    full_range=False,
                )
                answer = quicktime_placeholder_only_in_clli(output)
        except (SystemCodecsError, OSError, ValueError):
            answer = False
        with _detect_lock:
            _late_light_probe[self.path] = answer
        return answer

    def can_encode_audio(self, sample_rate: int, channels: int = 2) -> bool:
        """Whether this computer's AAC encoder accepts this audio rate and channel count
        (1, 2, or 6 or 8 for 5.1 and 7.1). macOS helpers before version 5 write at most
        stereo, whatever their probe says."""
        windows = self.label == "Windows"
        strict = windows or self.version >= 3
        rate = _aac_sample_rate(sample_rate, windows=windows)
        count = int(channels or 2)
        ch = count if count <= 2 else 6 if count <= 6 else 8
        if ch > 2 and not windows and self.version < SURROUND_HELPER_VERSION:
            return False
        key = (self.path, rate, ch)
        with _detect_lock:
            if key in _audio_encode_probe:
                return _audio_encode_probe[key]
        try:
            answer = bool(
                self._run(
                    ["canencode", "--audio-rate", str(rate), "--audio-channels", str(ch)],
                    timeout=30,
                ).get("aac", not strict)
            )
        except SystemCodecsError:
            answer = not strict
        with _detect_lock:
            _audio_encode_probe[key] = answer
        return answer

    def wav_layout(self, sample_rate: int, channels: int) -> str:
        """The channel layout a track of ``channels`` goes to the AAC encoder in: the
        source's own where the encoder takes it (surround as 5.1 or 7.1), else the nearest
        it does take; mono goes as stereo to an encoder that refuses mono (PA-19)."""
        count = int(channels or 2)
        if count == 1:
            keep = self.can_encode_audio(sample_rate, 1) or not self.can_encode_audio(
                sample_rate, 2
            )
            return "mono" if keep else "stereo"
        if count > 2:
            for layout in ("5.1",) if count <= 6 else ("7.1", "5.1"):
                if self.can_encode_audio(sample_rate, WAV_LAYOUT_CHANNELS[layout]):
                    return layout
        return "stereo"

    def probe(self, path: str) -> dict:
        return self._run(["probe", str(path)], timeout=120)

    def readable(self, path: str, *, audio_only: bool = False) -> bool:
        """Whether the system can decode this file's video (or, for audio_only, its audio)."""
        try:
            info = self.probe(path)
        except SystemCodecsError:
            return False
        if not info.get("readable"):
            return False
        if audio_only:
            tracks = info.get("audio_tracks")
            if tracks is not None:
                return any(bool(item and item.get("decodable")) for item in tracks)
        track = info.get("audio" if audio_only else "video")
        return bool(track and track.get("decodable"))

    def timing(self, path: str) -> tuple[float, float]:
        info = self.probe(path)
        video = info.get("video") or {}
        return float(video.get("nominal_fps") or 0.0), float(info.get("duration") or 0.0)

    def encoder_for(
        self,
        video_codec: str,
        *,
        hdr: bool = False,
        container: str = "mp4",
        video_bit_depth: int = 8,
    ) -> str:
        is_windows = self.label.lower() == "windows"
        encoders = WINDOWS_SYSTEM_ENCODERS if is_windows else SYSTEM_ENCODERS
        if is_windows and video_codec in {"prores", "prores_hq"}:
            raise SystemCodecsError(
                "Apple ProRes is not provided by Windows system codecs. Choose HEVC, H.264 or AV1."
            )
        if self.version < 2 and (video_codec == "prores_hq" or (video_bit_depth == 10 and not hdr)):
            raise SystemCodecsError(
                f"High-bit-depth SDR requires an updated {self.label} media helper."
            )
        if video_codec not in encoders:
            raise SystemCodecsError(f"{self.name} do not encode {video_codec}.")
        if hdr and video_codec != "hevc":
            raise SystemCodecsError("HDR export needs HEVC.")
        if is_windows:
            if container != "mp4":
                raise SystemCodecsError(
                    "Windows system codecs write H.264 and HEVC into MP4. Choose MP4, "
                    "or select an FFmpeg you installed for MKV or MOV."
                )
            if not self.can_encode(video_codec, hdr=hdr, video_bit_depth=video_bit_depth):
                if hdr or video_bit_depth == 10:
                    raise SystemCodecsError(
                        "Windows needs a HEVC Main 10 encoder for 10-bit export. "
                        "Install the HEVC Video Extensions or choose AV1."
                    )
                if video_codec == "hevc":
                    raise SystemCodecsError(
                        "Windows has no usable HEVC encoder. Install the HEVC Video Extensions "
                        "from the Microsoft Store, or choose H.264 or AV1."
                    )
                raise SystemCodecsError(
                    "Windows has no usable H.264 encoder. Install the Media Feature Pack or choose AV1."
                )
            return encoders[video_codec]
        if container == "mov":
            if video_codec not in MOV_CODECS:
                raise SystemCodecsError(f"MOV holds HEVC or Apple ProRes, not {video_codec}.")
        elif video_codec in {"prores", "prores_hq"}:
            raise SystemCodecsError("Apple ProRes is written into MOV. Choose the MOV container.")
        elif container != "mp4":
            raise SystemCodecsError(
                f"{self.name} write H.264 into MP4 and HEVC into MP4 or MOV. Choose MP4, or select an "
                "FFmpeg you installed for MKV."
            )
        if (
            self.version >= 3
            and video_codec in {"h264", "hevc"}
            and not self.can_encode(video_codec, hdr=hdr, video_bit_depth=video_bit_depth)
        ):
            raise SystemCodecsError(
                f"macOS cannot encode {video_codec.upper()} with these settings. Choose AV1."
            )
        return encoders[video_codec]

    @contextmanager
    def _process(
        self,
        arguments: list[str],
        *,
        stdin: bool = False,
        cancel_event: threading.Event | None = None,
    ) -> Iterator[subprocess.Popen]:
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as errors:
            try:
                process = start_child(
                    [self.path, *arguments],
                    stdin=subprocess.PIPE if stdin else subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=errors,
                    creationflags=_creation_flags(),
                )
            except OSError as error:
                raise SystemCodecsError(
                    f"Could not start the system codec helper: {error}"
                ) from error
            process.error_log = errors  # type: ignore[attr-defined]
            watcher = _stop_on_cancel(process, cancel_event) if cancel_event is not None else None
            try:
                yield process
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                for pipe in (process.stdin, process.stdout):
                    if pipe is not None:
                        try:
                            pipe.close()
                        except OSError:
                            pass
                if watcher is not None:
                    # The helper has ended, so the watcher returns within its 0.1 s poll.
                    watcher.join(timeout=1.0)

    @staticmethod
    def _failure(process: subprocess.Popen, stage: str) -> SystemCodecsError:
        errors = process.error_log  # type: ignore[attr-defined]
        errors.seek(0)
        detail = " ".join(errors.read().strip().splitlines()[-3:])
        return SystemCodecsError(
            f"System codecs failed during {stage}: {detail or process.returncode}"
        )

    @staticmethod
    def _wait(process: subprocess.Popen, cancel_event: threading.Event | None, stage: str) -> None:
        while process.poll() is None:
            if cancel_event is not None and cancel_event.is_set():
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                raise InterruptedError("video job cancelled")
            time.sleep(0.05)
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")

    def _frames(
        self, process: subprocess.Popen, cancel_event: threading.Event | None
    ) -> Iterator[tuple[int, int, bytes]]:
        stdout = process.stdout
        assert stdout is not None
        while True:
            if _cancelled(cancel_event):
                process.terminate()
                raise InterruptedError("video job cancelled")
            header = stdout.read(FRAME_HEADER.size)
            if not header:
                return
            if len(header) != FRAME_HEADER.size:
                if _cancelled(cancel_event):
                    raise InterruptedError("video job cancelled")
                raise SystemCodecsError("The system codec helper stopped mid-frame.")
            pts, duration, length = FRAME_HEADER.unpack(header)
            payload = stdout.read(length)
            if len(payload) != length:
                if _cancelled(cancel_event):
                    raise InterruptedError("video job cancelled")
                raise SystemCodecsError("The system codec helper stopped mid-frame.")
            yield pts, duration, payload

    def _stream_header(
        self, process: subprocess.Popen, cancel_event: threading.Event | None, stage: str
    ) -> dict:
        stdout = process.stdout
        assert stdout is not None
        header_line = stdout.readline()
        if not header_line:
            self._wait(process, cancel_event, stage)
            raise self._failure(process, stage)
        header = json.loads(header_line)
        if header.get("stream") != STREAM_TAG:
            raise SystemCodecsError("Unexpected data from the system codec helper.")
        return header

    def convert_source(
        self,
        path: str,
        destination: str | Path,
        *,
        video: bool = True,
        frames: int = 0,
        audio: bool | None = None,
        cancel_event: threading.Event | None = None,
        progress: Callable[[int], None] | None = None,
        time_window: tuple[float, float] | None = None,
    ) -> None:
        """Write a lossless FFV1/FLAC MKV of ``path`` decoded by the system codecs.

        ``video=False`` converts only the soundtrack; ``frames`` limits the video to
        its first frames (a one-frame file serves the preview probe). The soundtrack
        is included unless ``frames`` is set; ``audio`` overrides that.
        ``time_window`` limits both streams to a padded presentation interval.
        """
        if video:
            from .video_normalization import square_pixel_width

            track = self.probe(path).get("video") or {}
            raw_w, raw_h = int(track.get("width") or 0), int(track.get("height") or 0)
            require_pixel_budget(raw_w, raw_h)
            shown_w = square_pixel_width(
                SimpleNamespace(sample_aspect_ratio=_aspect_ratio(track)), raw_w
            )
            require_pixel_budget(shown_w, raw_h)
        destination = Path(destination)
        with_audio = not frames if audio is None else audio
        with tempfile.TemporaryDirectory(
            prefix="localsr-media-", dir=destination.parent
        ) as scratch:
            arguments = ["decode", str(path)]
            if time_window is not None:
                start, length = time_window
                # AVAssetReader may clip a preroll frame to the range start.
                # Pad past the decoder's PTS tolerance so it can discard that frame.
                arguments += [
                    "--start-seconds",
                    str(max(0, start - 0.010)),
                    "--duration-seconds",
                    str(length + 0.020),
                ]
            if frames:
                arguments += ["--max-frames", str(frames)]
            if with_audio:
                arguments += ["--audio", str(Path(scratch) / "audio.wav")]
            else:
                arguments.append("--no-audio")
            if not video:
                arguments.append("--no-video")
            with self._process(arguments, cancel_event=cancel_event) as process:
                header = self._stream_header(process, cancel_event, "source conversion")
                raw_tracks = header.get("audio_tracks")
                if raw_tracks is None:
                    first_audio = header.get("audio")
                    soundtracks = [first_audio] if first_audio else []
                else:
                    soundtracks = [item for item in raw_tracks if item]
                import av

                count = 0
                with av.open(str(destination), "w", format="matroska") as container:
                    video_writer = (
                        _IntermediateVideo(container, header) if header.get("video") else None
                    )
                    audio_writers: list[_IntermediateAudio] = []
                    try:
                        for item in soundtracks:
                            audio_writers.append(_IntermediateAudio(container, item))
                        if video_writer is not None:
                            for pts, _duration, payload in self._frames(process, cancel_event):
                                for audio_writer in audio_writers:
                                    audio_writer.mux_until(pts / video_writer.timescale)
                                video_writer.write(pts, payload)
                                count += 1
                                if progress is not None:
                                    progress(count)
                            video_writer.flush()
                        for audio_writer in audio_writers:
                            audio_writer.flush()
                    finally:
                        for audio_writer in audio_writers:
                            audio_writer.close()
                self._wait(process, cancel_event, "source conversion")
                if process.returncode != 0:
                    raise self._failure(process, "source conversion")
                if video_writer is not None and count == 0:
                    raise SystemCodecsError("The system codecs decoded no frames from this video.")

    def decoded_frames(
        self,
        path: str,
        template: av.VideoFrame,
        *,
        cancel_event: threading.Event | None = None,
        limit: int = 0,
    ) -> Iterator[av.VideoFrame]:
        """The frames a lossless intermediate of ``path`` would decode to, read straight
        from the helper while it decodes, so no copy of the video is written.

        ``template`` is the decoded first frame of a one-frame intermediate of ``path``
        (``convert_source(frames=1)``): every frame of an intermediate has its time base,
        duration and colour tags, and a timestamp the muxer rounded onto that time base.
        ``limit`` stops the helper after that many frames. A failure part-way raises
        :class:`~localsr.core.video_io.SourceDecodeError`, which no export mistakes for
        a failed encoder.
        """
        from .video_io import SourceDecodeError

        try:
            yield from self._decoded_frames(path, template, cancel_event, limit)
            return
        except SystemCodecsError as error:
            message = str(error)
        # Raised outside the handler, so the error carries no SystemCodecsError context.
        raise SourceDecodeError("decode", message)

    def _decoded_frames(
        self,
        path: str,
        template: av.VideoFrame,
        cancel_event: threading.Event | None,
        limit: int,
    ) -> Iterator[av.VideoFrame]:
        arguments = ["decode", str(path), "--no-audio"]
        if limit:
            arguments += ["--max-frames", str(int(limit))]
        stage = "source decoding"
        with self._process(arguments, cancel_event=cancel_event) as process:
            pictures = _Pictures(self._stream_header(process, cancel_event, stage))
            if pictures.size != (template.width, template.height):
                raise SystemCodecsError("The video changed size since it was opened.")
            source_base = Fraction(1, pictures.timescale)
            count = 0
            for pts, _duration, payload in self._frames(process, cancel_event):
                picture = pictures.picture(pts, payload)
                picture.pts = _rescale(pts, source_base, template.time_base)
                picture.time_base = template.time_base
                picture.duration = template.duration
                for name in _COLOR_FIELDS:
                    setattr(picture, name, getattr(template, name))
                count += 1
                yield picture
            self._wait(process, cancel_event, stage)
            if process.returncode != 0:
                raise self._failure(process, stage)
            if count == 0:
                raise SystemCodecsError("The system codecs decoded no frames from this video.")

    def transcode_output(
        self,
        source: Path,
        destination: Path,
        *,
        video_codec: str,
        container: str,
        crf: int,
        hdr_format: str = "",
        width: int = 0,
        height: int = 0,
        fps: float = 30.0,
        cancel_event: threading.Event | None = None,
        progress: Callable[[int], None] | None = None,
        hdr_metadata=None,
        video_bit_depth: int = 8,
        soundtrack: bool = True,
    ) -> None:
        """Encode a LocalSR FFV1 master into H.264/HEVC (and AAC) with the system encoders.

        ``hdr_metadata`` goes to VideoToolbox as the mastering display and content light
        level SEI payloads. ``soundtrack`` false: the picture only, for a soundtrack that
        is copied in afterwards.
        """
        del width, height  # the master's own dimensions are used
        self.encoder_for(
            video_codec, hdr=bool(hdr_format), container=container, video_bit_depth=video_bit_depth
        )
        pixel_format = "p010le" if hdr_format or video_bit_depth == 10 else "nv12"
        if video_codec == "prores_hq":
            pixel_format = "p210le"
        with tempfile.TemporaryDirectory(
            prefix="localsr-media-", dir=Path(destination).parent
        ) as scratch:
            wavs = (
                self._master_audios(
                    source,
                    Path(scratch) / "audio.wav",
                    cancel_event,
                    windows=self.label == "Windows",
                    layout=self.wav_layout,
                )
                if soundtrack
                else []
            )
            arguments = [
                "encode",
                "--output",
                str(destination),
                "--codec",
                video_codec,
                "--container",
                container,
                "--quality",
                f"{_quality(crf):.3f}",
            ]
            if hdr_format:
                arguments += ["--hdr", hdr_format]
            if hdr_format and hdr_metadata is not None:
                mastering, light = hdr_metadata.sei_payloads()
                if mastering is not None:
                    arguments += ["--mastering-display", mastering.hex()]
                if light is not None:
                    arguments += ["--content-light", light.hex()]
            for wav in wavs:
                arguments += ["--audio", str(wav)]
            import av

            process_kwargs = {"cancel_event": cancel_event} if cancel_event is not None else {}
            with (
                av.open(str(source), options={"protocol_whitelist": "file"}) as master,
                self._process(arguments, stdin=True, **process_kwargs) as process,
            ):
                stdin = process.stdin
                assert stdin is not None
                stream = master.streams.video[0]
                stream.thread_type = "AUTO"
                time_base = stream.time_base or Fraction(1, 1000)
                origin = int(stream.start_time or 0)
                header = {
                    "stream": STREAM_TAG,
                    "width": stream.width,
                    "height": stream.height,
                    "format": pixel_format,
                    "timescale": time_base.denominator,
                    "full_range": int(stream.codec_context.color_range) == 2,
                    "color": _color_names(stream.codec_context),
                    "fps": float(fps) if fps and fps > 0 else 0.0,
                }
                sar = stream.sample_aspect_ratio or stream.codec_context.sample_aspect_ratio
                if sar and sar != 1:
                    header["sar"] = [int(sar.numerator), int(sar.denominator)]
                count = 0
                try:
                    stdin.write(json.dumps(header).encode("utf-8") + b"\n")
                    for frame in master.decode(stream):
                        if cancel_event is not None and cancel_event.is_set():
                            raise InterruptedError("video job cancelled")
                        pts = (
                            int((frame.pts - origin) if frame.pts is not None else count)
                            * time_base.numerator
                        )
                        payload = payload_from_frame(frame, pixel_format)
                        duration = int(frame.duration or 0) * time_base.numerator
                        stdin.write(FRAME_HEADER.pack(pts, duration, len(payload)))
                        stdin.write(payload)
                        count += 1
                        if progress is not None:
                            progress(count)
                    stdin.close()
                except BrokenPipeError:
                    self._wait(process, cancel_event, f"{video_codec.upper()} export")
                    raise self._failure(process, f"{video_codec.upper()} export") from None
                self._wait(process, cancel_event, f"{video_codec.upper()} export")
                if process.returncode != 0:
                    raise self._failure(process, f"{video_codec.upper()} export")
                if count == 0:
                    raise SystemCodecsError("The master video contains no frames.")

    def encode_frames(
        self,
        frames,
        destination: Path,
        *,
        video_codec: str,
        container: str,
        crf: int,
        fps: float,
        audio: Path | Sequence[Path] | None = None,
        color: dict[str, str] | None = None,
        full_range: bool | None = None,
        sar: tuple[int, int] | None = None,
        cancel_event: threading.Event | None = None,
        master_pixel_format: str | None = None,
        hdr_format: str = "",
        hdr_metadata=None,
    ) -> int:
        """Stream timed RGB frames straight into the system's hardware encoder.

        Each restored frame is converted to NV12, P010 or P210 and sent to the
        helper. A master pixel format requests the same planar conversion and
        encoder settings as the file-based route.
        """
        import av

        from .video_io import _raw_export_pixels, resolve_sdr_color

        pixel_format = "nv12"
        if master_pixel_format is not None:
            pixel_format = {"yuv420p": "nv12", "yuv420p10le": "p010le", "yuv422p10le": "p210le"}[
                master_pixel_format
            ]
            self.encoder_for(
                video_codec,
                container=container,
                hdr=bool(hdr_format),
                video_bit_depth=10 if pixel_format != "nv12" else 8,
            )
        else:
            self.encoder_for(video_codec, container=container)
        arguments = [
            "encode",
            "--output",
            str(destination),
            "--codec",
            video_codec,
            "--container",
            container,
            "--quality",
            f"{_quality(crf):.3f}",
        ]
        if master_pixel_format is None and video_codec != "prores":
            arguments.append("--no-reordering")
        if hdr_format:
            arguments += ["--hdr", hdr_format]
            color = {
                "primaries": "bt2020",
                "transfer": "smpte2084" if hdr_format == "PQ" else "arib-std-b67",
                "matrix": "bt2020nc",
            }
            full_range = False
            if hdr_metadata is not None:
                mastering, light = hdr_metadata.sei_payloads()
                if mastering is not None:
                    arguments += ["--mastering-display", mastering.hex()]
                if light is not None:
                    arguments += ["--content-light", light.hex()]
        reformatter = av.video.reformatter.VideoReformatter()
        if audio is not None:
            audio_paths = [audio] if isinstance(audio, (str, os.PathLike)) else list(audio)
            for item in audio_paths:
                arguments += ["--audio", str(item)]
        process_kwargs = {"cancel_event": cancel_event} if cancel_event is not None else {}
        with self._process(arguments, stdin=True, **process_kwargs) as process:
            stdin = process.stdin
            assert stdin is not None
            count = 0
            origin = None
            active_color: dict[str, str] = {}
            active_full_range = False
            try:
                for frame in frames:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    height, width = frame.rgb.shape[:2]
                    if origin is None:
                        origin = frame.timestamp
                        timescale = frame.time_base.denominator
                        if color is not None:
                            active_color = dict(color)
                            active_full_range = bool(full_range)
                        else:
                            resolved = getattr(frame, "color", None) or resolve_sdr_color(
                                2, 2, 2, 0, width=width, height=height
                            )
                            active_color = resolved.color_names()
                            active_full_range = (
                                bool(full_range) if full_range is not None else resolved.range == 2
                            )
                        header = {
                            "stream": STREAM_TAG,
                            "width": width,
                            "height": height,
                            "format": pixel_format,
                            "timescale": timescale,
                            "full_range": active_full_range,
                            "color": active_color,
                            "fps": float(fps) if fps and fps > 0 else 0.0,
                        }
                        if (
                            sar is not None
                            and int(sar[0]) > 0
                            and int(sar[1]) > 0
                            and int(sar[0]) != int(sar[1])
                        ):
                            header["sar"] = [int(sar[0]), int(sar[1])]
                        stdin.write(json.dumps(header).encode("utf-8") + b"\n")
                    pts = int(round((frame.timestamp - origin) * timescale))
                    if master_pixel_format is not None:
                        picture = _raw_export_pixels(
                            frame.rgb, master_pixel_format, hdr_format, frame.color, reformatter
                        )
                        payload = payload_from_frame(picture, pixel_format)
                        stdin.write(
                            FRAME_HEADER.pack(
                                pts, int(round(frame.duration * timescale)), len(payload)
                            )
                        )
                        stdin.write(payload)
                        count += 1
                        continue
                    picture = av.VideoFrame.from_ndarray(frame.rgb, format="rgb24")
                    dst_matrix = {
                        "bt709": av.video.reformatter.Colorspace.ITU709,
                        "fcc": av.video.reformatter.Colorspace.FCC,
                        "bt470bg": av.video.reformatter.Colorspace.ITU601,
                        "smpte170m": av.video.reformatter.Colorspace.SMPTE170M,
                        "bt601": av.video.reformatter.Colorspace.ITU601,
                        "smpte240m": av.video.reformatter.Colorspace.SMPTE240M,
                        "bt2020nc": av.video.reformatter.Colorspace.BT2020,
                        "bt2020": av.video.reformatter.Colorspace.BT2020,
                    }.get(str(active_color.get("matrix") or ""))
                    dst_range = (
                        av.video.reformatter.ColorRange.JPEG
                        if active_full_range
                        else av.video.reformatter.ColorRange.MPEG
                    )
                    if dst_matrix is not None or active_full_range:
                        matrix_code = (
                            dst_matrix
                            if dst_matrix is not None
                            else av.video.reformatter.Colorspace.ITU601
                        )
                        picture = picture.reformat(
                            format="nv12",
                            src_colorspace=matrix_code,
                            dst_colorspace=matrix_code,
                            src_color_range=av.video.reformatter.ColorRange.JPEG,
                            dst_color_range=dst_range,
                        )
                    payload = payload_from_frame(picture, "nv12")
                    stdin.write(
                        FRAME_HEADER.pack(pts, int(round(frame.duration * timescale)), len(payload))
                    )
                    stdin.write(payload)
                    count += 1
                stdin.close()
            except BrokenPipeError:
                self._wait(process, cancel_event, f"{video_codec.upper()} export")
                raise self._failure(process, f"{video_codec.upper()} export") from None
            self._wait(process, cancel_event, f"{video_codec.upper()} export")
            if process.returncode != 0:
                raise self._failure(process, f"{video_codec.upper()} export")
            if count == 0:
                raise SystemCodecsError("The inference pipeline produced no frames.")
            return count

    def source_audio(
        self, source: Path, wav: Path, cancel_event: threading.Event | None
    ) -> Path | list[Path] | None:
        """Decode a source's audio tracks to PCM WAV aligned to its video, for ``encode_frames``."""
        paths = self._master_audios(
            source, wav, cancel_event, windows=self.label == "Windows", layout=self.wav_layout
        )
        if not paths:
            return None
        return paths[0] if len(paths) == 1 else paths

    @classmethod
    def _master_audio(
        cls, source: Path, wav: Path, cancel_event: threading.Event | None
    ) -> Path | None:
        """Decode the master's first decodable audio track to 16-bit PCM WAV, aligned to
        the video's start."""
        paths = cls._master_audios(source, wav, cancel_event, limit=1)
        return paths[0] if paths else None

    @classmethod
    def _master_audios_with_languages(
        cls,
        source: Path,
        wav: Path,
        cancel_event: threading.Event | None,
        *,
        limit: int = 0,
        windows: bool = False,
        layout: Callable[[int, int], str] | None = None,
        start_seconds: Fraction | float | None = None,
        max_seconds: float | None = None,
        stream_indices: set[int] | None = None,
    ) -> list[tuple[int, Path, str | None]]:
        """Decode the master's decodable audio tracks to 16-bit PCM WAV files, returning
        ``(stream_index, wav_path, language)`` only for tracks that produced audio samples."""
        import av

        with av.open(str(source), options={"protocol_whitelist": "file"}) as master:
            selected = [
                (stream.index, stream.metadata.get("language"))
                for stream in master.streams
                if stream.type == "audio"
                and stream_decodable(stream)
                and (stream_indices is None or stream.index in stream_indices)
            ]
            if limit > 0:
                selected = selected[:limit]
            if not selected:
                return []
            if start_seconds is not None:
                video_start = Fraction(start_seconds)
            else:
                video = next((stream for stream in master.streams if stream.type == "video"), None)
                video_start = (
                    (video.start_time or 0) * (video.time_base or Fraction(1, 1000))
                    if video is not None
                    else Fraction(0)
                )
        written_tracks: list[tuple[int, Path, str | None]] = []
        for index, language in selected:
            target = (
                wav
                if not written_tracks
                else wav.with_name(f"{wav.stem}.{len(written_tracks)}{wav.suffix}")
            )
            out = cls._decode_audio_stream(
                source,
                index,
                target,
                video_start,
                cancel_event,
                windows=windows,
                layout=layout,
                max_seconds=max_seconds,
            )
            if out is not None:
                written_tracks.append((index, out, language))
        return written_tracks

    @classmethod
    def _master_audios(
        cls,
        source: Path,
        wav: Path,
        cancel_event: threading.Event | None,
        *,
        limit: int = 0,
        windows: bool = False,
        layout: Callable[[int, int], str] | None = None,
        start_seconds: Fraction | float | None = None,
        max_seconds: float | None = None,
        stream_indices: set[int] | None = None,
    ) -> list[Path]:
        """Decode the master's decodable audio tracks to 16-bit PCM WAV files, aligned to
        the video's start. ``layout(rate, channels)`` names each file's channel layout
        (see :meth:`wav_layout`); without it, mono stays mono and the rest is stereo."""
        return [
            path
            for _, path, _ in cls._master_audios_with_languages(
                source,
                wav,
                cancel_event,
                limit=limit,
                windows=windows,
                layout=layout,
                start_seconds=start_seconds,
                max_seconds=max_seconds,
                stream_indices=stream_indices,
            )
        ]

    @staticmethod
    def _decode_audio_stream(
        source: Path,
        stream_index: int,
        wav: Path,
        video_start: Fraction,
        cancel_event: threading.Event | None,
        *,
        windows: bool = False,
        layout: Callable[[int, int], str] | None = None,
        max_seconds: float | None = None,
    ) -> Path | None:
        import av

        with av.open(str(source), options={"protocol_whitelist": "file"}) as master:
            audio = master.streams[stream_index]
            source_channels = audio.codec_context.layout.nb_channels
            name = (
                layout(int(audio.rate or 48000), source_channels)
                if layout is not None
                else "mono"
                if source_channels == 1
                else "stereo"
            )
            channels = WAV_LAYOUT_CHANNELS[name]
            rate = _aac_sample_rate(audio.rate, windows=windows)
            sample_bytes = channels * 2
            max_bytes = (
                max(0, round(float(max_seconds) * rate)) * sample_bytes
                if max_seconds is not None and max_seconds > 0
                else None
            )
            pad_cap_bytes = max_bytes
            if pad_cap_bytes is None and master.streams.video:
                video = master.streams.video[0]
                if video.duration and video.time_base:
                    vid_secs = float(video.duration * video.time_base)
                    if vid_secs > 0:
                        pad_cap_bytes = round(vid_secs * rate) * sample_bytes
                elif master.duration and master.duration > 0:
                    pad_cap_bytes = (
                        round((float(master.duration) / 1_000_000) * rate) * sample_bytes
                    )
            resampler = av.AudioResampler(format="s16", layout=name, rate=rate)
            skip = 0
            written = 0

            def write_converted(converted: av.AudioFrame, output: _WavWriter) -> None:
                nonlocal skip, written
                if skip >= converted.samples:
                    skip -= converted.samples
                    return
                raw = bytes(converted.planes[0])[: converted.samples * sample_bytes]
                if skip > 0:
                    raw = raw[skip * sample_bytes :]
                    skip = 0
                if raw and max_bytes is not None:
                    remaining = max_bytes - written
                    if remaining <= 0:
                        return
                    if len(raw) > remaining:
                        raw = raw[:remaining]
                if raw:
                    output.writeframes(raw)
                    written += len(raw)

            with _WavWriter(wav, rate, name) as output:
                held = None
                first = True
                skip_track = False
                silence_chunk_size = max(sample_bytes, ((1 << 20) // sample_bytes) * sample_bytes)

                def frame_start(frame) -> Fraction:
                    return (
                        frame.pts * frame.time_base
                        if frame.pts is not None and frame.time_base is not None
                        else Fraction(str(frame.time or 0))
                    )

                def start_at(audio_start: Fraction) -> None:
                    nonlocal skip_track, skip, written
                    gap = audio_start - video_start
                    if gap > Fraction(1, 1000):
                        pad_bytes = round(gap * rate) * sample_bytes
                        if pad_cap_bytes is not None and pad_bytes >= pad_cap_bytes - written:
                            # Track begins at or beyond the video's end: skip it completely.
                            skip_track = True
                            return
                        if pad_cap_bytes is not None:
                            pad_bytes = min(pad_bytes, max(0, pad_cap_bytes - written))
                        if pad_bytes > 0:
                            zeros = bytes(min(pad_bytes, silence_chunk_size))
                            remaining = pad_bytes
                            while remaining > 0:
                                if cancel_event is not None and cancel_event.is_set():
                                    raise InterruptedError("video job cancelled")
                                piece = min(remaining, len(zeros))
                                output.writeframes(zeros if piece == len(zeros) else zeros[:piece])
                                written += piece
                                remaining -= piece
                    elif gap < 0:
                        skip = round(-gap * rate)

                for frame in master.decode(audio):
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    if skip_track or (max_bytes is not None and written >= max_bytes):
                        break
                    if first:
                        # Hold the first frame until the second shows where it really ends.
                        first = False
                        held = frame
                        continue
                    if held is not None:
                        # A trim keeps the whole block that straddles its start but clamps
                        # that block's time to the start: where it overlaps the next
                        # block, it began earlier by that much, and that head is dropped.
                        audio_start = frame_start(held)
                        if held.sample_rate and frame.pts is not None:
                            ends_at = frame_start(frame)
                            began = ends_at - Fraction(held.samples, held.sample_rate)
                            if began < audio_start - Fraction(1, 1000):
                                audio_start = began
                        start_at(audio_start)
                        if skip_track:
                            held = None
                            break
                        for converted in resampler.resample(held):
                            write_converted(converted, output)
                        held = None
                    for converted in resampler.resample(frame):
                        write_converted(converted, output)
                if (
                    held is not None
                    and not skip_track
                    and (max_bytes is None or written < max_bytes)
                ):
                    start_at(frame_start(held))
                    if not skip_track:
                        for converted in resampler.resample(held):
                            write_converted(converted, output)
                if not skip_track:
                    for converted in resampler.resample(None):
                        write_converted(converted, output)
        if written == 0:
            wav.unlink(missing_ok=True)
            return None
        return wav


def downmix_note(
    source: Path,
    system: SystemCodecs | None = None,
    *,
    stream_indices: set[int] | None = None,
) -> str | None:
    """The note for a source whose decoded tracks reach ``system``'s AAC encoder with
    fewer channels than they have (see :meth:`SystemCodecs.wav_layout`); without a
    helper, as stereo."""
    import av

    try:
        with av.open(str(source), options={"protocol_whitelist": "file"}) as master:
            tracks = [
                (int(stream.rate or 48000), stream.codec_context.layout.nb_channels)
                for stream in master.streams
                if stream.type == "audio"
                and stream_decodable(stream)
                and (stream_indices is None or stream.index in stream_indices)
            ]
    except (av.FFmpegError, OSError):
        return None
    lost = [
        (channels, layout)
        for rate, channels in tracks
        if channels > 2
        and WAV_LAYOUT_CHANNELS[
            layout := system.wav_layout(rate, channels) if system is not None else "stereo"
        ]
        < channels
    ]
    if not lost:
        return None
    channels, layout = max(lost)
    return f"The {channels}-channel audio was mixed down to {layout} on this export route."


def decoded_audio_languages(source: Path) -> list[str | None]:
    """The language of each track :meth:`SystemCodecs._master_audios` decodes, in order:
    the helper writes its AAC tracks without one (PA-30)."""
    import av

    try:
        with av.open(str(source), options={"protocol_whitelist": "file"}) as master:
            return [
                stream.metadata.get("language")
                for stream in master.streams
                if stream.type == "audio" and stream_decodable(stream)
            ]
    except (av.FFmpegError, OSError):
        return []


class _WavWriter:
    """16-bit PCM WAV; surround layouts get WAVE_FORMAT_EXTENSIBLE with their channel
    mask, so the helper and FFmpeg read the channels as the layout they are."""

    def __init__(self, path: Path, rate: int, layout: str) -> None:
        self.path = Path(path)
        self.rate = int(rate)
        self.channels = WAV_LAYOUT_CHANNELS[layout]
        self.mask = WAV_CHANNEL_MASKS.get(layout, 0)
        self.data = 0
        self.file = open(self.path, "wb")  # noqa: SIM115 - closed in __exit__
        self.file.write(self._header())

    def _header(self) -> bytes:
        align = self.channels * 2
        rates = struct.pack("<HHIIHH", 0, self.channels, self.rate, self.rate * align, align, 16)
        if self.mask:
            body = (
                struct.pack("<H", 0xFFFE)
                + rates[2:]
                + struct.pack("<HHI", 22, 16, self.mask)
                + _PCM_SUBFORMAT
            )
        else:
            body = struct.pack("<H", 1) + rates[2:]
        return (
            b"RIFF"
            + struct.pack("<I", 4 + 8 + len(body) + 8 + self.data)
            + b"WAVEfmt "
            + struct.pack("<I", len(body))
            + body
            + b"data"
            + struct.pack("<I", self.data)
        )

    def writeframes(self, data: bytes) -> None:
        self.file.write(data)
        self.data += len(data)

    def __enter__(self) -> _WavWriter:
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.file.seek(0)
            self.file.write(self._header())
        finally:
            self.file.close()


__all__ = [
    "ENVIRONMENT_VARIABLE",
    "HELPER_NAME",
    "STREAM_TAG",
    "SYSTEM_ENCODERS",
    "SystemCodecs",
    "SystemCodecsError",
    "decoded_audio_languages",
    "detect_system_codecs",
    "downmix_note",
    "frame_from_payload",
    "helper_candidates",
    "payload_from_frame",
    "rotate_planar",
]
