"""Composable stream stages for the frame-by-frame video pipeline."""

from __future__ import annotations

import logging
import os
import queue
import threading
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Protocol

import av
import numpy as np
import torch

from . import sleep_recovery
from .deflicker import AnalysisFrame, prepare_analysis_frame
from .frame_interpolation import InterpolationTarget, interpolate_frames
from .grain import add_grain_to_frame
from .hdr import anchor_hdr_detail, anchor_hdr_preview, tone_map_to_sdr
from .inference import InferenceEngine, UnstableRestorationError, VideoFixTileCache
from .live_preview import video_proxy_stride
from .sharpen_steps import SHARPENING_STEPS, FrameFilter
from .stabilise import build_stabilise_stage
from .steps import PHASES, STEPS_BY_ID, resolved_step_params
from .temporal_denoise import build_temporal_denoise_stage
from .video_colour import colour_frames
from .video_io import (
    ClipStageFallback,
    TimedVideoFrame,
    VideoStageError,
    rgb8,
    uint8_chw_to_rgb_hwc,
)
from .vimage_resize import resize_rgb_chw_to_hwc

if TYPE_CHECKING:
    from .eta import RemainingTime
    from .face_detection import FaceMask
    from .sdr_to_hdr import SdrToHdr
    from .video_pipeline import VideoFixStage, VideoJobConfig


def rgb_to_tensor(rgb: np.ndarray) -> torch.Tensor:
    """Convert an HxWx3 uint8 RGB array to a (3, H, W) float32 tensor in [0, 1]."""
    arr = rgb.astype(np.float32)
    arr /= np.float32(255.0)
    return torch.from_numpy(arr).permute(2, 0, 1)


def mix_with_input(strength: float, source: torch.Tensor, fixed: np.ndarray) -> np.ndarray:
    """``source + strength * (fixed - source)`` for a (3, H, W) float ``source`` in [0, 1].

    ``fixed`` is the model's output, 8-bit or float in [0, 1]; the mix keeps its dtype so
    the frame goes on in the depth it would have had without the mix.
    """
    reference = source.detach().cpu().float()
    if tuple(reference.shape[1:]) != tuple(fixed.shape[1:]):
        reference = torch.nn.functional.interpolate(
            reference[None], size=tuple(fixed.shape[1:]), mode="bilinear", align_corners=False
        )[0]
    base = reference.numpy()
    if fixed.dtype == np.uint8:
        base = base * 255.0
        mixed = base + np.float32(strength) * (fixed.astype(np.float32) - base)
        return np.rint(mixed).clip(0, 255).astype(np.uint8)
    mixed = base + np.float32(strength) * (fixed.astype(np.float32) - base)
    return mixed.clip(0.0, 1.0).astype(np.float32)


@dataclass(frozen=True)
class StreamFrame:
    """One video frame plus the per-frame side data carried across stream stages."""

    frame: TimedVideoFrame
    frame_index: int = 0
    source_rgb: np.ndarray | None = None
    source_preview: np.ndarray | None = None
    analysis: AnalysisFrame | None = None
    tensor: torch.Tensor | None = None
    out_chw: np.ndarray | None = None
    faces_source_rgb: np.ndarray | None = None

    def with_pixels(self, rgb: np.ndarray) -> StreamFrame:
        return replace(self, frame=self.frame.with_pixels(rgb), tensor=None, out_chw=None)


class VideoStreamStage(Protocol):
    """Stream transform taking an iterator of frames and yielding transformed frames."""

    def __call__(self, frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]: ...


def _noop_tile_progress(_completed: int, _total: int, _active_tile: int) -> None:
    """Tile timing is reported by ``tile_callback``; the engine requires a callback."""


