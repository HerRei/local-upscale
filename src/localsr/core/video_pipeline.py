"""Frame-by-frame video super-resolution pipeline.

This is the simple, flicker-prone pipeline: each frame is restored
independently using the existing image InferenceEngine. A future
VideoSRAdapter (RealBasicVSR/RVRT) will plug into the same loop and
replace the per-frame call with a multi-frame temporal call without
changing the decode/encode/cancel/progress plumbing here.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import closing
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import av
import numpy as np
import torch

from . import sleep_recovery
from .audio_denoise import cleaned_audio_source
from .deflicker import AnalysisFrame, deflicker_stream
from .disk_space import require_video_room
from .eta import RemainingTime
from .face_compositing import blend_tile_outputs, classify_tile
from .face_detection import FaceMask, detect_faces, face_mask_for_tile_core
from .frame_interpolation import ORDERS, InterpolationTarget
from .inference import InferenceEngine
from .media_codecs import av1_film_grain_level, validate_output
from .sdr_to_hdr import SdrToHdr
from .steps import STEPS_BY_ID, resolved_step_params
from .tiling import generate_tiles
from .video_chain import VideoChainContext, build_video_stages, is_nafnet_model, run_video_chain
from .video_chain import rgb_to_tensor as rgb_to_tensor
from .video_io import (
    ClipStageFallback,
    TimedVideoFrame,
    VideoStageError,
    _should_keep_partial,
    check_video_scan,
    count_video_frames,
    decode_timed_frames,
    encode_video,
    frame_rate_from_timestamps,
    is_partial_output,
    needs_lossless_master,
    probe_video,
    resolve_job_subtitles,
    selected_frame_count,
    validate_hdr_encoder,
    written_seconds,
)
from .video_normalization import (
    INVERSE_TELECINE_FILTERS,
    SCAN_MIN_DECIDED,
    Deinterlace,
    ScanCheck,
    inverse_telecine_available,
    is_film_rate,
)


def _prefetch(items, depth: int):
    """Run an iterator on a background thread, up to ``depth`` items ahead.

    Decoding, restoring and encoding then overlap instead of taking turns: the
    encoder and large array copies release the GIL while the next frame is
    restored on the Neural Engine or GPU. Items and the producer's exception
    arrive in order; closing the consumer stops the producer after its current
    item.
    """
    buffer: queue.Queue = queue.Queue(maxsize=depth)
    stopped = threading.Event()
    finished = object()

    def offer(entry) -> bool:
        while not stopped.is_set():
            try:
                buffer.put(entry, timeout=0.1)
                return True
            except queue.Full:
                continue
        return False

    def produce() -> None:
        try:
            for item in items:
                entry = (item, None)
                item = None
                if not offer(entry):
                    return
                entry = None
            offer((finished, None))
        except BaseException as error:  # noqa: BLE001 - re-raised by the consumer
            offer((finished, error))

    worker = threading.Thread(target=produce, name="localsr-video-prefetch", daemon=True)
    worker.start()
    try:
        while True:
            item, error = buffer.get()
            if item is finished:
                if error is not None:
                    raise error
                return
            yield item
            item = None
    finally:
        stopped.set()
        worker.join()
        close = getattr(items, "close", None)
        if callable(close):
            close()


def _deflicker_frames(
    restored: Iterator[
        TimedVideoFrame
        | np.ndarray
        | tuple[TimedVideoFrame | np.ndarray, AnalysisFrame | np.ndarray]
    ],
    window: int = 3,
    cancel_event: threading.Event | None = None,
    on_frame: Callable[[int], None] | None = None,
    keep: Callable[[], bool] | None = None,
    *,
    device_str: str = "cpu",
) -> Iterator[TimedVideoFrame | np.ndarray]:
    """Source-driven de-flicker wrapper preserving the streaming/cancel contract.

    ``window`` sets the Stage A temporal half-window radius (clamped to 1..9 frames).
    """

    def paired():
        for item in restored:
            if isinstance(item, tuple):
                yield item
            else:
                source = item.rgb if isinstance(item, TimedVideoFrame) else item
                yield (item, source)

    yield from deflicker_stream(
        paired(),
        window=window,
        device_str=device_str,
        cancel_event=cancel_event,
        on_frame=on_frame,
        keep=keep,
    )


@dataclass(frozen=True)
class VideoFixStage:
    model_path: str
    model_info: object
    model_id: str = ""
    halo: int = 0
    fix: str | None = None
    time_factor: float = 1.0
    step_id: str = ""
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.step_id:
            if self.fix:
                resolved = self.fix
            elif getattr(self.model_info, "architecture", "") == "DDColor":
                resolved = "colour"
            else:
                resolved = "restore"
            object.__setattr__(self, "step_id", resolved)


@dataclass(frozen=True)
class VideoFacesConfig:
    """The Faces step of a video: the face model and how much of its change is kept."""

    model_path: str
    model_info: object
    strength: float = 1.0
    # Frames between detector runs (the tracker follows each face in between), and a stand-in
    # landmarker for tests; None builds the real one from the downloaded bundle.
    detect_every: int = 6
    landmarker: object | None = None
    # Optional <48 px source-eye-distance companion checkpoint (dormant while None).
    small_model_path: str | None = None
    small_model_info: object | None = None


# Keyframe spacing of the temporal video colour (see video_colour.colour_frames).
COLOUR_KEYFRAME_INTERVAL = 12


@dataclass
class VideoJobConfig:
    video_path: str
    model_path: str
    output_video_path: str
    model_info: object | None
    device_str: str
    precision_str: str
    tile_size: int
    halo: int
    safe_memory: bool
    container: str = "mp4"
    video_codec: str = "av1"
    crf: int = 18
    start_frame: int | None = None
    end_frame: int | None = None
    fps_override: float | None = None
    face_model_path: str | None = None
    face_model_info: object | None = None
    face_detection_interval: int = 5
    deflicker: bool = False
    # Half-window radius (1-9 frames) for Stage A temporal deflicker.
    deflicker_window: int = 3
    output_scale: int | None = None
    face_fidelity: float = 0.7
    hdr_mode: str = "reject"
    temporary_directory: str | None = None
    # A MediaBridge (system codecs and/or the user's FFmpeg) for formats LocalSR omits.
    external_ffmpeg: object | None = None
    # Source of audio/subtitles when it differs from the decoded picture source.
    audio_path: str | None = None
    # Optional frame interpolation (see frame_interpolation.py): "off", "x2", "x4",
    # "fps60" or "fps120", run before or after the upscale.
    interpolation: str = "off"
    interpolation_order: str = "after_upscale"
    # With "x2" or "x4": play the added frames over that many times the length, at the
    # source's own rate. The result has no audio or subtitles.
    slow_motion: bool = False
    # Optional speech audio cleanup via DeepFilterNet3 ONNX.
    audio_denoise: bool = False
    audio_denoise_bundle_dir: str | None = None
    audio_denoiser: object | None = None
    # The worker resolves the initial codec before inference; retain retry intent.
    automatic_codec: bool = False
    preprocess_stages: tuple[VideoFixStage, ...] = ()
    # Model-less steps that run after the main model, in registry order: Dehalo and Natural
    # sharpen on each frame at its final size, Film grain on every frame the job writes.
    postprocess_stages: tuple[VideoFixStage, ...] = ()
    # Faces (core/faces): runs on every frame after the main model, SDR video only.
    faces: VideoFacesConfig | None = None
    primary_time_factor: float = 1.0
    # Restore's own model as a fix: how much of its result is kept (1.0 is all of it).
    primary_strength: float = 1.0
    keep_partial: bool = True
    # The SDR to HDR step's parameters (``format``, ``strength``), when the job has it.
    sdr_to_hdr: dict[str, Any] | None = None
    video_bit_depth: int = 8
    av1_film_grain: bool = False
    image_sequence: bool = False
    sequence_fps: float | None = None
    # Original input video path when decodable_source substituted a StreamedVideo or copy.
    original_video_path: str | None = None
    # Primary model metadata for clip-level NAFNet fallback when Restore runs a 1× noise model.
    primary_model_id: str = ""
    primary_fix: str | None = None
    # Optional fallback 1× denoiser (SCUNet, scunet_color_real_psnr) when NAFNet is rejected on
    # any frame of a clip. None skips the noise stage for the whole clip instead.
    noise_fallback: VideoFixStage | Callable[[], VideoFixStage | None] | None = None


@dataclass
class VideoJobResult:
    output_path: str
    frames_processed: int
    elapsed_seconds: float
    inference_seconds: float
    partial: bool = False
    kept_seconds: float = 0.0
    kept_frames: int = 0
    output_duration_seconds: float = 0.0


def run_video_job(
    config: VideoJobConfig,
    engine: InferenceEngine,
    cancel_event: threading.Event,
    frame_started_cb: Callable[[int, int], None] | None = None,
    frame_completed_cb: Callable[[int, int, str], None] | None = None,
    enhanced_frame_cb: Callable[[int, int, np.ndarray], None] | None = None,
    progress_cb: Callable[[int, int, float, float | None], None] | None = None,
    tile_callback: Callable[..., None] | None = None,
    tile_progress_cb: Callable[..., None] | None = None,
    warning_callback: Callable[[str], None] | None = None,
    source_frame_cb: Callable[[int, int, np.ndarray], None] | None = None,
    stage_cb: Callable[..., None] | None = None,
    audio_progress_cb: Callable[[int, int, float, float | None], None] | None = None,
    synthesizer=None,
    keep_partial: bool | Callable[[], bool] | None = None,
) -> VideoJobResult:
    """Run a video upscale job end-to-end.

    frame_started_cb(frame_index, total_frames) and
    frame_completed_cb(frame_index, total_frames, jpeg_b64) are called
    per frame. progress_cb(frames_done, total_frames, elapsed_seconds, remaining_seconds)
    is called after each frame; the remaining time is None until the speed is measured. All callbacks are optional. With
    ``config.interpolation`` set, ``synthesizer`` makes the in-between frames.

    Sources in a format LocalSR does not include are first converted to a
    lossless intermediate by the user's selected FFmpeg, if any. A video only
    the system codecs decode is read from them while the job runs instead.
    """
    from dataclasses import replace

    from .image_sequence import open_sequence
    from .media_bridge import automatic_video_codec, decodable_source, validate_export

    # Restore's last fix is represented as the primary model by the UI. Treat
    # DDColor as a fix so the same temporal stage handles both restore modes.
    if getattr(config.model_info, "architecture", "") == "DDColor":
        config = replace(
            config,
            preprocess_stages=(
                *config.preprocess_stages,
                VideoFixStage(
                    model_path=config.model_path,
                    model_info=config.model_info,
                    fix="colour",
                    time_factor=config.primary_time_factor,
                ),
            ),
            model_path="",
            model_info=None,
        )

    if config.slow_motion and config.audio_denoise:
        # There is no sound to clean, so no cleaned copy is made either.
        config = replace(config, audio_denoise=False)

    if config.video_codec == "auto":
        config = replace(
            config,
            automatic_codec=True,
            video_codec=automatic_video_codec(
                config.external_ffmpeg,
                config.container,
                export_hdr_mode(
                    config.video_path,
                    config.external_ffmpeg,
                    config.hdr_mode,
                    config.sdr_to_hdr is not None,
                ),
                config.video_bit_depth,
            ),
        )

    validate_output(config.video_codec, config.container, video_bit_depth=config.video_bit_depth)
    # The 10-bit refusal comes first, so it reads the same on every computer (whether
    # H.264 and ProRes can be written at all differs by platform and is checked after).
    _refuse_eight_bit_hdr_export(config)
    validate_export(
        config.external_ffmpeg,
        config.video_codec,
        config.container,
        video_bit_depth=(
            8
            if config.hdr_mode == "preserve" and config.container != "mov"
            else config.video_bit_depth
        ),
    )
    original_video_path = config.video_path if isinstance(config.video_path, str) else None
    if config.image_sequence or Path(config.video_path).is_dir():
        config = replace(config, video_path=open_sequence(config.video_path, config.sequence_fps))
    with decodable_source(
        config.video_path,
        ffmpeg=config.external_ffmpeg,
        temporary_directory=config.temporary_directory,
        cancel_event=cancel_event,
        output_container=config.container,
        on_convert=(lambda: stage_cb("external_decode")) if stage_cb else None,
        decode_audio=bool(config.audio_denoise and config.fps_override is None),
        stream_video=True,
    ) as (frame_source, audio_source):
        return _run_video_job(
            replace(
                config,
                video_path=frame_source,
                audio_path=config.audio_path or audio_source,
                original_video_path=original_video_path,
            ),
            engine,
            cancel_event,
            frame_started_cb=frame_started_cb,
            frame_completed_cb=frame_completed_cb,
            enhanced_frame_cb=enhanced_frame_cb,
            progress_cb=progress_cb,
            tile_callback=tile_callback,
            tile_progress_cb=tile_progress_cb,
            warning_callback=warning_callback,
            source_frame_cb=source_frame_cb,
            stage_cb=stage_cb,
            audio_progress_cb=audio_progress_cb,
            synthesizer=synthesizer,
            keep_partial=keep_partial,
        )


def _run_video_job(
    config: VideoJobConfig,
    engine: InferenceEngine,
    cancel_event: threading.Event,
    *,
    frame_started_cb,
    frame_completed_cb,
    enhanced_frame_cb,
    progress_cb,
    tile_callback,
    tile_progress_cb,
    warning_callback,
    source_frame_cb,
    stage_cb,
    audio_progress_cb=None,
    synthesizer=None,
    keep_partial: bool | Callable[[], bool] | None = None,
) -> VideoJobResult:
    # Python 3.11's Windows monotonic clock can tick more slowly than a tile.
    # Measure short inference intervals with the highest-resolution clock so
    # a completed tile does not incorrectly report zero elapsed time / ETA.
    job_started_at = time.perf_counter()
    inference_started_at: float | None = None

    from .image_sequence import ImageSequence

    probe = probe_video(config.video_path)
    preserve_hdr = bool(probe.hdr_format and config.hdr_mode == "preserve")
    # HDR preservation always writes 10-bit HDR and overrides any stale stored 10-bit SDR setting.
    if preserve_hdr and config.video_bit_depth != 8:
        config = replace(config, video_bit_depth=8)
    high_depth = not preserve_hdr and (
        config.video_bit_depth == 10
        or config.video_codec == "prores_hq"
        or config.container == "sequence"
    )
    transfer = 18 if probe.hdr_format == "HLG" else 16
    precision_str = "fp32" if preserve_hdr or high_depth else config.precision_str
    if preserve_hdr:
        validate_hdr_encoder(config.video_codec, config.external_ffmpeg, config.container)
        if config.deflicker:
            raise ValueError("De-flicker is not yet supported with HDR preservation.")
        if any(stage.step_id == "stabilise" for stage in config.preprocess_stages):
            raise ValueError("Stabilise is not yet supported with HDR preservation.")
        # Dehalo, Natural sharpen and Film grain are made for SDR: the grain is added to the
        # signal, which in PQ is a far larger step of light than in the SDR gamma.
        if config.postprocess_stages:
            raise ValueError(
                f"{STEPS_BY_ID[config.postprocess_stages[0].step_id].label} is not yet "
                "supported with HDR preservation."
            )
        if any(stage.step_id == "temporal_denoise" for stage in config.preprocess_stages):
            raise ValueError("Temporal denoise is not yet supported with HDR preservation.")
        if any(
            stage.step_id == "colour" or stage.fix == "colour" for stage in config.preprocess_stages
        ):
            raise ValueError("Colour is not yet supported with HDR preservation.")
    if high_depth:
        if config.deflicker or config.interpolation != "off":
            raise ValueError(
                "High-bit-depth video export requires de-flicker and interpolation to be off."
            )
        if any(
            stage.step_id == "colour" or stage.fix == "colour" for stage in config.preprocess_stages
        ):
            raise ValueError("High-bit-depth video export requires Colour to be off.")
        if any(stage.step_id == "temporal_denoise" for stage in config.preprocess_stages):
            raise ValueError("High-bit-depth video export requires Temporal denoise to be off.")
    for stage in config.preprocess_stages:
        if stage.model_info is None:
            continue
        if int(getattr(stage.model_info, "scale", 0)) != 1:
            raise ValueError("A preprocessing restoration checkpoint must have native scale 1×.")
        if (
            int(getattr(stage.model_info, "in_channels", 3)) != 3
            or int(getattr(stage.model_info, "out_channels", 3)) != 3
        ):
            raise ValueError("A fix must preserve the working frame channels.")
    if config.fps_override is not None and (
        not np.isfinite(config.fps_override) or config.fps_override <= 0
    ):
        raise ValueError("Video FPS override must be a finite positive number.")
    fps = config.fps_override if config.fps_override else probe.fps
    if fps <= 0:
        fps = 25.0
    sdr_to_hdr = _sdr_to_hdr_converter(config, probe, engine)
    scan = _scan_step(config, probe, engine, cancel_event)
    # The frame chain sees the step as it will run, or not at all when it keeps the frames.
    config = replace(
        config,
        preprocess_stages=tuple(
            stage
            if stage.step_id != "deinterlace"
            else replace(stage, params={"mode": scan.mode, "parity": scan.parity})
            for stage in config.preprocess_stages
            if stage.step_id != "deinterlace" or scan is not None
        ),
    )
    if scan is not None:
        fps *= float(scan.frames_per_source_frame)
    interpolation = _interpolation_target(config, fps, preserve_hdr, synthesizer)
    if interpolation is not None and not interpolation.applies_to(fps):
        if warning_callback:
            warning_callback(
                f"This video already plays at {fps:g} fps, so frame interpolation to "
                f"{interpolation.output_fps(fps):g} fps was skipped."
            )
        interpolation = None
    before_upscale = interpolation is not None and config.interpolation_order == "before_upscale"

    selected_source_frames = selected_frame_count(
        probe.frame_count, config.start_frame, config.end_frame
    )
    total_frames = selected_source_frames
    if scan is not None:
        total_frames = round(total_frames * scan.frames_per_source_frame)
    if before_upscale and interpolation is not None:
        total_frames = interpolation.expected_frames(total_frames, fps)
    base_fps = (
        config.fps_override if config.fps_override else (probe.fps if probe.fps > 0 else 25.0)
    )
    expected_seconds = (
        probe.duration_seconds
        if (
            config.start_frame is None
            and config.end_frame is None
            and config.fps_override is None
            and probe.duration_seconds > 0
        )
        else (selected_source_frames / base_fps if base_fps > 0 else 0.0)
    )
    if config.slow_motion and interpolation is not None and interpolation.multiplier:
        expected_seconds *= interpolation.multiplier
    # One estimate for the tile and the frame reports. Model loading and the first tile,
    # which compiles and warms up, are not part of the speed it measures.
    remaining_time = RemainingTime(total_frames) if total_frames > 0 else None

    model_info = config.model_info
    native_scale = int(getattr(model_info, "scale", 1)) if model_info is not None else 1
    output_scale = int(config.output_scale or native_scale)
    if model_info is not None:
        if output_scale < 1 or output_scale > native_scale:
            raise ValueError(
                f"Video output scale must be between 1 and the model's native {native_scale}× scale."
            )
    elif output_scale != 1:
        raise ValueError("Video output scale must be 1 when no upscaling model is used.")
    # At 1×, an upscaling model (native scale > 1) or empty model is skipped;
    # 1× restoration models (Restore task) keep running as usual.
    skip_primary_sr = output_scale == 1 and (model_info is None or native_scale > 1)
    if preserve_hdr:
        checked_infos = (
            *(stage.model_info for stage in config.preprocess_stages),
            *(() if skip_primary_sr else (config.model_info, config.face_model_info)),
        )
        for info in checked_infos:
            if info is not None and str(getattr(info, "architecture", "")).upper() != "HAT":
                raise ValueError("HDR preservation currently supports HAT models only (Labs).")
    output_width = probe.width * output_scale
    output_height = probe.height * output_scale
    if (
        config.automatic_codec
        and config.video_codec == "hevc"
        and config.container == "mp4"
        and (output_width % 2 != 0 or output_height % 2 != 0)
    ):
        config = replace(config, video_codec="av1", automatic_codec=False)
    from .media_bridge import validate_export

    export_fps = (
        interpolation.output_fps(fps)
        if interpolation is not None and not config.slow_motion
        else fps
    )
    export_frames = (
        interpolation.expected_frames(total_frames, fps)
        if interpolation is not None and not before_upscale
        else total_frames
    )
    rate_unchanged = config.fps_override is None
    raw_audio_source = (
        config.audio_path
        if isinstance(config.video_path, ImageSequence)
        else (config.audio_path or config.video_path)
    )
    validate_export(
        config.external_ffmpeg,
        config.video_codec,
        config.container,
        hdr=preserve_hdr,
        size=(output_width, output_height),
        fps=float(export_fps),
        video_bit_depth=config.video_bit_depth,
        audio_source=(
            raw_audio_source
            if rate_unchanged
            and not config.slow_motion
            and isinstance(raw_audio_source, (str, Path))
            else None
        ),
    )
    export_hdr_format = (
        sdr_to_hdr.hdr_format
        if sdr_to_hdr is not None
        else probe.hdr_format
        if preserve_hdr
        else ""
    )
    whole_clip = config.start_frame is None and config.end_frame is None and rate_unchanged
    # SDR-to-PQ measures MaxCLL/MaxFALL while rendering; the stream routes write them last.
    late_light = sdr_to_hdr is not None and sdr_to_hdr.hdr_format == "PQ"
    needs_master = needs_lossless_master(
        config.external_ffmpeg,
        config.video_codec,
        config.container,
        export_hdr_format,
        config.video_bit_depth,
        output_width,
        output_height,
        whole_clip,
        audio_source=raw_audio_source if rate_unchanged and not config.slow_motion else None,
        fps=export_fps,
        hdr_metadata=sdr_to_hdr.metadata()
        if late_light
        else probe.hdr_metadata
        if preserve_hdr and probe.hdr_format == "PQ"
        else None,
        late_light=late_light,
    )
    require_video_room(
        {
            "temporary_directory": config.temporary_directory,
            "output_video_path": config.output_video_path,
            "container": config.container,
            "video_codec": config.video_codec,
            "video_bit_depth": config.video_bit_depth,
        },
        output_width,
        output_height,
        export_frames,
        master=needs_master,
    )

    with cleaned_audio_source(
        raw_audio_source,
        enabled=bool(config.audio_denoise and rate_unchanged and probe.has_audio),
        bundle_dir=config.audio_denoise_bundle_dir,
        denoiser=config.audio_denoiser,  # type: ignore[arg-type]
        temporary_directory=config.temporary_directory,
        output_video_path=config.output_video_path,
        cancel_event=cancel_event,
        stage_cb=stage_cb,
        progress_cb=audio_progress_cb,
        started_at=job_started_at,
    ) as (effective_audio_source, reencode_audio):
        # Audio cleanup reports its own percentage up to 100; the frame loop that comes
        # next (and its model loading) starts a new step, or the app reads 100 as saving.
        if stage_cb is not None:
            stage_cb("reading_frames")
        return _run_video_frames(
            config,
            engine,
            cancel_event,
            probe=probe,
            preserve_hdr=preserve_hdr,
            transfer=transfer,
            precision_str=precision_str,
            fps=fps,
            interpolation=interpolation,
            before_upscale=before_upscale,
            total_frames=total_frames,
            expected_seconds=expected_seconds,
            remaining_time=remaining_time,
            model_info=model_info,
            native_scale=native_scale,
            output_scale=output_scale,
            skip_primary_sr=skip_primary_sr,
            output_width=output_width,
            output_height=output_height,
            job_started_at=job_started_at,
            inference_started_at=inference_started_at,
            effective_audio_source=effective_audio_source,
            raw_audio_source=raw_audio_source,
            reencode_audio=reencode_audio,
            rate_unchanged=rate_unchanged,
            frame_started_cb=frame_started_cb,
            frame_completed_cb=frame_completed_cb,
            enhanced_frame_cb=enhanced_frame_cb,
            progress_cb=progress_cb,
            tile_callback=tile_callback,
            tile_progress_cb=tile_progress_cb,
            warning_callback=warning_callback,
            source_frame_cb=source_frame_cb,
            stage_cb=stage_cb,
            synthesizer=synthesizer,
            keep_partial=keep_partial,
            deinterlace=scan,
            sdr_to_hdr=sdr_to_hdr,
        )


# What the scan check found, as the job's note says it.
_SCAN_NOTES = {
    "film": "Film found · back to {rate} fps",
    "interlaced": "Interlaced found · deinterlaced",
    "progressive": "Not interlaced · kept as it is",
    "unknown": "Scan unclear · kept as it is",
    "match": "Fields pair like film at {fps} fps · matched, every frame kept",
}


def _film_rate_issue(config: VideoJobConfig, probe) -> str:
    """Why Film cannot run on this video, or "" when it can: its frames must come at 29.97
    or 30 fps by the stream's rate and by their own timestamps."""
    rates = [probe.fps]
    try:
        measured = frame_rate_from_timestamps(config.video_path)
    except (av.FFmpegError, OSError, ValueError):
        measured = None
    if measured is not None:
        rates.append(measured)
    wrong = next((rate for rate in rates if not is_film_rate(rate)), None)
    if wrong is None:
        return ""
    return (
        "Film undoes a 3:2 pulldown, which needs frames at 29.97 or 30 fps; this video's "
        f"frames come at {wrong:.3f} fps. Choose Deinterlace instead."
    )


