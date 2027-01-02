"""Optional, user-installed FFmpeg for patent-licensed formats.

LocalSR never downloads, bundles or links this program. When the user selects
an FFmpeg executable they installed themselves, LocalSR runs it as a separate
process to convert H.264/HEVC/AAC and other formats that LocalSR's own media
runtime deliberately omits. Frames travel through a raw video pipe or lossless FFV1/FLAC files, so no code
from that program is loaded here.
"""

from __future__ import annotations

import ntpath
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from .child_processes import native_environment
from .child_processes import start as start_child
from .child_processes import stop as stop_child
from .disk_space import available_bytes
from .media_codecs import (
    EXTERNAL_FFMPEG_HINT,
    UNDECODABLE_VIDEO_MESSAGE,
    UndecodableVideoError,
    audio_stream_usable,
    subtitle_is_bitmap,
    subtitle_is_text,
    subtitle_omitted_note,
    video_stream_decodable,
)
from .pixel_budget import MAX_INPUT_PIXELS

ENVIRONMENT_VARIABLE = "LOCALSR_EXTERNAL_FFMPEG"
_VERSION_PATTERN = re.compile(r"^ffmpeg version (\S+)", re.MULTILINE)
# A path in a line FFmpeg or the system's loader wrote: /…, ~/…, C:\… or \\server\….
_PATH_IN_TEXT = re.compile(r"(?:(?<!\w)[A-Za-z]:|~)?[\\/][^\s:'\"`()\[\]{},;]*")
_PIX_FMTS_PATTERN = re.compile(r"Supported pixel formats:\s*(.+)")
_HEVC_MIN_DIMENSION = 64
_H264_ENCODERS = (
    "h264_nvenc",
    "h264_qsv",
    "h264_amf",
    "h264_mf",
    "h264_videotoolbox",
    "libx264",
)
_HEVC_ENCODERS = (
    "hevc_nvenc",
    "hevc_qsv",
    "hevc_amf",
    "hevc_mf",
    "hevc_videotoolbox",
    "libx265",
)
_HEVC_10BIT_ENCODERS = (
    "hevc_nvenc",
    "hevc_qsv",
    "hevc_amf",
    "hevc_videotoolbox",
    "libx265",
)
_HEVC_10BIT_PIX_FMT = {
    "libx265": "yuv420p10le",
    "hevc_videotoolbox": "p010le",
    "hevc_nvenc": "p010le",
    "hevc_qsv": "p010le",
    "hevc_amf": "p010le",
}
_COMMON_LOCATIONS = (
    "/opt/homebrew/bin/ffmpeg",
    "/usr/local/bin/ffmpeg",
    "/usr/bin/ffmpeg",
    "/snap/bin/ffmpeg",
)


class ExternalFFmpegError(RuntimeError):
    """A failed or unavailable user-installed FFmpeg conversion."""


@dataclass(frozen=True)
class ExternalFFmpeg:
    path: str
    version: str
    encoders: frozenset[str]
    ten_bit_encoders: frozenset[str] | None = None

    def hevc_10bit_encoders(self) -> tuple[str, ...]:
        """Available HEVC encoders in preference order that accept 10-bit input."""
        capable = self.ten_bit_encoders
        return tuple(
            name
            for name in _HEVC_10BIT_ENCODERS
            if name in self.encoders and (capable is None or name in capable)
        )

    def encoder_candidates(
        self, video_codec: str, *, hdr: bool = False, video_bit_depth: int = 8
    ) -> tuple[str, ...]:
        if video_codec == "hevc" and (hdr or video_bit_depth == 10):
            return self.hevc_10bit_encoders()
        if video_codec == "prores_hq":
            candidates = ("prores_ks",)
        elif video_codec == "h264":
            candidates = _H264_ENCODERS
        else:
            candidates = _HEVC_ENCODERS
        return tuple(name for name in candidates if name in self.encoders)

    def encoder_for(self, video_codec: str, *, hdr: bool = False, video_bit_depth: int = 8) -> str:
        candidates = self.encoder_candidates(video_codec, hdr=hdr, video_bit_depth=video_bit_depth)
        main10 = video_codec == "hevc" and (hdr or video_bit_depth == 10)
        for name in candidates:
            if _encoder_works(self, name, main10):
                return name
        # With a hardware-only installation, preserve the actual export error (and the
        # existing 10-bit SDR recovery) if there is no working alternative.
        if candidates:
            return candidates[0]
        if main10:
            if any(name in self.encoders for name in _HEVC_ENCODERS):
                raise ExternalFFmpegError(
                    f"The selected FFmpeg ({self.path}) has HEVC encoders, but none support "
                    "10-bit HEVC. Use 8-bit HEVC, or choose AV1, VP9 or FFV1 for 10-bit export."
                )
            raise ExternalFFmpegError(
                f"The selected FFmpeg ({self.path}) has no 10-bit HEVC encoder. "
                "Install an FFmpeg build with libx265 or a 10-bit hardware HEVC encoder, "
                "or choose AV1, VP9 or FFV1."
            )
        raise ExternalFFmpegError(
            f"The selected FFmpeg ({self.path}) has no {video_codec.upper()} encoder. "
            "Install a full FFmpeg build."
        )


def _windows_path_ffmpeg(path: str, current_directory: str) -> str | None:
    """Search absolute PATH entries without Windows' implicit current directory."""
    current = ntpath.normcase(ntpath.realpath(current_directory))
    for entry in path.split(";"):
        directory = ntpath.expandvars(entry.strip().strip('"'))
        drive, tail = ntpath.splitdrive(directory)
        if not drive or not ntpath.isabs(directory):
            continue
        if drive.startswith("\\\\"):
            parts = drive[2:].split("\\")
            if len(parts) < 2 or not parts[0] or not parts[1] or parts[0] == ".":
                continue
            if parts[0] == "?":
                if parts[1].upper() == "UNC":
                    if len(parts) != 4 or not parts[2] or not parts[3]:
                        continue
                elif not (
                    len(parts) == 2
                    and len(parts[1]) == 2
                    and parts[1][0].isascii()
                    and parts[1][0].isalpha()
                    and parts[1][1] == ":"
                    and tail.startswith(("\\", "/"))
                ):
                    continue
        directory = ntpath.realpath(directory)
        if ntpath.normcase(directory) == current:
            continue
        for suffix in (".exe", ".com"):
            candidate = ntpath.realpath(ntpath.join(directory, "ffmpeg" + suffix))
            if ntpath.isfile(candidate):
                return candidate
    return None


def discover_candidates() -> list[str]:
    """Return plausible installed FFmpeg executables, without running them."""
    found: list[str] = []
    if os.name == "nt":
        which = _windows_path_ffmpeg(os.environ.get("PATH", ""), os.getcwd())
        candidates = [which] if which else []
    else:
        which = shutil.which("ffmpeg")
        candidates = ([which] if which else []) + list(_COMMON_LOCATIONS)
    for candidate in candidates:
        if candidate and Path(candidate).is_file() and candidate not in found:
            found.append(candidate)
    return found


def _creation_flags() -> int:
    return 0x0800_0000 if os.name == "nt" else 0


def _file(path: str | os.PathLike[str]) -> str:
    """``path`` as FFmpeg's file protocol names it on the command line: a name that
    starts like another protocol (``concat:``, ``http:``) or holds ``|`` still names
    that local file."""
    return "file:" + os.fspath(path)


# How a playlist or a list of other files starts: HLS, FFmpeg's concat list, XML (DASH, IMF).
_FILE_LIST_STARTS = (b"#EXTM3U", b"ffconcat", b"<")


