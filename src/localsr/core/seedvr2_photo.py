"""SeedVR2 Recover (Labs, off by default): the SeedVR2 video engine on a single photo.

A photo is one frame through ``SeedVR2Engine.process_frames`` (batch 1, so one latent
frame). Results larger than the memory gate allows run in overlapping output tiles; each
tile is a separate one-frame job, and neighbouring tiles are blended with linear ramps over
their whole overlap, so where two tiles drew detail slightly differently the change is
spread over the overlap instead of standing at one column.

The engine already tiles its VAE (128 px with 1/8 overlap, upstream's blend); these photo
tiles only bound the diffusion model's activations, which grow with the frame's area.

Nothing here is offered unless ``LSR_LABS_SEEDVR2_RECOVER=1`` (``labs_enabled``).
"""

from __future__ import annotations

import math
import os
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from localsr.core.memory_errors import Refusal

FEATURE = "image_seedvr2_recover"
LABS_SWITCH = "LSR_LABS_SEEDVR2_RECOVER"
# The video catalog's 3B Q4 bundle: the only SeedVR2 bundle with the MLX DiT on Macs, and the
# smallest download. Phase A (82 % preferred over Photo M) ran the FP16 3B on the same frames.
MODEL_ID = "seedvr2_3b_q4"
SCALES = (1, 2, 4)
GIB = 1024**3
MP = 1_000_000

# Output pixels per diffusion pass. Fewer pixels per pass cost time (Tesla T4, 3B Q4, warm:
# 6.95 s for 0.49 MP, 20.6 s for 1.98 MP, 76.2 s for 7.96 MP; six 0.6 MP tiles for a 2 MP
# photo took 45-47 s against 19.6-20.7 s in one pass) and detail (the six tiles kept 0.87-1.11
# of the one-pass Laplacian energy), so the gate takes the largest pass that fits and refuses
# below this one instead of crawling.
MIN_TILE_PIXELS = 512 * 512
# The largest pass measured on CUDA (Tesla T4: 7.96 MP in 11.3 GiB reserved, time still linear;
# the Radeon VII also ran 12 MP in 12.5 GiB, at 23.5 s per MP against 20.1 at 8 MP).
MAX_TILE_PIXELS = 8 * MP
# Output overlap between neighbouring tiles (pixels of the result).
DEFAULT_OVERLAP = 128

# Peak memory of one pass, need = BASE + PER_MP * tile megapixels (3B Q4, batch 1).
# MPS: video_memory.seed_mps_peak_estimate with the MLX DiT resident (M1 Pro 3B Q4 540p/720p
# video peaks, 136-seedvr2-perf), i.e. unified memory the whole process needs. Not measured
# on single photos yet.
# CUDA: Tesla T4 peak reserved 3.57 / 4.26 / 5.19 / 7.06 / 11.27 GiB at 0.49 / 0.99 / 1.98 /
# 3.98 / 7.96 MP (3.1 GiB + 1.02 GiB per MP), rounded up.
# ROCm: Radeon VII (gfx906) peak reserved 3.65 / 3.95 / 4.76 / 6.37 / 9.46 / 12.48 GiB at
# 0.49 / 0.99 / 1.98 / 3.98 / 7.96 / 11.99 MP (3.2 GiB + 0.78 GiB per MP); the card's own
# counter (sysfs, HIP context and MIOpen workspace included) peaked 0.5 GiB above reserved.
BASE_BYTES = {"mps": 5.0 * GIB, "cuda": 3.3 * GIB, "rocm": 3.8 * GIB}
PER_MP_BYTES = {"mps": 2.3 * GIB, "cuda": 1.1 * GIB, "rocm": 0.85 * GIB}
# Macs: SeedVR2 Labs needs 16 GB of unified memory (the video catalog's floor), and the
# system keeps this much of the free memory for itself.
MPS_MIN_TOTAL_BYTES = 16 * GIB
MPS_SYSTEM_RESERVE = 1 * GIB
GPU_RESERVE = int(0.5 * GIB)


class RecoverRefused(Refusal, ValueError):
    """Recover cannot run here; the message says why and what to change."""


def labs_enabled() -> bool:
    """Recover is a Labs experiment: off unless its switch is set."""
    return os.environ.get(LABS_SWITCH, "") == "1"


def feature_available(video_engines: Sequence[str]) -> bool:
    return labs_enabled() and "seedvr2" in video_engines


# ---------------------------------------------------------------- memory gate


@dataclass(frozen=True)
class Plan:
    backend: str
    tile_pixels: int
    need_bytes: int


def need_bytes(backend: str, tile_pixels: int) -> int:
    return int(BASE_BYTES[backend] + PER_MP_BYTES[backend] * tile_pixels / MP)


