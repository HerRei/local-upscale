"""Temporal video denoise: a motion-compensated, robust average over neighbouring frames.

Noise differs from frame to frame while the picture mostly does not, so averaging a pixel with
the same surface in the frames around it removes noise without smoothing detail inside a frame
and without the flicker a per-frame denoiser leaves behind (it cleans each frame on its own, so
what it removes and what it keeps changes from frame to frame).

Each frame is averaged with up to ``RADIUS`` frames before and after it of the same shot:

1. Dense motion (OpenCV's DIS optical flow, Kroeger et al., ECCV 2016) on a grey copy of at
   most ``FLOW_EDGE`` px lines up each neighbour with the frame.
2. A neighbour counts at a pixel by how well it matches the frame there, measured over a small
   window against what two frames of the same surface differ by through noise alone (twice the
   noise variance). A pixel the motion could not follow (an object that turned, something
   uncovered, a wrong flow vector) matches badly and keeps its own value.
3. The frame's own value and the neighbours', weighted so, are averaged.

This is motion-compensated temporal filtering as described by Dubois and Sabri (IEEE Trans.
Communications, 1984), with the match weighting of non-local means (Buades et al., 2005). The
noise level is measured from the frames themselves (the spread of the differences between
aligned frames), so there is no noise profile to build.
"""

from __future__ import annotations

import statistics
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING, TypeVar

import cv2
import numpy as np

if TYPE_CHECKING:
    from .video_chain import StreamFrame, VideoStepContext, VideoStreamStage
    from .video_pipeline import VideoFixStage

K = TypeVar("K")

# Most frames averaged on each side of a frame, at strength 100.
MAX_RADIUS = 4
# Strength points that bring in the next frame on each side: at 25 the nearest neighbours count in
# full, at 50 the second ones too, and between two steps the new neighbours count in part.
STRENGTH_PER_FRAME = 25
# The motion is measured on a grey copy whose long edge is at most this.
FLOW_EDGE = 960
# How far a match may differ from pure noise, in units of twice the noise variance, before a
# neighbour stops counting. Measured on synthetic noise at 5, 10 and 20 levels: a larger value
# lets in ghosts behind motion and gains no noise reduction in still areas.
TOLERANCE = 0.4
# A match within this multiple of twice the noise variance counts in full.
MATCH_MARGIN = 1.25
# Window (px, odd) over which a neighbour is compared with the frame.
MATCH_WINDOW = 5
# Lowest and highest noise level (8-bit levels) taken from a measurement: below the first, the
# footage has nothing to remove; above the second, the measurement is picking up motion.
NOISE_FLOOR = 0.8
NOISE_CEILING = 40.0
# Share of the previous frame's measured level kept: the level of a clip changes slowly, and
# one frame's measurement is noisy.
NOISE_MEMORY = 0.6
# Frames with a side below this are handed back as they are: the motion search needs room.
MIN_EDGE = 16
# A cut: the frame is compared with the one before it on a 32 x 24 copy of the grey frames. Two
# frames of one shot stay correlated through motion, noise and a change of brightness (measured:
# 0.93 and up on real clips, 0.96 on the moving-object test, 1.0 on a flash and a fade); two
# unrelated scenes are not (measured on synthetic scenes of the same tonal range: -0.16 to 0.22
# at a mean difference of only 15 to 21 grey levels, which is why the mean difference of
# video_colour's cut test, set for another scale, never saw them). Flat frames (a fade to black)
# have no correlation to speak of and fall back on the mean difference.
CUT_CORRELATION = 0.5
CUT_FLAT_STD = 2.0
CUT_FLAT_DIFFERENCE = 40.0
# For n ~ N(0, 2 s^2) (the difference of two frames of the same surface), the 40th percentile of
# |n| is 0.5244 * sqrt(2) * s. The lower part of the spread is used, so a moving edge the flow
# missed does not raise the measured level.
_NOISE_PERCENTILE = 40
_NOISE_RATIO = 0.5244 * 2**0.5


@dataclass
class _Entry:
    key: object
    rgb: np.ndarray
    grey: np.ndarray
    shot: int
    # Presentation time in seconds, when the caller has it.
    time: float | None = None