def _names_other_files(argument: str) -> bool:
    """Whether the local input ``file:…`` is a playlist or file list rather than a video."""
    if not argument.startswith("file:"):
        return False
    path = argument.removeprefix("file:")
    try:
        if not os.path.isfile(path):
            return False
        with open(path, "rb") as stream:
            head = stream.read(64)
    except OSError:
        return False
    return head.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(_FILE_LIST_STARTS)


def local_inputs_only(command: list[str]) -> list[str]:
    """``command`` with every input limited to the file and pipe protocols, refusing a
    playlist or file list saved as a video (HLS or DASH text named .mp4). An FFmpeg without
    the CVE-2023-6601 fix (before 6.1) would follow it to a URL or put other local files
    into the output."""
    guarded: list[str] = []
    for index, argument in enumerate(command):
        if argument == "-i":
            following = command[index + 1] if index + 1 < len(command) else ""
            if _names_other_files(following):
                raise ExternalFFmpegError(
                    f"{Path(following.removeprefix('file:')).name} is a playlist or a list of "
                    "other files, not a video. LocalSR does not open it."
                )
            guarded += ["-protocol_whitelist", "file,pipe"]
        guarded.append(argument)
    return guarded


def _start_failure(selected: str, executable: str, result: subprocess.CompletedProcess) -> str:
    """Why the selected FFmpeg did not answer ``-version``: how it ended and the last line it
    wrote, such as the library the system's loader could not use. Other paths in that line
    keep only their file name, so the message names no folder but the selected one."""
    code = result.returncode
    ended = f"signal {-code}" if code < 0 else f"exit code {code if code < 256 else hex(code)}"
    lines = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
    if not lines:
        return f"The selected FFmpeg could not run ({selected}, {ended})."
    last = lines[-1].replace(executable, "\0")
    last = _PATH_IN_TEXT.sub(lambda path: ntpath.basename(path.group().rstrip("/\\")), last)
    last = last.removeprefix("\0: ").replace("\0", selected)
    if len(last) > 200:
        last = last[:199] + "…"
    return f"The selected FFmpeg could not run ({selected}, {ended}): {last}"


def load_external_ffmpeg(path: str | None) -> ExternalFFmpeg | None:
    """Validate the user's selected FFmpeg; ``None`` or empty means disabled."""
    selected = (path or os.environ.get(ENVIRONMENT_VARIABLE, "")).strip()
    if not selected:
        return None
    executable = Path(selected).expanduser()
    if not executable.is_file() or not os.access(executable, os.X_OK):
        raise ExternalFFmpegError(
            f"The selected external FFmpeg is not an executable file: {selected}"
        )

    # Every launch of the user's FFmpeg gets the system's libraries (native_environment): a
    # frozen Linux engine, and an AppImage around it, put their own first, and a newer FFmpeg
    # would load those and not start (#264).
    def ask(option: str) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(
                [str(executable), "-hide_banner", option],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=20,
                creationflags=_creation_flags(),
                env=native_environment(),
            )
        except OSError as error:
            if getattr(error, "winerror", None) == 193:
                raise ExternalFFmpegError(
                    f"The selected file is not a valid Windows FFmpeg program ({selected}). "
                    "Choose ffmpeg.exe, or click Find installed."
                ) from error
            raise ExternalFFmpegError(f"Could not run the selected FFmpeg: {error}") from error
        except subprocess.SubprocessError as error:
            raise ExternalFFmpegError(f"Could not run the selected FFmpeg: {error}") from error

    version = ask("-version")
    if version.returncode != 0:
        raise ExternalFFmpegError(_start_failure(selected, str(executable), version))
    match = _VERSION_PATTERN.search(version.stdout)
    if match is None:
        raise ExternalFFmpegError(f"The selected program does not identify as FFmpeg: {selected}")
    encoders = ask("-encoders")
    if encoders.returncode != 0:
        raise ExternalFFmpegError(_start_failure(selected, str(executable), encoders))
    names = frozenset(
        parts[1]
        for line in encoders.stdout.splitlines()
        if len(parts := line.split()) >= 2 and len(parts[0]) == 6 and parts[0][0] in "VAS"
    )
    ten_bit_candidates = [name for name in _HEVC_10BIT_ENCODERS if name in names]
    ten_bit = (
        frozenset(name for name in ten_bit_candidates if _encoder_supports_10bit(executable, name))
        if ten_bit_candidates
        else None
    )
    return ExternalFFmpeg(str(executable), match.group(1), names, ten_bit_encoders=ten_bit)


_PRORES_ENCODERS = ("prores_ks", "prores_aw", "prores_videotoolbox")


def check_ffmpeg(path: str) -> dict:
    """What the FFmpeg at ``path`` would unlock, for the one-click "Use system FFmpeg".

    Runs the program (``-version`` and ``-encoders``) only because the user asked to use it.
    ``ok`` is false when it does not run, is not FFmpeg, or writes neither H.264 nor HEVC.
    """
    answer = {
        "ok": False,
        "path": path,
        "version": "",
        "h264": False,
        "hevc": False,
        "prores": False,
        "error": "",
    }
    if not path.strip():
        answer["error"] = "No FFmpeg program was given."
        return answer
    try:
        ffmpeg = load_external_ffmpeg(path)
    except ExternalFFmpegError as error:
        answer["error"] = str(error)
        return answer
    if ffmpeg is None:
        answer["error"] = "No FFmpeg program was given."
        return answer
    answer["version"] = ffmpeg.version
    answer["h264"] = any(name in ffmpeg.encoders for name in _H264_ENCODERS)
    answer["hevc"] = any(name in ffmpeg.encoders for name in _HEVC_ENCODERS)
    answer["prores"] = any(name in ffmpeg.encoders for name in _PRORES_ENCODERS)
    if not (answer["h264"] or answer["hevc"]):
        answer["error"] = (
            f"This FFmpeg ({ffmpeg.version}) has no H.264 or HEVC encoder, so LocalSR cannot "
            "save those videos with it. It may be too old or a reduced build: install a current "
            "FFmpeg with libx264 and libx265."
        )
        return answer
    answer["ok"] = True
    return answer


def check_main(argv: list[str]) -> int:
    """``--check-ffmpeg PATH``: print :func:`check_ffmpeg`'s answer as one JSON line."""
    import json

    answer = check_ffmpeg(argv[0] if argv else "")
    print(json.dumps(answer), flush=True)
    return 0 if answer["ok"] else 1


