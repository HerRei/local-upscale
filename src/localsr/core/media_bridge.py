"""Which program opens or writes the formats LocalSR's own runtime omits.

LocalSR bundles only royalty-free codecs. For H.264, HEVC, AAC and the other
patent-licensed formats it can use, in this order:

1. the codecs that ship with the operating system (macOS's AVFoundation and
   Windows's Media Foundation), reached through the ``localsr-media`` helper, and
2. an FFmpeg the user installed and selected.

Both hand frames through lossless FFV1/FLAC intermediates, so the pipeline
treats them alike; a video job reads the system codecs' frames as they are
decoded instead of waiting for a whole copy. A :class:`MediaBridge` holds
whichever are available and picks one per file and per export.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from . import external_ffmpeg as user_ffmpeg
from .external_ffmpeg import ExternalFFmpeg, ExternalFFmpegError, ensure_free_space, plan_source
from .image_formats import system_image_output_formats
from .media_codecs import (
    EXTERNAL_FFMPEG_HINT,
    EXTERNAL_OUTPUT_CODECS,
    SYSTEM_OUTPUT_CODECS,
    UNDECODABLE_VIDEO_MESSAGE,
    UndecodableVideoError,
    normalize_container,
    require_even_dimensions,
)
from .media_route import note_route
from .system_codecs import (
    WAV_LAYOUT_CHANNELS,
    SystemCodecs,
    SystemCodecsError,
    decoded_audio_languages,
    detect_system_codecs,
    downmix_note,
)

if TYPE_CHECKING:
    from .image_sequence import ImageSequence
    from .video_io import StreamedVideo

Provider = SystemCodecs | ExternalFFmpeg

MACOS_ONLY_MESSAGE = (
    "MOV and ProRes export use the codecs of macOS, which this computer does not have."
)


@dataclass(frozen=True)
class MediaBridge:
    system: SystemCodecs | None = None
    user: ExternalFFmpeg | None = None

    def source_provider(self, path: str, *, audio_only: bool = False) -> Provider | None:
        """The program that can decode this file: the system first, then the user's FFmpeg."""
        if self.system is not None and self.system.readable(path, audio_only=audio_only):
            return self.system
        return self.user

    def export_provider(
        self,
        video_codec: str,
        *,
        hdr: bool = False,
        container: str = "mp4",
        video_bit_depth: int = 8,
        size: tuple[int, int] | None = None,
        fps: float = 0.0,
        color: str = "",
    ) -> Provider:
        """The program that writes this export, or raise with the reason none can."""
        reasons: list[str] = []
        if self.system is not None:
            try:
                self.system.encoder_for(
                    video_codec,
                    hdr=hdr,
                    container=container,
                    **({"video_bit_depth": 10} if video_bit_depth == 10 else {}),
                )
                if (
                    getattr(self.system, "label", None) == "Windows"
                    or (getattr(self.system, "version", 1) >= 3 and video_codec in {"h264", "hevc"})
                ) and size is not None:
                    if not self.system.can_encode(
                        video_codec,
                        *size,
                        fps=fps,
                        color=color,
                        hdr=hdr,
                        video_bit_depth=video_bit_depth,
                    ):
                        raise SystemCodecsError(
                            f"{self.system.label} cannot encode {video_codec.upper()} at {size[0]}x{size[1]}. "
                            "Choose AV1 or select an FFmpeg you installed."
                        )
                elif (
                    size is not None
                    and video_codec in SYSTEM_OUTPUT_CODECS
                    and not self.system.can_encode(video_codec, *size, fps=fps, color=color)
                ):
                    raise SystemCodecsError(
                        f"This Mac cannot encode Apple ProRes at {size[0]}x{size[1]}. "
                        "Choose HEVC or H.264."
                    )
                return self.system
            except SystemCodecsError as error:
                reasons.append(str(error))
        # The user's FFmpeg also writes the high-bit-depth MOV delivery formats.
        if self.user is not None and (
            (
                self.system is not None
                and getattr(self.system, "label", None) == "Windows"
                and video_codec in {"h264", "hevc"}
            )
            or video_codec == "prores_hq"
            or (container == "mov" and video_codec == "hevc" and (hdr or video_bit_depth == 10))
            or (container != "mov" and video_codec not in SYSTEM_OUTPUT_CODECS)
        ):
            self.user.encoder_for(
                video_codec, hdr=hdr, **({"video_bit_depth": 10} if video_bit_depth == 10 else {})
            )
            return self.user
        if (
            self.system is None
            and (container == "mov" or video_codec in SYSTEM_OUTPUT_CODECS)
            and video_codec != "prores_hq"
            and not hdr
            and video_bit_depth != 10
        ):
            raise ExternalFFmpegError(MACOS_ONLY_MESSAGE)
        raise ExternalFFmpegError(reasons[0] if reasons else EXTERNAL_FFMPEG_HINT)

    def encoder_for(self, video_codec: str, *, hdr: bool = False, container: str = "mp4") -> str:
        provider = self.export_provider(video_codec, hdr=hdr, container=container)
        if isinstance(provider, SystemCodecs):
            return provider.encoder_for(video_codec, hdr=hdr, container=container)
        return provider.encoder_for(video_codec, hdr=hdr)

    def converter_label(self, path: str, *, audio_only: bool = False) -> str:
        """How to refer to the program that will convert ``path`` in a user-facing note."""
        provider = self.source_provider(path, audio_only=audio_only)
        if isinstance(provider, SystemCodecs):
            return provider.label
        if provider is not None:
            return "your FFmpeg"
        return ""


