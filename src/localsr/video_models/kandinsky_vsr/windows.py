"""Temporal windows for Kandinsky VSR 2.0.

The KVAE compresses time four to one with a causal first frame, so the model takes clips of
1 + 4k frames. A clip longer than one window is cut into windows of that length which
overlap. Each shared frame is a linear blend of the windows that cover it. A short last
window repeats its last frame to reach a valid model length.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass

import numpy as np

# The KVAE's temporal compression: a window holds 1 + TEMPORAL_FACTOR * k frames.
TEMPORAL_FACTOR = 4


def model_frame_count(frames: int) -> int:
    """The smallest 1 + 4k that holds ``frames`` frames."""
    if frames < 1:
        raise ValueError(f"A clip needs at least one frame, got {frames}.")
    return 1 + TEMPORAL_FACTOR * ((frames - 1 + TEMPORAL_FACTOR - 1) // TEMPORAL_FACTOR)


def is_model_frame_count(frames: int) -> bool:
    return frames >= 1 and (frames - 1) % TEMPORAL_FACTOR == 0


def _feather(count: int) -> np.ndarray:
    return (np.arange(count, dtype=np.float32) + 0.5) / max(1, count)


@dataclass(frozen=True)
class TemporalWindow:
    """Source frames ``start`` to ``start + frames``, run as ``padded`` model frames (the
    last frame repeated) and blended with ``weights`` (one per source frame)."""

    start: int
    frames: int
    padded: int
    weights: np.ndarray

    @property
    def stop(self) -> int:
        return self.start + self.frames


def plan_windows(n_frames: int, window: int, overlap: int) -> tuple[TemporalWindow, ...]:
    """Windows of ``window`` frames (1 + 4k) covering ``n_frames`` source frames.

    Windows advance by ``window - overlap`` frames. Each frame belongs to at most two
    windows. Pad the last window to the next 1 + 4k by repeating its last frame.
    """
    if not is_model_frame_count(window):
        raise ValueError(f"A Kandinsky VSR window holds 1 + 4k frames, not {window}.")
    if overlap < 0 or 2 * overlap > window - 1:
        raise ValueError(
            f"The window overlap must be between 0 and {(window - 1) // 2} frames, not {overlap}."
        )
    if n_frames < 1:
        raise ValueError(f"A clip needs at least one frame, got {n_frames}.")
    ramp = _feather(overlap)
    windows = []
    for start in range(0, max(1, n_frames - overlap), window - overlap):
        count = min(window, n_frames - start)
        weights = np.ones(count, dtype=np.float32)
        if overlap and start:
            weights[:overlap] = ramp
        if overlap and start + count < n_frames:
            weights[-overlap:] = 1 - ramp
        windows.append(TemporalWindow(start, count, model_frame_count(count), weights))
    return tuple(windows)


def blend_windows(
    n_frames: int,
    windows: Sequence[TemporalWindow],
    run: Callable[[TemporalWindow], list[np.ndarray]],
) -> Iterator[np.ndarray]:
    """Yield the ``n_frames`` blended uint8 frames, running each window when it is needed.

    ``run`` returns a window's ``frames`` output frames (uint8, all the same size). A frame
    covered by one window is passed through; a frame in an overlap is held in float32 until
    the last window that covers it is done, so only the overlaps are ever held twice.
    """
    coverage = np.zeros(n_frames, dtype=np.int32)
    for window in windows:
        coverage[window.start : window.stop] += 1
    if np.any(coverage == 0):
        raise ValueError("The temporal windows leave frames uncovered.")
    single: dict[int, np.ndarray] = {}
    shared: dict[int, tuple[np.ndarray, float]] = {}
    emitted = 0
    for index, window in enumerate(windows):
        outputs = run(window)
        if len(outputs) != window.frames:
            raise ValueError(
                f"A window of {window.frames} frames gave {len(outputs)} output frames."
            )
        for offset, frame in enumerate(outputs):
            position = window.start + offset
            if coverage[position] == 1:
                single[position] = frame
                continue
            weight = float(window.weights[offset])
            total, weights = shared.get(position, (0.0, 0.0))
            shared[position] = (total + frame.astype(np.float32) * weight, weights + weight)
        finished_until = windows[index + 1].start if index + 1 < len(windows) else n_frames
        while emitted < finished_until:
            if emitted in single:
                yield single.pop(emitted)
            else:
                total, weights = shared.pop(emitted)
                yield np.clip(np.rint(total / weights), 0.0, 255.0).astype(np.uint8)
            emitted += 1


def crossfade_context(previous: Sequence[np.ndarray], current: Sequence[np.ndarray]) -> list:
    """Blend the frames a window shares with the previous call's last frames.

    ``previous`` are the frames returned for those source frames before; ``current`` the
    new window's frames for the same source frames. The weight moves linearly from the old
    to the new output, the feather ``plan_windows`` uses inside a call.
    """
    if len(previous) != len(current):
        raise ValueError("The shared frames of two windows must be the same number.")
    count = len(current)
    blended = []
    for old, new, weight in zip(previous, current, _feather(count), strict=True):
        mixed = old.astype(np.float32) * (1.0 - weight) + new.astype(np.float32) * weight
        blended.append(np.clip(np.rint(mixed), 0.0, 255.0).astype(np.uint8))
    return blended