def _encoder_supports_10bit(executable: Path, encoder: str) -> bool:
    """Return True when FFmpeg reports the required 10-bit pixel format for ``encoder``."""
    expected = _HEVC_10BIT_PIX_FMT.get(encoder)
    if expected is None:
        return False
    try:
        result = subprocess.run(
            [str(executable), "-hide_banner", "-h", f"encoder={encoder}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_creation_flags(),
            env=native_environment(),
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if result.returncode != 0:
        return True
    match = _PIX_FMTS_PATTERN.search(result.stdout)
    if match is None:
        # Minimal or mocked binaries that do not print pixel-format help fail open.
        return True
    supported = set(match.group(1).split())
    return expected in supported or "yuv420p10le" in supported or "p010le" in supported


def _run(
    ffmpeg: ExternalFFmpeg,
    arguments: list[str],
    *,
    cancel_event: threading.Event | None,
    progress: Callable[[int], None] | None = None,
    stage: str,
) -> None:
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
        *arguments,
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
        stopped = threading.Event()

        def watch_cancel():
            while not stopped.wait(0.1):
                if cancel_event is not None and cancel_event.is_set():
                    stop_child(process)
                    return

        watcher = threading.Thread(target=watch_cancel, daemon=True)
        try:
            watcher.start()
            for line in stdout:
                if progress is not None and line.startswith("frame="):
                    try:
                        progress(int(line.split("=", 1)[1]))
                    except ValueError:
                        pass
            code = process.wait()
        finally:
            stopped.set()
            # Whatever ended this call, FFmpeg must not keep converting on its own.
            stop_child(process)
        watcher.join(timeout=1)
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if code != 0:
            errors.seek(0)
            detail = errors.read().strip().splitlines()[-6:]
            raise ExternalFFmpegError(
                f"External FFmpeg failed during {stage}: " + (" ".join(detail) or f"exit {code}")
            )


def _scrub_paths(detail: str, paths: tuple[Path, ...]) -> str:
    for path in paths:
        detail = detail.replace(str(path), path.name)
    return _PATH_IN_TEXT.sub(lambda match: ntpath.basename(match.group()), detail)


class StreamingEncoderError(ExternalFFmpegError):
    """The frame pipe failed, after inference may already have produced frames."""

    def __init__(self, message: str, encoder: str, retryable: bool):
        super().__init__(message)
        self.encoder = encoder
        self.retryable = retryable


def _run_frame_pipe(
    ffmpeg: ExternalFFmpeg,
    arguments: list[str],
    frames,
    write_frames,
    *,
    encoder: str,
    cancel_event: threading.Event | None,
    paths: tuple[Path, ...],
    on_draining=None,
) -> None:
    """One pending frame plus the writer's active frame; never spool rendered pictures."""
    command = [
        ffmpeg.path,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        *arguments,
    ]
    pending: queue.Queue = queue.Queue(maxsize=1)
    slot = threading.Semaphore(1)
    done = object()
    stopped = threading.Event()
    writer_errors: list[BaseException] = []
    with tempfile.TemporaryFile(mode="w+t", encoding="utf-8", errors="replace") as errors:
        try:
            process = start_child(
                local_inputs_only(command),
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=errors,
                creationflags=_creation_flags(),
                env=native_environment(),
            )
        except OSError as error:
            detail = _scrub_paths(str(error), (*paths, Path(ffmpeg.path)))
            raise StreamingEncoderError(
                f"External FFmpeg failed during video export: {detail}", encoder, False
            ) from error
        assert process.stdin is not None

        def check_cancel():
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")

        def consume():
            while not stopped.is_set():
                try:
                    item = pending.get(timeout=0.1)
                except queue.Empty:
                    continue
                slot.release()
                if item is done:
                    return
                yield item
                item = None

        def write():
            try:
                write_frames(process.stdin, consume())
            except BaseException as error:
                writer_errors.append(error)
            finally:
                with suppress(OSError):
                    process.stdin.close()

        def watch():
            while not stopped.wait(0.1):
                if cancel_event is not None and cancel_event.is_set():
                    stop_child(process, grace=1)
                    return

        writer = threading.Thread(target=write, name="localsr-ffmpeg-writer", daemon=True)
        watcher = threading.Thread(target=watch, name="localsr-ffmpeg-cancel", daemon=True)

        writer.start()
        watcher.start()
        drained = False
        iterator = iter(frames)
        try:
            while True:
                check_cancel()
                if writer_errors or process.poll() is not None:
                    stopped.set()
                    break
                # Reserve the queue slot before requesting another restored frame.
                if not slot.acquire(timeout=0.1):
                    continue
                check_cancel()
                if writer_errors or process.poll() is not None:
                    stopped.set()
                    break
                item = next(iterator, done)
                pending.put_nowait(item)
                if item is done:
                    drained = True
                    if on_draining is not None:
                        on_draining()
                    break
                item = None
            writer.join()  # cancellation watcher will unblock a blocked stdin write
            code = process.wait()
            check_cancel()
            if code != 0 or writer_errors or not drained:
                errors.seek(0)
                detail = " ".join(errors.read().strip().splitlines()[-6:])
                detail = _scrub_paths(detail, (*paths, Path(ffmpeg.path)))
                if not detail and writer_errors and not isinstance(writer_errors[0], OSError):
                    raise writer_errors[0]
                # A restartable inference pipeline can retry a failed hardware export.
                # A non-replayable caller still receives the original stage error.
                retryable = (
                    _is_hardware(encoder)
                    and code != 0
                    and not any(
                        word in detail.lower()
                        for word in ("no space", "disk full", "permission denied", "disk quota")
                    )
                )
                raise StreamingEncoderError(
                    f"External FFmpeg failed during video export: {detail or f'exit {code}'}",
                    encoder,
                    retryable,
                )
        finally:
            stopped.set()
            stop_child(process, grace=1)
            writer.join()
            watcher.join()
            process.stdin.close()


def _run_with_fallbacks(
    ffmpeg: ExternalFFmpeg,
    attempts: list[list[str]],
    *,
    cancel_event: threading.Event | None,
    progress: Callable[[int], None] | None,
    stage: str,
    output: Path,
) -> int:
    """Run each argument list until one succeeds; return the successful attempt's index."""
    last_error: ExternalFFmpegError | None = None
    for index, arguments in enumerate(attempts):
        try:
            _run(ffmpeg, arguments, cancel_event=cancel_event, progress=progress, stage=stage)
            return index
        except ExternalFFmpegError as error:
            last_error = error
            try:
                output.unlink()
            except FileNotFoundError:
                pass
    assert last_error is not None
    raise last_error


@dataclass(frozen=True)
class SourcePlan:
    video_decodable: bool
    audio_needs_conversion: bool


def plan_source(path: str, container: str = "mkv", *, decode_audio: bool = False) -> SourcePlan:
    """Inspect which parts of a source LocalSR's bundled runtime can handle.

    A container LocalSR cannot even read (for example FLV) needs full conversion.
    When ``decode_audio`` is true, audio streams without a bundled decoder also
    require conversion because they cannot be stream-copied directly.
    """
    import av

    try:
        source = av.open(
            path, options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
        )
    except av.FFmpegError:
        if Path(path).is_file():
            return SourcePlan(False, True)
        raise
    with source:
        video = next((stream for stream in source.streams if stream.type == "video"), None)
        if video is None:
            from .video_io import no_video_stream_message

            raise ValueError(no_video_stream_message(path, source))
        audio_help = any(
            not audio_stream_usable(stream, None if decode_audio else container)
            for stream in source.streams
            if stream.type == "audio"
        )
        return SourcePlan(video_stream_decodable(video), audio_help)


def _container_hdr_setparams(source: str) -> str:
    """Return a setparams filter expression when the container carries HDR tags that a decoder
    (such as ProRes in QuickTime MOV) can overwrite with unspecified during FFV1 transcoding."""
    import av

    try:
        with av.open(
            source, options={"protocol_whitelist": "file", "max_pixels": str(MAX_INPUT_PIXELS)}
        ) as container:
            video = next((stream for stream in container.streams if stream.type == "video"), None)
            ctx = getattr(video, "codec_context", None) if video is not None else None
            if ctx is None:
                return ""
            transfer = int(getattr(ctx, "color_trc", 0) or 0)
            if transfer not in (16, 18):
                return ""
            primaries = int(getattr(ctx, "color_primaries", 0) or 0)
            matrix = int(getattr(ctx, "colorspace", 0) or 0)
            parts = [f"color_trc={'smpte2084' if transfer == 16 else 'arib-std-b67'}"]
            if primaries == 9:
                parts.append("color_primaries=bt2020")
            if matrix == 9:
                parts.append("colorspace=bt2020nc")
            return "setparams=" + ":".join(parts)
    except (av.FFmpegError, OSError):
        return ""


def _container_audio_copy_flags(path: Path, container: str, *, via_mkv: bool = False) -> list[bool]:
    import av

    from .media_codecs import native_player_audio_copy_supported, stream_copy_supported

    try:
        if not path.is_file():
            return []
        with av.open(str(path), options={"protocol_whitelist": "file"}) as source:
            return [
                (not via_mkv or stream_copy_supported(stream, "mkv"))
                and native_player_audio_copy_supported(stream, container)
                for stream in source.streams.audio
            ]
    except (av.FFmpegError, OSError):
        return []


def _container_audio_copyable(path: Path, container: str, *, via_mkv: bool = False) -> bool:
    flags = _container_audio_copy_flags(path, container, via_mkv=via_mkv)
    return bool(flags) and all(flags)


def _audio_codec_args(
    container: str,
    encoders: set[str] | frozenset[str],
    *,
    copy_flags: list[bool] | tuple[bool, ...] | None = None,
    copy_audio: bool = False,
) -> list[str]:
    """Build ``-c:a`` (or per-stream ``-c:a:<idx>``) codec arguments for ``container``."""
    if container not in {"mp4", "mov"}:
        return ["-c:a", "copy"]
    if copy_flags:
        if all(copy_flags):
            return ["-c:a", "copy"]
        if any(copy_flags):
            args: list[str] = []
            for idx, should_copy in enumerate(copy_flags):
                if should_copy or (container == "mp4" and "aac" not in encoders):
                    args.extend([f"-c:a:{idx}", "copy"])
                elif container == "mp4":
                    args.extend([f"-c:a:{idx}", "aac", f"-b:a:{idx}", "192k"])
                else:
                    args.extend([f"-c:a:{idx}", "pcm_s16le"])
            return args
    if copy_audio:
        return ["-c:a", "copy"]
    if container == "mp4":
        return ["-c:a", "aac", "-b:a", "192k"] if "aac" in encoders else ["-c:a", "copy"]
    return ["-c:a", "pcm_s16le"]


def _intermediate_audio_copyable(path: str, output_container: str) -> bool:
    return _container_audio_copyable(Path(path), output_container, via_mkv=True)


def _intermediate_arguments(
    source: str,
    destination: Path,
    *,
    video: bool,
    frames: int = 0,
    copy_audio: bool = False,
    audio_copy_flags: list[bool] | tuple[bool, ...] | None = None,
    include_audio: bool = True,
):
    base = ["-i", _file(source), "-map_metadata", "0", "-map_chapters", "-1", "-dn"]
    if video:
        hdr_filter = _container_hdr_setparams(source)
        base += [
            "-map",
            "0:v:0",
            *(["-vf", hdr_filter] if hdr_filter else []),
            "-c:v",
            "ffv1",
            "-level",
            "3",
            "-g",
            "1",
            "-fps_mode",
            "passthrough",
            "-enc_time_base:v",
            "demux",
        ]
    else:
        base += ["-vn"]
    if frames:
        return [*base, "-frames:v", str(frames), "-an", "-sn", "-f", "matroska", _file(destination)]
    tail = ["-copyts", "-f", "matroska", _file(destination)]
    if not include_audio:
        return [[*base, "-an", "-sn", *tail]]
    if audio_copy_flags and any(audio_copy_flags) and not all(audio_copy_flags):
        mixed = [
            arg
            for idx, should_copy in enumerate(audio_copy_flags)
            for arg in (f"-c:a:{idx}", "copy" if should_copy else "flac")
        ]
        codec_attempts = [mixed, ["-c:a", "flac"]]
    elif copy_audio or (audio_copy_flags and all(audio_copy_flags)):
        codec_attempts = [["-c:a", "copy"], ["-c:a", "flac"]]
    else:
        codec_attempts = [["-c:a", "flac"]]
    return [
        [*base, "-map", "0:a?", *audio_args, *subtitles, *tail]
        for audio_args in codec_attempts
        for subtitles in (["-map", "0:s?", "-c:s", "copy"], ["-sn"])
    ]


def ensure_free_space(directory: str | Path, required_bytes: int, purpose: str) -> None:
    free = available_bytes(directory)
    if free < required_bytes:
        raise ExternalFFmpegError(
            f"Not enough free disk space for {purpose}: about {required_bytes / 1e9:.1f} GB "
            f"is needed in {directory}, {free / 1e9:.1f} GB is available."
        )


def lossless_size_estimate(width: int, height: int, frames: int, *, ten_bit: bool = False) -> int:
    """Conservative FFV1 size estimate: about 60% of raw 4:2:0 samples."""
    bytes_per_pixel = 1.5 * (2 if ten_bit else 1)
    return int(max(1, width) * max(1, height) * max(1, frames) * bytes_per_pixel * 0.6)


@contextmanager
def decodable_source(
    path: str,
    *,
    ffmpeg: ExternalFFmpeg | None,
    temporary_directory: str | None = None,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int], None] | None = None,
    output_container: str = "mkv",
    on_convert: Callable[[], None] | None = None,
    decode_audio: bool = False,
    time_window: tuple[float, float] | None = None,
    include_audio: bool = True,
) -> Iterator[tuple[str, str]]:
    """Yield ``(frame_source, audio_source)`` paths that the bundled runtime can read.

    The original file is used whenever possible. Otherwise the user's FFmpeg
    creates an FFV1 intermediate with copied or FLAC audio that is deleted afterwards.
    """
    plan = plan_source(
        path, output_container, decode_audio=decode_audio if include_audio else False
    )
    if plan.video_decodable and (not include_audio or not plan.audio_needs_conversion):
        yield path, path
        return
    if ffmpeg is None:
        if not plan.video_decodable:
            raise UndecodableVideoError(UNDECODABLE_VIDEO_MESSAGE)
        # Keep the enhanced video; the remux step reports the omitted track.
        yield path, path
        return
    if on_convert is not None:
        on_convert()
    directory = tempfile.mkdtemp(prefix="localsr-external-", dir=temporary_directory)
    try:
        intermediate = Path(directory) / "source.mkv"
        if not plan.video_decodable:
            # Undecodable streams expose no dimensions; FFmpeg itself reports
            # an exhausted disk. Refuse obviously insufficient space up front.
            required_space = (
                100_000_000 if (time_window is not None and not include_audio) else 2_000_000_000
            )
            ensure_free_space(directory, required_space, "a lossless copy of the source video")
        copy_audio = (
            include_audio
            and not decode_audio
            and _intermediate_audio_copyable(path, output_container)
        )
        audio_copy_flags = (
            None
            if not include_audio or copy_audio or decode_audio
            else _container_audio_copy_flags(Path(path), output_container, via_mkv=True)
        )
        attempts = _intermediate_arguments(
            path,
            intermediate,
            video=not plan.video_decodable,
            copy_audio=copy_audio,
            audio_copy_flags=audio_copy_flags,
            include_audio=include_audio,
        )
        if time_window is not None:
            start, length = time_window
            container_start = _container_start_seconds(path, ffmpeg=ffmpeg)
            # FFmpeg's input -ss is relative to the container start_time; -copyts
            # retains the original presentation timestamps in the intermediate.
            attempts = [
                [
                    "-ss",
                    str(max(0.0, start - container_start - 0.002)),
                    "-t",
                    str(length + 0.004),
                    *args,
                ]
                for args in attempts
            ]
        _run_with_fallbacks(
            ffmpeg,
            attempts,
            cancel_event=cancel_event,
            progress=progress,
            stage="source conversion",
            output=intermediate,
        )
        if plan.video_decodable:
            yield path, str(intermediate)
        else:
            yield str(intermediate), str(intermediate)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