def admit(backend: str, *, total_bytes: int, free_bytes: int, output_pixels: int) -> Plan:
    """The largest pass that fits ``free_bytes`` (unified memory on a Mac, device memory on a
    graphics card), capped at the output's size and MAX_TILE_PIXELS; refuses below
    MIN_TILE_PIXELS."""
    if backend not in BASE_BYTES:
        raise RecoverRefused(
            "Recover needs an Apple, NVIDIA CUDA or AMD ROCm graphics processor. "
            "Use Photo M on this device."
        )
    if backend == "mps":
        if total_bytes < MPS_MIN_TOTAL_BYTES:
            raise RecoverRefused(
                "Recover needs a Mac with 16 GB of memory or more. Use Photo M on this Mac."
            )
        budget = free_bytes - MPS_SYSTEM_RESERVE
    else:
        budget = free_bytes - GPU_RESERVE
    fits = (budget - BASE_BYTES[backend]) / PER_MP_BYTES[backend] * MP
    tile = int(min(fits, MAX_TILE_PIXELS, max(output_pixels, MIN_TILE_PIXELS)))
    if tile < MIN_TILE_PIXELS:
        smallest = need_bytes(backend, MIN_TILE_PIXELS)
        where = "memory" if backend == "mps" else "graphics memory"
        raise RecoverRefused(
            f"Recover needs about {smallest / GIB:.1f} GiB of free {where}; "
            f"{max(0, free_bytes) / GIB:.1f} GiB is free. Close other apps and try again, "
            "or use Photo M."
        )
    return Plan(backend, tile, need_bytes(backend, tile))


# ---------------------------------------------------------------- tiles