def as_bridge(value: MediaBridge | Provider | None) -> MediaBridge | None:
    if value is None or isinstance(value, MediaBridge):
        return value
    if isinstance(value, SystemCodecs):
        return MediaBridge(system=value)
    return MediaBridge(user=value)


_media_probe_started = False
_media_probe_lock = threading.Lock()


def start_media_probe() -> None:
    """Warm system-codec and external-FFmpeg probes in a daemon thread at worker startup.

    Both probes spawn short external subprocesses (which release the GIL), so running them
    early overlaps them with the host handshake and Torch import before capabilities_request.
    """
    global _media_probe_started
    with _media_probe_lock:
        if _media_probe_started:
            return
        _media_probe_started = True

    def _probe() -> None:
        try:
            detect_system_codecs()
        except Exception:  # noqa: BLE001 - capability report will retry on demand
            pass
        try:
            implicit_user_ffmpeg()
        except Exception:  # noqa: BLE001 - capability report will retry on demand
            pass

    threading.Thread(target=_probe, name="media-probe", daemon=True).start()


def implicit_user_ffmpeg(*, refresh: bool = False) -> ExternalFFmpeg | None:
    """Implicit FFmpeg execution is disabled; candidates are suggested without running them."""
    _ = refresh
    return None


def automatic_video_codec(
    bridge: MediaBridge | None, container: str, hdr_mode: str, video_bit_depth: int = 8
) -> str:
    """The fastest export this computer offers for the "Automatic" video format.

    The system's hardware HEVC encoder (macOS, MP4/MOV, SDR) receives frames as
    they are restored; everywhere else LocalSR's own AV1 encoder is used.

    Windows only picks a system codec it can also decode: many GPU drivers bring an HEVC
    encoder, but HEVC decoding needs the paid HEVC Video Extensions, and without them
    LocalSR could not preview, compare or reopen its own export, and WebView2 could not play
    it (lane 464, P5c-1). There Automatic takes HEVC only with a HEVC decoder, then H.264.
    """
    system = bridge.system if bridge is not None else None
    if system is not None and hdr_mode != "preserve":
        windows = str(getattr(system, "label", "")).lower() == "windows"
        for codec in ("hevc", "h264") if windows else ("hevc",):
            if windows and codec not in system.decoders:
                continue
            try:
                system.encoder_for(
                    codec,
                    container=container,
                    **({"video_bit_depth": 10} if video_bit_depth == 10 else {}),
                )
            except SystemCodecsError:
                continue
            return codec
    # MOV holds only HEVC or ProRes, so AV1 would be refused there.
    return "hevc" if container == "mov" else "av1"