@dataclass
class VideoChainContext:
    """Shared job configuration, callbacks, and mutable runtime state for stream stages."""

    config: VideoJobConfig
    engine: InferenceEngine
    cancel_event: threading.Event
    preserve_hdr: bool
    transfer: int
    precision_str: str
    fps: float
    interpolation: InterpolationTarget | None
    before_upscale: bool
    total_frames: int
    remaining_time: RemainingTime | None
    model_info: object | None
    native_scale: int
    output_scale: int
    skip_primary_sr: bool
    use_face_aware: bool
    output_width: int
    output_height: int
    job_started_at: float
    colour_index: int | None
    has_preprocess_stages: bool
    stage_offsets: list[float]
    stage_spans: list[float]
    primary_stage_index: int
    frame_started_cb: Callable[[int, int], None] | None
    frame_completed_cb: Callable[[int, int, str], None] | None
    enhanced_frame_cb: Callable[[int, int, np.ndarray], None] | None
    progress_cb: Callable[[int, int, float, float | None], None] | None
    tile_callback: Callable[..., None] | None
    tile_progress_cb: Callable[..., None] | None
    warning_callback: Callable[[str], None] | None
    source_frame_cb: Callable[[int, int, np.ndarray], None] | None
    stage_cb: Callable[..., None] | None
    synthesizer: Any
    keep_partial: bool | Callable[[], bool] | None
    now_fn: Callable[[], float]
    detect_faces_fn: Callable[..., FaceMask]
    process_face_aware_fn: Callable[..., np.ndarray]
    deflicker_fn: Callable[..., Iterator[TimedVideoFrame | np.ndarray]]
    prefetch_fn: Callable[[Iterator[Any], int], Iterator[Any]]
    release_after_last_fn: Callable[[Iterator[Any], Any, str], Iterator[Any]]
    should_keep_partial_fn: Callable[[Any], bool]
    colour_keyframe_interval: int
    inference_started_at: float | None = None
    frames_processed: int = 0
    warned_unstable: set[int] = field(default_factory=set)
    cached_face_mask: FaceMask | None = None
    frames_since_detection: int = 0
    field_order: str = "unknown"
    # The job's SDR to HDR step (core/sdr_to_hdr.py), run on the finished frames.
    sdr_to_hdr: SdrToHdr | None = None
    high_depth_sdr: bool = False
    sleep_detector: Any = None
    rebuild_models_fn: Callable[[], None] | None = None
    sleep_failure_cause: BaseException | None = None
    sleep_platform_name: str | None = None

    def run_gpu_unit(
        self,
        work: Callable[[], Any],
        *,
        rebuild: Callable[[], None] | None = None,
        device_str: str | None = None,
    ) -> Any:
        """Run one GPU frame/pair with single rebuild-and-retry if the OS slept."""
        detector = self.sleep_detector or sleep_recovery.get_sleep_detector()
        target_device = self.config.device_str if device_str is None else device_str
        resolved_device = getattr(self.engine, "_loaded_device", None)
        span = detector.start()
        try:
            return work()
        except Exception as error:  # noqa: BLE001
            if (
                self.cancel_event.is_set()
                or not sleep_recovery.is_sleep_gpu_error(
                    error, target_device, resolved_device=resolved_device
                )
                or not span.slept()
            ):
                raise
            rebuilder = rebuild if rebuild is not None else self.rebuild_models_fn
            try:
                if rebuilder is not None:
                    rebuilder()
                else:
                    sleep_recovery.reset_gpu_after_sleep(target_device)
                if self.cancel_event.is_set():
                    raise InterruptedError("video job cancelled")
                result = work()
            except InterruptedError:
                raise
            except Exception as retry_error:  # noqa: BLE001
                if self.cancel_event.is_set():
                    raise InterruptedError("video job cancelled") from retry_error
                self.sleep_failure_cause = retry_error
                self.sleep_platform_name = detector.platform_name
                raise InterruptedError("video job sleep interrupted") from retry_error
            continued = sleep_recovery.sleep_continued_message(platform_name=detector.platform_name)
            logging.getLogger(__name__).info("%s", continued)
            if self.warning_callback is not None:
                self.warning_callback(continued)
            return result

    @property
    def float_frames(self) -> bool:
        return self.preserve_hdr or self.high_depth_sdr

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise InterruptedError("video job cancelled")

    def mark_inference_started(self) -> None:
        if self.inference_started_at is None:
            self.inference_started_at = self.now_fn()

    def record_tile_eta(self, frame_index: int, stage_index: int, done: int, count: int) -> None:
        if self.remaining_time is None or not count:
            return
        progress_value = (
            frame_index
            + self.stage_offsets[stage_index]
            + self.stage_spans[stage_index] * (done / count)
        )
        if self.has_preprocess_stages and frame_index == 0 and done == 1 and stage_index > 0:
            self.remaining_time.skip_warmup(self.now_fn(), progress_value)
        else:
            self.remaining_time.update(self.now_fn(), progress_value)

    def make_tile_callback(
        self,
        frame_index: int,
        stage_index: int,
        source_rgb: np.ndarray,
        *,
        forward_tiles: bool,
    ) -> Callable[..., None]:
        def _callback(phase, tile, pixels, done, count, image_w, image_h, size) -> None:
            if phase == "completed":
                self.record_tile_eta(frame_index, stage_index, done, count)
            if forward_tiles and self.tile_progress_cb is not None:
                elapsed = self.now_fn() - self.job_started_at
                remaining = self.remaining_time.remaining() if self.remaining_time else None
                self.tile_progress_cb(
                    frame_index, self.total_frames, done, count, elapsed, remaining, size
                )
            if forward_tiles and self.tile_callback is not None:
                if pixels is not None and self.preserve_hdr:
                    # The HDR anchor of a whole 4K tile took ~1 s in the inference thread, and
                    # the live preview keeps ~2 tiles a second and shows a <= 640 px proxy: ask
                    # it first (``wants_pixels(final)`` on the callback), then anchor only the
                    # proxy's samples. The export's own anchor runs later on the whole frame.
                    wants_pixels = getattr(self.tile_callback, "wants_pixels", None)
                    if wants_pixels is not None and not wants_pixels(done >= count):
                        pixels = None
                    else:
                        core = source_rgb[
                            tile.core_y : tile.core_y + tile.core_h,
                            tile.core_x : tile.core_x + tile.core_w,
                        ]
                        pixels = anchor_hdr_preview(
                            core,
                            pixels.transpose(1, 2, 0),
                            self.transfer,
                            video_proxy_stride(*pixels.shape[1:]),
                        ).transpose(2, 0, 1)
                self.tile_callback(phase, tile, pixels, done, count, image_w, image_h, size)

        return _callback

    def warn_unstable(self, stage_index: int, stage: VideoFixStage, error: Exception) -> None:
        if stage_index in self.warned_unstable:
            return
        self.warned_unstable.add(stage_index)
        label = stage.fix or "restoration"
        note = (
            f"The {label} fix ({stage.model_id or stage.model_path}) was "
            f"skipped for one or more frames because the model became "
            f"unstable: {error}"
        )
        if self.warning_callback is not None:
            self.warning_callback(note)
        add_note = getattr(self.engine, "add_note", None)
        if callable(add_note):
            add_note(note)

    def working_tensor(self, item: StreamFrame) -> torch.Tensor:
        if item.tensor is not None:
            return item.tensor
        rgb = item.frame.rgb
        return torch.from_numpy(rgb).permute(2, 0, 1) if self.float_frames else rgb_to_tensor(rgb)


@dataclass(frozen=True)
class VideoStepContext:
    """Per-stage position metadata passed to ``VIDEO_STEP_HANDLERS`` factories."""

    shared: VideoChainContext
    stage_index: int
    report_tiles: bool
    is_final_stage: bool


VideoStepHandler = Callable[["VideoFixStage", VideoStepContext], VideoStreamStage]
_TILE_CACHE_FIX_MODELS = {
    "fbcnn_color": "FBCNN",
    "scunet_color_real_psnr": "SCUNet",
    "denoise_realplksr_1x": "PLKSR",
}


def is_nafnet_model(model_info: object | None, model_id: str = "") -> bool:
    """Whether a video stage runs a NAFNet model guarded by ``_nafnet_unstable``."""
    if str(getattr(model_info, "architecture", "")).lower() == "nafnet":
        return True
    return model_id.lower().startswith("nafnet")


def _run_gpu_unit(
    ctx: Any,
    work: Callable[[], Any],
    *,
    rebuild: Callable[[], None] | None = None,
    device_str: str | None = None,
) -> Any:
    runner = getattr(ctx, "run_gpu_unit", None)
    if callable(runner):
        return runner(work, rebuild=rebuild, device_str=device_str)
    return work()


