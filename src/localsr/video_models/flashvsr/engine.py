"""LocalSR adapter around the vendored MLX FlashVSR v1.1 Tiny video upscaler.

Drives the streaming MLX FlashVSRTinyPipeline over one independent window of
context + new frames at 4x fixed scale, with 128-multiple spatial edge padding,
8n+1 temporal padding, analytic unified-memory tile planning, and linear feather
blending across 128 px tile overlaps.
"""

from __future__ import annotations

import gc
import logging
import math
import mmap
import os
import re
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np
from PIL import Image

from localsr.core.hardware import _mps_memory, _system_memory
from localsr.core.output_writer import default_work_directory

if TYPE_CHECKING:
    import torch

_logger = logging.getLogger(__name__)

OUTPUT_SCALE = 4
SPATIAL_MULTIPLE = 128
MAX_TILE_SIDE = 1408
MIN_TILE_SIDE = 512
TILE_OVERLAP = 128
BUDGET_FRACTION = 0.85
FLOAT16_CANVAS_ELEMENTS = 150_000_000
MEMMAP_CANVAS_BYTES = 256 * 1024 * 1024
MPS_CACHE_LIMIT_BYTES = 2 * 1024 * 1024 * 1024
GIB = 1024**3
MAC_COMPACT_FREE_BYTES = 5 * GIB
MAC_COMPACT_METAL_BYTES = int(5.3 * GIB)
# The dense 37-frame planner needs about 9 GiB for its minimum multi-tile geometry.
MAC_RESIDENT_FREE_BYTES = 9 * GIB
MAC_COMPACT_CACHE_BYTES = 64 * 1024**2
MAC_COMPACT_TILE = (512, 384)
MAC_COMPACT_LARGE_OUTPUT_TILE = (384, 384)
MAC_COMPACT_WINDOW = 13
MAC_COMPACT_STANDARD_OUTPUT = (1920, 1080)
MAC_COMPACT_OUTPUT = (3842, 2160)
# Measured on M1 Pro (13 frames, 3838x2160 AV1): lp=2 peaks at 1.24 GB vs 1.59 GB (lp=3) / 1.92 GB (lp=4).
MAC_COMPACT_AV1_LARGE_OUTPUT_THREADS = 2

# FlashVSR outputs 8n - 3 frames when fed 8n + 1 frames (n >= 3).
# Window 37 + 4 repeated tail frames = 41 = 8*5 + 1, yielding 37 outputs with
# zero wasted streaming steps; overlap 8 gives 29 new frames per window.
DEFAULT_TEMPORAL_WINDOW = 37
DEFAULT_TEMPORAL_OVERLAP = 8
MAX_TEMPORAL_WINDOW = 61

# FlashVSR+ presets by catalog model_id. Every other FlashVSR model is v1.1.
PLUS_LAYOUTS = {"flashvsr_plus_turbo": "plus_turbo", "flashvsr_plus_base": "plus_base"}

# Memory model: budget = 0.85 * mps_recommended_working_set - host_buffers;
# max_tile_area = (effective_budget - FIXED_MEMORY_BYTES) / scaled_per_pixel.
# Fitted from two bfloat16 measurements on Apple M1 Pro (16 GB, 37-frame window / n_pad = 41,
# mx.get_peak_memory) after freeing lq_np and tile_frames upon conversion:
#   512x256 (131,072 px): peak_mlx =  7,297,914,864 B (footprint 12,295,391,872 B, max_rss 5,344,313,344 B, 0 swaps)
#   768x512 (393,216 px): peak_mlx = 10,952,918,736 B (footprint 12,456,282,200 B, max_rss 6,137,610,240 B, 0 swaps)
MPS_CALIBRATED_PAD_FRAMES = 41
FIXED_MEMORY_BYTES = 5_470_412_928
PER_PIXEL_MEMORY_BYTES = 13_942.7

# CUDA / ROCm PyTorch bfloat16 memory model (gather attention, the packaged path): host buffers
# (lq_padded, canvas) live in system RAM, so only VRAM scales with n_pad.
# max_tile_area = (budget - ROCM_FIXED_MEMORY_BYTES) / scaled_per_pixel, budget =
# DISCRETE_BUDGET_FRACTION * free VRAM (torch.cuda.mem_get_info).
# Measured with LocalSR's engine on an AMD Radeon RX 9060 XT (16 GB, gfx1200, PyTorch 2.14.1+rocm7.2),
# 37-frame window (n_pad = 41), torch.cuda.max_memory_allocated:
#   512x256  (  131,072 px): 5.76 GB allocated, 6.00 GB reserved
#   896x512  (  458,752 px): 8.07 GB allocated, 8.37 GB reserved
#   768x1408 (1,081,344 px): 12.10 GB allocated but 16.2 GB reserved, with out-of-memory retries that
#                            made it 10x slower per pixel: the allocator needs headroom beyond the
#                            allocated peak, hence the lower budget fraction for discrete GPUs.
# Linear fit through the first two: 4.84 GB + 7.04 kB per output pixel at n_pad = 41.
ROCM_CALIBRATED_PAD_FRAMES = 41
ROCM_FIXED_MEMORY_BYTES = 4_840_000_000
ROCM_PER_PIXEL_MEMORY_BYTES = 7_040.0
DISCRETE_BUDGET_FRACTION = 0.70

_MEMORY_MODELS = {
    "mps": (FIXED_MEMORY_BYTES, PER_PIXEL_MEMORY_BYTES, MPS_CALIBRATED_PAD_FRAMES, True),
    "rocm": (
        ROCM_FIXED_MEMORY_BYTES,
        ROCM_PER_PIXEL_MEMORY_BYTES,
        ROCM_CALIBRATED_PAD_FRAMES,
        False,
    ),
    "cuda": (
        ROCM_FIXED_MEMORY_BYTES,
        ROCM_PER_PIXEL_MEMORY_BYTES,
        ROCM_CALIBRATED_PAD_FRAMES,
        False,
    ),
}


@dataclass(frozen=True)
class FlashVSRTile:
    """One output-space tile (multiple of 128 px) and its 2D blend weights."""

    x: int
    y: int
    width: int
    height: int
    weights: np.ndarray


@dataclass(frozen=True)
class FlashVSRTilePlan:
    """Spatial tiling and 128-multiple padding plan for an output frame."""

    out_width: int
    out_height: int
    padded_width: int
    padded_height: int
    tile_width: int
    tile_height: int
    budget_bytes: int
    max_tile_area: int
    tiles: tuple[FlashVSRTile, ...]


@dataclass(frozen=True)
class FlashVSRMacPlan:
    max_temporal_window: int
    quantization_bits: int | None
    budget_bytes: int
    metal_limit_bytes: int | None = None


def mac_memory_snapshot() -> tuple[int, int]:
    """Read the app's reclaimable memory and the Metal working-set ceiling."""
    total, available = _system_memory()
    recommended, _ = _mps_memory(total, available)
    return available, recommended


def plan_mac_memory(
    device: str, *, available_bytes: int, working_set_bytes: int
) -> FlashVSRMacPlan:
    """Choose the MLX plan before loading weights, using current unified memory."""
    if device not in {"mps", "mlx"}:
        raise ValueError(f"FlashVSR's Mac memory planner cannot use {device!r}.")
    usable = min(available_bytes, working_set_bytes)
    if usable < MAC_COMPACT_FREE_BYTES:
        free_hundredths = usable * 100 // GIB
        free_gb = f"{free_hundredths / 100:.2f}".rstrip("0").rstrip(".")
        raise RuntimeError(
            "FlashVSR v1.1 needs 5 GB of free memory on this Mac. "
            f"{free_gb} GB is free now. Use Per frame with Real-ESRGAN."
        )
    budget = min(available_bytes, int(working_set_bytes * BUDGET_FRACTION))
    if budget >= MAC_RESIDENT_FREE_BYTES:
        return FlashVSRMacPlan(MAX_TEMPORAL_WINDOW, None, budget)
    return FlashVSRMacPlan(
        MAC_COMPACT_WINDOW,
        4,
        MAC_COMPACT_FREE_BYTES,
        min(working_set_bytes, MAC_COMPACT_METAL_BYTES),
    )