def load_media_bridge(user_path: str | None) -> MediaBridge | None:
    """The available converters: the system codecs, then the user's selected FFmpeg."""
    user = user_ffmpeg.load_external_ffmpeg(user_path)
    system = detect_system_codecs()
    if user is None and system is None:
        return None
    return MediaBridge(system=system, user=user)


def media_capabilities() -> dict:
    """What the desktop app needs to know about the formats LocalSR's runtime omits."""
    system = detect_system_codecs()
    return {
        "system_codecs": (
            {
                "label": system.label,
                "decode": list(system.decoders),
                "encode": [
                    codec
                    for codec in ("h264", "hevc", "prores", "prores_hq", "aac")
                    if system.can_encode(codec)
                ],
                "containers": ["mp4"] if system.label == "Windows" else ["mp4", "mov"],
            }
            if system is not None
            else None
        ),
        # The system encoders' formats (HEIC), then DNG, which LocalSR itself writes for RAW photos.
        "image_output": [*system_image_output_formats(), "dng"],
        "external_ffmpeg": {
            "detected": [],
            "candidates": user_ffmpeg.discover_candidates(),
        },
    }


def undecodable_message(bridge: MediaBridge | None) -> str:
    """Why a video cannot be opened, naming the codecs that were tried."""
    if bridge is not None and bridge.system is not None:
        if bridge.system.label == "Windows":
            return (
                "Windows could not decode this video. For HEVC videos, install the HEVC Video "
                "Extensions from the Microsoft Store, or select an FFmpeg you installed."
            )
        return (
            f"This video uses a format that neither LocalSR nor {bridge.system.label} can decode "
            "(for example WMV, DivX, FLV or H.263). " + EXTERNAL_FFMPEG_HINT
        )
    return UNDECODABLE_VIDEO_MESSAGE


def system_codecs_available() -> bool:
    return detect_system_codecs() is not None


def _validate_system_audio(provider: SystemCodecs, audio_source: str | Path) -> None:
    """Verify before inference that the system AAC encoder accepts every decodable track."""
    path = Path(audio_source)
    if not path.is_file():
        return
    import av

    from .media_codecs import stream_decodable

    try:
        with av.open(str(path), options={"protocol_whitelist": "file"}) as container:
            tracks = [
                (int(stream.rate or 48000), int(stream.codec_context.layout.nb_channels or 2))
                for stream in container.streams
                if stream.type == "audio" and stream_decodable(stream)
            ]
    except (av.AVError, OSError):
        return
    for rate, channels in tracks:
        # Surround the encoder cannot take goes to it with fewer channels (wav_layout).
        layout = provider.wav_layout(rate, channels)
        if not provider.can_encode_audio(rate, WAV_LAYOUT_CHANNELS[layout]):
            raise ValueError(
                f"{'Windows' if provider.label == 'Windows' else 'This Mac'} cannot encode the video's {rate} Hz audio as AAC. "
                "Choose AV1 under Output › Video format."
            )


def validate_export(
    ffmpeg: MediaBridge | Provider | None,
    video_codec: str,
    container: str,
    *,
    hdr: bool = False,
    size: tuple[int, int] | None = None,
    fps: float = 0.0,
    color: str = "",
    video_bit_depth: int = 8,
    audio_source: str | Path | None = None,
) -> None:
    """Fail before inference when nothing can write an H.264/HEVC, MOV or ProRes export."""
    container = normalize_container(container)
    system_only = container == "mov" or video_codec in SYSTEM_OUTPUT_CODECS
    if not system_only and video_codec not in EXTERNAL_OUTPUT_CODECS:
        return
    if size is not None:
        require_even_dimensions(video_codec, size[0], size[1])
    bridge = as_bridge(ffmpeg)
    if (
        system_only
        and (bridge is None or bridge.system is None)
        and video_codec != "prores_hq"
        and not hdr
        and video_bit_depth != 10
    ):
        raise ValueError(MACOS_ONLY_MESSAGE)
    if bridge is None:
        raise ValueError(
            f"{video_codec.upper()} export uses the FFmpeg installed on this computer, "
            "which is not selected. " + EXTERNAL_FFMPEG_HINT
        )
    try:
        provider = bridge.export_provider(
            video_codec,
            hdr=hdr,
            container=container,
            video_bit_depth=video_bit_depth,
            size=size,
            fps=fps,
            color=color,
        )
    except ExternalFFmpegError as error:
        raise ValueError(str(error)) from error
    if isinstance(provider, SystemCodecs) and audio_source is not None:
        _validate_system_audio(provider, audio_source)