def _build_fix_model_stage(stage: VideoFixStage, step_ctx: VideoStepContext) -> VideoStreamStage:
    """Build a per-frame 1x restoration model stage (used before or after Colour)."""
    if not stage.model_path or stage.model_info is None:
        raise ValueError(f"Video fix stage {stage.step_id!r} requires a model path and model info.")
    ctx = step_ctx.shared
    halo = max(ctx.config.halo, stage.halo)

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        float_options = {"float_output": True} if ctx.float_frames else {}
        cache_architecture = _TILE_CACHE_FIX_MODELS.get(stage.model_id)
        cache_options = (
            {"frame_cache": VideoFixTileCache()}
            if cache_architecture is not None
            and cache_architecture == getattr(stage.model_info, "architecture", None)
            and isinstance(ctx.engine, InferenceEngine)
            else {}
        )
        for item in frames:
            if step_ctx.report_tiles:
                ctx.check_cancelled()
            if step_ctx.report_tiles:
                source_rgb = item.source_rgb if item.source_rgb is not None else item.frame.rgb
                tile_cb = ctx.make_tile_callback(
                    item.frame_index,
                    step_ctx.stage_index,
                    source_rgb,
                    forward_tiles=step_ctx.is_final_stage,
                )
                tensor = ctx.working_tensor(item)
                progress_cb = _noop_tile_progress
            else:
                tile_cb = None
                tensor = ctx.working_tensor(item)
                progress_cb = lambda *_: None  # noqa: E731

            def _run_fix(_tensor=tensor, _progress_cb=progress_cb, _tile_cb=tile_cb):
                ctx.engine.switch_model(stage.model_path)
                return ctx.engine.process_frame(
                    img_tensor=_tensor,
                    model_info=stage.model_info,
                    tile_size=ctx.config.tile_size,
                    halo=halo,
                    cancel_event=ctx.cancel_event,
                    progress_callback=_progress_cb,
                    safe_memory=ctx.config.safe_memory,
                    **({"tile_callback": _tile_cb} if _tile_cb is not None else {}),
                    whole_frame=True,
                    **float_options,
                    **cache_options,
                )

            try:
                output = _run_gpu_unit(ctx, _run_fix)
            except UnstableRestorationError as error:
                if is_nafnet_model(stage.model_info, stage.model_id):
                    raise ClipStageFallback(
                        stage_index=step_ctx.stage_index,
                        stage=stage,
                        error=error,
                        is_primary=False,
                    ) from error
                ctx.warn_unstable(step_ctx.stage_index, stage, error)
                yield item
                continue

            strength = float(stage.params.get("strength", 1.0))
            if strength < 1.0:
                output = mix_with_input(strength, tensor, output)
            if step_ctx.report_tiles:
                if step_ctx.is_final_stage and not ctx.preserve_hdr:
                    next_tensor = None
                else:
                    next_tensor = (
                        torch.from_numpy(output).to(torch.float32, copy=True)
                        if ctx.float_frames
                        else torch.from_numpy(output).to(torch.float32, copy=True).div_(255.0)
                    )
                yield replace(item, out_chw=output, tensor=next_tensor)
            else:
                yield item.with_pixels(_native_scale_sdr_rgb(output))

    return _stage


def _build_colour_stage(stage: VideoFixStage, step_ctx: VideoStepContext) -> VideoStreamStage:
    """Build the temporal keyframe-propagated Colour stage."""
    if not stage.model_path or stage.model_info is None:
        raise ValueError("Video colour stage requires a model path and model info.")
    ctx = step_ctx.shared
    interval = ctx.colour_keyframe_interval
    halo = max(ctx.config.halo, stage.halo)

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        pending: deque[StreamFrame] = deque()
        prepared = 0
        first_output = False
        first_batch = min(interval + 1, ctx.total_frames or interval + 1)

        def input_pixels() -> Iterator[np.ndarray]:
            nonlocal prepared
            for item in frames:
                pending.append(item)
                # Colour needs a batch of frames before the first one can be finished;
                # until then the frame progress cannot move, so the batch is counted.
                prepared += 1
                if not first_output and ctx.stage_cb is not None:
                    ctx.stage_cb("colour_preparing", prepared, first_batch)
                yield item.frame.rgb

        def colourise(pixels: np.ndarray) -> np.ndarray:
            def _run_colour():
                ctx.engine.switch_model(stage.model_path)
                return ctx.engine.process_frame(
                    img_tensor=rgb_to_tensor(pixels),
                    model_info=stage.model_info,
                    tile_size=ctx.config.tile_size,
                    halo=halo,
                    cancel_event=ctx.cancel_event,
                    progress_callback=lambda *_: None,
                    safe_memory=ctx.config.safe_memory,
                    whole_frame=True,
                )

            result = _run_gpu_unit(ctx, _run_colour)
            return _native_scale_sdr_rgb(result)

        for coloured in colour_frames(input_pixels(), colourise, interval=interval):
            first_output = True
            origin = pending.popleft()
            yield origin.with_pixels(coloured)

    return _stage


