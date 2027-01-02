"""Live ×2 (Labs): whole video frames through a tiny PULSE ×2 model on the Neural Engine.

The frame-by-frame video path runs tiles, per-frame tensor copies and the encoder one after
another, which keeps a 720p clip near 3 fps on an M1 Pro. The live mode instead streams three
stages side by side, each behind a small bounded queue: decoding, one whole-frame Core ML call
per frame (the measured 720p program in ``coreml_runtime.MEASURED_PULSE_WHOLE_FRAMES``), and
the encoder. Core ML called through PyObjC and PyTorch's copies release the GIL, so the stages
overlap. A stop ends every stage at its next frame.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from .model_catalog import LIVE_ENGINE_KIND, LIVE_MODEL_ID, VIDEO_CATALOG_BY_ID
from .video_engines import live_runtime_issue

logger = logging.getLogger(__name__)

ENGINE_KIND = LIVE_ENGINE_KIND
MODEL_ID = LIVE_MODEL_ID
SCALE = 2
# The program shapes measured for the model: 1280x720 landscape and its portrait turn.
# Smaller frames are padded into the program; larger ones are refused.
LANDSCAPE_SHAPE = (720, 1280)
PORTRAIT_SHAPE = (1280, 720)
# Frames in flight between two stages. Four 1440p frames are 44 MB.
QUEUE_DEPTH = 4

NO_NEURAL_ENGINE = (
    "Live ×2 could not start on the Neural Engine of this Mac. Choose another video model."
)


class LiveVideoUnavailable(RuntimeError):
    """The live mode cannot run this job; the message is fit for the status bar."""


def runtime_issue() -> str | None:
    """Why this engine cannot offer the live mode, or None (video_engines.live_runtime_issue)."""
    return live_runtime_issue()


def too_large_message(width: int, height: int) -> str:
    return (
        f"Live ×2 works on videos up to 1280×720 (or 720×1280 upright); this one is "
        f"{width}×{height}. Choose another video model, or a smaller copy of the video."
    )


def program_shape(width: int, height: int) -> tuple[int, int] | None:
    """The (height, width) program a ``width`` x ``height`` frame runs in, or None if too large."""
    if width <= 0 or height <= 0:
        return None
    for shape in (LANDSCAPE_SHAPE, PORTRAIT_SHAPE) if width >= height else (PORTRAIT_SHAPE,):
        if height <= shape[0] and width <= shape[1]:
            return shape
    return None


def checkpoint_in(bundle_dir: str | Path) -> Path:
    """The model file of an installed Live ×2 bundle."""
    model = VIDEO_CATALOG_BY_ID[MODEL_ID]
    return Path(bundle_dir) / model.files[0].filename


def to_uint8(restored) -> np.ndarray:
    """A 1x3xHxW output in [0, 1] (Core ML's FP16, or PyTorch's FP32) as HxWx3 bytes.

    In PyTorch: NumPy has no vectorised FP16 arithmetic, 178 ms per 1440p frame against 5 ms.
    """
    import torch

    output = restored.detach()
    if output.device.type != "cpu":
        output = output.float().cpu()
    return (
        output[0].clamp(0, 1).mul_(255).add_(0.5).to(torch.uint8).permute(1, 2, 0).contiguous()
    ).numpy()


class LiveUpscaler:
    """Live ×2 loaded for one program shape: call it with HxWx3 bytes, get 2Hx2Wx3 bytes."""

    def __init__(
        self,
        checkpoint: str | Path,
        shape: tuple[int, int],
        *,
        expected_frames: int = 1,
        cancel_event: threading.Event | None = None,
        status_callback: Callable[[str], None] | None = None,
        adapter=None,
    ):
        import torch

        from .coreml_runtime import NEURAL_ENGINE
        from .edition import LEGACY_APPLE_SILICON_MACOS_REASON, is_legacy_apple_silicon_macos
        from .model_adapter import ModelAdapter

        if is_legacy_apple_silicon_macos():
            raise LiveVideoUnavailable(LEGACY_APPLE_SILICON_MACOS_REASON)
        self.shape = tuple(shape)
        adapter = adapter if adapter is not None else ModelAdapter()
        descriptor, _ = adapter.load(
            str(checkpoint),
            torch.device("mps"),
            torch.float32,
            coreml_units=(NEURAL_ENGINE,),
        )
        model = getattr(descriptor, "model", None)
        if (
            model is None
            or not hasattr(model, "whole_frame_shape")
            or getattr(model, "architecture", "") != "PULSE"
            or int(getattr(model, "scale", 0)) != SCALE
        ):
            raise LiveVideoUnavailable(NO_NEURAL_ENGINE)
        model.cancel_event = cancel_event
        model.status_callback = status_callback
        model.prepare(0, 0, frame=self.shape)
        if (
            model.whole_frame_shape(
                self.shape[0], self.shape[1], 0, expected_frames=max(1, int(expected_frames))
            )
            != self.shape
            or not model.prepare_whole_frame()
        ):
            raise LiveVideoUnavailable(NO_NEURAL_ENGINE)
        self.model = model
        self._descriptor = descriptor

    @property
    def unit(self) -> str | None:
        """The Core ML unit the frames run on (None once they fell back to PyTorch)."""
        return getattr(self.model, "active_unit", None)

    def __call__(self, rgb: np.ndarray) -> np.ndarray:
        import numpy as np
        import torch

        height, width = rgb.shape[:2]
        if height > self.shape[0] or width > self.shape[1]:
            raise LiveVideoUnavailable(too_large_message(width, height))
        tensor = torch.from_numpy(np.ascontiguousarray(rgb, dtype=np.uint8))
        planar = tensor.permute(2, 0, 1).unsqueeze(0).float().div_(255)
        with torch.no_grad():
            restored = self.model(planar)
        return to_uint8(restored)

    def close(self) -> None:
        self.model = None
        self._descriptor = None


class _AnyEvent:
    """View over a local stage-stop event and an optional job cancel event."""

    def __init__(self, stop: threading.Event, cancel: threading.Event | None) -> None:
        self._stop = stop
        self._cancel = cancel

    def is_set(self) -> bool:
        return self._stop.is_set() or (self._cancel is not None and self._cancel.is_set())

    def set(self) -> None:
        self._stop.set()


def stream(
    frames: Iterable,
    upscale: Callable[[np.ndarray], np.ndarray],
    *,
    cancel_event: threading.Event | None = None,
    depth: int = QUEUE_DEPTH,
) -> Iterator:
    """Decode, upscale and hand on frames in three overlapping stages.

    ``frames`` yields objects with ``rgb`` and ``with_pixels`` (``video_io.TimedVideoFrame``);
    the result yields them upscaled, in order, at most ``depth`` frames behind each stage.
    Errors of either stage reach the consumer; a cancel raises InterruptedError there.
    """
    from .hw_video import overlap_iterator

    stop_stages = threading.Event()
    stage_cancel = _AnyEvent(stop_stages, cancel_event)
    decoded = overlap_iterator(
        iter(frames), max_items=depth, cancel_event=stage_cancel, thread_name="localsr-live-decode"
    )

    def upscaled() -> Iterator:
        try:
            for frame in decoded:
                yield frame.with_pixels(upscale(frame.rgb))
        except BaseException:
            stop_stages.set()
            raise
        finally:
            decoded.close()

    outer = overlap_iterator(
        upscaled(), max_items=depth, cancel_event=cancel_event, thread_name="localsr-live-ane"
    )

    def pipeline() -> Iterator:
        try:
            yield from outer
        finally:
            stop_stages.set()
            outer.close()

    return pipeline()


class LiveEngine:
    """The temporal-engine face of Live ×2, for the preview patch (one frame at a time)."""

    max_temporal_window = 1
    max_temporal_overlap = 0

    def __init__(self, bundle_dir, device: str = "mps", precision: str = "fp16", **_options):
        if issue := runtime_issue():
            raise LiveVideoUnavailable(issue)
        self.checkpoint = checkpoint_in(bundle_dir)
        self.device = device
        self._upscalers: dict[tuple[int, int], LiveUpscaler] = {}

    def _upscaler(self, width: int, height: int, cancel_event) -> LiveUpscaler:
        shape = program_shape(width, height)
        if shape is None:
            raise LiveVideoUnavailable(too_large_message(width, height))
        if shape not in self._upscalers:
            self._upscalers.clear()
            self._upscalers[shape] = LiveUpscaler(self.checkpoint, shape, cancel_event=cancel_event)
        return self._upscalers[shape]

    def process_frames(self, frames, *, cancel_event=None, progress_callback=None, **_options):
        results = []
        for index, rgb in enumerate(frames):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            height, width = rgb.shape[:2]
            results.append(self._upscaler(width, height, cancel_event)(rgb))
            if progress_callback is not None:
                progress_callback("upscaling", index + 1, len(frames))
        return results

    def close(self) -> None:
        for upscaler in self._upscalers.values():
            upscaler.close()
        self._upscalers.clear()