def platform_label() -> str:
    return {"darwin": "macOS", "win32": "Windows"}.get(sys.platform, "Linux")


@contextmanager
def decodable_source(
    path: str | ImageSequence,
    *,
    ffmpeg: MediaBridge | Provider | None,
    temporary_directory: str | None = None,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int], None] | None = None,
    output_container: str = "mkv",
    on_convert: Callable[[], None] | None = None,
    decode_audio: bool = False,
    stream_video: bool = False,
    time_window: tuple[float, float] | None = None,
    include_audio: bool = True,
) -> Iterator[tuple[str | StreamedVideo | ImageSequence, str | None]]:
    """Yield ``(frame_source, audio_source)`` paths the bundled runtime can read.

    The original file is used whenever possible. Otherwise the system codecs or
    the user's FFmpeg write a lossless intermediate that is deleted afterwards.
    With ``stream_video``, video only the system codecs decode is not copied: the
    frame source is a :class:`StreamedVideo` that ``probe_video`` and
    ``decode_timed_frames`` read as the helper decodes it, and the audio source a
    lossless file of the soundtrack and the first frame.
    """
    image_sequence_mod = sys.modules.get("localsr.core.image_sequence")
    if image_sequence_mod is not None and isinstance(path, image_sequence_mod.ImageSequence):
        yield path, None
        return
    bridge = as_bridge(ffmpeg)
    plan = plan_source(
        path, output_container, decode_audio=decode_audio if include_audio else False
    )
    if plan.video_decodable and (not include_audio or not plan.audio_needs_conversion):
        yield path, path
        return
    provider = (
        bridge.source_provider(path, audio_only=plan.video_decodable)
        if bridge is not None
        else None
    )
    if provider is None:
        if not plan.video_decodable:
            raise UndecodableVideoError(undecodable_message(bridge))
        if decode_audio and plan.audio_needs_conversion:
            raise ExternalFFmpegError(
                "This video's audio uses a format LocalSR does not include, so Clean up audio "
                "needs macOS codecs or an installed FFmpeg. " + EXTERNAL_FFMPEG_HINT
            )
        # Keep the enhanced video; the remux step reports the omitted track.
        yield path, path
        return
    if isinstance(provider, ExternalFFmpeg):
        if not plan.video_decodable:
            note_route("convert", "your FFmpeg")
        with user_ffmpeg.decodable_source(
            path,
            ffmpeg=provider,
            temporary_directory=temporary_directory,
            cancel_event=cancel_event,
            progress=progress,
            output_container=output_container,
            on_convert=on_convert,
            decode_audio=decode_audio,
            time_window=time_window,
            include_audio=include_audio,
        ) as sources:
            yield sources
        return
    if on_convert is not None:
        on_convert()
    directory = tempfile.mkdtemp(prefix="localsr-media-", dir=temporary_directory)
    try:
        intermediate = Path(directory) / "source.mkv"
        if stream_video and time_window is None and not plan.video_decodable:
            reuse_original_audio = not include_audio or (
                not decode_audio
                and not plan.audio_needs_conversion
                and normalize_container(output_container) in {"mp4", "mov"}
            )
            yield (
                _streamed_source(
                    provider,
                    path,
                    intermediate,
                    cancel_event,
                    audio=not reuse_original_audio,
                ),
                str(path) if reuse_original_audio else str(intermediate),
            )
            return
        if not plan.video_decodable:
            required_space = (
                100_000_000 if (time_window is not None and not include_audio) else 2_000_000_000
            )
            ensure_free_space(directory, required_space, "a lossless copy of the source video")
            note_route("convert", provider.name)
        provider.convert_source(
            path,
            intermediate,
            video=not plan.video_decodable,
            cancel_event=cancel_event,
            progress=progress,
            **({"audio": False} if not include_audio else {}),
            **({"time_window": time_window} if time_window is not None else {}),
        )
        if plan.video_decodable:
            yield path, str(intermediate)
        else:
            yield str(intermediate), str(intermediate)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def _streamed_source(
    provider: SystemCodecs,
    path: str,
    reference: Path,
    cancel_event: threading.Event | None,
    *,
    audio: bool = True,
) -> StreamedVideo:
    """Write the first frame (and, when ``audio`` is true, the soundtrack) of ``path``
    losslessly; the remaining video frames are read straight from the helper later."""
    from dataclasses import replace

    from .video_io import StreamedVideo, probe_video

    info = provider.probe(path)
    duration_est = float(info.get("duration") or 0.0)
    raw_tracks = info.get("audio_tracks")
    tracks = (
        [t for t in raw_tracks if isinstance(t, dict)]
        if isinstance(raw_tracks, list)
        else ([info["audio"]] if isinstance(info.get("audio"), dict) else [])
    )
    pcm = (
        sum(
            duration_est
            * float(track.get("sample_rate") or 0)
            * min(int(track.get("channels") or 0), 8)
            * 2
            for track in tracks
        )
        if audio
        else 0.0
    )
    ensure_free_space(
        reference.parent, int(2 * pcm) + 100_000_000, "the soundtrack of the source video"
    )
    provider.convert_source(path, reference, frames=1, audio=audio, cancel_event=cancel_event)
    probe = probe_video(str(reference))
    # A full copy ends with its last frame or its soundtrack, whichever is later.
    video_end = float((info.get("video") or {}).get("duration") or 0.0)
    duration = max(probe.duration_seconds, video_end)
    frames = int(round(duration * probe.fps)) if probe.fps else 0
    return StreamedVideo(
        path=path,
        reference=str(reference),
        probe=replace(
            probe,
            frame_count=frames,
            duration_seconds=duration,
            frame_count_estimated=True,
            has_audio=probe.has_audio or bool(tracks),
        ),
        decoder=provider,
    )