def _scan_filters_loaded() -> bool:
    """In-memory check for fieldmatch/decimate/idet/copy without writing the probe cache file."""
    return set(INVERSE_TELECINE_FILTERS) <= set(av.filter.filters_available)


def _run_scan_check(config: VideoJobConfig, cancel_event) -> ScanCheck:
    if not _scan_filters_loaded():
        return ScanCheck("unknown", "", 0, 0, 0, 1.0)
    try:
        return check_video_scan(config.video_path, cancel_event)
    except (av.FFmpegError, OSError, ValueError):
        # A picture format idet or fieldmatch cannot read (or a stubbed path): as unclear as a still.
        return ScanCheck("unknown", "", 0, 0, 0, 1.0)


def _scan_step(config: VideoJobConfig, probe, engine, cancel_event) -> Deinterlace | None:
    """The job's deinterlace step as it will run, or None when it leaves the frames alone.

    Automatic (no explicit deinterlace stage) verifies the file's flags with the scan check
    and falls back to Detect's result when the content is combed or wrongly flagged.
    ``field`` / ``frame`` with parity ``auto`` pick the field order from the content when it is
    combed, and leave verified-progressive files alone. ``film`` always runs. ``detect`` runs
    the scan check on the first frames and picks ``film``, ``frame`` in the field order it
    found, or nothing.
    """
    stage = next(
        (stage for stage in config.preprocess_stages if stage.step_id == "deinterlace"), None
    )
    add_note = getattr(engine, "add_note", None)
    note = add_note if callable(add_note) else (lambda _text: None)
    if stage is None:
        if (
            probe.codec == "image_sequence"
            or (0 < probe.frame_count < SCAN_MIN_DECIDED)
            or not _scan_filters_loaded()
        ):
            return None
        found = _run_scan_check(config, cancel_event)
        if found.kind == "unknown":
            # Too few frames or too little movement to verify flags: let the decoder's flags decide.
            return None
        if found.kind == "progressive":
            return Deinterlace("keep")
        kind = found.kind
        if kind == "film" and _film_rate_issue(config, probe):
            kind = "progressive" if found.duplicates else "match"
        if kind == "progressive":
            return Deinterlace("keep")
        fps = f"{probe.fps:.3f}".rstrip("0").rstrip(".")
        rate = f"{probe.fps * 4 / 5:.3f}".rstrip("0").rstrip(".")
        note(_SCAN_NOTES[kind].format(rate=rate, fps=fps))
        if kind == "interlaced":
            return Deinterlace("frame", found.field_order)
        return Deinterlace(kind, found.field_order)
    mode = stage.params.get("mode", "frame")
    parity = stage.params.get("parity", "auto")
    if probe.codec == "image_sequence":
        note("Image sequence kept progressive")
        return None
    if mode in {"film", "detect"} and not inverse_telecine_available():
        raise ValueError(
            "This LocalSR build cannot undo a pulldown: its media runtime lacks FFmpeg's "
            "fieldmatch, decimate and idet filters."
        )
    if mode == "film" and (issue := _film_rate_issue(config, probe)):
        raise ValueError(issue)
    if mode == "detect":
        found = _run_scan_check(config, cancel_event)
        if found.kind == "unknown" and probe.field_order in {"tff", "bff"}:
            # Too little movement to tell: the file's own flags decide, as without a check.
            return Deinterlace("frame", parity)
        chosen_parity = found.field_order if parity == "auto" else parity
        kind = found.kind
        if kind == "film" and _film_rate_issue(config, probe):
            # Fields that pair at a rate no pulldown makes: pair them, drop nothing. A
            # repeated frame alone at such a rate is left as it is.
            kind = "progressive" if found.duplicates else "match"
        fps = f"{probe.fps:.3f}".rstrip("0").rstrip(".")
        rate = f"{probe.fps * 4 / 5:.3f}".rstrip("0").rstrip(".")
        note(_SCAN_NOTES[kind].format(rate=rate, fps=fps))
        if kind == "interlaced":
            return Deinterlace("frame", chosen_parity)
        if kind in {"film", "match"}:
            return Deinterlace(kind, chosen_parity)
        # Progressive (or unclear without flags): the frames stay exactly as decoded, also
        # those a file flags interlaced, which the default bwdif would otherwise rebuild.
        return Deinterlace("keep")
    if mode != "film" and parity == "auto":
        found = _run_scan_check(config, cancel_event)
        if found.kind in {"interlaced", "film"} and found.field_order in {"tff", "bff"}:
            return Deinterlace(mode, found.field_order)
        if found.kind == "progressive":
            note("Already progressive · kept as it is")
            return Deinterlace("keep") if probe.field_order in {"tff", "bff"} else None
        if probe.field_order == "progressive":
            note("Already progressive · kept as it is")
            return None
    return Deinterlace(mode, parity)