def radius_for(strength: int) -> int:
    """Frames used on each side at this strength (0 to 100)."""
    if strength <= 0:
        return 0
    return min(MAX_RADIUS, max(1, -(-strength // STRENGTH_PER_FRAME)))


def share_for(strength: int, distance: int) -> float:
    """How much of its match weight a neighbour ``distance`` frames away keeps."""
    return min(1.0, max(0.0, strength / STRENGTH_PER_FRAME - (distance - 1)))


def flow_grey(rgb: np.ndarray) -> np.ndarray:
    """An 8-bit grey copy, no longer than ``FLOW_EDGE``, lightly blurred so noise does not
    steer the flow."""
    height, width = rgb.shape[:2]
    scale = min(1.0, FLOW_EDGE / max(height, width))
    grey = cv2.cvtColor(np.ascontiguousarray(rgb), cv2.COLOR_RGB2GRAY)
    if scale < 1.0:
        grey = cv2.resize(
            grey,
            (max(8, round(width * scale)), max(8, round(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    return cv2.GaussianBlur(grey, (0, 0), 1.2)


def is_cut(previous: np.ndarray, current: np.ndarray) -> bool:
    """Whether ``current`` starts a new shot, from the two grey frames (``flow_grey``)."""
    small = [
        cv2.resize(grey, (32, 24), interpolation=cv2.INTER_AREA).astype(np.float32)
        for grey in (previous, current)
    ]
    difference = float(np.abs(small[0] - small[1]).mean())
    centred = [grey - grey.mean() for grey in small]
    spread = [float(np.sqrt((grey**2).mean())) for grey in centred]
    if min(spread) < CUT_FLAT_STD:
        return difference > CUT_FLAT_DIFFERENCE
    correlation = float((centred[0] * centred[1]).mean() / (spread[0] * spread[1]))
    return correlation < CUT_CORRELATION


def _flow(source: np.ndarray, target: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """Flow at full size such that ``source(x) ~ target(x + flow(x))``."""
    dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
    flow = dis.calc(source, target, None)
    width, height = size
    if flow.shape[1] != width or flow.shape[0] != height:
        scale_x, scale_y = width / flow.shape[1], height / flow.shape[0]
        flow = cv2.resize(flow, (width, height), interpolation=cv2.INTER_LINEAR)
        flow[:, :, 0] *= scale_x
        flow[:, :, 1] *= scale_y
    return flow


def _align(rgb: np.ndarray, flow: np.ndarray, grid: tuple[np.ndarray, np.ndarray]) -> np.ndarray:
    x, y = grid
    return cv2.remap(
        rgb,
        x + flow[:, :, 0],
        y + flow[:, :, 1],
        cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_REPLICATE,
    )


def measure_noise(frame: np.ndarray, aligned: np.ndarray) -> float:
    """The noise level (8-bit levels) of ``frame``, from its difference to an aligned frame."""
    sample = frame[::4, ::4].astype(np.int16) - aligned[::4, ::4]
    spread = np.percentile(np.abs(sample), _NOISE_PERCENTILE)
    return float(spread / _NOISE_RATIO)


def _weight(
    frame: np.ndarray, aligned: np.ndarray, variance2: float, tolerance: float
) -> np.ndarray:
    """Per pixel weight (H, W, 1) of ``aligned`` against ``frame``; ``variance2`` is twice the
    noise variance."""
    difference = frame.astype(np.float32)
    difference -= aligned
    np.multiply(difference, difference, out=difference)
    msd = difference.mean(axis=2)
    msd = cv2.boxFilter(msd, -1, (MATCH_WINDOW, MATCH_WINDOW), borderType=cv2.BORDER_REPLICATE)
    msd /= variance2
    msd -= MATCH_MARGIN
    np.maximum(msd, 0.0, out=msd)
    msd /= -tolerance
    np.exp(msd, out=msd)
    return msd[:, :, None]


def _denoise_one(
    entry: _Entry,
    neighbours: list[tuple[_Entry, int]],
    *,
    strength: int,
    noise: float | None,
    check_cancelled: Callable[[], None] | None,
) -> tuple[np.ndarray, float | None]:
    """The frame averaged with its aligned neighbours (each with its distance in frames), and the
    noise level to carry on."""
    height, width = entry.rgb.shape[:2]
    if min(height, width) < MIN_EDGE:
        return entry.rgb, noise
    grid = np.meshgrid(np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32))
    # A neighbour that is the very same picture (footage with repeated frames: 24 to 30 fps
    # conversion, 12 fps drawn at 24, a screen capture) carries the frame's own noise: it adds
    # nothing to the average, shows no noise to measure, and counted in full it would hold the
    # frame's own weight up against the real neighbours.
    distinct: list[tuple[_Entry, int]] = []
    for other, distance in neighbours:
        same_as = [entry.rgb, *(kept.rgb for kept, _ in distinct)]
        if not any(np.array_equal(other.rgb, picture) for picture in same_as):
            distinct.append((other, distance))
    aligned: list[np.ndarray] = []
    for other, _distance in distinct:
        if check_cancelled is not None:
            check_cancelled()
        flow = _flow(entry.grey, other.grey, (width, height))
        aligned.append(_align(other.rgb, flow, grid))
    if not aligned:
        return entry.rgb, noise
    neighbours = distinct
    # The nearest neighbour that is another picture is the best aligned, so the noise is
    # measured on it.
    nearest = min(range(len(neighbours)), key=lambda index: neighbours[index][1])
    measured = measure_noise(entry.rgb, aligned[nearest])
    measured = min(max(measured, NOISE_FLOOR), NOISE_CEILING)
    level = measured if noise is None else NOISE_MEMORY * noise + (1 - NOISE_MEMORY) * measured
    variance2 = 2.0 * level * level
    total = entry.rgb.astype(np.float32)
    weights = np.ones((height, width, 1), dtype=np.float32)
    for (_other, distance), neighbour in zip(neighbours, aligned, strict=True):
        weight = _weight(entry.rgb, neighbour, variance2, TOLERANCE)
        weight *= share_for(strength, distance)
        total += weight * neighbour
        weights += weight
    total /= weights
    np.clip(total, 0.0, 255.0, out=total)
    return np.rint(total).astype(np.uint8), level


def temporal_denoise_frames(
    frames: Iterable[tuple[K, np.ndarray]],
    *,
    strength: int,
    check_cancelled: Callable[[], None] | None = None,
    time_of: Callable[[K], float | None] | None = None,
) -> Iterator[tuple[K, np.ndarray]]:
    """Denoise ``(key, pixels)`` pairs (8-bit RGB) in order, yielding each key with its pixels.

    With ``time_of`` (a key's presentation time in seconds) a neighbour's distance is its time
    apart in units of the clip's usual frame interval, not its place in the list: a frame after a
    pause or a dropped frame (variable frame rate, a screen capture) is as far as it is in time.

    A frame leaves once ``radius_for(strength)`` frames of its shot have arrived after it, or
    when its shot ends, so the stream lags by that many frames and holds at most twice that
    plus one. A cut or a new frame size starts a new shot, and no frame is averaged across it.
    Strength 0 returns every frame unchanged.
    """
    radius = radius_for(strength)
    buffer: list[_Entry] = []
    # Index in `buffer` of the next frame to leave.
    ready = 0
    shot = 0
    # The noise level of each shot still in the buffer: the frames of a shot that ended leave
    # after the first frames of the next one have arrived, and must not hand their level on.
    levels: dict[int, float] = {}
    # The gaps between consecutive frames seen so far (seconds), for the usual frame interval.
    gaps: list[float] = []

    def distance(index: int, other: int) -> int:
        a, b = buffer[index].time, buffer[other].time
        if a is None or b is None or not gaps:
            return abs(index - other)
        return max(1, round(abs(a - b) / statistics.median(gaps)))

    def leave(index: int) -> tuple[K, np.ndarray]:
        entry = buffer[index]
        if strength <= 0:
            return entry.key, entry.rgb  # type: ignore[return-value]
        neighbours = [
            (buffer[j], distance(index, j))
            for j in range(max(0, index - radius), min(len(buffer), index + radius + 1))
            if j != index and buffer[j].shot == entry.shot and distance(index, j) <= radius
        ]
        rgb, level = _denoise_one(
            entry,
            neighbours,
            strength=strength,
            noise=levels.get(entry.shot),
            check_cancelled=check_cancelled,
        )
        if level is not None:
            levels[entry.shot] = level
        for old in [number for number in levels if number < buffer[0].shot]:
            del levels[old]
        return entry.key, rgb  # type: ignore[return-value]

    def drain(final: bool) -> Iterator[tuple[K, np.ndarray]]:
        nonlocal ready
        while ready < len(buffer):
            entry = buffer[ready]
            after = sum(1 for later in buffer[ready + 1 :] if later.shot == entry.shot)
            ended = buffer[-1].shot != entry.shot or final
            if after < radius and not ended:
                break
            yield leave(ready)
            ready += 1
            surplus = ready - radius
            if surplus > 0:
                del buffer[:surplus]
                ready -= surplus

    previous: _Entry | None = None
    for key, rgb in frames:
        if check_cancelled is not None:
            check_cancelled()
        if rgb.dtype != np.uint8:
            raise ValueError("Temporal denoise works on 8-bit frames.")
        grey = flow_grey(rgb) if strength > 0 else np.zeros((1, 1), dtype=np.uint8)
        if previous is not None and (
            rgb.shape != previous.rgb.shape or (strength > 0 and is_cut(previous.grey, grey))
        ):
            shot += 1
        time = time_of(key) if time_of is not None else None
        if previous is not None and time is not None and previous.time is not None:
            if time > previous.time:
                gaps.append(time - previous.time)
                del gaps[:-64]
        previous = _Entry(key, rgb, grey, shot, time)
        buffer.append(previous)
        yield from drain(False)
    yield from drain(True)


def build_temporal_denoise_stage(
    stage: VideoFixStage, step_ctx: VideoStepContext
) -> VideoStreamStage:
    """The ``temporal_denoise`` video step: runs on decoded frames, before the fixes."""
    ctx = step_ctx.shared
    strength = int(stage.params.get("strength", 75))

    def _stage(frames: Iterator[StreamFrame]) -> Iterator[StreamFrame]:
        pairs = ((item, item.frame.rgb) for item in frames)
        for item, rgb in temporal_denoise_frames(
            pairs,
            strength=strength,
            check_cancelled=ctx.check_cancelled,
            time_of=lambda item: float(item.frame.timestamp),
        ):
            yield item.with_pixels(rgb) if rgb is not item.frame.rgb else item

    return _stage