def _build_deinterlace_stage(stage: VideoFixStage, step_ctx: VideoStepContext) -> VideoStreamStage:
    ctx = step_ctx.shared
    mode = stage.params.get("mode", "frame")
    parity = stage.params.get("parity", "auto")
    field_order = getattr(ctx, "field_order", "unknown")
    if mode in {"film", "detect", "match", "keep"}:
        # These need the decoder's frame rate and run where the video is decoded
        # (video_normalization.display_frames); frames from anywhere else are refused.
        def decoded_only(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
            for item in frames:
                ctx.check_cancelled()
                if not item.frame.deinterlaced_by_step:
                    raise ValueError("Film and the scan check run where the video is decoded.")
                yield item

        return decoded_only
    if parity == "auto" and field_order == "progressive":

        def passthrough(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
            for item in frames:
                ctx.check_cancelled()
                yield item

        return passthrough
    if parity == "auto":
        parity = field_order if field_order in {"tff", "bff"} else "auto"

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        graph = None
        pending: deque[StreamFrame] = deque()
        emitted = 0

        def drain():
            nonlocal emitted
            while True:
                try:
                    filtered = graph.pull()
                except (av.error.BlockingIOError, av.error.EOFError):
                    break
                ctx.check_cancelled()
                origin = pending[0]
                rgb = filtered.to_ndarray(format=pixel_format)
                if is_float:
                    rgb = rgb.astype(np.float32) / 65535.0
                half = origin.frame.duration / 2
                timing = replace(
                    origin.frame,
                    rgb=rgb,
                    timestamp=origin.frame.timestamp
                    + (half if mode == "field" and emitted % 2 else 0),
                    duration=half if mode == "field" else origin.frame.duration,
                    time_base=origin.frame.time_base / 2
                    if mode == "field"
                    else origin.frame.time_base,
                )
                yield replace(origin, frame=timing, tensor=None, out_chw=None)
                emitted += 1
                if mode == "frame" or emitted % 2 == 0:
                    pending.popleft()

        for item in frames:
            ctx.check_cancelled()
            if item.frame.deinterlaced_by_step:
                # Decoding ran this step where the field flags are; splitting its
                # frames again would pair up two copies of the same moment.
                yield item
                continue
            rgb = item.frame.rgb
            is_float = rgb.dtype == np.float32
            high_depth = rgb.dtype == np.uint16 or is_float
            pixel_format = "rgb48le" if high_depth else "rgb24"
            planar = "gbrp16le" if high_depth else "gbrp"
            if is_float:
                rgb = np.rint(np.clip(rgb, 0, 1) * 65535).astype(np.uint16)
            frame = av.VideoFrame.from_ndarray(rgb, format=pixel_format)
            frame.pts = item.frame.index
            frame.time_base = item.frame.duration
            if graph is None:
                graph = av.filter.Graph()
                source = graph.add_buffer(template=frame)
                convert = graph.add("format", f"pix_fmts={planar}")
                deinterlace = graph.add(
                    "bwdif",
                    f"mode=send_{'field' if mode == 'field' else 'frame'}:parity={parity}:deint=all",
                )
                sink = graph.add("buffersink")
                source.link_to(convert)
                convert.link_to(deinterlace)
                deinterlace.link_to(sink)
                graph.configure()
            pending.append(item)
            graph.push(frame)
            yield from drain()
        if graph is not None:
            graph.push(None)
            yield from drain()

    return _stage


def _build_grain_stage(stage: VideoFixStage, step_ctx: VideoStepContext) -> VideoStreamStage:
    """Film grain on the finished frames: a new pattern on every frame (core/grain.py)."""
    ctx = step_ctx.shared
    params = resolved_step_params(stage.step_id, stage.params)

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        # The frame's place in the output, not in the source: frames added by interpolation
        # get patterns of their own too.
        for number, item in enumerate(frames):
            ctx.check_cancelled()
            rgb = add_grain_to_frame(
                item.frame.rgb,
                strength=int(params["strength"]),
                seed=int(params["seed"]),
                frame=number,
                size=float(params["size"]),
                colour=bool(params["colour"]),
            )
            yield item if rgb is item.frame.rgb else item.with_pixels(rgb)

    return _stage


# Dispatch video preprocessing/fix/grade steps by registry step id.
VIDEO_STEP_HANDLERS: dict[str, VideoStepHandler] = {
    "deinterlace": _build_deinterlace_stage,
    "stabilise": build_stabilise_stage,
    "temporal_denoise": build_temporal_denoise_stage,
    "grain": _build_grain_stage,
    "blur": _build_fix_model_stage,
    "jpeg": _build_fix_model_stage,
    "noise": _build_fix_model_stage,
    "colour": _build_colour_stage,
    "restore": _build_fix_model_stage,
}


class _SleepRecoveringSynthesizer:
    """Wrap an interpolation synthesizer so a sleep-caused GPU failure rebuilds once."""

    def __init__(self, inner: Any, ctx: VideoChainContext) -> None:
        self._inner = inner
        self._ctx = ctx

    def _rebuild(self) -> None:
        device = getattr(self._inner, "device", None)
        device_str = str(device) if device is not None else self._ctx.config.device_str
        sleep_recovery.reset_gpu_after_sleep(device_str)
        model = getattr(self._inner, "model", None)
        if model is not None and device is not None and getattr(device, "type", "cpu") != "cpu":
            dtype = torch.float16 if getattr(self._inner, "half", False) else torch.float32
            self._inner.model = model.to("cpu").to(device, dtype)

    def synthesize(self, first, second, timesteps, cancel_event=None):
        device = getattr(self._inner, "device", None)
        device_str = str(device) if device is not None else self._ctx.config.device_str
        return _run_gpu_unit(
            self._ctx,
            lambda: self._inner.synthesize(first, second, timesteps, cancel_event),
            rebuild=self._rebuild,
            device_str=device_str,
        )

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _interpolate_before_stage(ctx: VideoChainContext) -> VideoStreamStage:
    assert ctx.interpolation is not None
    target = ctx.interpolation

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        # On this thread, not the decoder's: one thread drives the GPU.
        if ctx.synthesizer is not None and hasattr(ctx.synthesizer, "configure_for_job"):
            ratio = (
                max(1.0, target.output_fps(ctx.fps) / ctx.fps)
                if ctx.fps > 0
                else float(target.multiplier or 2)
            )
            expected_synthesized = max(0, round(ctx.total_frames * (1.0 - 1.0 / ratio)))
            ctx.synthesizer.configure_for_job(expected_synthesized)
        synthesizer = (
            _SleepRecoveringSynthesizer(ctx.synthesizer, ctx)
            if ctx.synthesizer is not None
            else None
        )
        timed = interpolate_frames(
            (item.frame for item in frames), target, synthesizer, ctx.cancel_event
        )
        for frame in timed:
            yield StreamFrame(frame=frame)

    return _stage


def _capture_source_side_data_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Capture 640 px preview and de-flicker analysis before Colour / pre-Colour fixes."""

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        for item in frames:
            ctx.check_cancelled()
            ctx.mark_inference_started()
            rgb = item.frame.rgb
            preview = None
            if ctx.source_frame_cb is not None:
                stride = max(1, int(np.ceil(max(rgb.shape[:2]) / 640)))
                preview = rgb[::stride, ::stride].copy()
                if ctx.high_depth_sdr:
                    preview = rgb8(preview)
            analysis = prepare_analysis_frame(rgb) if ctx.config.deflicker else None
            yield replace(item, source_preview=preview, analysis=analysis)

    return _stage


def _frame_begin_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Fire frame-start/source callbacks and initialize the per-frame working state."""

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        for output_frame_index, item in enumerate(frames):
            ctx.check_cancelled()
            ctx.mark_inference_started()
            rgb = item.frame.rgb
            if ctx.frame_started_cb is not None:
                ctx.frame_started_cb(output_frame_index, ctx.total_frames)
            if ctx.source_frame_cb is not None:
                source = item.source_preview if item.source_preview is not None else rgb
                ctx.source_frame_cb(output_frame_index, ctx.total_frames, source)
            analysis = item.analysis
            if ctx.config.deflicker and analysis is None:
                analysis = prepare_analysis_frame(rgb)
            # Defer float32 tensor conversion until a neural stage asks for it via
            # ``ctx.working_tensor(item)``, so non-neural jobs (stabilise, temporal denoise,
            # RIFE, SDR-to-HDR) never allocate an unused 100 MB float32 copy at 4K.
            out_chw = rgb.transpose(2, 0, 1) if ctx.colour_index is not None else None
            yield replace(
                item,
                frame_index=output_frame_index,
                source_rgb=rgb if (ctx.preserve_hdr or ctx.use_face_aware) else None,
                analysis=analysis,
                tensor=None,
                out_chw=out_chw,
            )

    return _stage


def _primary_upscale_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Run the primary SR/restoration checkpoint (general or face-aware)."""

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        float_options = {"float_output": True} if ctx.float_frames else {}
        for item in frames:
            source_rgb = item.source_rgb if item.source_rgb is not None else item.frame.rgb
            tensor = ctx.working_tensor(item)
            observed_tile = ctx.make_tile_callback(
                item.frame_index,
                ctx.primary_stage_index,
                source_rgb,
                forward_tiles=True,
            )
            if ctx.use_face_aware:
                if (
                    ctx.cached_face_mask is None
                    or ctx.frames_since_detection >= ctx.config.face_detection_interval
                ):
                    detect_input = (
                        tone_map_to_sdr(source_rgb, ctx.transfer, 9)
                        if ctx.preserve_hdr
                        else rgb8(source_rgb)
                    )
                    ctx.cached_face_mask = ctx.detect_faces_fn(
                        detect_input, cancel_event=ctx.cancel_event
                    )
                    ctx.frames_since_detection = 0
                else:
                    ctx.frames_since_detection += 1

                if ctx.cached_face_mask.has_faces:
                    out_chw = _run_gpu_unit(
                        ctx,
                        lambda _tensor=tensor, _tile=observed_tile: ctx.process_face_aware_fn(
                            engine=ctx.engine,
                            img_tensor=_tensor,
                            face_mask=ctx.cached_face_mask,
                            general_model_path=ctx.config.model_path,
                            face_model_path=ctx.config.face_model_path,
                            general_model_info=ctx.model_info,
                            face_model_info=ctx.config.face_model_info,
                            device_str=ctx.config.device_str,
                            precision_str=ctx.precision_str,
                            tile_size=ctx.config.tile_size,
                            halo=ctx.config.halo,
                            cancel_event=ctx.cancel_event,
                            safe_memory=ctx.config.safe_memory,
                            face_fidelity=ctx.config.face_fidelity,
                            tile_callback=_tile,
                            **float_options,
                        ),
                    )
                else:
                    # No faces detected — use the general model. The face model was
                    # loaded last, and a frame with faces leaves either one active.
                    def _run_general_no_face(_tensor=tensor, _tile=observed_tile):
                        ctx.engine.switch_model(ctx.config.model_path)
                        return ctx.engine.process_frame(
                            img_tensor=_tensor,
                            model_info=ctx.model_info,
                            tile_size=ctx.config.tile_size,
                            halo=ctx.config.halo,
                            cancel_event=ctx.cancel_event,
                            progress_callback=_noop_tile_progress,
                            safe_memory=ctx.config.safe_memory,
                            tile_callback=_tile,
                            whole_frame=True,
                            expected_video_frames=ctx.total_frames,
                            **float_options,
                        )

                    out_chw = _run_gpu_unit(ctx, _run_general_no_face)
            else:

                def _run_primary(_tensor=tensor, _tile=observed_tile):
                    if ctx.has_preprocess_stages or ctx.config.faces is not None:
                        ctx.engine.switch_model(ctx.config.model_path)
                    return ctx.engine.process_frame(
                        img_tensor=_tensor,
                        model_info=ctx.model_info,
                        tile_size=ctx.config.tile_size,
                        halo=ctx.config.halo,
                        cancel_event=ctx.cancel_event,
                        progress_callback=_noop_tile_progress,
                        safe_memory=ctx.config.safe_memory,
                        tile_callback=_tile,
                        whole_frame=True,
                        expected_video_frames=ctx.total_frames,
                        **float_options,
                    )

                try:
                    out_chw = _run_gpu_unit(ctx, _run_primary)
                except UnstableRestorationError as error:
                    if (
                        ctx.native_scale == 1
                        and ctx.output_scale == 1
                        and is_nafnet_model(ctx.model_info, ctx.config.primary_model_id)
                    ):
                        raise ClipStageFallback(
                            stage_index=None,
                            stage=None,
                            error=error,
                            is_primary=True,
                        ) from error
                    raise
            if ctx.config.primary_strength < 1.0:
                out_chw = mix_with_input(ctx.config.primary_strength, tensor, out_chw)
            faces_source_rgb = None
            if (
                ctx.config.faces is not None
                and ctx.config.faces.small_model_path
                and not ctx.preserve_hdr
            ):
                faces_source_rgb = np.ascontiguousarray(
                    tensor.detach().cpu().float().permute(1, 2, 0).numpy()
                )
            yield replace(item, out_chw=out_chw, faces_source_rgb=faces_source_rgb)

    return _stage


def _native_scale_sdr_rgb(chw: np.ndarray) -> np.ndarray:
    # The tiled video engine writes into an interleaved allocation. Use that
    # allocation directly when handing the native-size frame to the encoder.
    if (
        os.environ.get("LOCALSR_DISABLE_NATIVE_RGB_VIEW") != "1"
        and chw.ndim == 3
        and chw.dtype == np.uint8
        and chw.shape[0] == 3
    ):
        rgb = chw.transpose(1, 2, 0)
        if rgb.flags.c_contiguous:
            return rgb
    return uint8_chw_to_rgb_hwc(chw)


def _resize_and_anchor_frame(item: StreamFrame, ctx: VideoChainContext) -> StreamFrame:
    """Convert one frame's model output to target RGB, resize when requested, and anchor HDR."""
    source_rgb = item.source_rgb if item.source_rgb is not None else item.frame.rgb
    out_chw = item.out_chw
    if ctx.skip_primary_sr:
        if ctx.preserve_hdr:
            if out_chw is not None and item.tensor is not None:
                out_rgb = item.tensor.permute(1, 2, 0).clamp(0, 1).numpy().copy()
                out_rgb = anchor_hdr_detail(source_rgb, out_rgb, ctx.transfer)
            else:
                out_rgb = item.frame.rgb
        else:
            out_rgb = _native_scale_sdr_rgb(out_chw) if out_chw is not None else item.frame.rgb
    elif ctx.float_frames:
        assert out_chw is not None
        out_rgb = out_chw.transpose(1, 2, 0)
        if ctx.output_scale != ctx.native_scale:
            out_rgb = (
                torch.nn.functional.interpolate(
                    torch.from_numpy(out_chw).unsqueeze(0),
                    size=(ctx.output_height, ctx.output_width),
                    mode="bicubic",
                    align_corners=False,
                    antialias=True,
                )[0]
                .permute(1, 2, 0)
                .clamp(0, 1)
                .numpy()
                .copy()
            )
        if ctx.preserve_hdr:
            out_rgb = anchor_hdr_detail(source_rgb, out_rgb, ctx.transfer)
    else:
        assert out_chw is not None
        if ctx.output_scale != ctx.native_scale:
            out_rgb = resize_rgb_chw_to_hwc(out_chw, (ctx.output_width, ctx.output_height))
        else:
            out_rgb = _native_scale_sdr_rgb(out_chw)
    return replace(item.with_pixels(out_rgb), source_rgb=None, out_chw=None)


def _resize_and_anchor_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Convert model output to target RGB, resize when requested, and anchor HDR detail.

    When resizing or HDR detail adaptation runs, work executes on a dedicated worker thread
    bounded to one frame in flight (``N = 1`` in the worker) so frame ``i``'s CPU resample
    overlaps frame ``i + 1``'s inference without touching ``ctx.engine`` or changing bytes.
    """
    use_worker = (
        not ctx.skip_primary_sr and ctx.output_scale != ctx.native_scale
    ) or ctx.preserve_hdr

    def _serial_stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        for item in frames:
            yield _resize_and_anchor_frame(item, ctx)

    if not use_worker:
        return _serial_stage

    def _worker_stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        in_queue: queue.Queue[StreamFrame | object] = queue.Queue(maxsize=1)
        out_queue: queue.Queue[tuple[StreamFrame | None, BaseException | None]] = queue.Queue(
            maxsize=1
        )
        stop = threading.Event()
        sentinel = object()
        worker: threading.Thread | None = None
        pending = False

        def work() -> None:
            while not stop.is_set():
                try:
                    entry = in_queue.get(timeout=0.02)
                except queue.Empty:
                    continue
                if entry is sentinel or stop.is_set():
                    return
                try:
                    resized = _resize_and_anchor_frame(entry, ctx)  # type: ignore[arg-type]
                    entry = None
                except BaseException as error:  # noqa: BLE001 - re-raised by consumer
                    entry = None
                    while not stop.is_set():
                        try:
                            out_queue.put((None, error), timeout=0.02)
                            return
                        except queue.Full:
                            continue
                    return
                while not stop.is_set():
                    try:
                        out_queue.put((resized, None), timeout=0.02)
                        resized = None
                        break
                    except queue.Full:
                        continue

        def take_result() -> StreamFrame:
            nonlocal pending
            while True:
                ctx.check_cancelled()
                try:
                    result, error = out_queue.get(timeout=0.02)
                except queue.Empty:
                    continue
                pending = False
                if error is not None:
                    raise error
                assert result is not None
                return result

        def submit(item: StreamFrame) -> None:
            nonlocal worker, pending
            if worker is None:
                worker = threading.Thread(target=work, name="localsr-video-resize", daemon=True)
                worker.start()
            while True:
                ctx.check_cancelled()
                try:
                    in_queue.put(item, timeout=0.02)
                    pending = True
                    return
                except queue.Full:
                    continue

        try:
            for item in frames:
                ctx.check_cancelled()
                if pending:
                    ready = take_result()
                    submit(item)
                    yield ready
                else:
                    submit(item)
            if pending:
                yield take_result()
        finally:
            stop.set()
            if worker is not None:
                try:
                    in_queue.put_nowait(sentinel)
                except queue.Full:
                    pass
                while True:
                    try:
                        out_queue.get_nowait()
                    except queue.Empty:
                        break
                worker.join()
            close = getattr(frames, "close", None)
            if callable(close):
                close()

    return _worker_stage


def _postprocess_stage(stage: VideoFixStage, ctx: VideoChainContext) -> VideoStreamStage:
    """A model-less step (Dehalo, Natural sharpen) on every frame at its final size."""
    frame_filter = FrameFilter(stage.step_id, stage.params, ctx.output_scale)

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        for item in frames:
            ctx.check_cancelled()
            yield item.with_pixels(frame_filter(item.frame.rgb))

    return _stage


def _faces_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Restore the faces of each finished frame (core/faces/video.py): tracked from frame to
    frame, steadied and faded, with the face model's change pasted in. Only the pixels the
    change reaches are rewritten, so a frame without a face is returned as it came."""
    faces = ctx.config.faces
    assert faces is not None

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        from . import face_detection
        from .faces.model import torch_restorer
        from .faces.restore import MIN_SOURCE_EYE_DISTANCE, FaceSettings
        from .faces.video import VideoFaceRestorer

        restorer: VideoFaceRestorer | None = None

        def _ensure_restorer() -> VideoFaceRestorer:
            nonlocal restorer
            if restorer is None:
                landmarker = faces.landmarker
                if landmarker is None:
                    bundle = face_detection._detector_model_path(
                        store=None, cancel_event=ctx.cancel_event, allow_download=True
                    )
                    landmarker = face_detection.landmarker_for(bundle)
                module, device, precision = ctx.engine.loaded_model(faces.model_path)
                if faces.small_model_path:
                    s_mod, s_dev, s_prec = ctx.engine.loaded_model(faces.small_model_path)
                    restorer = VideoFaceRestorer(
                        landmarker,
                        torch_restorer(module, device, precision, batch=1),
                        FaceSettings(
                            strength=faces.strength,
                            min_source_eye_distance=MIN_SOURCE_EYE_DISTANCE,
                        ),
                        small_restore=torch_restorer(s_mod, s_dev, s_prec, batch=1),
                        fps=ctx.fps,
                        detect_every=faces.detect_every,
                    )
                else:
                    restorer = VideoFaceRestorer(
                        landmarker,
                        torch_restorer(module, device, precision, batch=1),
                        FaceSettings(strength=faces.strength),
                        fps=ctx.fps,
                        detect_every=faces.detect_every,
                    )
            return restorer

        def _rebuild_faces() -> None:
            nonlocal restorer
            restorer = None
            if ctx.rebuild_models_fn is not None:
                ctx.rebuild_models_fn()
            else:
                sleep_recovery.reset_gpu_after_sleep(ctx.config.device_str)

        for item in frames:
            ctx.check_cancelled()
            rgb = item.frame.rgb
            is_float = np.issubdtype(rgb.dtype, np.floating)
            source = (
                rgb.astype(np.float32, copy=False) if is_float else rgb.astype(np.float32) / 255.0
            )
            pre_upscale = item.faces_source_rgb
            if pre_upscale is not None:
                item = replace(item, faces_source_rgb=None)

            def _run_faces(_source=source, _pre=pre_upscale):
                active_restorer = _ensure_restorer()
                ctx.engine.switch_model(faces.model_path)
                if _pre is not None:
                    return active_restorer.process(_source, source_frame=_pre)
                return active_restorer.process(_source)

            restored = _run_gpu_unit(ctx, _run_faces, rebuild=_rebuild_faces)
            if restored is source:
                yield item
                continue
            touched = np.any(restored != source, axis=2)
            has_touched = bool(touched.any())
            if has_touched:
                rgb = rgb.copy()
                rgb[touched] = (
                    restored[touched].astype(rgb.dtype, copy=False)
                    if is_float
                    else np.rint(restored[touched] * 255.0).astype(np.uint8)
                )
            yield item.with_pixels(rgb) if has_touched else item
        # Every frame went through: say so when no face was restored, as a photo does.
        add_note = getattr(ctx.engine, "add_note", None)
        if restorer is not None and not restorer.faces_restored and callable(add_note):
            add_note(
                "The faces were too small to restore."
                if restorer.faces_seen
                else "No faces were found."
            )

    return _stage


def _frame_complete_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Record frame completion, preview, and progress/ETA updates."""

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        for item in frames:
            out_rgb = item.frame.rgb
            ctx.frames_processed += 1
            if ctx.enhanced_frame_cb is not None:
                ctx.enhanced_frame_cb(item.frame_index, ctx.total_frames, out_rgb)
            if ctx.frame_completed_cb is not None:
                ctx.frame_completed_cb(item.frame_index, ctx.total_frames, "")
            if ctx.progress_cb is not None:
                now = ctx.now_fn()
                if ctx.remaining_time is not None:
                    ctx.remaining_time.update(now, ctx.frames_processed)
                ctx.progress_cb(
                    min(ctx.frames_processed, max(0, ctx.total_frames - 1))
                    if ctx.interpolation is not None
                    and not ctx.before_upscale
                    and ctx.total_frames > 0
                    else ctx.frames_processed,
                    ctx.total_frames,
                    now - ctx.job_started_at,
                    ctx.remaining_time.remaining() if ctx.remaining_time else None,
                )
            yield item

    return _stage


def _deflicker_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Apply temporal source-driven de-flicker using attached AnalysisFrame side data."""

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        def report_deflicker(index: int) -> None:
            if ctx.stage_cb is not None:
                ctx.stage_cb("deflickering", index + 1, ctx.total_frames)

        def paired():
            for item in frames:
                assert item.analysis is not None
                yield (item.frame, item.analysis)

        smoothed = ctx.deflicker_fn(
            paired(),
            ctx.config.deflicker_window,
            ctx.cancel_event,
            report_deflicker,
            keep=lambda: ctx.should_keep_partial_fn(
                ctx.config.keep_partial if ctx.keep_partial is None else ctx.keep_partial
            ),
            device_str=ctx.config.device_str,
        )
        for frame in smoothed:
            yield StreamFrame(frame=frame)

    return _stage


def _interpolate_after_stage(ctx: VideoChainContext) -> VideoStreamStage:
    assert ctx.interpolation is not None
    target = ctx.interpolation

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        if ctx.synthesizer is not None and hasattr(ctx.synthesizer, "configure_for_job"):
            expected_synthesized = max(
                0, target.expected_frames(ctx.total_frames, ctx.fps) - ctx.total_frames
            )
            ctx.synthesizer.configure_for_job(expected_synthesized)
        synthesizer = (
            _SleepRecoveringSynthesizer(ctx.synthesizer, ctx)
            if ctx.synthesizer is not None
            else None
        )
        # A keeping stop still writes the frames the upscale finished (bug hunt V10).
        timed = interpolate_frames(
            (item.frame for item in frames),
            target,
            synthesizer,
            ctx.cancel_event,
            keep=lambda: ctx.should_keep_partial_fn(
                ctx.config.keep_partial if ctx.keep_partial is None else ctx.keep_partial
            ),
        )
        for frame in timed:
            yield StreamFrame(frame=frame)
        if ctx.progress_cb is not None:
            ctx.progress_cb(
                ctx.frames_processed,
                ctx.total_frames,
                ctx.now_fn() - ctx.job_started_at,
                ctx.remaining_time.remaining() if ctx.remaining_time else None,
            )

    return _stage


def _slow_motion_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Play the frames the chain made over ``factor`` times as long, at their own rate."""
    assert ctx.interpolation is not None
    factor = ctx.interpolation.multiplier

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        origin: Fraction | None = None
        for item in frames:
            frame = item.frame
            if origin is None:
                origin = frame.timestamp
            stretched = replace(
                frame,
                timestamp=origin + (frame.timestamp - origin) * factor,
                duration=frame.duration * factor,
            )
            yield replace(item, frame=stretched)

    return _stage


def _sdr_to_hdr_stage(ctx: VideoChainContext) -> VideoStreamStage:
    """Expand the finished SDR frames to HDR: the last step, after every SDR-only one."""
    convert = ctx.sdr_to_hdr
    assert convert is not None

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        device_str = str(getattr(convert, "device", getattr(ctx.config, "device_str", "cpu")))
        for item in frames:
            ctx.check_cancelled()
            converted = _run_gpu_unit(
                ctx,
                lambda rgb=item.frame.rgb: convert(rgb),
                rebuild=lambda: sleep_recovery.reset_gpu_after_sleep(device_str),
                device_str=device_str,
            )
            yield replace(item, frame=item.frame.with_pixels(converted))

    return _stage


def _is_geometry(stage: VideoFixStage) -> bool:
    step = STEPS_BY_ID.get(stage.step_id)
    return step is not None and step.phase == "geometry"


def _require_sdr_for_finish(ctx: VideoChainContext) -> VideoStreamStage:
    """Refuse Faces, Dehalo, Natural sharpen and Film grain on frames that carry preserved PQ/HLG: the decoder
    gives SDR frames as RGB8 and preserved PQ/HLG as float. A 10-bit SDR export gives float
    frames too, but they are SDR, and the steps take them."""

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        for item in frames:
            if ctx.preserve_hdr or (item.frame.rgb.dtype != np.uint8 and not ctx.high_depth_sdr):
                raise VideoStageError(
                    "decode",
                    "Faces, Dehalo, Natural sharpen and Film grain are not available with HDR "
                    "preservation. Choose Convert to SDR or turn off the finish steps.",
                )
            yield item

    return _stage


# Steps that run on the decoded frames, ahead of frames added before upscaling and of every
# fix: the geometry steps, then Temporal denoise (it averages real frames, never invented ones).
def _runs_on_decoded_frames(stage: VideoFixStage) -> bool:
    return _is_geometry(stage) or stage.step_id == "temporal_denoise"


def _decoded_frame_order(entry: tuple[int, VideoFixStage]) -> tuple[int, int]:
    step = STEPS_BY_ID[entry[1].step_id]
    return PHASES.index(step.phase), step.order


def _dispatch_preprocess_stage(
    stage: VideoFixStage,
    ctx: VideoChainContext,
    stage_index: int,
    *,
    report_tiles: bool,
    is_final_stage: bool,
) -> VideoStreamStage:
    handler = VIDEO_STEP_HANDLERS.get(stage.step_id)
    if handler is None:
        raise ValueError(f"No video handler registered for step {stage.step_id!r}.")
    step_ctx = VideoStepContext(
        shared=ctx,
        stage_index=stage_index,
        report_tiles=report_tiles,
        is_final_stage=is_final_stage,
    )
    return handler(stage, step_ctx)


# Per-queue frame-byte budgets for background prefetch queues. Keeps decode/encode
# overlap at 4K (at least 1 frame in flight) without holding 600 MB of 4K float32 frames.
_INPUT_PREFETCH_BUDGET_BYTES = 64 * 1024 * 1024
_OUTPUT_PREFETCH_BUDGET_BYTES = 32 * 1024 * 1024


def _prefetch_depth(
    width: int, height: int, bytes_per_pixel: int, max_depth: int, budget_bytes: int
) -> int:
    if width <= 0 or height <= 0:
        return max_depth
    frame_bytes = max(1, int(width) * int(height) * max(1, int(bytes_per_pixel)))
    return max(1, min(max_depth, budget_bytes // frame_bytes))


def build_video_stages(ctx: VideoChainContext) -> list[VideoStreamStage]:
    """Build the ordered stream stages from ``ctx.config`` without executing them."""
    stages: list[VideoStreamStage] = []
    finishing = [
        stage for stage in ctx.config.postprocess_stages if stage.step_id in SHARPENING_STEPS
    ]
    scale = max(1, int(getattr(ctx, "output_scale", 1) or 1))
    out_width = int(getattr(ctx, "output_width", 0) or 0)
    out_height = int(getattr(ctx, "output_height", 0) or 0)
    input_width = out_width // scale if out_width > 0 else 0
    input_height = out_height // scale if out_height > 0 else 0
    float_frames = bool(getattr(ctx, "float_frames", False))
    sdr_to_hdr = getattr(ctx, "sdr_to_hdr", None)
    input_bpp = 12 if float_frames else 3
    output_bpp = 12 if (float_frames or sdr_to_hdr is not None) else 3
    input_prefetch = _prefetch_depth(
        input_width, input_height, input_bpp, 4, _INPUT_PREFETCH_BUDGET_BYTES
    )
    output_prefetch = _prefetch_depth(
        out_width, out_height, output_bpp, 2, _OUTPUT_PREFETCH_BUDGET_BYTES
    )
    if ctx.config.postprocess_stages or ctx.config.faces is not None:
        stages.append(_require_sdr_for_finish(ctx))
    if ctx.colour_index is None:
        stages.append(lambda s, d=input_prefetch: ctx.prefetch_fn(s, d))
    # Geometry and Temporal denoise run on the decoded frames in registry order (Deinterlace,
    # Stabilise, then Temporal denoise), before frames are added and before the side data of
    # the live pictures is taken.
    geometry = sorted(
        (
            (idx, stage)
            for idx, stage in enumerate(ctx.config.preprocess_stages)
            if _runs_on_decoded_frames(stage)
        ),
        key=_decoded_frame_order,
    )
    for idx, stage in geometry:
        stages.append(
            _dispatch_preprocess_stage(stage, ctx, idx, report_tiles=False, is_final_stage=False)
        )
    if ctx.before_upscale and ctx.interpolation is not None:
        stages.append(_interpolate_before_stage(ctx))

    preprocess = ctx.config.preprocess_stages
    if ctx.colour_index is not None:
        stages.append(_capture_source_side_data_stage(ctx))
        for idx, stage in enumerate(preprocess[: ctx.colour_index]):
            if _runs_on_decoded_frames(stage):
                continue
            stages.append(
                _dispatch_preprocess_stage(
                    stage, ctx, idx, report_tiles=False, is_final_stage=False
                )
            )
        colour_stage = preprocess[ctx.colour_index]
        stages.append(
            _dispatch_preprocess_stage(
                colour_stage, ctx, ctx.colour_index, report_tiles=False, is_final_stage=False
            )
        )
        after_colour_start = ctx.colour_index + 1
    else:
        after_colour_start = 0

    stages.append(_frame_begin_stage(ctx))

    for idx in range(after_colour_start, len(preprocess)):
        stage = preprocess[idx]
        if _runs_on_decoded_frames(stage):
            continue
        is_final = ctx.skip_primary_sr and idx == len(preprocess) - 1
        stages.append(
            _dispatch_preprocess_stage(stage, ctx, idx, report_tiles=True, is_final_stage=is_final)
        )

    if not ctx.skip_primary_sr:
        stages.append(_primary_upscale_stage(ctx))
    stages.append(_resize_and_anchor_stage(ctx))
    if ctx.config.faces is not None:
        stages.append(_faces_stage(ctx))
    for stage in sorted(finishing, key=lambda candidate: STEPS_BY_ID[candidate.step_id].order):
        stages.append(_postprocess_stage(stage, ctx))
    stages.append(_frame_complete_stage(ctx))
    stages.append(lambda s: ctx.release_after_last_fn(s, ctx.engine, ctx.config.device_str))

    if ctx.config.deflicker:
        stages.append(_deflicker_stage(ctx))
    if ctx.interpolation is not None and not ctx.before_upscale:
        stages.append(_interpolate_after_stage(ctx))
    if ctx.config.slow_motion:
        stages.append(_slow_motion_stage(ctx))
    # Film grain sees every frame the job writes, and runs before SDR to HDR; Dehalo and
    # Natural sharpen ran earlier, between the resize and the frame report.
    for idx, stage in enumerate(ctx.config.postprocess_stages):
        if stage.step_id in SHARPENING_STEPS:
            continue
        stages.append(
            _dispatch_preprocess_stage(stage, ctx, idx, report_tiles=False, is_final_stage=False)
        )
    if ctx.sdr_to_hdr is not None:
        stages.append(_sdr_to_hdr_stage(ctx))
    if ctx.colour_index is None:
        stages.append(lambda s, d=output_prefetch: ctx.prefetch_fn(s, d))
    return stages


def run_video_chain(
    source_frames: Iterator[TimedVideoFrame],
    ctx: VideoChainContext,
    stages: list[VideoStreamStage] | None = None,
) -> Iterator[TimedVideoFrame]:
    """Compose and run the full video stream chain, yielding frames for the encoder."""
    built = build_video_stages(ctx) if stages is None else stages
    stream: Iterator[StreamFrame] = (StreamFrame(frame=frame) for frame in source_frames)
    for stage in built:
        stream = stage(stream)
    for item in stream:
        yield item.frame