def export_hdr_mode(path, external_ffmpeg, hdr_mode: str, converts_to_hdr: bool) -> str:
    """The HDR handling the export will really have, for the Automatic format's pick.

    SDR to HDR on an SDR source writes HDR (``preserve``); on a source that is already HDR
    the step is skipped and the job's own ``hdr_mode`` decides.
    """
    if not converts_to_hdr:
        return hdr_mode
    try:
        source_hdr = probe_video(path, external_ffmpeg).hdr_format
    except Exception:  # noqa: BLE001 - the job's own probe reports an unreadable source
        source_hdr = ""
    return hdr_mode if source_hdr else "preserve"


SDR_TO_HDR_EIGHT_BIT_MESSAGE = (
    "SDR to HDR writes 10-bit HDR video: choose HEVC, AV1, VP9 or FFV1 as the format."
)


def _refuse_eight_bit_hdr_export(config: VideoJobConfig) -> None:
    """Refuse SDR to HDR into a format that cannot hold HDR before anything else looks at the
    export: 8-bit H.264 and ProRes, ProRes 422 HQ and the image sequences, which are SDR only.
    Whether a platform can write a format at all differs by computer and is checked after, so
    the reason is the same everywhere. A source that is already HDR skips the step, so it is
    not refused here."""
    if config.sdr_to_hdr is None:
        return
    sdr_only = config.video_codec in {"prores_hq", "png16", "tiff16"} or (
        config.container == "sequence"
    )
    if config.video_codec not in {"h264", "prores"} and not sdr_only:
        return
    try:
        source_hdr = probe_video(config.video_path, config.external_ffmpeg).hdr_format
    except Exception:  # noqa: BLE001 - the job's own probe reports an unreadable source
        return
    if source_hdr:
        return
    if sdr_only:
        # The format's own reason: "ProRes export is SDR", "Image sequence export is SDR only".
        validate_output(config.video_codec, config.container, hdr=True)
    raise ValueError(SDR_TO_HDR_EIGHT_BIT_MESSAGE)


