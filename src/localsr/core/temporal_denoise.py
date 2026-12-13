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

import contextvars
import statistics
from collections import OrderedDict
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
# Byte budget for cached low-resolution optical flows kept between frames (about 4 MiB each at
# 4K, where flows are 960 x 540 float32 x 2; 64 MiB holds up to 16 flows, covering MAX_RADIUS=4).
FLOW_CACHE_BUDGET_BYTES = 64 * 1024 * 1024
# Fixed-point iterations used when inverting a cached forward flow (i -> j) into (j -> i).
_FLOW_INVERT_ITERS = 2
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
    # Picture identity shared by consecutive identical frames so repeated frames reuse flows.
    pic_id: int = 0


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


class _FlowCache:
    """Bounded LRU cache of low-resolution optical flows reused across frames."""

    def __init__(self, max_bytes: int = FLOW_CACHE_BUDGET_BYTES) -> None:
        self.max_bytes = max(0, max_bytes)
        self._entries: OrderedDict[tuple[int, int], np.ndarray] = OrderedDict()
        self.used_bytes = 0
        self._dis: cv2.DISOpticalFlow | None = None
        self._grids: dict[tuple[int, int], tuple[np.ndarray, np.ndarray]] = {}
        self._scaled: dict[tuple[int, int], np.ndarray] = {}

    def _estimator(self) -> cv2.DISOpticalFlow:
        if self._dis is None:
            self._dis = cv2.DISOpticalFlow_create(cv2.DISOPTICAL_FLOW_PRESET_MEDIUM)
        return self._dis

    def _grid(self, height: int, width: int) -> tuple[np.ndarray, np.ndarray]:
        grid = self._grids.get((height, width))
        if grid is None:
            grid_x, grid_y = np.meshgrid(
                np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32)
            )
            grid = (grid_x, grid_y)
            self._grids[(height, width)] = grid
        return grid

    def _invert(self, flow: np.ndarray) -> np.ndarray:
        """Approximate backward flow ``v(y) = -u(y + v(y))`` at flow resolution."""
        height, width = flow.shape[:2]
        grid_x, grid_y = self._grid(height, width)
        inv = -flow
        for _ in range(_FLOW_INVERT_ITERS):
            inv = -cv2.remap(
                flow,
                grid_x + inv[:, :, 0],
                grid_y + inv[:, :, 1],
                cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
        return inv

    def scaled_scratch(self, height: int, width: int) -> np.ndarray:
        """Contiguous ``(2, H, W)`` buffer for scaling flow components before resizing."""
        buf = self._scaled.get((height, width))
        if buf is None:
            self._scaled.clear()
            buf = np.empty((2, height, width), dtype=np.float32)
            self._scaled[(height, width)] = buf
        return buf

    def get(
        self, src_id: int, dst_id: int, src_grey: np.ndarray, dst_grey: np.ndarray
    ) -> np.ndarray:
        """Return low-res flow ``src(x) ~ dst(x + flow(x))``, reusing or inverting cached entries."""
        forward = (src_id, dst_id)
        cached = self._entries.get(forward)
        if cached is not None:
            self._entries.move_to_end(forward)
            return cached
        reverse = (dst_id, src_id)
        cached_rev = self._entries.get(reverse)
        if cached_rev is not None:
            self._entries.move_to_end(reverse)
            return self._invert(cached_rev)
        flow = self._estimator().calc(src_grey, dst_grey, None)
        nbytes = flow.nbytes
        if nbytes <= self.max_bytes:
            while self.used_bytes + nbytes > self.max_bytes and self._entries:
                _, evicted = self._entries.popitem(last=False)
                self.used_bytes -= evicted.nbytes
            self._entries[forward] = flow
            self.used_bytes += nbytes
        return flow

    def evict_unused(self, alive_ids: set[int]) -> None:
        """Drop cached flows referencing frames no longer in an active window."""
        dead = [key for key in self._entries if key[0] not in alive_ids or key[1] not in alive_ids]
        for key in dead:
            self.used_bytes -= self._entries.pop(key).nbytes


# Rows per strip for RGB float32 scratch work inside ``_DenoiseWorkspace`` (~6 MB per strip at
# 4K instead of two 100 MB full-frame 3-channel float32 scratch arrays).
_DENOISE_STRIP_ROWS = 128


class _DenoiseWorkspace:
    """Reusable scratch arrays for ``_denoise_one`` to avoid per-neighbour allocs.

    ``map_x``/``map_y`` (used only during ``_align_into``) alias ``msd``/``msd2`` (used only
    during ``_accumulate_neighbour``), and 3-channel float32 scratch work runs in row strips.
    """

    def __init__(self, height: int, width: int) -> None:
        self.shape = (height, width)
        self.arange_x = np.arange(width, dtype=np.float32)[None, :]
        self.arange_y = np.arange(height, dtype=np.float32)[:, None]
        self.aligned = np.empty((height, width, 3), dtype=np.uint8)
        self.total = np.empty((height, width, 3), dtype=np.float32)
        self.weights = np.empty((height, width), dtype=np.float32)
        self.map_x = np.empty((height, width), dtype=np.float32)
        self.map_y = np.empty((height, width), dtype=np.float32)
        self.msd = self.map_x
        self.msd2 = self.map_y
        strip_rows = min(height, _DENOISE_STRIP_ROWS)
        self.strip = np.empty((strip_rows, width, 3), dtype=np.float32)
        self.strip_b = np.empty((strip_rows, width, 3), dtype=np.float32)


def _pictures_equal(a: np.ndarray, b: np.ndarray) -> bool:
    if a is b:
        return True
    if a.shape != b.shape:
        return False
    if not np.array_equal(a[::32, ::32], b[::32, ::32]):
        return False
    return np.array_equal(a, b)


def _align_into(
    src: _Entry,
    dst: _Entry,
    flow_cache: _FlowCache,
    ws: _DenoiseWorkspace,
) -> None:
    """Warp ``dst.rgb`` into ``ws.aligned`` using the cached or computed flow ``src -> dst``."""
    height, width = ws.shape
    flow_lr = flow_cache.get(src.pic_id, dst.pic_id, src.grey, dst.grey)
    flow_height, flow_width = flow_lr.shape[:2]
    if flow_width != width or flow_height != height:
        scale_x, scale_y = width / flow_width, height / flow_height
        scaled = flow_cache.scaled_scratch(flow_height, flow_width)
        np.multiply(flow_lr[:, :, 0], scale_x, out=scaled[0])
        np.multiply(flow_lr[:, :, 1], scale_y, out=scaled[1])
        cv2.resize(scaled[0], (width, height), dst=ws.map_x, interpolation=cv2.INTER_LINEAR)
        cv2.resize(scaled[1], (width, height), dst=ws.map_y, interpolation=cv2.INTER_LINEAR)
    else:
        np.copyto(ws.map_x, flow_lr[:, :, 0])
        np.copyto(ws.map_y, flow_lr[:, :, 1])
    ws.map_x += ws.arange_x
    ws.map_y += ws.arange_y
    cv2.remap(
        dst.rgb,
        ws.map_x,
        ws.map_y,
        cv2.INTER_LINEAR,
        dst=ws.aligned,
        borderMode=cv2.BORDER_REPLICATE,
    )


def measure_noise(frame: np.ndarray, aligned: np.ndarray) -> float:
    """The noise level (8-bit levels) of ``frame``, from its difference to an aligned frame."""
    sample = frame[::4, ::4].astype(np.int16) - aligned[::4, ::4]
    spread = np.percentile(np.abs(sample), _NOISE_PERCENTILE)
    return float(spread / _NOISE_RATIO)


def _accumulate_neighbour(
    frame: np.ndarray,
    ws: _DenoiseWorkspace,
    inv_3var2: float,
    inv_neg_tol: float,
    share: float,
) -> None:
    """Compute patch-match weight for ``ws.aligned`` against ``frame`` and add into ``ws.total``."""
    height = ws.shape[0]
    strip_rows = ws.strip.shape[0]
    for row in range(0, height, strip_rows):
        end = min(height, row + strip_rows)
        buf = ws.strip[: end - row]
        np.subtract(frame[row:end], ws.aligned[row:end], out=buf, dtype=np.float32)
        cv2.multiply(buf, buf, dst=buf)
        np.add(buf[:, :, 0], buf[:, :, 1], out=ws.msd[row:end])
        np.add(ws.msd[row:end], buf[:, :, 2], out=ws.msd[row:end])
    cv2.boxFilter(
        ws.msd,
        -1,
        (MATCH_WINDOW, MATCH_WINDOW),
        dst=ws.msd2,
        borderType=cv2.BORDER_REPLICATE,
    )
    ws.msd2 *= inv_3var2
    ws.msd2 -= MATCH_MARGIN
    np.maximum(ws.msd2, 0.0, out=ws.msd2)
    ws.msd2 *= inv_neg_tol
    cv2.exp(ws.msd2, dst=ws.msd2)
    if share != 1.0:
        ws.msd2 *= share
    for row in range(0, height, strip_rows):
        end = min(height, row + strip_rows)
        buf = ws.strip[: end - row]
        w_buf = ws.strip_b[: end - row]
        w_slice = ws.msd2[row:end]
        cv2.merge((w_slice, w_slice, w_slice), dst=w_buf)
        np.copyto(buf, ws.aligned[row:end])
        cv2.multiply(buf, w_buf, dst=buf)
        cv2.add(ws.total[row:end], buf, dst=ws.total[row:end])
    cv2.add(ws.weights, ws.msd2, dst=ws.weights)


_ACTIVE_DENOISE_STATE: contextvars.ContextVar[
    tuple[_FlowCache, _DenoiseWorkspace | None] | None
] = contextvars.ContextVar("_ACTIVE_DENOISE_STATE", default=None)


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
    # A neighbour that is the very same picture (footage with repeated frames: 24 to 30 fps
    # conversion, 12 fps drawn at 24, a screen capture) carries the frame's own noise: it adds
    # nothing to the average, shows no noise to measure, and counted in full it would hold the
    # frame's own weight up against the real neighbours.
    distinct: list[tuple[_Entry, int]] = []
    for other, distance in neighbours:
        same_as = [entry.rgb, *(kept.rgb for kept, _ in distinct)]
        if not any(_pictures_equal(other.rgb, picture) for picture in same_as):
            distinct.append((other, distance))
    if not distinct:
        return entry.rgb, noise
    state = _ACTIVE_DENOISE_STATE.get()
    cache = state[0] if state is not None else _FlowCache(0)
    shared_ws = state[1] if state is not None else None
    ws = (
        shared_ws
        if shared_ws is not None and shared_ws.shape == (height, width)
        else _DenoiseWorkspace(height, width)
    )
    # The nearest neighbour that is another picture is the best aligned, so process it first to
    # measure noise without holding every aligned neighbour in memory at once.
    nearest = min(range(len(distinct)), key=lambda index: distinct[index][1])
    ordered = (
        distinct
        if nearest == 0
        else [distinct[nearest], *distinct[:nearest], *distinct[nearest + 1 :]]
    )
    np.copyto(ws.total, entry.rgb)
    ws.weights.fill(1.0)
    level: float | None = None
    inv_3var2 = 0.0
    inv_neg_tol = -1.0 / TOLERANCE
    for index, (other, distance) in enumerate(ordered):
        if check_cancelled is not None:
            check_cancelled()
        _align_into(entry, other, cache, ws)
        if index == 0:
            measured = measure_noise(entry.rgb, ws.aligned)
            measured = min(max(measured, NOISE_FLOOR), NOISE_CEILING)
            level = (
                measured if noise is None else NOISE_MEMORY * noise + (1 - NOISE_MEMORY) * measured
            )
            variance2 = 2.0 * level * level
            inv_3var2 = 1.0 / (3.0 * variance2)
        _accumulate_neighbour(entry.rgb, ws, inv_3var2, inv_neg_tol, share_for(strength, distance))
    out = np.empty((height, width, 3), dtype=np.uint8)
    strip_rows = ws.strip.shape[0]
    for row in range(0, height, strip_rows):
        end = min(height, row + strip_rows)
        buf = ws.strip[: end - row]
        w_buf = ws.strip_b[: end - row]
        w_slice = ws.weights[row:end]
        cv2.merge((w_slice, w_slice, w_slice), dst=w_buf)
        cv2.divide(ws.total[row:end], w_buf, dst=buf)
        np.clip(buf, 0.0, 255.0, out=buf)
        np.rint(buf, out=buf)
        out[row:end] = buf.astype(np.uint8)
    return out, level


def temporal_denoise_frames(
    frames: Iterable[tuple[K, np.ndarray]],
    *,
    strength: int,
    check_cancelled: Callable[[], None] | None = None,
    time_of: Callable[[K], float | None] | None = None,
    flow_cache_bytes: int = FLOW_CACHE_BUDGET_BYTES,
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
    flow_cache = _FlowCache(flow_cache_bytes) if strength > 0 else None
    workspace: _DenoiseWorkspace | None = None
    next_pic_id = 0

    def distance(index: int, other: int) -> int:
        a, b = buffer[index].time, buffer[other].time
        if a is None or b is None or not gaps:
            return abs(index - other)
        return max(1, round(abs(a - b) / statistics.median(gaps)))

    def leave(index: int) -> tuple[K, np.ndarray]:
        nonlocal workspace
        entry = buffer[index]
        if strength <= 0:
            return entry.key, entry.rgb  # type: ignore[return-value]
        height, width = entry.rgb.shape[:2]
        if min(height, width) >= MIN_EDGE and (
            workspace is None or workspace.shape != (height, width)
        ):
            workspace = _DenoiseWorkspace(height, width)
        neighbours = [
            (buffer[j], distance(index, j))
            for j in range(max(0, index - radius), min(len(buffer), index + radius + 1))
            if j != index and buffer[j].shot == entry.shot and distance(index, j) <= radius
        ]
        token = (
            _ACTIVE_DENOISE_STATE.set((flow_cache, workspace)) if flow_cache is not None else None
        )
        try:
            rgb, level = _denoise_one(
                entry,
                neighbours,
                strength=strength,
                noise=levels.get(entry.shot),
                check_cancelled=check_cancelled,
            )
        finally:
            if token is not None:
                _ACTIVE_DENOISE_STATE.reset(token)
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
            if flow_cache is not None:
                active_shots = {item.shot for item in buffer[ready:]}
                flow_cache.evict_unused(
                    {item.pic_id for item in buffer if item.shot in active_shots}
                )

    previous: _Entry | None = None
    try:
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
            if (
                previous is not None
                and previous.shot == shot
                and _pictures_equal(rgb, previous.rgb)
            ):
                pic_id = previous.pic_id
            else:
                pic_id = next_pic_id
                next_pic_id += 1
            previous = _Entry(key, rgb, grey, shot, time, pic_id=pic_id)
            buffer.append(previous)
            yield from drain(False)
        yield from drain(True)
    finally:
        buffer.clear()
        workspace = None
        flow_cache = None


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