@contextmanager
def first_frame_source(
    path: str,
    *,
    ffmpeg: ExternalFFmpeg,
    temporary_directory: str | None = None,
    frames: int = 1,
    cancel_event: threading.Event | None = None,
) -> Iterator[str]:
    """Create a lossless intermediate of the first ``frames`` frames (no sound) for probing
    or checking an undecodable video."""
    directory = tempfile.mkdtemp(prefix="localsr-probe-", dir=temporary_directory)
    try:
        intermediate = Path(directory) / "frame.mkv"
        _run(
            ffmpeg,
            _intermediate_arguments(path, intermediate, video=True, frames=frames),
            cancel_event=cancel_event,
            stage="video probe",
        )
        yield str(intermediate)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


_DURATION = re.compile(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)")
_START = re.compile(r"start:\s*(-?\d+(?:\.\d+)?)")
_FPS = re.compile(r"(\d+(?:\.\d+)?) fps")


def _container_start_seconds(path: str, *, ffmpeg: ExternalFFmpeg | None = None) -> float:
    """Read the container's ``start_time`` in seconds so input ``-ss`` lands on ``start``."""
    try:
        import av

        av_err = getattr(av, "FFmpegError", None) or getattr(av, "AVError", OSError)
        try:
            with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
                if container.start_time is not None:
                    return float(container.start_time) / 1_000_000.0
                for stream in container.streams:
                    if (
                        stream.type == "video"
                        and stream.start_time is not None
                        and stream.time_base is not None
                    ):
                        return float(stream.start_time * stream.time_base)
                return 0.0
        except (av_err, OSError, ValueError):
            pass
    except ImportError:
        pass
    if ffmpeg is not None:
        result = subprocess.run(
            local_inputs_only([ffmpeg.path, "-hide_banner", "-i", _file(path)]),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=_creation_flags(),
            env=native_environment(),
        )
        found = _START.search(result.stderr)
        if found:
            return float(found.group(1))
    return 0.0