def _spans(length: int, tile: int, overlap: int, align: int) -> list[tuple[int, int]]:
    tile = max(align, tile // align * align)
    if length <= tile:
        return [(0, length)]
    stride = max(align, tile - overlap - align)
    count = 1 + math.ceil((length - tile) / stride)
    starts = [i * (length - tile) // (count - 1) // align * align for i in range(count - 1)]
    starts.append(-(-(length - tile) // align) * align)
    return [(start, min(start + tile, length)) for start in starts]


def plan_tiles(
    width: int, height: int, tile: int, overlap: int, *, align: int = 1
) -> list[tuple[int, int, int, int]]:
    """(x0, y0, x1, y1) boxes, at most ``tile`` on a side, starting on ``align`` and
    overlapping their neighbours by at least ``overlap``."""
    xs = _spans(width, tile, overlap, align)
    ys = _spans(height, tile, overlap, align)
    return [(x0, y0, x1, y1) for y0, y1 in ys for x0, x1 in xs]


def _ramp(spans: list[tuple[int, int]], index: int, scale: int) -> np.ndarray:
    """1-D weights of one span: ramps across the whole overlap with each neighbour."""
    start, end = spans[index]
    weights = np.ones((end - start) * scale, np.float32)
    if index > 0:
        left = (spans[index - 1][1] - start) * scale
        weights[:left] *= (np.arange(left, dtype=np.float32) + 0.5) / left
    if index + 1 < len(spans):
        right = (end - spans[index + 1][0]) * scale
        weights[len(weights) - right :] *= (np.arange(right, 0, -1, dtype=np.float32) - 0.5) / right
    return weights


def recover(
    image: np.ndarray,
    scale: int,
    run_tile: Callable[[np.ndarray], np.ndarray],
    *,
    tile_pixels: int,
    overlap: int = DEFAULT_OVERLAP,
    progress: Callable[[int, int], None] | None = None,
) -> np.ndarray:
    """Run ``run_tile`` (one uint8 frame in, ``scale`` x out) over ``image``.

    ``tile_pixels`` and ``overlap`` are in pixels of the result. A result that fits one pass
    is one call with the whole photo.
    """
    height, width = image.shape[:2]
    out_h, out_w = height * scale, width * scale
    if out_h * out_w <= tile_pixels:
        if progress is not None:
            progress(0, 1)
        result = _exact(run_tile(image), out_h, out_w)
        if progress is not None:
            progress(1, 1)
        return result

    align = max(2, 16 // scale)
    side = max(align, int(math.isqrt(int(tile_pixels)) // scale))
    lap = max(align, -(-overlap // scale))
    xs = _spans(width, side, lap, align)
    ys = _spans(height, side, lap, align)
    total = len(xs) * len(ys)
    acc = np.zeros((out_h, out_w, image.shape[2]), np.float32)
    weight = np.zeros((out_h, out_w, 1), np.float32)
    done = 0
    for iy, (y0, y1) in enumerate(ys):
        wy = _ramp(ys, iy, scale)
        for ix, (x0, x1) in enumerate(xs):
            if progress is not None:
                progress(done, total)
            tile = np.ascontiguousarray(image[y0:y1, x0:x1])
            out = _exact(run_tile(tile), (y1 - y0) * scale, (x1 - x0) * scale)
            w = wy[:, None, None] * _ramp(xs, ix, scale)[None, :, None]
            sy, sx = slice(y0 * scale, y1 * scale), slice(x0 * scale, x1 * scale)
            acc[sy, sx] += out.astype(np.float32) * w
            weight[sy, sx] += w
            done += 1
    if progress is not None:
        progress(total, total)
    acc /= weight
    return np.clip(np.rint(acc), 0, 255).astype(np.uint8)


def _exact(result: np.ndarray, height: int, width: int) -> np.ndarray:
    if result.shape[:2] == (height, width):
        return result
    from PIL import Image

    return np.asarray(Image.fromarray(result).resize((width, height), Image.Resampling.LANCZOS))


def engine_runner(
    engine: Any,
    scale: int,
    *,
    seed: int = 42,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> Callable[[np.ndarray], np.ndarray]:
    """One photo tile as a one-frame SeedVR2 clip at ``scale`` x its short edge.

    SeedVR2 rounds its result to even sizes; an odd tile is padded by one edge pixel and the
    result cut back, so tiles keep their exact place on the output grid.
    """

    def run(tile: np.ndarray) -> np.ndarray:
        height, width = tile.shape[:2]
        pad_h, pad_w = height % 2, width % 2
        if pad_h or pad_w:
            tile = np.pad(tile, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
        kwargs: dict[str, Any] = {
            "resolution": scale * min(tile.shape[:2]),
            "batch_size": 1,
            "seed": seed,
        }
        if cancel_event is not None:
            kwargs["cancel_event"] = cancel_event
        if progress_callback is not None:
            kwargs["progress_callback"] = progress_callback
        out = engine.process_frames([tile], **kwargs)[0]
        return out[: height * scale, : width * scale]

    return run


def backend_for(device: str) -> str:
    """'mps', 'cuda' or 'rocm' (PyTorch calls AMD GPUs "cuda"), else the device kind."""
    kind = device.split(":", 1)[0]
    if kind == "cuda":
        import torch

        return "rocm" if getattr(torch.version, "hip", None) else "cuda"
    return kind


def device_memory(device: str) -> tuple[int, int]:
    """(total, free) bytes of the pool the gate checks: unified memory on a Mac, device
    memory on a graphics card."""
    import psutil

    from localsr.core.video_memory import read_memory

    if device.startswith("mps"):
        ram = psutil.virtual_memory()
        return int(ram.total), int(ram.available)
    values = read_memory(device)
    return int(values.get("device_total_memory", 0)), int(values.get("device_free_memory", 0))


def recover_photo(
    image: np.ndarray,
    scale: int,
    *,
    bundle_dir: str,
    device: str,
    seed: int = 42,
    overlap: int = DEFAULT_OVERLAP,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    engine_factory: Callable[..., Any] | None = None,
    memory: tuple[int, int] | None = None,
) -> np.ndarray:
    """Recover one photo (uint8 HxWx3) at ``scale`` x: admit, load SeedVR2 3B Q4 for the
    admitted pass size, run one frame per tile, release the model."""
    if scale not in SCALES:
        raise RecoverRefused(f"Recover enlarges 1x, 2x or 4x, not {scale}x.")
    height, width = image.shape[:2]
    total, free = memory if memory is not None else device_memory(device)
    plan = admit(
        backend_for(device),
        total_bytes=total,
        free_bytes=free,
        output_pixels=height * width * scale * scale,
    )
    side = min(max(height, width) * scale, math.isqrt(plan.tile_pixels))
    pass_size = (side, min(side, min(height, width) * scale))
    if engine_factory is None:
        from localsr.video_models.seedvr2.engine import SeedVR2Engine

        engine_factory = SeedVR2Engine
    engine = engine_factory(
        bundle_dir, device, "auto", model_id=MODEL_ID, output_size=pass_size, total_frames=1
    )
    try:
        run = engine_runner(engine, scale, seed=seed, cancel_event=cancel_event)
        return recover(
            image, scale, run, tile_pixels=plan.tile_pixels, overlap=overlap, progress=progress
        )
    finally:
        engine.close()


# ---------------------------------------------------------------- seam measure


def seam_score(
    image: np.ndarray, positions: Sequence[int], *, axis: int, context: int = 8
) -> float:
    """How much stronger the step across each seam line is than the steps beside it
    (1 = like its surroundings; a hard tile edge on smooth content scores far above 2).

    ``positions`` are the first index after each seam along ``axis`` (1 = columns)."""
    data = image.astype(np.float32).mean(axis=2) if image.ndim == 3 else image.astype(np.float32)
    if axis == 0:
        data = data.T
    steps = np.abs(np.diff(data, axis=1)).mean(axis=0)
    ratios = []
    for p in positions:
        i = p - 1
        if i < 1 or i >= len(steps) - 1:
            continue
        around = np.r_[steps[max(0, i - context) : i], steps[i + 1 : i + 1 + context]]
        ratios.append(steps[i] / max(float(np.median(around)), 1.0))
    return float(max(ratios)) if ratios else 0.0