def compact_prefix_decode_enabled(bits: int | None, dtype: str, chip: str) -> bool:
    if bits != 4:
        return False
    override = os.environ.get("LOCALSR_FLASHVSR_COMPACT_PREFIX")
    if override is not None:
        return override == "1"
    # RC2 real-weight M1 Pro Q4/BF16, 13/8 windows: 5.9% less processing time,
    # identical uint8 frames and unchanged MLX peak under the 8 GiB simulation.
    return dtype == "bfloat16" and chip == "Apple M1 Pro"


@contextmanager
def _mlx_limits(cache_limit: int, memory_limit: int | None = None):
    import mlx.core as mx

    previous_cache = mx.set_cache_limit(cache_limit)
    previous_memory = None
    try:
        if previous_cache < cache_limit:
            mx.set_cache_limit(previous_cache)
        if memory_limit is not None:
            previous_memory = mx.set_memory_limit(memory_limit)
            if previous_memory < memory_limit:
                mx.set_memory_limit(previous_memory)
        yield
    finally:
        if previous_memory is not None:
            mx.set_memory_limit(previous_memory)
        mx.set_cache_limit(previous_cache)
        mx.clear_cache()


def ceil_multiple(value: int, multiple: int = SPATIAL_MULTIPLE) -> int:
    if value <= 0:
        raise ValueError(f"Dimension must be positive, got {value}")
    return ((value + multiple - 1) // multiple) * multiple


def padded_frame_count(n_frames: int, layout: str = "v11") -> int:
    """Smallest frame count the stream takes whose decoded output covers n_frames.

    Both streams produce F - 4 output frames from F input frames. v1.1 takes
    F = 8n + 1 with n >= 3, FlashVSR+ takes F = 16n + 1.
    """
    if n_frames <= 0:
        raise ValueError(f"frames must be non-empty, got {n_frames}")
    if layout != "v11":
        return 16 * ((n_frames + 3 + 15) // 16) + 1
    n = max(3, (n_frames + 10) // 8)
    return 8 * n + 1


def mps_recommended_working_set_bytes() -> int:
    """Return Apple Silicon recommended GPU working set using hardware.py."""
    return mac_memory_snapshot()[1]


def rocm_free_memory_bytes(device: str = "cuda") -> int:
    """Return available CUDA/ROCm VRAM in bytes (free + PyTorch's own reserved pool, <= total).

    ``torch.cuda.mem_get_info`` reports driver-level free VRAM, which already excludes PyTorch's
    caching-allocator reserved segments. Including ``memory_reserved`` (not only ``memory_allocated``)
    prevents warm runs from losing reusable cached segments and degrading to more, slower tiles.
    """
    import torch

    from localsr.core.video_memory import cuda_effective_mem_get_info

    free, total = cuda_effective_mem_get_info(device)
    own_vram = 0
    try:
        if torch.cuda.is_available():
            allocated = int(torch.cuda.memory_allocated(device))
            reserved = int(torch.cuda.memory_reserved(device))
            own_vram = max(allocated, reserved)
    except (RuntimeError, AttributeError):
        own_vram = 0
    return min(int(total), int(free) + own_vram)


def _env_toggle(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or not raw.strip() or raw.strip().lower() == "auto":
        return default
    val = raw.strip().lower()
    if val in ("1", "true", "yes", "on"):
        return True
    if val in ("0", "false", "no", "off"):
        return False
    raise ValueError(f"{name} must be 0/1/auto, got {raw!r}")


def _resolve_torch_runtime_config(
    backend: str, device: str, precision: str
) -> tuple[Any, bool, bool, bool, bool]:
    """Select verified per-architecture PyTorch defaults (every switch overridable via env).

    Returns ``(torch_dtype, batched_lq, tcd_channels_last, rocm_tcd_empty_cache, gpu_io)``.
    """
    import torch

    cuda_avail = torch.cuda.is_available()
    gcn_arch = ""
    if cuda_avail:
        try:
            props = torch.cuda.get_device_properties(device)
            gcn_arch = str(getattr(props, "gcnArchName", "") or "").split(":", 1)[0]
        except Exception:  # noqa: BLE001
            pass

    torch_dtype = resolve_torch_dtype(device, precision)
    default_batched_lq = True
    if backend == "cuda":
        from localsr.core.cuda_tuning import (
            FLASHVSR_FP16_SWITCH,
            FLASHVSR_LQ_BATCHED_SWITCH,
            cuda_tuning_disabled,
            detect_cuda_device_info,
            select_cuda_flashvsr_dtype,
            select_cuda_flashvsr_lq_batched,
        )

        info = detect_cuda_device_info(device)
        default_batched_lq = _env_toggle(
            FLASHVSR_LQ_BATCHED_SWITCH, select_cuda_flashvsr_lq_batched(info=info)
        )
        # An engine dtype or global precision override takes priority over the tuning switch.
        if (
            info is not None
            and info.arch_class == "turing"
            and torch_dtype == torch.float16
            and all(
                os.environ.get(name, "").strip().lower() in ("", "auto")
                for name in (FLASHVSR_TORCH_DTYPE_ENV, "LOCALSR_CUDA_NON_NATIVE_BF16")
            )
            and (cuda_tuning_disabled() or not _env_toggle(FLASHVSR_FP16_SWITCH, True))
        ):
            torch_dtype = select_cuda_flashvsr_dtype(info=info)
    batched_lq = _env_toggle("LOCALSR_FLASHVSR_BATCHED_LQ", default_batched_lq)
    # Serial NHWC TCDecoder eliminates cuDNN NCHW<->NHWC transposes on NVIDIA CUDA (~16% of GPU
    # time on L4) with zero extra VRAM; never enabled by default on ROCm (2.25x slower on gfx1200).
    default_channels_last = (
        backend == "cuda" and cuda_avail and torch_dtype in (torch.bfloat16, torch.float16)
    )
    tcd_channels_last = _env_toggle("LOCALSR_FLASHVSR_TCD_CHANNELS_LAST", default_channels_last)
    # On RDNA3/4 (gfx11*/gfx12*), per-MemBlock torch.cuda.empty_cache() costs ~11% TCDecoder time
    # with zero peak-VRAM reduction; keep enabled on legacy gfx906 / unknown ROCm unless overridden.
    default_rocm_empty_cache = backend == "rocm" and not gcn_arch.startswith(("gfx12", "gfx11"))
    rocm_tcd_empty_cache = _env_toggle(
        "LOCALSR_FLASHVSR_ROCM_TCD_EMPTY_CACHE", default_rocm_empty_cache
    )
    gpu_io = _env_toggle("LOCALSR_FLASHVSR_GPU_IO", True)
    return torch_dtype, batched_lq, tcd_channels_last, rocm_tcd_empty_cache, gpu_io


def _has_rocm() -> bool:
    import torch

    return bool(getattr(getattr(torch, "version", None), "hip", None))


def _has_cuda() -> bool:
    import torch

    return bool(getattr(getattr(torch, "version", None), "cuda", None))


def _low_memory_message(backend: str, detail: str, *, max_resolution: int | None = None) -> str:
    if max_resolution is not None:
        advice = (
            f"Choose an output resolution of {max_resolution} px or less, or frame-by-frame video."
        )
    else:
        advice = "Close other applications or choose Per frame."
    if backend == "rocm":
        return f"Not enough AMD ROCm GPU memory for FlashVSR: {detail}. {advice}"
    if backend == "cuda":
        return f"Not enough NVIDIA CUDA GPU memory for FlashVSR: {detail}. {advice}"
    return f"Not enough Apple Silicon unified memory for FlashVSR: {detail}. {advice}"


def compute_axis_starts(length: int, tile_len: int, overlap: int = TILE_OVERLAP) -> list[int]:
    """Return 1D tile start offsets covering [0, length) with uniform tile_len.

    Edge tiles are shifted inward so every tile has exact width tile_len, and
    adjacent tiles overlap by at least `overlap` pixels when tiled.
    """
    if tile_len >= length:
        return [0]
    stride = tile_len - overlap
    if stride <= 0:
        raise ValueError(f"tile_len ({tile_len}) must exceed overlap ({overlap})")
    starts: list[int] = []
    pos = 0
    while True:
        if pos + tile_len >= length:
            starts.append(length - tile_len)
            break
        starts.append(pos)
        pos += stride
    return starts


def _axis_feather_weights(starts: Sequence[int], tile_len: int) -> list[np.ndarray]:
    """Compute 1D linear feather weights per tile along one axis so weights sum to 1."""
    count = len(starts)
    weights: list[np.ndarray] = []
    for idx in range(count):
        w = np.ones(tile_len, dtype=np.float32)
        if idx > 0:
            ov_left = (starts[idx - 1] + tile_len) - starts[idx]
            if ov_left > 0:
                w[:ov_left] = (np.arange(ov_left, dtype=np.float32) + 0.5) / float(ov_left)
        if idx < count - 1:
            ov_right = (starts[idx] + tile_len) - starts[idx + 1]
            if ov_right > 0:
                w[tile_len - ov_right :] = 1.0 - (
                    (np.arange(ov_right, dtype=np.float32) + 0.5) / float(ov_right)
                )
        weights.append(w)
    return weights


def _choose_tile_dimensions(
    pad_w: int,
    pad_h: int,
    max_area: int,
    max_tile_side: int,
) -> tuple[int, int] | None:
    """Select uniform tile dimensions (tw, th) in multiples of 128 px, or None."""
    if pad_w <= max_tile_side and pad_h <= max_tile_side and pad_w * pad_h <= max_area:
        return pad_w, pad_h

    min_w = MIN_TILE_SIDE if pad_w >= MIN_TILE_SIDE else pad_w
    min_h = MIN_TILE_SIDE if pad_h >= MIN_TILE_SIDE else pad_h
    max_w = min(max_tile_side, pad_w)
    max_h = min(max_tile_side, pad_h)

    widths = list(range(min_w, max_w + 1, SPATIAL_MULTIPLE)) if max_w >= min_w else [pad_w]
    heights = list(range(min_h, max_h + 1, SPATIAL_MULTIPLE)) if max_h >= min_h else [pad_h]

    best_score: tuple[int, int, int, int] | None = None
    best_dims: tuple[int, int] | None = None
    for tw in widths:
        for th in heights:
            if tw * th > max_area:
                continue
            xs = compute_axis_starts(pad_w, tw, TILE_OVERLAP)
            ys = compute_axis_starts(pad_h, th, TILE_OVERLAP)
            nx, ny = len(xs), len(ys)
            score = (nx * ny, min(nx, ny), abs(tw - th), -(tw * th))
            if best_score is None or score < best_score:
                best_score = score
                best_dims = (tw, th)

    return best_dims


def _canvas_buffer_bytes(out_width: int, out_height: int, n_in: int) -> int:
    canvas_elem_bytes = 2 if n_in * out_width * out_height > FLOAT16_CANVAS_ELEMENTS else 4
    canvas_bytes = n_in * out_width * out_height * 3 * canvas_elem_bytes
    weight_bytes = out_width * out_height * 4
    return canvas_bytes + weight_bytes


def _use_memmap_canvas(out_width: int, out_height: int, n_in: int) -> bool:
    return _canvas_buffer_bytes(out_width, out_height, n_in) > MEMMAP_CANVAS_BYTES


def _host_buffer_bytes(
    tile_width: int,
    tile_height: int,
    out_width: int,
    out_height: int,
    n_in: int,
    *,
    include_canvas: bool,
) -> int:
    """Host RAM held concurrently on unified memory: one tile's LQ + output, plus RAM canvas."""
    tile_bytes = n_in * tile_width * tile_height * 3 * 5
    if not include_canvas or _use_memmap_canvas(out_width, out_height, n_in):
        return tile_bytes
    return tile_bytes + _canvas_buffer_bytes(out_width, out_height, n_in)


def _plan_tile_dims(
    out_width: int,
    out_height: int,
    *,
    n_frames: int,
    fixed_bytes: float,
    scaled_per_pixel: float,
    unified_memory: bool,
    budget_bytes: int,
    max_tile_side: int,
) -> tuple[tuple[int, int, int, int, int] | None, str]:
    pad_w = ceil_multiple(out_width, SPATIAL_MULTIPLE)
    pad_h = ceil_multiple(out_height, SPATIAL_MULTIPLE)

    single_host = (
        _host_buffer_bytes(
            pad_w,
            pad_h,
            out_width,
            out_height,
            n_frames,
            include_canvas=False,
        )
        if unified_memory
        else 0
    )
    single_max_area = int((budget_bytes - single_host - fixed_bytes) / scaled_per_pixel)
    if pad_w <= max_tile_side and pad_h <= max_tile_side and pad_w * pad_h <= single_max_area:
        return (pad_w, pad_h, pad_w, pad_h, single_max_area), ""

    canvas_host = (
        _canvas_buffer_bytes(out_width, out_height, n_frames)
        if unified_memory and not _use_memmap_canvas(out_width, out_height, n_frames)
        else 0
    )
    tile_host_per_pixel = float(15 * n_frames) if unified_memory else 0.0
    max_area = int(
        (budget_bytes - canvas_host - fixed_bytes) / (scaled_per_pixel + tile_host_per_pixel)
    )
    if max_area < MIN_TILE_SIDE * MIN_TILE_SIDE:
        return None, "the memory budget leaves less than a 512x512 output tile"
    dims = _choose_tile_dimensions(pad_w, pad_h, max_area, max_tile_side)
    if dims is None:
        return None, "no valid tile size fits within the available memory budget"
    tw, th = dims
    return (pad_w, pad_h, tw, th, max_area), ""


def _scaled_output_dimensions(out_width: int, out_height: int, resolution: int) -> tuple[int, int]:
    shorter = min(out_width, out_height)
    ratio = float(resolution) / float(shorter)
    return max(2, int(out_width * ratio) // 2 * 2), max(2, int(out_height * ratio) // 2 * 2)


def _max_fitting_resolution(
    out_width: int,
    out_height: int,
    *,
    n_frames: int,
    fixed_bytes: float,
    scaled_per_pixel: float,
    unified_memory: bool,
    budget_bytes: int,
    max_tile_side: int,
) -> int | None:
    shorter = min(out_width, out_height)
    max_even = ((shorter - 1) // 2) * 2
    if max_even < 2:
        return None

    def fits(res: int) -> bool:
        cand_w, cand_h = _scaled_output_dimensions(out_width, out_height, res)
        planned, _ = _plan_tile_dims(
            cand_w,
            cand_h,
            n_frames=n_frames,
            fixed_bytes=fixed_bytes,
            scaled_per_pixel=scaled_per_pixel,
            unified_memory=unified_memory,
            budget_bytes=budget_bytes,
            max_tile_side=max_tile_side,
        )
        return planned is not None

    if not fits(2):
        return None
    lo, hi = 1, max_even // 2
    best = 2
    while lo <= hi:
        mid = (lo + hi) // 2
        res = mid * 2
        if fits(res):
            best = res
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def plan_tiles(
    out_width: int,
    out_height: int,
    *,
    n_frames: int = DEFAULT_TEMPORAL_WINDOW,
    backend: str = "mps",
    device: str = "mps",
    budget_bytes: int | None = None,
    max_tile_side: int = MAX_TILE_SIDE,
    tile_size_override: tuple[int, int] | None = None,
    layout: str = "v11",
) -> FlashVSRTilePlan:
    """Plan 128-aligned output tiles and feather weights from the backend memory budget."""
    if backend not in _MEMORY_MODELS:
        raise ValueError(f"Unsupported FlashVSR memory model backend: {backend!r}")
    fixed_bytes, per_pixel_bytes, calibrated_pad_frames, unified_memory = _MEMORY_MODELS[backend]
    n_pad = padded_frame_count(n_frames, layout)
    scaled_per_pixel = per_pixel_bytes * max(1.0, float(n_pad) / float(calibrated_pad_frames))

    pad_w = ceil_multiple(out_width, SPATIAL_MULTIPLE)
    pad_h = ceil_multiple(out_height, SPATIAL_MULTIPLE)

    if budget_bytes is None:
        raw_budget = (
            rocm_free_memory_bytes(device)
            if backend in ("rocm", "cuda")
            else mps_recommended_working_set_bytes()
        )
        fraction = DISCRETE_BUDGET_FRACTION if backend in ("rocm", "cuda") else BUDGET_FRACTION
        budget_bytes = int(raw_budget * fraction)

    if tile_size_override is not None:
        tw, th = tile_size_override
        if tw <= 0 or th <= 0 or tw % SPATIAL_MULTIPLE != 0 or th % SPATIAL_MULTIPLE != 0:
            raise ValueError(f"Tile size must be positive multiples of 128, got {(tw, th)}")
        xs = compute_axis_starts(pad_w, tw, TILE_OVERLAP)
        ys = compute_axis_starts(pad_h, th, TILE_OVERLAP)
        host_bytes = (
            _host_buffer_bytes(
                tw,
                th,
                out_width,
                out_height,
                n_frames,
                include_canvas=len(xs) * len(ys) > 1,
            )
            if unified_memory
            else 0
        )
        max_area = int((budget_bytes - host_bytes - fixed_bytes) / scaled_per_pixel)
    else:
        planned, detail = _plan_tile_dims(
            out_width,
            out_height,
            n_frames=n_frames,
            fixed_bytes=fixed_bytes,
            scaled_per_pixel=scaled_per_pixel,
            unified_memory=unified_memory,
            budget_bytes=budget_bytes,
            max_tile_side=max_tile_side,
        )
        if planned is None:
            max_res = _max_fitting_resolution(
                out_width,
                out_height,
                n_frames=n_frames,
                fixed_bytes=fixed_bytes,
                scaled_per_pixel=scaled_per_pixel,
                unified_memory=unified_memory,
                budget_bytes=budget_bytes,
                max_tile_side=max_tile_side,
            )
            raise RuntimeError(_low_memory_message(backend, detail, max_resolution=max_res))
        pad_w, pad_h, tw, th, max_area = planned
        xs = compute_axis_starts(pad_w, tw, TILE_OVERLAP)
        ys = compute_axis_starts(pad_h, th, TILE_OVERLAP)

    wx_list = _axis_feather_weights(xs, tw)
    wy_list = _axis_feather_weights(ys, th)

    tiles: list[FlashVSRTile] = []
    for row_idx, y in enumerate(ys):
        wy = wy_list[row_idx]
        for col_idx, x in enumerate(xs):
            wx = wx_list[col_idx]
            weights = np.outer(wy, wx).astype(np.float32)
            tiles.append(FlashVSRTile(x=x, y=y, width=tw, height=th, weights=weights))

    return FlashVSRTilePlan(
        out_width=out_width,
        out_height=out_height,
        padded_width=pad_w,
        padded_height=pad_h,
        tile_width=tw,
        tile_height=th,
        budget_bytes=budget_bytes,
        max_tile_area=max(0, max_area),
        tiles=tuple(tiles),
    )


def output_size(in_width: int, in_height: int, resolution: int) -> tuple[int, int]:
    """Output size for a requested shorter edge: source proportions, even sides.

    0 means the model's own 4x. Rounding matches the SeedVR2 engine and the worker's
    disk estimate, so every temporal engine reports the same size for a request.
    """
    shorter = min(in_width, in_height)
    if resolution <= 0:
        resolution = shorter * OUTPUT_SCALE
    ratio = resolution / shorter
    return max(2, int(in_width * ratio) // 2 * 2), max(2, int(in_height * ratio) // 2 * 2)


def compact_mac_encoder_threads(
    plan: FlashVSRMacPlan | None, video_codec: str, width: int, height: int
) -> int:
    """Cap in-process SVT-AV1 threads above 1080p on the compact Mac plan to stay under 1.5 GB."""
    if plan is None or plan.quantization_bits is None or video_codec.strip().lower() != "av1":
        return 0
    long_edge, short_edge = MAC_COMPACT_STANDARD_OUTPUT
    if max(width, height) > long_edge or min(width, height) > short_edge:
        return MAC_COMPACT_AV1_LARGE_OUTPUT_THREADS
    return 0


def compact_mac_output_issue(in_width: int, in_height: int, resolution: int) -> str | None:
    """Only admit the compact plan's measured output envelope and recommend a target that fits."""
    out_width, out_height = output_size(in_width, in_height, resolution)
    long_edge, short_edge = MAC_COMPACT_OUTPUT
    if max(out_width, out_height) <= long_edge and min(out_width, out_height) <= short_edge:
        return None
    detail = f"{min(out_width, out_height)} px won’t fit right now."
    for target in (short_edge, 1440, 1080, 720, 512, 256):
        width, height = output_size(in_width, in_height, target)
        if max(width, height) <= long_edge:
            return f"{detail} Use {target} px."
    return f"{detail} Use Per frame with Real-ESRGAN."


def model_size(in_width: int, in_height: int, out_width: int, out_height: int) -> tuple[int, int]:
    """The size FlashVSR runs at: the output itself up to 4x, beyond that 4x.

    The model restores a bicubic-enlarged clip, so any size up to its training scale
    works directly; a larger request is resized from the 4x result afterwards.
    """
    if out_width <= in_width * OUTPUT_SCALE and out_height <= in_height * OUTPUT_SCALE:
        return out_width, out_height
    return in_width * OUTPUT_SCALE, in_height * OUTPUT_SCALE


def upscale_and_pad_tile(
    frames: Sequence[np.ndarray],
    out_w: int,
    out_h: int,
    tile: FlashVSRTile,
    *,
    resample: Image.Resampling = Image.Resampling.BICUBIC,
) -> np.ndarray:
    """Crop, resize, and edge-replicate pad source frames on demand for one output tile."""
    in_h, in_w = frames[0].shape[:2]
    vis_w = min(tile.width, out_w - tile.x)
    vis_h = min(tile.height, out_h - tile.y)
    if vis_w <= 0 or vis_h <= 0:
        raise ValueError(
            f"Tile {(tile.x, tile.y, tile.width, tile.height)} lies outside {(out_w, out_h)}"
        )

    scale_x = float(in_w) / float(out_w)
    scale_y = float(in_h) / float(out_h)
    fx0 = float(tile.x) * scale_x
    fy0 = float(tile.y) * scale_y
    fx1 = float(tile.x + vis_w) * scale_x
    fy1 = float(tile.y + vis_h) * scale_y

    support = 3.0 if resample == Image.Resampling.LANCZOS else 2.0
    margin_x = int(math.ceil(support * max(1.0, scale_x))) + 2
    margin_y = int(math.ceil(support * max(1.0, scale_y))) + 2

    # Align source crop to exact rational steps when the step is small (e.g. 4x, 2x, 1.5x)
    # so Pillow resizes with the same phase grid as the full-frame path.
    gcd_x = math.gcd(in_w, out_w)
    gcd_y = math.gcd(in_h, out_h)
    in_step_x, out_step_x = in_w // gcd_x, out_w // gcd_x
    in_step_y, out_step_y = in_h // gcd_y, out_h // gcd_y
    use_aligned = in_step_x <= 64 and in_step_y <= 64

    if use_aligned:
        sx0 = max(0, ((int(math.floor(fx0)) - margin_x) // in_step_x) * in_step_x)
        sy0 = max(0, ((int(math.floor(fy0)) - margin_y) // in_step_y) * in_step_y)
        sx1 = min(
            in_w,
            ((int(math.ceil(fx1)) + margin_x + in_step_x - 1) // in_step_x) * in_step_x,
        )
        sy1 = min(
            in_h,
            ((int(math.ceil(fy1)) + margin_y + in_step_y - 1) // in_step_y) * in_step_y,
        )
        crop_out_w = (sx1 - sx0) * out_step_x // in_step_x
        crop_out_h = (sy1 - sy0) * out_step_y // in_step_y
        off_x = tile.x - (sx0 * out_step_x // in_step_x)
        off_y = tile.y - (sy0 * out_step_y // in_step_y)
        box = None
    else:
        sx0 = max(0, int(math.floor(fx0)) - margin_x)
        sy0 = max(0, int(math.floor(fy0)) - margin_y)
        sx1 = min(in_w, int(math.ceil(fx1)) + margin_x)
        sy1 = min(in_h, int(math.ceil(fy1)) + margin_y)
        crop_out_w, crop_out_h = vis_w, vis_h
        off_x, off_y = 0, 0
        box = (fx0 - sx0, fy0 - sy0, fx1 - sx0, fy1 - sy0)

    pad_right = tile.width - vis_w
    pad_bottom = tile.height - vis_h
    tile_lq = np.empty((len(frames), tile.height, tile.width, 3), dtype=np.uint8)
    for idx, frame in enumerate(frames):
        if frame.shape != (in_h, in_w, 3):
            raise ValueError(
                f"Expected frame shape {(in_h, in_w, 3)}, got {frame.shape} at index {idx}"
            )
        cropped = Image.fromarray(frame[sy0:sy1, sx0:sx1])
        resized = cropped.resize((crop_out_w, crop_out_h), resample, box=box)
        resized_arr = np.asarray(resized, dtype=np.uint8)
        tile_lq[idx, :vis_h, :vis_w, :] = resized_arr[off_y : off_y + vis_h, off_x : off_x + vis_w]
        if pad_right > 0:
            tile_lq[idx, :vis_h, vis_w:, :] = tile_lq[idx, :vis_h, vis_w - 1 : vis_w, :]
        if pad_bottom > 0:
            tile_lq[idx, vis_h:, :, :] = tile_lq[idx, vis_h - 1 : vis_h, :, :]
    return tile_lq


def _to_output(frame: np.ndarray, width: int, height: int) -> np.ndarray:
    """Resize a model-size frame to the requested output (only needed beyond 4x)."""
    if frame.shape[1] != width or frame.shape[0] != height:
        frame = np.asarray(
            Image.fromarray(frame).resize((width, height), Image.Resampling.LANCZOS), np.uint8
        )
    return np.ascontiguousarray(frame)


def _resolve_device_and_backend(device: str) -> tuple[str, str]:
    device_str = str(device)
    backend = device_str.split(":", 1)[0]
    if backend == "auto":
        if sys.platform == "darwin":
            return "mps", "mps"
        if _has_rocm():
            return "cuda", "rocm"
        if _has_cuda():
            return "cuda", "cuda"
        raise ValueError(
            "FlashVSR runs on Apple Silicon GPU (mps), NVIDIA CUDA, or AMD ROCm GPU only. "
            "Choose Per frame for the CPU or other backends."
        )
    if backend == "mps":
        return "mps", "mps"
    if backend == "cuda":
        if not re.fullmatch(r"cuda(?::\d+)?", device_str):
            raise ValueError(f"Invalid FlashVSR CUDA/ROCm device: {device!r}")
        if _has_rocm():
            return device_str, "rocm"
        if _has_cuda():
            return device_str, "cuda"
        raise ValueError(
            "FlashVSR on GPU requires NVIDIA CUDA or AMD ROCm. "
            "Choose Per frame for the CPU or other backends."
        )
    raise ValueError(
        "FlashVSR runs on Apple Silicon GPU (mps), NVIDIA CUDA, or AMD ROCm GPU only. "
        "Choose Per frame for the CPU or other backends."
    )


class _BlendAccumulator:
    """Host-RAM or disk-backed (memmap) accumulator for multi-tile blending."""

    def __init__(
        self,
        n_in: int,
        out_h: int,
        out_w: int,
        canvas_dtype: np.dtype[Any],
        *,
        use_memmap: bool,
        temporary_directory: str | os.PathLike | None = None,
    ) -> None:
        self._tmpdir: tempfile.TemporaryDirectory[str] | None = None
        if not use_memmap:
            self.canvas: np.ndarray = np.zeros((n_in, out_h, out_w, 3), dtype=canvas_dtype)
            self.weight_sum: np.ndarray = np.zeros((out_h, out_w), dtype=np.float32)
            return

        base_dir = (
            Path(temporary_directory)
            if temporary_directory is not None
            else default_work_directory()
        )
        base_dir.mkdir(parents=True, exist_ok=True)
        self._tmpdir = tempfile.TemporaryDirectory(prefix="localsr-flashvsr-", dir=base_dir)
        try:
            root = Path(self._tmpdir.name)
            self.canvas = np.memmap(
                root / "canvas.dat",
                dtype=canvas_dtype,
                mode="w+",
                shape=(n_in, out_h, out_w, 3),
            )
            self.weight_sum = np.memmap(
                root / "weight_sum.dat",
                dtype=np.float32,
                mode="w+",
                shape=(out_h, out_w),
            )
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> _BlendAccumulator:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    def reclaim_file_pages(self) -> None:
        """Make completed blend writes reclaimable before the next Metal dispatch."""
        for buffer in (self.canvas, self.weight_sum):
            if isinstance(buffer, np.memmap):
                buffer.flush()
                buffer._mmap.madvise(mmap.MADV_DONTNEED)

    def close(self) -> None:
        for attr in ("canvas", "weight_sum"):
            arr = getattr(self, attr, None)
            if arr is None:
                continue
            delattr(self, attr)
            if isinstance(arr, np.memmap):
                mmap_obj = getattr(arr, "_mmap", None)
                if mmap_obj is not None and not mmap_obj.closed:
                    mmap_obj.close()
            del arr
        if self._tmpdir is not None:
            tmpdir = self._tmpdir
            self._tmpdir = None
            tmpdir.cleanup()


FLASHVSR_TORCH_DTYPE_ENV = "LOCALSR_FLASHVSR_TORCH_DTYPE"


def resolve_torch_dtype(
    device: str | Any,
    precision: str = "bf16",
    *,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
) -> Any:
    """Choose PyTorch FlashVSR dtype: native BF16 where available, else FP16 on CUDA/ROCm.

    FlashVSR ignores the generic Spandrel ``precision`` setting (kept in the signature for
    caller compatibility) and picks from the GPU's native BF16 capability. Verified with
    real weights on Kaggle Tesla T4 (sm_75): FP16 runs 4.0-4.3x faster than emulated BF16
    at 45.76 dB (896x512) / 43.21 dB (1080p) with all-finite outputs.
    Override with ``LOCALSR_FLASHVSR_TORCH_DTYPE`` or ``LOCALSR_CUDA_NON_NATIVE_BF16``.
    """
    del precision
    import torch

    mod = torch if torch_module is None else torch_module
    dev = mod.device(device)
    if dev.type == "cuda":
        from localsr.core.cuda_precision import choose_cuda_bf16_dtype

        return choose_cuda_bf16_dtype(
            dev,
            fp16_safe=True,
            env_var=FLASHVSR_TORCH_DTYPE_ENV,
            env=env,
            torch_module=mod,
        )
    return mod.bfloat16


class FlashVSREngine:
    """One job's worth of FlashVSR v1.1 or FlashVSR+ Tiny state (MLX on MPS or PyTorch on CUDA/ROCm) and tiling."""

    temporary_directory: str | os.PathLike | None = None

    def __init__(
        self,
        bundle_dir: str,
        device: str = "mps",
        precision: str = "bf16",
        model_id: str = "",
        *,
        cuda_dtype: torch.dtype | None = None,
    ) -> None:
        resolved_device, backend_kind = _resolve_device_and_backend(device)
        if cuda_dtype is not None and backend_kind != "cuda":
            raise ValueError("The FlashVSR CUDA dtype override requires NVIDIA CUDA.")
        self._layout = PLUS_LAYOUTS.get(model_id, "v11")
        if self._layout != "v11" and backend_kind == "mps":
            raise ValueError("FlashVSR+ runs on NVIDIA CUDA or AMD ROCm GPUs only.")
        self.bundle_dir = Path(bundle_dir)
        self.device = resolved_device
        self._backend = backend_kind
        self.max_temporal_window = MAX_TEMPORAL_WINDOW
        self._budget_bytes_override: int | None = None
        self._tile_size_override: tuple[int, int] | None = None
        self._upscale_resample: Image.Resampling = Image.Resampling.BICUBIC
        self.temporary_directory = None

        if self._backend == "mps":
            import mlx.core as mx

            from .mlx_flashvsr.pipeline import FlashVSRTinyPipeline

            mlx_dtype_name = os.environ.get("LOCALSR_FLASHVSR_MLX_DTYPE", "bfloat16")
            if mlx_dtype_name not in ("bfloat16", "float16"):
                raise ValueError(
                    f"LOCALSR_FLASHVSR_MLX_DTYPE must be 'bfloat16' or 'float16', got {mlx_dtype_name!r}"
                )
            self.dtype: Any = mlx_dtype_name
            self._mlx_dtype = getattr(mx, mlx_dtype_name)
            available, working_set = mac_memory_snapshot()
            plan = plan_mac_memory("mps", available_bytes=available, working_set_bytes=working_set)
            self._mac_plan = plan
            self.max_temporal_window = plan.max_temporal_window
            self._compact_prefix_decode = (
                plan.quantization_bits is not None
                and compact_prefix_decode_enabled(
                    plan.quantization_bits,
                    mlx_dtype_name,
                    str(mx.device_info(mx.gpu).get("device_name", "")),
                )
            )
            cache_bytes = (
                MAC_COMPACT_CACHE_BYTES if plan.quantization_bits else MPS_CACHE_LIMIT_BYTES
            )
            with _mlx_limits(cache_bytes, plan.metal_limit_bytes):
                self.pipeline: Any = FlashVSRTinyPipeline.from_pretrained(
                    self.bundle_dir,
                    dtype=mlx_dtype_name,
                    quantization_bits=plan.quantization_bits,
                    stage_weights=plan.quantization_bits is not None,
                )
                # Finish lazy operations on the preparation thread before the worker uses them.
                to_eval: list[Any] = [self.pipeline.dit.parameters(), self.pipeline.dit.freqs]
                if self.pipeline.TCDecoder is not None:
                    to_eval.append(self.pipeline.TCDecoder.parameters())
                if self.pipeline.prompt_emb_posi is not None:
                    to_eval.append(self.pipeline.prompt_emb_posi)
                mx.eval(*to_eval)
        else:
            import torch

            from localsr.core.rocm_env import configure_rocm_env_for_device

            from .torch_flashvsr.pipeline import FlashVSRTinyPipeline as TorchFlashVSRTinyPipeline

            dev = torch.device(self.device)
            configure_rocm_env_for_device(dev.type, dev.index, torch_module=torch, model="flashvsr")

            (
                self.dtype,
                batched_lq,
                tcd_channels_last,
                rocm_tcd_empty_cache,
                gpu_io,
            ) = _resolve_torch_runtime_config(self._backend, self.device, precision)
            if cuda_dtype is not None:
                if cuda_dtype not in (torch.float16, torch.bfloat16):
                    raise ValueError("FlashVSR's CUDA dtype override supports FP16 and BF16.")
                self.dtype = cuda_dtype
            self._torch_gpu_io = gpu_io
            self.pipeline = TorchFlashVSRTinyPipeline.from_pretrained(
                self.bundle_dir,
                device=self.device,
                dtype=self.dtype,
                layout=self._layout,
            )
            if hasattr(self.pipeline, "batched_lq_proj"):
                self.pipeline.batched_lq_proj = batched_lq
            if self._backend == "cuda" and self.dtype == torch.bfloat16:
                from localsr.core.cuda_tuning import select_cuda_flashvsr_lq_conv2d

                lq_proj = getattr(getattr(self.pipeline, "dit", None), "LQ_proj_in", None)
                if lq_proj is not None and select_cuda_flashvsr_lq_conv2d(self.device):
                    lq_proj.set_conv2d()
            self.tcd_dtype: Any = self.dtype
            tcdecoder = getattr(self.pipeline, "TCDecoder", None)
            if tcdecoder is not None:
                if self._backend == "rocm" and hasattr(tcdecoder, "set_rocm_cache_release"):
                    tcdecoder.set_rocm_cache_release(rocm_tcd_empty_cache)
                from localsr.core.cuda_tuning import select_rocm_flashvsr_tcd_dtype

                target_tcd_dtype = select_rocm_flashvsr_tcd_dtype(self.device, dit_dtype=self.dtype)
                if target_tcd_dtype is not None:
                    self.tcd_dtype = target_tcd_dtype
                    if target_tcd_dtype != self.dtype and hasattr(tcdecoder, "to"):
                        tcdecoder.to(dtype=target_tcd_dtype)
                if tcd_channels_last and hasattr(tcdecoder, "decoder"):
                    tcdecoder.decoder.to(memory_format=torch.channels_last)
                    if hasattr(self.pipeline, "tcd_channels_last"):
                        self.pipeline.tcd_channels_last = True
                elif hasattr(self.pipeline, "tcd_channels_last"):
                    self.pipeline.tcd_channels_last = False

            if self._backend == "cuda":
                from .torch_flashvsr.rocm_attention import active_flashvsr_attention_backend

                active_flashvsr_attention_backend(
                    torch.device(self.device), self.dtype, log_selection=True
                )

    def release(self) -> None:
        """Free loaded model weights and clear the GPU allocator cache."""
        backend = getattr(self, "_backend", "mps")
        pipe = getattr(self, "pipeline", None)
        if pipe is not None:
            tcdecoder = getattr(pipe, "TCDecoder", None)
            if tcdecoder is not None:
                if hasattr(tcdecoder, "set_rocm_cache_release"):
                    tcdecoder.set_rocm_cache_release(False)
                if hasattr(tcdecoder, "clean_mem"):
                    tcdecoder.clean_mem()
            dit = getattr(pipe, "dit", None)
            if dit is not None:
                if hasattr(dit, "clear_cross_kv"):
                    dit.clear_cross_kv()
                lq_proj = getattr(dit, "LQ_proj_in", None)
                if lq_proj is not None and hasattr(lq_proj, "clear_cache"):
                    lq_proj.clear_cache()
            pipe.dit = None
            pipe.TCDecoder = None
            pipe.ColorCorrector = None
            pipe.prompt_emb_posi = None
            pipe.t = None
            pipe.t_mod = None
            self.pipeline = None
        gc.collect()
        if backend in ("rocm", "cuda"):
            import torch

            torch.cuda.empty_cache()
        else:
            try:
                import mlx.core as mx

                mx.clear_cache()
            except ImportError:
                pass

    def close(self) -> None:
        self.release()

    def encoder_threads_for(self, video_codec: str, width: int, height: int) -> int:
        return compact_mac_encoder_threads(
            getattr(self, "_mac_plan", None), video_codec, width, height
        )

    def _run_tile(
        self,
        lq_tile_uint8: np.ndarray,
        n_in: int,
        n_pad: int,
        tile: FlashVSRTile,
        seed: int,
        step_callback: Callable[[int, int], None],
    ) -> np.ndarray:
        """Run FlashVSRTinyPipeline on one (n_in, tile_h, tile_w, 3) uint8 tile."""
        if getattr(self, "_backend", "mps") == "mps" and not getattr(
            self, "_numpy_stub_arrays", False
        ):
            plan = getattr(self, "_mac_plan", None)
            if plan is not None and plan.quantization_bits is not None:
                cache_bytes, memory_bytes = MAC_COMPACT_CACHE_BYTES, plan.metal_limit_bytes
            else:
                cache_bytes, memory_bytes = MPS_CACHE_LIMIT_BYTES, None
            with _mlx_limits(cache_bytes, memory_bytes):
                return self._run_tile_arrays(lq_tile_uint8, n_in, n_pad, tile, seed, step_callback)
        return self._run_tile_arrays(lq_tile_uint8, n_in, n_pad, tile, seed, step_callback)

    def _run_tile_arrays(
        self,
        lq_tile_uint8: np.ndarray,
        n_in: int,
        n_pad: int,
        tile: FlashVSRTile,
        seed: int,
        step_callback: Callable[[int, int], None],
    ) -> np.ndarray:
        from localsr.core.cuda_precision import validate_model_output

        if n_pad > n_in:
            pad_tail = np.repeat(lq_tile_uint8[-1:], n_pad - n_in, axis=0)
            tile_frames = np.concatenate([lq_tile_uint8, pad_tail], axis=0)
            del pad_tail
        else:
            tile_frames = lq_tile_uint8

        topk_ratio = 2.0 * 768.0 * 1280.0 / float(tile.height * tile.width)
        backend = getattr(self, "_backend", "mps")
        use_gpu_io = backend in ("rocm", "cuda") and getattr(self, "_torch_gpu_io", False)
        single_tile_u8 = bool(getattr(self, "_single_tile_u8", False))

        if getattr(self, "_numpy_stub_arrays", False):
            # (T, H, W, 3) uint8 -> (1, 3, T, H, W) float32 in [-1, 1]
            lq_np = np.transpose(tile_frames, (3, 0, 1, 2)).astype(np.float32)
            del tile_frames
            lq_np /= 127.5
            lq_np -= 1.0
            lq_arr: Any = lq_np[None, ...]
        elif backend in ("rocm", "cuda"):
            import torch

            torch_dtype = getattr(self, "dtype", torch.bfloat16)
            if not isinstance(torch_dtype, torch.dtype):
                torch_dtype = torch.bfloat16
            if use_gpu_io:
                u8_t = torch.from_numpy(np.ascontiguousarray(tile_frames)).to(
                    device=self.device, non_blocking=torch.cuda.is_available()
                )
                del tile_frames
                lq_arr = (
                    u8_t.permute(3, 0, 1, 2)
                    .unsqueeze(0)
                    .float()
                    .div_(127.5)
                    .sub_(1.0)
                    .to(dtype=torch_dtype)
                    .contiguous()
                )
                del u8_t
            else:
                lq_np = np.transpose(tile_frames, (3, 0, 1, 2)).astype(np.float32)
                del tile_frames
                lq_np /= 127.5
                lq_np -= 1.0
                lq_np = lq_np[None, ...]
                lq_arr = torch.from_numpy(lq_np).to(device=self.device, dtype=torch_dtype)
                del lq_np
        else:
            import mlx.core as mx

            # (T, H, W, 3) uint8 -> (1, 3, T, H, W) float32 in [-1, 1]
            lq_np = np.transpose(tile_frames, (3, 0, 1, 2)).astype(np.float32)
            del tile_frames
            lq_np /= 127.5
            lq_np -= 1.0
            lq_np = lq_np[None, ...]
            mlx_dtype = getattr(self, "_mlx_dtype", mx.bfloat16)
            lq_arr = mx.array(lq_np, dtype=mx.float32).astype(mlx_dtype)
            mx.eval(lq_arr)
            del lq_np

        decode_options = (
            {"output_frames": n_in} if getattr(self, "_compact_prefix_decode", False) else {}
        )
        out_tensor = self.pipeline(
            height=tile.height,
            width=tile.width,
            num_frames=n_pad,
            seed=seed,
            LQ_video=lq_arr,
            is_full_block=False,
            if_buffer=True,
            topk_ratio=topk_ratio,
            kv_ratio=3.0,
            local_range=11,
            color_fix=True,
            progress_callback=step_callback,
            **decode_options,
        )

        if isinstance(out_tensor, np.ndarray):
            arr = out_tensor[:, :n_in, :, :].astype(np.float32)
        elif backend in ("rocm", "cuda"):
            import torch

            sliced = out_tensor[:, :n_in, :, :]
            if use_gpu_io:
                if not bool(torch.isfinite(sliced).all().item()):
                    raise RuntimeError(
                        "FlashVSR produced non-finite output (NaN or Inf), likely due to numerical overflow."
                    )
                res_hwc = (
                    sliced.detach()
                    .permute(1, 2, 3, 0)
                    .float()
                    .add_(1.0)
                    .mul_(127.5)
                    .clamp_(0.0, 255.0)
                )
                if single_tile_u8:
                    arr = res_hwc.round_().to(torch.uint8).cpu().numpy()
                else:
                    arr = res_hwc.cpu().numpy()
                del res_hwc
            else:
                arr = sliced.detach().to(device="cpu", dtype=torch.float32).numpy()
            del out_tensor, sliced, lq_arr
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            if use_gpu_io:
                validate_model_output(arr, source=lq_tile_uint8, label="FlashVSR")
                return arr
        else:
            import mlx.core as mx

            sliced = out_tensor[:, :n_in, :, :]
            mx.eval(sliced)
            arr = np.asarray(sliced.astype(mx.float32))
            del out_tensor, sliced, lq_arr
            mx.clear_cache()

        # (3, T, H, W) in [-1, 1] -> (T, H, W, 3) in [0, 255]
        arr = np.array(np.transpose(arr, (1, 2, 3, 0)), dtype=np.float32, copy=True)
        if not bool(np.isfinite(arr).all()):
            raise RuntimeError(
                "FlashVSR produced non-finite output (NaN or Inf), likely due to numerical overflow."
            )
        arr += 1.0
        arr *= 127.5
        np.clip(arr, 0.0, 255.0, out=arr)
        validate_model_output(arr, source=lq_tile_uint8, label="FlashVSR")
        return arr

    def process_frames(
        self,
        frames: list[np.ndarray],
        *,
        resolution: int = 0,
        batch_size: int = DEFAULT_TEMPORAL_WINDOW,
        temporal_overlap: int = DEFAULT_TEMPORAL_OVERLAP,
        seed: int = 42,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
        tile_callback: Callable[..., None] | None = None,
        temporary_directory: str | os.PathLike | None = None,
    ) -> list[np.ndarray]:
        """Upscale a temporal window of RGB uint8 frames to `resolution` (shorter edge)."""
        del batch_size, temporal_overlap
        if self.pipeline is None:
            raise RuntimeError("FlashVSREngine has been released.")

        def check_cancelled() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("FlashVSR job cancelled")

        def report(stage: str, completed: int = 0, total: int = 0) -> None:
            check_cancelled()
            if progress_callback is not None:
                progress_callback(stage, completed, total)

        check_cancelled()
        if not frames:
            return []

        in_h, in_w = frames[0].shape[:2]
        n_in = len(frames)
        layout = getattr(self, "_layout", "v11")
        n_pad = padded_frame_count(n_in, layout)
        final_w, final_h = output_size(in_w, in_h, resolution)
        out_w, out_h = model_size(in_w, in_h, final_w, final_h)
        mac_plan = getattr(self, "_mac_plan", None)
        compact_mac = mac_plan is not None and mac_plan.quantization_bits is not None
        budget_bytes = getattr(self, "_budget_bytes_override", None)
        tile_size = getattr(self, "_tile_size_override", None)
        if mac_plan is not None:
            budget_bytes = mac_plan.budget_bytes if budget_bytes is None else budget_bytes
            if compact_mac:
                if issue := compact_mac_output_issue(in_w, in_h, resolution):
                    raise RuntimeError(issue)
                if n_in > mac_plan.max_temporal_window:
                    raise ValueError(
                        f"FlashVSR needs windows of {mac_plan.max_temporal_window} frames "
                        "or fewer with the free memory on this Mac."
                    )
                if tile_size is None:
                    long_edge, short_edge = MAC_COMPACT_STANDARD_OUTPUT
                    if max(final_w, final_h) > long_edge or min(final_w, final_h) > short_edge:
                        max_w, max_h = MAC_COMPACT_LARGE_OUTPUT_TILE
                    else:
                        max_w, max_h = (
                            MAC_COMPACT_TILE if out_w >= out_h else MAC_COMPACT_TILE[::-1]
                        )
                    tile_size = min(max_w, ceil_multiple(out_w)), min(max_h, ceil_multiple(out_h))
        plan = plan_tiles(
            out_w,
            out_h,
            n_frames=n_in,
            backend=getattr(self, "_backend", "mps"),
            device=getattr(self, "device", "mps"),
            budget_bytes=budget_bytes,
            tile_size_override=tile_size,
            layout=layout,
        )

        resample = getattr(self, "_upscale_resample", Image.Resampling.BICUBIC)
        report("preparing_clip", 0, 0)

        num_tiles = len(plan.tiles)
        if num_tiles == 1:
            tile = plan.tiles[0]
            check_cancelled()
            if tile_callback is not None:
                tile_callback("enhancing", "started", 0, 1, 0, 0, out_w, out_h, out_w, out_h)

            def single_step(step: int, total_steps: int) -> None:
                report("enhancing", step, total_steps)

            lq_tile = upscale_and_pad_tile(frames, out_w, out_h, tile, resample=resample)
            check_cancelled()
            self._single_tile_u8 = True
            try:
                tile_out = self._run_tile(lq_tile, n_in, n_pad, tile, seed, single_step)
            finally:
                self._single_tile_u8 = False
            del lq_tile
            check_cancelled()
            if tile_out.dtype == np.uint8:
                cropped = tile_out[:, :out_h, :out_w, :]
            else:
                cropped = np.rint(tile_out[:, :out_h, :out_w, :]).astype(np.uint8)
            del tile_out
            if tile_callback is not None:
                tile_callback("enhancing", "completed", 1, 1, 0, 0, out_w, out_h, out_w, out_h)
            report("finishing", 1, 1)
            return [_to_output(cropped[idx], final_w, final_h) for idx in range(n_in)]

        # Keep the blended canvas in float32 unless very large (> 150M elements) to avoid
        # excessive size, and spill large windows to disk-backed memmap instead of unified RAM.
        canvas_dtype = np.float16 if n_in * out_h * out_w > FLOAT16_CANVAS_ELEMENTS else np.float32
        scratch_dir = (
            temporary_directory
            if temporary_directory is not None
            else getattr(self, "temporary_directory", None)
        )
        use_memmap = _use_memmap_canvas(out_w, out_h, n_in)

        with _BlendAccumulator(
            n_in,
            out_h,
            out_w,
            np.dtype(canvas_dtype),
            use_memmap=use_memmap,
            temporary_directory=scratch_dir,
        ) as acc:
            for tile_idx, tile in enumerate(plan.tiles):
                check_cancelled()
                vis_w = min(tile.width, out_w - tile.x)
                vis_h = min(tile.height, out_h - tile.y)
                if tile_callback is not None and vis_w > 0 and vis_h > 0:
                    tile_callback(
                        "enhancing",
                        "started",
                        tile_idx,
                        num_tiles,
                        tile.x,
                        tile.y,
                        vis_w,
                        vis_h,
                        out_w,
                        out_h,
                    )

                def tile_step(step: int, total_steps: int, idx: int = tile_idx) -> None:
                    report("enhancing", idx * total_steps + step, num_tiles * total_steps)

                lq_tile = upscale_and_pad_tile(frames, out_w, out_h, tile, resample=resample)
                check_cancelled()
                tile_out = self._run_tile(lq_tile, n_in, n_pad, tile, seed, tile_step)
                del lq_tile
                check_cancelled()

                if vis_w > 0 and vis_h > 0:
                    w_crop = tile.weights[:vis_h, :vis_w]
                    w_3d = w_crop[:, :, None]
                    y0, y1 = tile.y, tile.y + vis_h
                    x0, x1 = tile.x, tile.x + vis_w
                    for frame_idx in range(n_in):
                        acc.canvas[frame_idx, y0:y1, x0:x1, :] += (
                            tile_out[frame_idx, :vis_h, :vis_w, :] * w_3d
                        ).astype(canvas_dtype)
                    acc.weight_sum[y0:y1, x0:x1] += w_crop
                del tile_out
                if compact_mac and use_memmap:
                    acc.reclaim_file_pages()

                if tile_callback is not None and vis_w > 0 and vis_h > 0:
                    tile_callback(
                        "enhancing",
                        "completed",
                        tile_idx + 1,
                        num_tiles,
                        tile.x,
                        tile.y,
                        vis_w,
                        vis_h,
                        out_w,
                        out_h,
                    )

            if np.any(acc.weight_sum <= 0):
                raise RuntimeError("FlashVSR tile plan left uncovered output pixels.")
            # Normalise one frame at a time: a whole-window float32 copy is several GB at 4K.
            weights = acc.weight_sum[:, :, None]
            result = []
            for idx in range(n_in):
                check_cancelled()
                frame = np.clip(acc.canvas[idx].astype(np.float32) / weights, 0.0, 255.0)
                result.append(_to_output(np.rint(frame).astype(np.uint8), final_w, final_h))
                del frame
            del weights
        report("finishing", 1, 1)
        return result