def external_timing(ffmpeg: ExternalFFmpeg, path: str) -> tuple[float, float]:
    """Read ``(fps, duration_seconds)`` from FFmpeg's input summary."""
    result = subprocess.run(
        local_inputs_only([ffmpeg.path, "-hide_banner", "-i", _file(path)]),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=_creation_flags(),
        env=native_environment(),
    )
    duration = _DURATION.search(result.stderr)
    fps = _FPS.search(result.stderr)
    seconds = (
        int(duration.group(1)) * 3600 + int(duration.group(2)) * 60 + float(duration.group(3))
        if duration
        else 0.0
    )
    return (float(fps.group(1)) if fps else 0.0), seconds


def external_has_audio(ffmpeg: ExternalFFmpeg, path: str) -> bool:
    """Whether FFmpeg's input summary lists an audio stream."""
    result = subprocess.run(
        local_inputs_only([ffmpeg.path, "-hide_banner", "-i", _file(path)]),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=30,
        creationflags=_creation_flags(),
        env=native_environment(),
    )
    return bool(re.search(r"Stream #.*: Audio:", result.stderr))


_HDR_COLOR = {
    "HLG": ("bt2020", "arib-std-b67", "bt2020nc"),
    "PQ": ("bt2020", "smpte2084", "bt2020nc"),
}


def _sdr_color_tags(source: Path, width: int, height: int) -> tuple[str, str, str, str]:
    """Read SDR colour tags from the FFV1 master, defaulting untagged HD to BT.709."""
    import av

    from .video_io import resolve_sdr_color

    primaries = transfer = matrix = 2
    color_range = 0
    pix_fmt = ""
    w, h = int(width), int(height)
    try:
        with av.open(str(source), options={"protocol_whitelist": "file"}) as container:
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is not None:
                ctx = stream.codec_context
                primaries = int(getattr(ctx, "color_primaries", 2) or 2)
                transfer = int(getattr(ctx, "color_trc", 2) or 2)
                matrix = int(getattr(ctx, "colorspace", 2) or 2)
                color_range = int(getattr(ctx, "color_range", 0) or 0)
                pix_fmt = str(getattr(ctx, "pix_fmt", "") or "")
                w = w or int(stream.width or 0)
                h = h or int(stream.height or 0)
    except Exception:
        pass
    return resolve_sdr_color(
        primaries, transfer, matrix, color_range, width=w, height=h, pix_fmt=pix_fmt
    ).ffmpeg_names()


def _probe_video_dimensions(source: Path) -> tuple[int, int]:
    """Return ``(width, height)`` of ``source``'s first video stream, or ``(0, 0)``."""
    if not source.is_file():
        return 0, 0
    import av

    try:
        with av.open(str(source), options={"protocol_whitelist": "file"}) as probed:
            stream = next((s for s in probed.streams if s.type == "video"), None)
            if stream is not None:
                return int(stream.width or 0), int(stream.height or 0)
    except (av.FFmpegError, OSError):
        pass
    return 0, 0


def _emit_note(
    note: str,
    note_callback: Callable[[str], None] | None,
    warning_callback: Callable[[str], None] | None,
) -> None:
    if note_callback is not None:
        note_callback(note)
    if warning_callback is not None:
        warning_callback(note)


# FFmpeg chooses its default device independently of the model's inference device. The
# visibility settings are part of that choice, and a replaced binary gets a fresh probe.
_hardware_verdicts: dict[tuple, str | None] = {}
_hardware_lock = threading.Lock()


def _hardware_key(ffmpeg: ExternalFFmpeg, encoder: str, main10: bool) -> tuple:
    executable = os.path.realpath(ffmpeg.path)
    try:
        stat = os.stat(executable)
        identity = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        identity = ()
    return (
        executable,
        ffmpeg.version,
        identity,
        encoder,
        main10,
        os.environ.get("CUDA_VISIBLE_DEVICES"),
        os.environ.get("HIP_VISIBLE_DEVICES"),
        os.environ.get("ONEAPI_DEVICE_SELECTOR"),
    )


def _is_hardware(encoder: str) -> bool:
    return encoder not in {"libx264", "libx265", "prores_ks"}


def _quality_args(encoder: str, crf: int) -> list[str]:
    quality = max(0, min(51, int(crf)))
    qp = str(quality)
    if encoder in {"libx264", "libx265"}:
        return ["-crf", qp, "-preset", "medium"]
    if encoder.endswith("_nvenc"):
        return ["-rc", "vbr", "-cq", str(max(1, quality)), "-b:v", "0", "-preset", "p5"]
    if encoder.endswith("_qsv"):
        return ["-global_quality", str(max(1, quality))]
    if encoder.endswith("_amf"):
        return ["-rc", "cqp", "-qp_i", qp, "-qp_p", qp]
    percent = str(round(100 - quality * 90 / 51))
    if encoder.endswith("_videotoolbox"):
        return ["-q:v", percent, "-allow_sw", "0"]
    if encoder.endswith("_mf"):
        return ["-rate_control", "quality", "-quality", percent, "-hw_encoding", "1"]
    return []


def _bitrate_args(encoder: str, crf: int, width: int, height: int, fps: float) -> list[str]:
    # Only used when the driver's constant-quality mode failed its probe. A six-CRF
    # increase halves the target instead of giving every quality setting the same bitrate.
    quality = max(0, min(51, int(crf)))
    bitrate = max(100_000, int(width * height * max(1.0, fps) * 0.12 * 2 ** ((18 - quality) / 6)))
    hardware = ["-allow_sw", "0"] if encoder.endswith("_videotoolbox") else ["-hw_encoding", "1"]
    return ["-b:v", str(bitrate), *hardware]