def _sdr_to_hdr_converter(config: VideoJobConfig, probe, engine) -> SdrToHdr | None:
    """The job's SDR to HDR conversion, checked against the export before any model loads."""
    if config.sdr_to_hdr is None:
        return None
    if probe.hdr_format:
        add_note = getattr(engine, "add_note", None)
        if callable(add_note):
            # The source's HDR is kept only when the job preserves HDR; otherwise it is
            # tone-mapped to SDR as the job says, and the step has nothing to do either way.
            add_note(
                "Already HDR · kept as it is"
                if config.hdr_mode == "preserve"
                else "Already HDR · SDR to HDR skipped, saved as SDR as set"
            )
        return None
    if config.video_codec in {"h264", "prores"}:
        raise ValueError(SDR_TO_HDR_EIGHT_BIT_MESSAGE)
    validate_hdr_encoder(config.video_codec, config.external_ffmpeg, config.container)
    kind = config.device_str.split(":", 1)[0]
    usable = (kind == "cuda" and torch.cuda.is_available()) or (
        kind == "mps" and torch.backends.mps.is_available()
    )
    return SdrToHdr(
        transfer=str(config.sdr_to_hdr.get("format", "pq")),
        strength=float(config.sdr_to_hdr.get("strength", 0.5)),
        device=config.device_str if usable else "cpu",
    )