@contextmanager
def first_frame_source(
    path: str,
    *,
    ffmpeg: MediaBridge | Provider,
    temporary_directory: str | None = None,
    frames: int = 1,
    cancel_event: threading.Event | None = None,
) -> Iterator[str]:
    """A lossless intermediate of the first ``frames`` frames, without sound, for probing
    or checking a video LocalSR cannot decode."""
    bridge = as_bridge(ffmpeg)
    provider = bridge.source_provider(path) if bridge is not None else None
    if provider is None:
        raise UndecodableVideoError(undecodable_message(bridge))
    if isinstance(provider, ExternalFFmpeg):
        with user_ffmpeg.first_frame_source(
            path,
            ffmpeg=provider,
            temporary_directory=temporary_directory,
            frames=frames,
            cancel_event=cancel_event,
        ) as frame_path:
            yield frame_path
        return
    directory = tempfile.mkdtemp(prefix="localsr-probe-", dir=temporary_directory)
    try:
        intermediate = Path(directory) / "frame.mkv"
        provider.convert_source(
            path, intermediate, frames=frames, audio=False, cancel_event=cancel_event
        )
        yield str(intermediate)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def external_timing(ffmpeg: MediaBridge | Provider, path: str) -> tuple[float, float]:
    """``(fps, duration_seconds)`` of a file LocalSR's runtime cannot read."""
    bridge = as_bridge(ffmpeg)
    provider = bridge.source_provider(path) if bridge is not None else None
    if provider is None:
        return 0.0, 0.0
    if isinstance(provider, ExternalFFmpeg):
        return user_ffmpeg.external_timing(provider, path)
    return provider.timing(path)


def external_has_audio(ffmpeg: MediaBridge | Provider, path: str) -> bool:
    """Whether a file LocalSR's runtime cannot read has an audio track."""
    bridge = as_bridge(ffmpeg)
    provider = bridge.source_provider(path) if bridge is not None else None
    if provider is None:
        return True
    if isinstance(provider, ExternalFFmpeg):
        return user_ffmpeg.external_has_audio(provider, path)
    try:
        return bool(provider.probe(path).get("audio"))
    except SystemCodecsError:
        return True