def _probe_hardware_encoder(ffmpeg: ExternalFFmpeg, encoder: str, main10: bool) -> str | None:
    # Turing and newer NVENC devices can require a width of at least 145 pixels.
    size = 256 if encoder.endswith("_nvenc") else 128
    pixel_format = _HEVC_10BIT_PIX_FMT.get(encoder, "p010le") if main10 else "yuv420p"
    command = [
        ffmpeg.path,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-f",
        "rawvideo",
        "-pixel_format",
        pixel_format,
        "-video_size",
        f"{size}x{size}",
        "-framerate",
        "25",
        "-i",
        "pipe:0",
        "-frames:v",
        "2",
        "-an",
        "-c:v",
        encoder,
    ]
    tail = [
        "-pix_fmt",
        pixel_format,
        *(["-profile:v", "main10"] if main10 else []),
        "-f",
        encoder.split("_")[0],
        "pipe:1",
    ]
    modes = [("quality", _quality_args(encoder, 18))]
    if encoder.endswith(("_videotoolbox", "_mf")):
        modes.append(("bitrate", _bitrate_args(encoder, 18, size, size, 25)))
    for mode, quality_args in modes:
        try:
            result = subprocess.run(
                local_inputs_only([*command, *quality_args, *tail]),
                input=bytes(size * size * (6 if main10 else 3)),
                capture_output=True,
                timeout=15,
                creationflags=_creation_flags(),
                env=native_environment(),
            )
            if result.returncode == 0 and result.stdout:
                return mode
        except (OSError, subprocess.SubprocessError):
            return None
    return None


def _encoder_works(ffmpeg: ExternalFFmpeg, encoder: str, main10: bool) -> bool:
    if not _is_hardware(encoder):
        return True
    key = _hardware_key(ffmpeg, encoder, main10)
    with _hardware_lock:
        if key not in _hardware_verdicts:
            _hardware_verdicts[key] = _probe_hardware_encoder(ffmpeg, encoder, main10)
        return bool(_hardware_verdicts[key])


def _encoder_plans(
    ffmpeg, video_codec, hdr_format, video_bit_depth, hdr_metadata, crf, *, size=None
):
    main10 = bool(hdr_format) or (video_codec == "hevc" and video_bit_depth == 10)
    candidates = ffmpeg.encoder_candidates(
        video_codec, hdr=bool(hdr_format), video_bit_depth=video_bit_depth
    )
    if not candidates:
        ffmpeg.encoder_for(video_codec, hdr=bool(hdr_format), video_bit_depth=video_bit_depth)
    software = "libx264" if video_codec == "h264" else "libx265"
    if software in candidates and (
        crf <= 0 or (hdr_metadata is not None and hdr_metadata.x265_params())
    ):
        # Lossless CRF 0 and HDR10 static mastering metadata need the software encoder.
        return (software,)
    if size is not None and software in candidates and min(size) > 0:
        # A successful device probe at its minimum size cannot establish that a
        # smaller export works. Keep the software option for those small pictures.
        def fits(name):
            if name.endswith("_nvenc"):
                minimum = 146 if video_codec == "h264" else 130
            elif name.endswith("_videotoolbox"):
                minimum = 64
            else:
                minimum = 128
            return not _is_hardware(name) or min(size) >= minimum

        candidates = tuple(name for name in candidates if fits(name))
    working = tuple(name for name in candidates if _encoder_works(ffmpeg, name, main10))
    return working or candidates


_HARDWARE_FALLBACK_NOTE = (
    "Trying another video encoder because the hardware encoder is unavailable."
)


def _video_encode_args(
    *,
    encoder: str,
    video_codec: str,
    container: str,
    crf: int,
    hdr_format: str,
    video_bit_depth: int,
    source: Path,
    width: int,
    height: int,
    fps: float,
    hdr_metadata,
    pad_size: tuple[int, int] | None,
    sdr_tags: tuple[str, str, str, str] | None = None,
    bitrate_only: bool = False,
    hevc_tag: str = "hvc1",
) -> list[str]:
    video = ["-map", "0:v:0"]
    if pad_size is not None:
        video += ["-vf", f"pad={pad_size[0]}:{pad_size[1]}:0:0:color=black"]
    video += ["-c:v", encoder]
    if bitrate_only:
        encoded_w, encoded_h = pad_size or (width, height)
        video += _bitrate_args(encoder, crf, encoded_w, encoded_h, fps)
    else:
        video += _quality_args(encoder, crf)
    if hdr_format or (video_codec == "hevc" and video_bit_depth == 10):
        primaries, transfer, matrix = _HDR_COLOR[hdr_format] if hdr_format else ("bt709",) * 3
        pix_fmt = _HEVC_10BIT_PIX_FMT.get(encoder, "p010le")
        video += [
            "-pix_fmt",
            pix_fmt,
            "-profile:v",
            "main10",
            "-color_primaries",
            primaries,
            "-color_trc",
            transfer,
            "-colorspace",
            matrix,
            "-color_range",
            "tv",
        ]
        if encoder == "libx265":
            static = [] if hdr_metadata is None else hdr_metadata.x265_params()
            video += [
                "-x265-params",
                ":".join(
                    [
                        "log-level=error:repeat-headers=1",
                        f"colorprim={primaries}:transfer={transfer}:colormatrix={matrix}",
                        *static,
                    ]
                ),
            ]
    elif encoder == "prores_ks":
        video += [
            "-pix_fmt",
            "yuv422p10le",
            "-profile:v",
            "hq",
            "-color_primaries",
            "bt709",
            "-color_trc",
            "bt709",
            "-colorspace",
            "bt709",
            "-color_range",
            "tv",
        ]
    else:
        primaries, transfer, matrix, color_range = sdr_tags or _sdr_color_tags(
            source, width, height
        )
        video += [
            "-pix_fmt",
            "yuv420p",
            "-color_primaries",
            primaries,
            "-color_trc",
            transfer,
            "-colorspace",
            matrix,
            "-color_range",
            color_range,
        ]
        if encoder == "libx265":
            video += ["-x265-params", "log-level=error"]
    if container in {"mp4", "mov"} and video_codec == "hevc":
        video += ["-tag:v", hevc_tag]
    return video