def _av1_film_grain_level(config: VideoJobConfig) -> int:
    if not config.av1_film_grain or config.video_codec != "av1":
        return 0
    grain_stage = next(
        (stage for stage in config.postprocess_stages if stage.step_id == "grain"),
        None,
    )
    if grain_stage is None:
        return 0
    params = resolved_step_params("grain", grain_stage.params)
    return av1_film_grain_level(int(params["strength"]))


def _video_has_colour(config: "VideoJobConfig", sample_frames: int = 3) -> bool:
    """True when the first frames carry real colour (the photo colour check, per frame)."""
    import cv2

    from localsr.image_models.ddcolor import COLORFUL_INPUT_CHROMA_THRESHOLD

    start = config.start_frame or 0
    # Closed when done: the helper decoding a streamed source stops with it.
    with closing(
        decode_timed_frames(
            config.video_path,
            start_frame=start,
            end_frame=start + sample_frames,
            hdr_mode=config.hdr_mode,
        )
    ) as frames:
        for _, item in zip(range(sample_frames), frames, strict=False):
            rgb = item.rgb
            if rgb.dtype != np.uint8:
                rgb = (np.clip(rgb, 0, 1) * 255).astype(np.uint8)
            lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
            chroma = float(np.hypot(lab[:, :, 1] - 128.0, lab[:, :, 2] - 128.0).mean())
            if chroma > COLORFUL_INPUT_CHROMA_THRESHOLD:
                return True
    return False


def _is_nafnet_noise_stage(stage: VideoFixStage) -> bool:
    if not is_nafnet_model(stage.model_info, stage.model_id):
        return False
    if stage.fix == "noise" or stage.step_id == "noise":
        return True
    if stage.model_id == "nafnet_sidd_width64":
        return True
    filename = str(getattr(stage.model_info, "filename", "") or stage.model_path).lower()
    return "sidd" in filename


def _is_nafnet_noise_primary(config: VideoJobConfig) -> bool:
    if config.model_info is None or int(getattr(config.model_info, "scale", 0)) != 1:
        return False
    if not is_nafnet_model(config.model_info, config.primary_model_id):
        return False
    if config.primary_fix == "noise" or config.primary_model_id == "nafnet_sidd_width64":
        return True
    filename = str(getattr(config.model_info, "filename", "") or config.model_path).lower()
    return "sidd" in filename


def _resolve_noise_fallback(
    config: VideoJobConfig, *, rejected_path: str, preserve_hdr: bool
) -> VideoFixStage | None:
    if preserve_hdr or config.noise_fallback is None:
        return None
    candidate = (
        config.noise_fallback() if callable(config.noise_fallback) else config.noise_fallback
    )
    if candidate is None or not candidate.model_path or candidate.model_info is None:
        return None
    if candidate.model_path == rejected_path:
        return None
    if is_nafnet_model(candidate.model_info, candidate.model_id):
        return None
    if int(getattr(candidate.model_info, "scale", 0)) != 1:
        return None
    if (
        int(getattr(candidate.model_info, "in_channels", 3)) != 3
        or int(getattr(candidate.model_info, "out_channels", 3)) != 3
    ):
        return None
    return candidate


def _emit_clip_notice(engine, warning_callback, note: str) -> None:
    if warning_callback is not None:
        warning_callback(note)
    add_note = getattr(engine, "add_note", None)
    if callable(add_note):
        add_note(note)


def _config_model_paths(config: VideoJobConfig, *, skip_primary_sr: bool) -> set[str]:
    paths = {stage.model_path for stage in config.preprocess_stages if stage.model_path}
    if not skip_primary_sr and config.model_path:
        paths.add(config.model_path)
    if config.faces is not None and config.faces.model_path:
        paths.add(config.faces.model_path)
    if config.faces is not None and config.faces.small_model_path:
        paths.add(config.faces.small_model_path)
    if not skip_primary_sr and config.face_model_path:
        paths.add(config.face_model_path)
    return paths


def _apply_clip_fallback(
    config: VideoJobConfig,
    *,
    model_info: object | None,
    skip_primary_sr: bool,
    fallback_event: ClipStageFallback,
    engine: InferenceEngine,
    preserve_hdr: bool,
    precision_str: str,
    warning_callback,
) -> tuple[VideoJobConfig, object | None, bool]:
    """Update the clip's stage plan after a NAFNet rejection so every frame uses the same path."""
    error = fallback_event.error
    if fallback_event.is_primary:
        rejected_path = config.model_path
        allow_scunet = _is_nafnet_noise_primary(config)
        label = config.primary_fix or ("noise" if allow_scunet else "restoration")
        model_name = config.primary_model_id or config.model_path
        rejected_stage = None
    else:
        rejected_stage = fallback_event.stage
        assert isinstance(rejected_stage, VideoFixStage)
        rejected_path = rejected_stage.model_path
        allow_scunet = _is_nafnet_noise_stage(rejected_stage)
        label = rejected_stage.fix or ("noise" if allow_scunet else "restoration")
        model_name = rejected_stage.model_id or rejected_stage.model_path

    replacement = (
        _resolve_noise_fallback(config, rejected_path=rejected_path, preserve_hdr=preserve_hdr)
        if allow_scunet
        else None
    )

    if replacement is not None:
        if fallback_event.is_primary:
            config = replace(
                config,
                model_path=replacement.model_path,
                model_info=replacement.model_info,
                primary_model_id=replacement.model_id,
                primary_fix="noise",
                primary_time_factor=replacement.time_factor,
            )
            model_info = replacement.model_info
            skip_primary_sr = False
        else:
            assert fallback_event.stage_index is not None and rejected_stage is not None
            idx = fallback_event.stage_index
            new_stage = replace(
                replacement,
                fix=rejected_stage.fix or "noise",
                step_id=rejected_stage.step_id or "noise",
                params=dict(rejected_stage.params),
            )
            config = replace(
                config,
                preprocess_stages=(
                    config.preprocess_stages[:idx]
                    + (new_stage,)
                    + config.preprocess_stages[idx + 1 :]
                ),
            )
        if rejected_path and rejected_path not in _config_model_paths(
            config, skip_primary_sr=skip_primary_sr
        ):
            release = getattr(engine, "release_model", None)
            if callable(release):
                release(rejected_path)
        engine.load_model(
            replacement.model_path,
            config.device_str,
            precision_str,
            _SafeModelInfo(replacement.model_info, config.safe_memory),
        )
        note = (
            f"The {label} fix ({model_name}) became unstable on this clip and was re-run "
            f"from the start with {replacement.model_id or replacement.model_path}: {error}"
        )
        _emit_clip_notice(engine, warning_callback, note)
        return config, model_info, skip_primary_sr

    if fallback_event.is_primary:
        config = replace(
            config,
            model_path="",
            model_info=None,
            primary_model_id="",
            primary_fix=None,
        )
        model_info = None
        skip_primary_sr = True
    else:
        assert fallback_event.stage_index is not None
        idx = fallback_event.stage_index
        config = replace(
            config,
            preprocess_stages=(
                config.preprocess_stages[:idx] + config.preprocess_stages[idx + 1 :]
            ),
        )
    if rejected_path and rejected_path not in _config_model_paths(
        config, skip_primary_sr=skip_primary_sr
    ):
        release = getattr(engine, "release_model", None)
        if callable(release):
            release(rejected_path)
    note = (
        f"The {label} fix ({model_name}) was skipped for the whole clip "
        f"because the model became unstable: {error}"
    )
    _emit_clip_notice(engine, warning_callback, note)
    return config, model_info, skip_primary_sr


def _find_colour_index(preprocess_stages: tuple[VideoFixStage, ...]) -> int | None:
    colour_indices = [
        i
        for i, stage in enumerate(preprocess_stages)
        if stage.step_id == "colour"
        or stage.fix == "colour"
        or getattr(stage.model_info, "architecture", "") == "DDColor"
    ]
    if len(colour_indices) > 1:
        raise ValueError("Only one video colour stage is supported.")
    return colour_indices[0] if colour_indices else None