def transcode_output(
    ffmpeg: MediaBridge | Provider,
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
    reencode_audio: bool = False,
    note_callback: Callable[[str], None] | None = None,
    warning_callback: Callable[[str], None] | None = None,
) -> None:
    """Encode a LocalSR FFV1 master into H.264/HEVC with whichever program can."""
    bridge = as_bridge(ffmpeg)
    if bridge is None:
        raise ExternalFFmpegError(EXTERNAL_FFMPEG_HINT)
    provider = bridge.export_provider(
        video_codec,
        hdr=bool(hdr_format),
        container=container,
        video_bit_depth=video_bit_depth,
        size=(width, height),
        fps=fps,
    )
    note_route(
        "encode",
        f"{provider.name if isinstance(provider, SystemCodecs) else 'your FFmpeg'}, "
        f"{video_codec} from a lossless master",
    )
    if isinstance(provider, ExternalFFmpeg):
        user_ffmpeg.transcode_output(
            provider,
            source,
            destination,
            video_codec=video_codec,
            container=container,
            crf=crf,
            hdr_format=hdr_format,
            width=width,
            height=height,
            fps=fps,
            cancel_event=cancel_event,
            progress=progress,
            hdr_metadata=hdr_metadata,
            reencode_audio=reencode_audio,
            note_callback=note_callback,
            warning_callback=warning_callback,
            **({"video_bit_depth": video_bit_depth} if video_bit_depth != 8 else {}),
        )
        return
    import tempfile

    from .disk_space import disk_full_from
    from .media_codecs import normalize_container
    from .mp4_language import set_audio_languages
    from .video_io import (
        _all_native_player_audio_copyable,
        _copies_surround,
        _has_subtitle_streams,
        _helper_muxes_stream_audio,
        _mov_pcm_preserves_more_channels,
        _mux_soundtracks_with_stereo_fallback,
        _owned_output_temporary,
        _remove_system_sidecars,
        _remux_source_streams,
        written_seconds,
    )

    # The helper encodes the picture and any non-native sound; captions and compatible
    # native tracks (24-bit PCM in MOV, ALAC, E-AC-3, MP3, AAC, plus 7.1 PCM in MOV)
    # are remuxed without lossy downmix.
    source_path = Path(source)
    copy_all_sound = (not reencode_audio) and (
        _copies_surround(source_path, container)
        or _all_native_player_audio_copyable(source_path, container)
        or _mov_pcm_preserves_more_channels(source_path, provider, container)
    )
    mux_plan: list[tuple[set[int], set[int]]] = []
    mixed_sound = (
        not reencode_audio
        and not copy_all_sound
        and _helper_muxes_stream_audio(
            source_path, provider, container, reencode_audio=False, plan_out=mux_plan
        )
        and bool(mux_plan[0][0])
    )
    copy_sound = copy_all_sound or mixed_sound
    remux = copy_sound or _has_subtitle_streams(source_path)
    encoded = _owned_output_temporary(Path(destination), "picture") if remux else Path(destination)
    stereo_fallback_mux = False
    try:
        try:
            provider.transcode_output(
                source,
                encoded,
                video_codec=video_codec,
                container=container,
                crf=crf,
                hdr_format=hdr_format,
                width=width,
                height=height,
                fps=fps,
                cancel_event=cancel_event,
                progress=progress,
                hdr_metadata=hdr_metadata,
                **({"video_bit_depth": video_bit_depth} if video_bit_depth != 8 else {}),
                **({"soundtrack": False} if copy_sound else {}),
            )
        except SystemCodecsError as error:
            if (
                copy_sound
                or not getattr(provider, "muxes_soundtracks", False)
                or disk_full_from(error, encoded.parent) is not None
                or (cancel_event is not None and cancel_event.is_set())
                or downmix_note(source_path, None) is None
            ):
                raise
            stereo_fallback_mux = True
            if not remux:
                remux = True
                encoded = _owned_output_temporary(Path(destination), "picture")
            provider.transcode_output(
                source,
                encoded,
                video_codec=video_codec,
                container=container,
                crf=crf,
                hdr_format=hdr_format,
                width=width,
                height=height,
                fps=fps,
                cancel_event=cancel_event,
                progress=progress,
                hdr_metadata=hdr_metadata,
                soundtrack=False,
                **({"video_bit_depth": video_bit_depth} if video_bit_depth != 8 else {}),
            )
        if stereo_fallback_mux:
            video_seconds = written_seconds(str(encoded))
            with tempfile.TemporaryDirectory(
                prefix="localsr-media-", dir=Path(destination).parent
            ) as scratch:
                decoded_tracks = provider._master_audios_with_languages(
                    source_path,
                    Path(scratch) / "audio.wav",
                    cancel_event,
                    windows=provider.label == "Windows",
                    layout=lambda _rate, channels: "mono" if channels == 1 else "stereo",
                    max_seconds=video_seconds if video_seconds > 0 else None,
                )
                wavs = [path for _, path, _ in decoded_tracks]
                mux_languages = [language for _, _, language in decoded_tracks]
                if wavs:
                    sounded = Path(scratch) / f"sound{Path(destination).suffix}"
                    provider.mux_soundtracks(
                        encoded,
                        wavs,
                        sounded,
                        container=container,
                        cancel_event=cancel_event,
                    )
                    set_audio_languages(sounded, mux_languages)
                    if note_callback is not None and (note := downmix_note(source_path, None)):
                        note_callback(note)
                    os.replace(sounded, encoded)
            if not (
                _has_subtitle_streams(source_path)
                and _remux_source_streams(
                    encoded,
                    source_path,
                    Path(destination),
                    container_format=container,
                    include_source_audio=False,
                    cancel_event=cancel_event,
                    note_callback=note_callback,
                    warning_callback=warning_callback,
                )
            ):
                os.replace(encoded, destination)
            return
        if not copy_sound:
            set_audio_languages(encoded, decoded_audio_languages(source_path))
            if note_callback is not None and (note := downmix_note(source_path, provider)):
                note_callback(note)
        if mixed_sound:
            _, helper_indices = mux_plan[0]
            video_seconds = written_seconds(str(encoded))
            with tempfile.TemporaryDirectory(
                prefix="localsr-media-", dir=Path(destination).parent
            ) as scratch:
                aac_temp, replaced_map = _mux_soundtracks_with_stereo_fallback(
                    provider,
                    encoded,
                    source_path,
                    scratch=Path(scratch),
                    suffix=Path(destination).suffix,
                    container_format=container,
                    cancel_event=cancel_event,
                    note_callback=note_callback,
                    max_seconds=video_seconds if video_seconds > 0 else None,
                    stream_indices=helper_indices,
                )
                if not _remux_source_streams(
                    encoded,
                    source_path,
                    Path(destination),
                    container_format=container,
                    include_source_audio=True,
                    keep_priming=normalize_container(container) in {"mp4", "mov"},
                    replacement_audio=(aac_temp, replaced_map),
                    cancel_event=cancel_event,
                    note_callback=note_callback,
                    warning_callback=warning_callback,
                ):
                    os.replace(encoded, destination)
        elif remux and not _remux_source_streams(
            encoded,
            source_path,
            Path(destination),
            container_format=container,
            include_source_audio=copy_all_sound,
            keep_priming=normalize_container(container) in {"mp4", "mov"},
            cancel_event=cancel_event,
            note_callback=note_callback,
            warning_callback=warning_callback,
        ):
            os.replace(encoded, destination)
    finally:
        if remux:
            encoded.unlink(missing_ok=True)
            _remove_system_sidecars(encoded)


__all__ = [
    "MediaBridge",
    "Provider",
    "as_bridge",
    "decodable_source",
    "external_has_audio",
    "external_timing",
    "first_frame_source",
    "implicit_user_ffmpeg",
    "load_media_bridge",
    "media_capabilities",
    "platform_label",
    "system_codecs_available",
    "transcode_output",
    "undecodable_message",
    "validate_export",
]