def stream_output(
    ffmpeg,
    destination,
    frames,
    write_frames,
    *,
    video_codec,
    container,
    crf,
    width,
    height,
    fps,
    sdr_tags,
    cancel_event,
    hdr_format="",
    hdr_metadata=None,
    video_bit_depth=8,
    note_callback=None,
    warning_callback=None,
    on_draining=None,
    hevc_tag="hvc1",
    copy_audio: bool = False,
    audio_copy_flags: list[bool] | tuple[bool, ...] | None = None,
):
    """Encode the timestamped raw Matroska or high-depth NUT input. ``hevc_tag``
    ``hev1`` keeps the parameter sets in the MP4/MOV samples, as Matroska keeps them."""
    high_depth = bool(hdr_format) or video_bit_depth == 10 or video_codec == "prores_hq"
    candidates = _encoder_plans(
        ffmpeg, video_codec, hdr_format, video_bit_depth, hdr_metadata, crf, size=(width, height)
    )
    # Builds list hardware encoders whether or not the GPU exists. One the probe ruled out
    # is no fallback: the note is for a probed encoder that failed while exporting, which
    # the restarted pipeline reports.
    encoder = candidates[0]
    video = _video_encode_args(
        encoder=encoder,
        video_codec=video_codec,
        container=container,
        crf=crf,
        hdr_format=hdr_format,
        video_bit_depth=video_bit_depth,
        source=destination,
        width=width,
        height=height,
        fps=fps,
        hdr_metadata=hdr_metadata,
        pad_size=None,
        sdr_tags=sdr_tags,
        bitrate_only=_hardware_verdicts.get(
            _hardware_key(ffmpeg, encoder, bool(hdr_format) or video_bit_depth == 10)
        )
        == "bitrate",
        hevc_tag=hevc_tag,
    )
    if hdr_format:
        sdr_tags = (*_HDR_COLOR[hdr_format], "tv")
    quicktime = container in {"mp4", "mov"}
    audio = _audio_codec_args(
        container, ffmpeg.encoders, copy_flags=audio_copy_flags, copy_audio=copy_audio
    )
    subtitles = ["-c:s", "mov_text" if quicktime else "copy"]
    muxer = ["-f", container, "-movflags", "+faststart"] if quicktime else ["-f", "matroska"]
    try:
        _run_frame_pipe(
            ffmpeg,
            [
                "-f",
                "nut" if high_depth else "matroska",
                "-i",
                "pipe:0",
                "-vf",
                f"setparams=range={sdr_tags[3]}:color_primaries={sdr_tags[0]}:"
                f"color_trc={sdr_tags[1]}:colorspace={sdr_tags[2]}",
                *video,
                "-fps_mode",
                "passthrough",
                "-enc_time_base:v",
                "1/1000" if high_depth else "demux",
                "-map",
                "0:a?",
                *audio,
                "-map",
                "0:s?",
                *subtitles,
                *muxer,
                _file(destination),
            ],
            frames,
            write_frames,
            encoder=encoder,
            cancel_event=cancel_event,
            paths=(destination,),
            on_draining=on_draining,
        )
    except StreamingEncoderError as error:
        error.retryable = error.retryable and len(candidates) > 1
        raise


def finalize_content_light(
    ffmpeg,
    encoded: Path,
    destination: Path,
    levels: tuple[int, int] | None,
    *,
    container: str,
    temporary_directory: str | None,
    cancel_event,
) -> None:
    """Write the MaxCLL/MaxFALL measured while rendering into a libx265 MP4/MOV encode
    that started with the placeholder, and copy it into ``container`` (Matroska from a
    MOV whose samples keep their parameter sets). ``encoded`` is removed once its
    rewritten copy exists, so at most two copies are on disk."""
    from .late_light import LateLightError, rewrite_x265_light
    from .output_publish import owned_temporary

    quicktime = container in {"mp4", "mov"}
    rewritten = owned_temporary(temporary_directory or Path(destination).parent, "light")
    try:
        try:
            rewrite_x265_light(
                Path(encoded),
                rewritten,
                levels,
                quicktime_format="mp4" if container == "mp4" else "mov",
                cancel_event=cancel_event,
            )
        except LateLightError as error:
            raise ExternalFFmpegError(
                f"Could not write the measured HDR light levels: {error}"
            ) from error
        Path(encoded).unlink(missing_ok=True)
        # The movie time scale an encoder's MP4/MOV gets; Matroska gets the encoder's
        # own stream flags and tags, not the MOV's.
        muxer = (
            ["-tag:v", "hvc1", "-f", container, "-movie_timescale", "1000"]
            + ["-movflags", "+faststart"]
            if quicktime
            else [
                "-disposition:v:0",
                "0",
                "-metadata:s:v:0",
                "handler_name=",
                "-metadata:s:v:0",
                "vendor_id=",
                "-f",
                "matroska",
            ]
        )
        try:
            _run(
                ffmpeg,
                [
                    "-copyts",
                    "-i",
                    _file(rewritten),
                    "-map",
                    "0:v",
                    "-c",
                    "copy",
                    *muxer,
                    _file(destination),
                ],
                cancel_event=cancel_event,
                stage="HDR metadata",
            )
        except ExternalFFmpegError as error:
            raise ExternalFFmpegError(
                _scrub_paths(str(error), (rewritten, destination, Path(ffmpeg.path)))
            ) from error
    finally:
        rewritten.unlink(missing_ok=True)


def mux_streamed_auxiliary(
    ffmpeg,
    video,
    auxiliary,
    destination,
    *,
    container,
    cancel_event,
    note_callback=None,
    warning_callback=None,
    reencode_audio: bool = False,
):
    """Attach the Matroska soundtrack/captions to the already compressed NUT-fed video."""
    quicktime = container in {"mp4", "mov"}
    aac = ["-c:a", "aac", "-b:a", "192k"]
    copy = ["-c:a", "copy"]
    preferred, fallback = (aac, copy) if container == "mp4" else (copy, aac)
    if container == "mov":
        preferred, fallback = ["-c:a", "pcm_s16le"], copy
    if container == "mp4" and "aac" not in ffmpeg.encoders:
        preferred, fallback = copy, aac
    if container in {"mp4", "mov"} and not reencode_audio:
        copy_flags = _container_audio_copy_flags(Path(auxiliary), container)
        if any(copy_flags):
            preferred = _audio_codec_args(container, ffmpeg.encoders, copy_flags=copy_flags)
            fallback = aac if container == "mp4" else ["-c:a", "pcm_s16le"]
    muxer = ["-f", container, "-movflags", "+faststart"] if quicktime else ["-f", "matroska"]
    head = [
        "-copyts",
        "-i",
        _file(video),
        "-i",
        _file(auxiliary),
        "-map",
        "0:v",
        "-map",
        "1:a?",
        "-c:v",
        "copy",
    ]
    captions = ["-map", "1:s?", "-c:s", "mov_text" if quicktime else "copy"]
    tail = [*muxer, _file(destination)]
    try:
        chosen = _run_with_fallbacks(
            ffmpeg,
            [
                [*head, *audio, *subtitles, *tail]
                for subtitles in (captions, ["-sn"])
                for audio in (preferred, fallback)
            ],
            cancel_event=cancel_event,
            progress=None,
            stage="audio/subtitle remux",
            output=destination,
        )
    except ExternalFFmpegError as error:
        raise ExternalFFmpegError(
            _scrub_paths(str(error), (video, auxiliary, destination, Path(ffmpeg.path)))
        ) from error
    if chosen >= 2:
        _emit_note(subtitle_omitted_note(container), note_callback, warning_callback)


def remux_subtitles(ffmpeg, source, subtitles, destination, *, container, cancel_event):
    """Copy the compressed streams; only the subtitle packets have been shortened."""
    muxer = (
        ["-f", container, "-movflags", "+faststart"]
        if container in {"mp4", "mov"}
        else ["-f", "matroska"]
    )
    try:
        _run(
            ffmpeg,
            [
                "-i",
                _file(source),
                "-i",
                _file(subtitles),
                "-map",
                "0:v",
                "-map",
                "0:a?",
                "-map",
                "1:s?",
                "-c",
                "copy",
                *muxer,
                _file(destination),
            ],
            cancel_event=cancel_event,
            stage="subtitle remux",
        )
    except ExternalFFmpegError as error:
        raise ExternalFFmpegError(
            _scrub_paths(str(error), (source, subtitles, destination, Path(ffmpeg.path)))
        ) from error