def _run_video_frames(
    config: VideoJobConfig,
    engine: InferenceEngine,
    cancel_event: threading.Event,
    *,
    probe,
    preserve_hdr: bool,
    transfer: int,
    precision_str: str,
    fps: float,
    interpolation,
    before_upscale: bool,
    total_frames: int,
    expected_seconds: float,
    remaining_time,
    model_info,
    native_scale: int,
    output_scale: int,
    skip_primary_sr: bool,
    output_width: int,
    output_height: int,
    job_started_at: float,
    inference_started_at: float | None,
    effective_audio_source: str | None,
    raw_audio_source: str | None,
    reencode_audio: bool,
    rate_unchanged: bool,
    frame_started_cb,
    frame_completed_cb,
    enhanced_frame_cb,
    progress_cb,
    tile_callback,
    tile_progress_cb,
    warning_callback,
    source_frame_cb,
    stage_cb,
    synthesizer=None,
    keep_partial: bool | Callable[[], bool] | None = None,
    deinterlace: Deinterlace | None = None,
    sdr_to_hdr: SdrToHdr | None = None,
) -> VideoJobResult:
    # A frame pair that does not fit next to the fix and upscaling models may park them
    # in system memory; the engine brings them back before its next frame.
    park = getattr(engine, "park_models", None)
    if interpolation is not None and callable(park) and hasattr(synthesizer, "memory_relief"):
        synthesizer.memory_relief = park
    # Decide about Colour before loading anything, so a skipped DDColor never
    # occupies graphics memory.
    colour_index = _find_colour_index(config.preprocess_stages)
    if colour_index is not None and _video_has_colour(config):
        # Colour invents colours for black-and-white footage; on a colour video it
        # would replace the real colours with guesses.
        note = "This video already has colour, so Colour was skipped."
        config = replace(
            config,
            preprocess_stages=tuple(
                stage for i, stage in enumerate(config.preprocess_stages) if i != colour_index
            ),
        )
        colour_index = None
        _emit_clip_notice(engine, warning_callback, note)

    if config.faces is not None and preserve_hdr:
        if warning_callback is not None:
            warning_callback("Faces was skipped: it does not run on HDR video that keeps its HDR.")
        config = replace(config, faces=None)

    def _build_context(
        active_config: VideoJobConfig,
        active_model_info: object | None,
        active_skip_primary_sr: bool,
        active_remaining_time,
    ) -> VideoChainContext:
        active_colour_index = _find_colour_index(active_config.preprocess_stages)
        stage_weights = [
            max(0.05, float(stage.time_factor)) for stage in active_config.preprocess_stages
        ]
        if not active_skip_primary_sr:
            stage_weights.append(max(0.05, float(active_config.primary_time_factor)))
        total_stage_weight = sum(stage_weights) or 1.0
        stage_offsets: list[float] = []
        running_weight = 0.0
        for weight in stage_weights:
            stage_offsets.append(running_weight / total_stage_weight)
            running_weight += weight
        stage_spans = [weight / total_stage_weight for weight in stage_weights]
        primary_stage_index = len(active_config.preprocess_stages)
        use_face_aware = (
            not active_skip_primary_sr
            and active_config.face_model_path is not None
            and active_config.face_model_info is not None
        )
        active_ctx = VideoChainContext(
            config=active_config,
            engine=engine,
            cancel_event=cancel_event,
            preserve_hdr=preserve_hdr,
            high_depth_sdr=not preserve_hdr
            and (
                active_config.video_bit_depth == 10
                or active_config.video_codec == "prores_hq"
                or active_config.container == "sequence"
            ),
            transfer=transfer,
            precision_str=precision_str,
            fps=fps,
            interpolation=interpolation,
            before_upscale=before_upscale,
            total_frames=total_frames,
            remaining_time=active_remaining_time,
            model_info=active_model_info,
            native_scale=native_scale,
            output_scale=output_scale,
            skip_primary_sr=active_skip_primary_sr,
            use_face_aware=use_face_aware,
            output_width=output_width,
            output_height=output_height,
            job_started_at=job_started_at,
            colour_index=active_colour_index,
            has_preprocess_stages=bool(active_config.preprocess_stages),
            stage_offsets=stage_offsets,
            stage_spans=stage_spans,
            primary_stage_index=primary_stage_index,
            frame_started_cb=frame_started_cb,
            frame_completed_cb=frame_completed_cb,
            enhanced_frame_cb=enhanced_frame_cb,
            progress_cb=progress_cb,
            tile_callback=tile_callback,
            tile_progress_cb=tile_progress_cb,
            warning_callback=warning_callback,
            source_frame_cb=source_frame_cb,
            stage_cb=stage_cb,
            synthesizer=synthesizer,
            keep_partial=keep_partial,
            now_fn=lambda: time.perf_counter(),
            detect_faces_fn=lambda rgb, cancel_event=None: detect_faces(
                rgb, cancel_event=cancel_event
            ),
            process_face_aware_fn=process_frame_face_aware,
            deflicker_fn=_deflicker_frames,
            prefetch_fn=_prefetch,
            release_after_last_fn=_release_after_last_frame,
            should_keep_partial_fn=_should_keep_partial,
            colour_keyframe_interval=COLOUR_KEYFRAME_INTERVAL,
            inference_started_at=inference_started_at,
            field_order=probe.field_order,
            sdr_to_hdr=sdr_to_hdr,
        )
        active_ctx.rebuild_models_fn = lambda: rebuild_video_models(active_ctx)
        return active_ctx

    def load_video_models(active_ctx: VideoChainContext) -> None:
        active_config = active_ctx.config
        # Load the fix models once and reuse them for every frame.
        for stage in active_config.preprocess_stages:
            if stage.model_path and stage.model_info is not None:
                engine.load_model(
                    stage.model_path,
                    active_config.device_str,
                    precision_str,
                    _SafeModelInfo(stage.model_info, active_config.safe_memory),
                )
        if not active_ctx.skip_primary_sr:
            # Load the model once and reuse it for every frame.
            engine.load_model(
                active_config.model_path,
                active_config.device_str,
                precision_str,
                # safe_memory is enforced at the engine level via model_info.
                _SafeModelInfo(active_ctx.model_info, active_config.safe_memory),
            )
        # Pre-load the Faces model independently of primary SR on SDR video.
        if active_config.faces is not None and not preserve_hdr:
            engine.load_model(
                active_config.faces.model_path,
                active_config.device_str,
                precision_str,
                _SafeModelInfo(active_config.faces.model_info, active_config.safe_memory),
            )
            if (
                active_config.faces.small_model_path
                and active_config.faces.small_model_info is not None
            ):
                engine.load_model(
                    active_config.faces.small_model_path,
                    active_config.device_str,
                    precision_str,
                    _SafeModelInfo(active_config.faces.small_model_info, active_config.safe_memory),
                )
        # If face-aware mode is enabled, also pre-load the companion face model.
        if active_ctx.use_face_aware:
            engine.load_model(
                active_config.face_model_path,
                active_config.device_str,
                precision_str,
                _SafeModelInfo(active_config.face_model_info, active_config.safe_memory),
            )

    def rebuild_video_models(active_ctx: VideoChainContext) -> None:
        release = getattr(engine, "release_model", None)
        if callable(release):
            try:
                release(memory_pressure=True)
            except TypeError:
                release()
        sleep_recovery.reset_gpu_after_sleep(active_ctx.config.device_str)
        load_video_models(active_ctx)

    ctx = _build_context(config, model_info, skip_primary_sr, remaining_time)
    # Build and validate the stage chain before loading any models.
    stages = build_video_stages(ctx)
    load_video_models(ctx)

    encode_fps = (
        interpolation.output_fps(fps)
        if interpolation is not None and not config.slow_motion
        else fps
    )
    # Like a rate override, slow motion changes the length, so sound and subtitles that
    # would no longer line up are left out.
    keep_streams = rate_unchanged and not config.slow_motion
    if config.slow_motion and probe.has_audio:
        add_note = getattr(engine, "add_note", None)
        if callable(add_note):
            add_note("Slow motion · saved without sound")

    # The encoder consumes the generator directly so frames never accumulate
    # in memory beyond what PyAV's internal buffers hold. Compatible audio and
    # subtitle packets are trimmed and shifted onto the enhanced timeline.
    # A deliberate frame-rate override changes video speed, so passthrough
    # streams are omitted rather than silently producing drift.
    if not rate_unchanged and warning_callback:
        warning_callback(
            "FPS override changes playback speed; source audio and subtitles are omitted."
        )
    effective_keep_partial = config.keep_partial if keep_partial is None else keep_partial
    encode_keep_partial = (
        effective_keep_partial
        if sleep_recovery.is_cpu_device(config.device_str)
        else (
            lambda: (
                ctx.sleep_failure_cause is not None or _should_keep_partial(effective_keep_partial)
            )
        )
    )
    from .external_ffmpeg import _HARDWARE_FALLBACK_NOTE, StreamingEncoderError
    from .media_bridge import as_bridge

    max_restarts = len(config.preprocess_stages) + 2
    restarts = 0
    resolved_subtitle_source = resolve_job_subtitles(
        config.original_video_path
        or (config.video_path.path if hasattr(config.video_path, "path") else config.video_path),
        effective_audio_source,
        raw_audio_source,
        keep_streams=keep_streams,
        reencode_audio=reencode_audio,
        external_ffmpeg=config.external_ffmpeg,
        container=config.container,
        note_callback=getattr(engine, "add_note", None),
        warning_callback=warning_callback,
    )
    while True:
        output_frames = run_video_chain(
            decode_timed_frames(
                config.video_path,
                start_frame=config.start_frame,
                end_frame=config.end_frame,
                cancel_event=cancel_event,
                hdr_mode=config.hdr_mode,
                deinterlace=deinterlace,
                high_depth=ctx.high_depth_sdr,
                note_callback=getattr(engine, "add_note", None),
            ),
            ctx,
            stages=stages,
        )
        try:
            try:
                output_path = encode_video(
                    output_frames,
                    config.output_video_path,
                    fps=encode_fps,
                    container_format=config.container,
                    video_codec=config.video_codec,
                    video_bit_depth=config.video_bit_depth,
                    av1_film_grain=_av1_film_grain_level(config),
                    automatic_codec=config.automatic_codec,
                    note_callback=getattr(engine, "add_note", None),
                    crf=config.crf,
                    width=output_width,
                    height=output_height,
                    audio_source=effective_audio_source if keep_streams else None,
                    subtitle_source=resolved_subtitle_source,
                    reencode_audio=reencode_audio,
                    preserve_timing=rate_unchanged,
                    cancel_event=cancel_event,
                    warning_callback=warning_callback,
                    sdr_bt709=bool(probe.hdr_format and config.hdr_mode == "tone_map"),
                    sdr_color=probe.color if not preserve_hdr and sdr_to_hdr is None else None,
                    hdr_format=sdr_to_hdr.hdr_format
                    if sdr_to_hdr is not None
                    else probe.hdr_format
                    if preserve_hdr
                    else "",
                    hdr_metadata=(
                        sdr_to_hdr.metadata()
                        if sdr_to_hdr is not None
                        else probe.hdr_metadata
                        if preserve_hdr and probe.hdr_format == "PQ"
                        else None
                    ),
                    temporary_directory=config.temporary_directory,
                    external_ffmpeg=config.external_ffmpeg,
                    stage_callback=stage_cb,
                    stream_to_system=True,
                    whole_clip=config.start_frame is None and config.end_frame is None,
                    keep_partial=encode_keep_partial,
                    compute_device=config.device_str,
                )
                break
            except InterruptedError:
                if ctx.sleep_failure_cause is not None:
                    raise sleep_recovery.SleepRecoveryError(
                        sleep_recovery.sleep_failure_message(
                            saved_path=None,
                            platform_name=ctx.sleep_platform_name,
                        )
                    ) from ctx.sleep_failure_cause
                raise
            finally:
                # Ends the decoder now, also on a failure or fallback restart: a streamed
                # source's helper stops with it instead of waiting for the garbage collector.
                output_frames.close()
        except VideoStageError as error:
            failure = error.__cause__
            if (
                not isinstance(failure, StreamingEncoderError)
                or not failure.retryable
                or cancel_event.is_set()
            ):
                raise
            # Exclude the failed encoder for this job; the next clip may have a size
            # the same hardware supports. Restart inference without a replay file.
            bridge = as_bridge(config.external_ffmpeg)
            assert bridge is not None and bridge.user is not None
            config = replace(
                config,
                external_ffmpeg=replace(
                    bridge,
                    user=replace(bridge.user, encoders=bridge.user.encoders - {failure.encoder}),
                ),
            )
            _emit_clip_notice(engine, warning_callback, _HARDWARE_FALLBACK_NOTE)
            fresh_remaining = RemainingTime(total_frames) if total_frames > 0 else None
            ctx = _build_context(config, model_info, skip_primary_sr, fresh_remaining)
            stages = build_video_stages(ctx)
            load_video_models(ctx)
            if stage_cb is not None:
                stage_cb("reading_frames")
        except ClipStageFallback as fallback_event:
            if restarts >= max_restarts:
                raise VideoStageError("encode", str(fallback_event.error)) from fallback_event.error
            restarts += 1
            config, model_info, skip_primary_sr = _apply_clip_fallback(
                config,
                model_info=model_info,
                skip_primary_sr=skip_primary_sr,
                fallback_event=fallback_event,
                engine=engine,
                preserve_hdr=preserve_hdr,
                precision_str=precision_str,
                warning_callback=warning_callback,
            )
            fresh_remaining = RemainingTime(total_frames) if total_frames > 0 else None
            ctx = _build_context(config, model_info, skip_primary_sr, fresh_remaining)
            stages = build_video_stages(ctx)

    if ctx.sleep_failure_cause is not None:
        partial_saved = bool(output_path) and Path(str(output_path)).is_file()
        raise sleep_recovery.SleepRecoveryError(
            sleep_recovery.sleep_failure_message(
                saved_path=str(output_path) if partial_saved else None,
                platform_name=ctx.sleep_platform_name,
            ),
            partial_output_path=str(output_path) if partial_saved else None,
        ) from ctx.sleep_failure_cause

    completed_at = time.perf_counter()
    partial = is_partial_output(output_path, config.output_video_path)
    if config.container == "sequence":
        actual_seconds = probe_video(
            output_path, image_sequence=True, sequence_fps=encode_fps
        ).duration_seconds
    else:
        actual_seconds = written_seconds(output_path)
    missing_frames = total_frames - ctx.frames_processed
    # An estimated count (duration x average rate) overstates a variable-rate source, so
    # there only a picture that ends early in time says the file was cut off.
    estimated = bool(getattr(probe, "frame_count_estimated", False)) and expected_seconds > 0
    missing_seconds = expected_seconds - actual_seconds if expected_seconds > 0 else 0.0
    if (
        not partial
        and total_frames > 0
        and 0 < ctx.frames_processed < total_frames
        and missing_frames >= 5
        and (
            missing_seconds >= max(1.0, 0.05 * expected_seconds)
            if estimated
            else missing_frames / total_frames >= 0.05 or missing_seconds >= 2.0
        )
    ):
        note = _truncated_source_note(
            actual_seconds, expected_seconds, ctx.frames_processed, total_frames
        )
        if warning_callback is not None:
            warning_callback(note)
        add_note = getattr(engine, "add_note", None)
        if callable(add_note):
            add_note(note)
    return VideoJobResult(
        output_path=output_path,
        frames_processed=ctx.frames_processed,
        partial=partial,
        kept_seconds=actual_seconds if partial else 0.0,
        kept_frames=count_video_frames(output_path) if partial else 0,
        output_duration_seconds=actual_seconds,
        elapsed_seconds=completed_at - job_started_at,
        inference_seconds=(completed_at - (ctx.inference_started_at or completed_at)),
    )


def _format_note_seconds(seconds: float) -> str:
    if seconds >= 60.0:
        whole = round(seconds)
        return f"{whole // 60}:{whole % 60:02d}"
    return f"{seconds:.1f}".rstrip("0").rstrip(".") + " s"


def _truncated_source_note(
    actual_seconds: float, expected_seconds: float, actual_frames: int, expected_frames: int
) -> str:
    if actual_seconds > 0 and expected_seconds > 0:
        return (
            f"Source video ended early after {_format_note_seconds(actual_seconds)} of "
            f"{_format_note_seconds(expected_seconds)} ({actual_frames} of {expected_frames} "
            "frames); the file may be damaged."
        )
    return (
        f"Source video ended early after {actual_frames} of {expected_frames} frames; "
        "the file may be damaged."
    )


def _release_after_last_frame(frames, engine, device_str: str):
    """Free the fix and upscaling models once the last frame has passed through them.

    Interpolating after the upscale, de-flicker and the encoder still work on the last
    frames; on a shared-memory Mac the freed graphics memory is theirs, not the models'.
    """
    yield from frames
    release = getattr(engine, "release_model", None)
    if callable(release):
        release()
    kind = device_str.split(":", 1)[0]
    if kind == "mps" and torch.backends.mps.is_available():
        torch.mps.empty_cache()
    elif kind == "cuda" and torch.cuda.is_available():
        torch.cuda.empty_cache()