def transcode_output(
    ffmpeg: ExternalFFmpeg,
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
    note_callback: Callable[[str], None] | None = None,
    warning_callback: Callable[[str], None] | None = None,
    reencode_audio: bool = False,
) -> None:
    """Encode a LocalSR FFV1 master into H.264/HEVC with the user's FFmpeg.

    ``hdr_metadata`` (HDR10 static metadata) reaches x265; other encoders of the user's
    FFmpeg take only the colour tags from the command line.
    """
    # HDR export is always 10-bit HDR; ignore any stale stored 10-bit SDR setting.
    effective_bit_depth = 8 if hdr_format else video_bit_depth
    frame_w, frame_h = int(width), int(height)
    if (frame_w <= 0 or frame_h <= 0) and source.is_file():
        probed_w, probed_h = _probe_video_dimensions(source)
        frame_w = frame_w or probed_w
        frame_h = frame_h or probed_h

    effective_codec = video_codec
    pad_size: tuple[int, int] | None = None
    tiny_note: str | None = None
    # x265 3.5 refuses or aborts on frames smaller than one 64 px coding tree unit.
    if (
        video_codec == "hevc"
        and frame_w > 0
        and frame_h > 0
        and (frame_w < _HEVC_MIN_DIMENSION or frame_h < _HEVC_MIN_DIMENSION)
    ):
        can_fallback_h264 = (
            not hdr_format
            and effective_bit_depth == 8
            and container != "mov"
            and any(name in ffmpeg.encoders for name in _H264_ENCODERS)
        )
        if can_fallback_h264:
            effective_codec = "h264"
            tiny_note = (
                f"HEVC needs at least {_HEVC_MIN_DIMENSION}×{_HEVC_MIN_DIMENSION} pixels "
                f"(this video is {frame_w}×{frame_h}); saved as H.264 instead."
            )
        else:
            pad_size = (
                max(_HEVC_MIN_DIMENSION, frame_w),
                max(_HEVC_MIN_DIMENSION, frame_h),
            )
            tiny_note = (
                f"HEVC needs at least {_HEVC_MIN_DIMENSION}×{_HEVC_MIN_DIMENSION} pixels "
                f"(this video is {frame_w}×{frame_h}); padded to {pad_size[0]}×{pad_size[1]}."
            )

    main10 = bool(hdr_format) or (effective_codec == "hevc" and effective_bit_depth == 10)
    candidates = _encoder_plans(
        ffmpeg,
        effective_codec,
        hdr_format,
        effective_bit_depth,
        hdr_metadata,
        crf,
        size=pad_size or (frame_w, frame_h),
    )
    first_encoder = candidates[0]
    encoder_plans = [(name, effective_bit_depth, None) for name in candidates]
    if main10 and not hdr_format:
        encoder_plans.extend(
            (
                name,
                8,
                f"10-bit HEVC is not supported by {first_encoder} on this computer; "
                "saved as 8-bit HEVC instead.",
            )
            for name in _encoder_plans(
                ffmpeg, "hevc", "", 8, None, crf, size=pad_size or (frame_w, frame_h)
            )
        )

    quicktime = container in {"mp4", "mov"}
    muxer = ["-f", container, "-movflags", "+faststart"] if quicktime else ["-f", "matroska"]
    subtitles_copy = ["-map", "0:s?", "-c:s", "mov_text" if quicktime else "copy"]
    has_mapped_subtitles = False
    if quicktime and source.is_file():
        import av

        try:
            with av.open(str(source), options={"protocol_whitelist": "file"}) as probed:
                sub_streams = [stream for stream in probed.streams if stream.type == "subtitle"]
                if sub_streams:
                    text_subs = [stream for stream in sub_streams if subtitle_is_text(stream)]
                    other_subs = [stream for stream in sub_streams if not subtitle_is_text(stream)]
                    if other_subs:
                        note = subtitle_omitted_note(
                            container,
                            bitmap=any(subtitle_is_bitmap(stream) for stream in other_subs),
                        )
                        _emit_note(note, note_callback, warning_callback)
                    if text_subs:
                        subtitles_copy = [
                            arg for stream in text_subs for arg in ("-map", f"0:{stream.index}")
                        ] + ["-c:s", "mov_text"]
                        has_mapped_subtitles = True
                    else:
                        subtitles_copy = ["-sn"]
        except av.FFmpegError:
            pass
    audio = ["-map", "0:a?"]
    # The master carries lossless FLAC or copied audio. MP4 players expect AAC,
    # which the user's FFmpeg (not LocalSR) encodes; MKV keeps the audio as is.
    aac = ["-c:a", "aac", "-b:a", "192k"]
    preferred = aac if container == "mp4" else ["-c:a", "copy"]
    fallback = ["-c:a", "copy"] if container == "mp4" else aac
    if container == "mov":
        preferred, fallback = ["-c:a", "pcm_s16le"], ["-c:a", "copy"]

    if container in {"mp4", "mov"} and not reencode_audio:
        copy_flags = _container_audio_copy_flags(Path(source), container)
        if any(copy_flags):
            preferred = _audio_codec_args(container, ffmpeg.encoders, copy_flags=copy_flags)
            fallback = aac if container == "mp4" else ["-c:a", "pcm_s16le"]
    last_error: ExternalFFmpegError | None = None
    # Only a hardware encoder that failed while exporting is noted, not one the probe
    # ruled out: builds list nvenc, qsv, amf and mf whether or not the GPU exists.
    hardware_fallback = False
    for index, (encoder, plan_bit_depth, depth_note) in enumerate(encoder_plans):
        video = _video_encode_args(
            encoder=encoder,
            video_codec=effective_codec,
            container=container,
            crf=crf,
            hdr_format=hdr_format,
            video_bit_depth=plan_bit_depth,
            source=source,
            width=frame_w,
            height=frame_h,
            fps=fps,
            hdr_metadata=hdr_metadata,
            pad_size=pad_size,
            bitrate_only=_hardware_verdicts.get(
                _hardware_key(ffmpeg, encoder, bool(hdr_format) or plan_bit_depth == 10)
            )
            == "bitrate",
        )
        head = [
            "-i",
            _file(source),
            *video,
            "-fps_mode",
            "passthrough",
            "-enc_time_base:v",
            "demux",
        ]
        attempts = [
            [*head, *audio, *preferred, *subtitles_copy, *muxer, _file(destination)],
            [*head, *audio, *fallback, *subtitles_copy, *muxer, _file(destination)],
            [*head, *audio, *preferred, "-sn", *muxer, _file(destination)],
            [*head, *audio, *fallback, "-sn", *muxer, _file(destination)],
        ]
        try:
            chosen = _run_with_fallbacks(
                ffmpeg,
                attempts,
                cancel_event=cancel_event,
                progress=progress,
                stage=f"{effective_codec.upper()} export",
                output=destination,
            )
        except ExternalFFmpegError as error:
            last_error = error
            if (
                _is_hardware(encoder)
                and index + 1 < len(encoder_plans)
                and encoder_plans[index + 1][1] == plan_bit_depth
            ):
                hardware_fallback = True
            continue
        if tiny_note is not None:
            _emit_note(tiny_note, note_callback, warning_callback)
        if depth_note is not None:
            _emit_note(depth_note, note_callback, warning_callback)
        if hardware_fallback:
            _emit_note(_HARDWARE_FALLBACK_NOTE, note_callback, warning_callback)
        if chosen >= 2 and has_mapped_subtitles:
            _emit_note(subtitle_omitted_note(container), note_callback, warning_callback)
        return
    assert last_error is not None
    raise last_error


__all__ = [
    "ENVIRONMENT_VARIABLE",
    "EXTERNAL_FFMPEG_HINT",
    "ExternalFFmpeg",
    "ExternalFFmpegError",
    "SourcePlan",
    "check_ffmpeg",
    "check_main",
    "decodable_source",
    "discover_candidates",
    "ensure_free_space",
    "external_has_audio",
    "first_frame_source",
    "load_external_ffmpeg",
    "lossless_size_estimate",
    "plan_source",
    "transcode_output",
]