def _interpolation_target(
    config: VideoJobConfig, source_fps: float, preserve_hdr: bool, synthesizer
) -> InterpolationTarget | None:
    """Validate the interpolation request before any model loads."""
    target = InterpolationTarget.parse(config.interpolation)
    if config.slow_motion and (target is None or not target.multiplier):
        raise ValueError("Slow motion needs 2× or 4× added frames.")
    if target is None:
        return None
    if config.interpolation_order not in ORDERS:
        raise ValueError("Frame interpolation runs before or after the upscale.")
    if config.fps_override is not None:
        raise ValueError(
            "Frame interpolation keeps the source timing; it cannot be combined with an "
            "FPS override."
        )
    if preserve_hdr:
        raise ValueError(
            "Frame interpolation is not yet available with HDR preservation. "
            "Convert to SDR or turn interpolation off."
        )
    if synthesizer is None:
        raise ValueError("Frame interpolation needs its interpolation model; download it first.")
    if source_fps <= 0:
        raise ValueError("Frame interpolation needs the source frame rate.")
    return target


def process_frame_face_aware(
    engine: InferenceEngine,
    img_tensor: torch.Tensor,
    face_mask: FaceMask,
    general_model_path: str,
    face_model_path: str,
    general_model_info,
    face_model_info,
    device_str: str,
    precision_str: str,
    tile_size: int,
    halo: int,
    cancel_event: threading.Event,
    safe_memory: bool = True,
    face_fidelity: float = 0.7,
    face_threshold_high: float = 0.85,
    face_threshold_low: float = 0.15,
    progress_callback: Callable[[int, int, int], None] | None = None,
    tile_callback: Callable[..., None] | None = None,
    float_output: bool = False,
    bit_depth: int = 8,
) -> np.ndarray:
    """Process a single frame with per-tile model selection.

    Tiles whose core overlaps a face box >= face_threshold_high are run
    through the face model. Tiles with overlap <= face_threshold_low use
    the general model. Boundary tiles run both and are alpha-blended.

    Both models must share the same scale and output channels. Since the
    current face checkpoint has no native fidelity input, ``face_fidelity``
    linearly blends the restored result with a bicubic reconstruction of the
    original inside the smoothed face mask. Non-face pixels keep the general
    model result.

    progress_callback and tile_callback are optional — when provided,
    they receive the same per-tile notifications as the standard
    process_frame path so the GUI's progress bar and progressive
    preview work during face-aware restoration.
    """
    if int(face_model_info.scale) != int(general_model_info.scale):
        raise ValueError("Face and primary checkpoints must have the same native scale.")
    if int(face_model_info.out_channels) != int(general_model_info.out_channels):
        raise ValueError("Face and primary checkpoints must have compatible output channels.")

    _, h, w = img_tensor.shape
    scale = general_model_info.scale
    out_channels = general_model_info.out_channels
    out_shape = (out_channels, h * scale, w * scale)
    out_dtype = np.float32 if float_output else (np.uint16 if bit_depth == 16 else np.uint8)
    out_array = np.zeros(out_shape, dtype=out_dtype)
    float_options = (
        {"float_output": True} if float_output else ({"bit_depth": 16} if bit_depth == 16 else {})
    )
    float_options["tile_size"] = tile_size

    # Load both models once. Subsequent switching via switch_model is
    # instant — no torch reload, no VRAM spike.
    general_safe = _SafeModelInfo(general_model_info, safe_memory)
    face_safe = _SafeModelInfo(face_model_info, safe_memory)
    engine.load_model(general_model_path, device_str, precision_str, general_safe)
    engine.load_model(face_model_path, device_str, precision_str, face_safe)

    device = engine._loaded_device
    precision = engine._loaded_precision

    tiles = list(generate_tiles(w, h, tile_size, halo, scale))
    total_tiles = len(tiles)
    engine.prepare_tiles(tile_size, halo, general_model_path, picture=(h, w))
    engine.prepare_tiles(tile_size, halo, face_model_path, picture=(h, w))

    def identity_core_for(tile) -> np.ndarray:
        """Return the source core bicubic-resampled to the model output size."""
        import torch.nn.functional as functional

        source = img_tensor[
            :,
            tile.core_y : tile.core_y + tile.core_h,
            tile.core_x : tile.core_x + tile.core_w,
        ].unsqueeze(0)
        resized = functional.interpolate(
            source.float(),
            size=(tile.out_h, tile.out_w),
            mode="bicubic",
            align_corners=False,
            antialias=True,
        )
        if float_output:
            return resized.squeeze(0).clamp(0, 1).cpu().numpy()
        if bit_depth == 16:
            return (
                resized.squeeze(0)
                .clamp(0, 1)
                .mul(65535.0)
                .round()
                .to(torch.int32)
                .cpu()
                .numpy()
                .astype(np.uint16, copy=False)
            )
        return resized.squeeze(0).clamp(0, 1).mul(255).round().byte().cpu().numpy()

    for i, tile in enumerate(tiles):
        if cancel_event.is_set():
            raise InterruptedError("Cancelled")

        # Compute face overlap for this tile's core.
        alpha = face_mask_for_tile_core(
            face_mask.mask, tile.core_x, tile.core_y, tile.core_w, tile.core_h
        )
        tile_class = classify_tile(alpha, face_threshold_high, face_threshold_low)

        if tile_callback is not None:
            tile_callback("started", tile, None, i, total_tiles, w * scale, h * scale, tile_size)

        if tile_class == "face":
            engine.switch_model(general_model_path)
            general_core = engine.run_tile(
                tile,
                img_tensor,
                general_model_info,
                device,
                precision,
                halo,
                engine.active_model,
                **float_options,
            )
            identity_core = identity_core_for(tile)
            if face_fidelity <= 0.0:
                core_output = blend_tile_outputs(
                    identity_core,
                    general_core,
                    alpha,
                    fidelity=0.0,
                    identity_output=identity_core,
                )
            else:
                engine.switch_model(face_model_path)
                face_core = engine.run_tile(
                    tile,
                    img_tensor,
                    face_model_info,
                    device,
                    precision,
                    halo,
                    engine.active_model,
                    **float_options,
                )
                core_output = blend_tile_outputs(
                    face_core,
                    general_core,
                    alpha,
                    fidelity=face_fidelity,
                    identity_output=identity_core,
                )
        elif tile_class == "general":
            engine.switch_model(general_model_path)
            core_output = engine.run_tile(
                tile,
                img_tensor,
                general_model_info,
                device,
                precision,
                halo,
                engine.active_model,
                **float_options,
            )
        else:  # boundary
            engine.switch_model(general_model_path)
            general_core = engine.run_tile(
                tile,
                img_tensor,
                general_model_info,
                device,
                precision,
                halo,
                engine.active_model,
                **float_options,
            )
            engine.switch_model(face_model_path)
            face_core = engine.run_tile(
                tile,
                img_tensor,
                face_model_info,
                device,
                precision,
                halo,
                engine.active_model,
                **float_options,
            )
            core_output = blend_tile_outputs(
                face_core,
                general_core,
                alpha,
                fidelity=face_fidelity,
                identity_output=identity_core_for(tile),
            )

        out_array[:, tile.out_y : tile.out_y + tile.out_h, tile.out_x : tile.out_x + tile.out_w] = (
            core_output
        )

        if tile_callback is not None:
            tile_callback(
                "completed", tile, core_output, i + 1, total_tiles, w * scale, h * scale, tile_size
            )

        if progress_callback is not None:
            progress_callback(i + 1, total_tiles, tile_size)

        if device is not None:
            engine.after_tile(device, safe_memory)

    return out_array


@dataclass
class _SafeModelInfo:
    """Wraps a NormalizedModelInfo to expose safe_memory to InferenceEngine.

    InferenceEngine.load_model reads model_info.safe_memory to decide the
    GPU memory ceiling. NormalizedModelInfo does not carry that field, so
    we wrap it transparently for the video path only.
    """

    inner: object
    safe_memory: bool

    def __getattr__(self, name):
        return getattr(self.inner, name)
