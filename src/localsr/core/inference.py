import contextlib
import functools
import gc
import json
import logging
import math
import os
import platform
import threading
import time
import types
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F

from . import cpu_threads, fast_cnn, speed_modes, xpu_speed
from .coreml_units import APPLE_GPU_FP16, GATE_ARCH_ALIASES, engine_architecture
from .memory_errors import DeviceOutOfMemoryError, is_out_of_memory
from .model_catalog import file_stamp
from .mps_quantise import quantise_core, quantise_core_hwc
from .output_writer import OutputWriter
from .rocm_env import configure_rocm_env_for_device, rocm_gfx_arch
from .tile_statistics import TileStatistics, has_group_norm, sample_tiles
from .tiling import TileCoordinates, generate_tiles, make_tile

# Networks where every output pixel sees the whole input: DAT pools its channel attention over
# the tile and anchors its 8x32 attention windows at the tile's corner. Pixels mirrored around a
# tile at the picture's edge change that whole tile, not only the border band (4xBHI DAT2: 42 dB
# against a plain FP32 run), so their edge tiles stop at the picture's edge, as upstream runs them.
EDGE_CUT_ARCHITECTURES = frozenset({"DAT"})


def _cuts_edges(model_info: Any) -> bool:
    return getattr(model_info, "architecture", "") in EDGE_CUT_ARCHITECTURES


def _tile_compute_pixels(tile: TileCoordinates, model_info: Any, model: Any) -> int:
    """Padded input pixels the model actually runs for one tile."""
    fixed_shape = getattr(model, "fixed_input_shape", None)
    if fixed_shape:
        fh, fw = int(fixed_shape[0]), int(fixed_shape[1])
        if fh > 0 and fw > 0:
            return fh * fw
    tw, th = int(tile.halo_w), int(tile.halo_h)
    if not _cuts_edges(model_info):
        tw += int(tile.pad_left) + int(tile.pad_right)
        th += int(tile.pad_top) + int(tile.pad_bottom)
    mult = max(1, int(getattr(model_info, "size_requirements_mult", 1) or 1))
    min_size = max(1, int(getattr(model_info, "size_requirements_min", 1) or 1))
    square = bool(getattr(model_info, "size_requirements_square", False))
    target_w = ((max(tw, min_size) + mult - 1) // mult) * mult
    target_h = ((max(th, min_size) + mult - 1) // mult) * mult
    if square:
        target_w = target_h = max(target_w, target_h)
    return max(1, target_w * target_h)


def _assign_tile_work(tiles: list[TileCoordinates], model_info: Any, model: Any) -> None:
    """Annotate each tile with its padded compute pixels and the grid's total compute pixels."""
    works = [_tile_compute_pixels(tile, model_info, model) for tile in tiles]
    total = sum(works)
    for tile, work in zip(tiles, works, strict=True):
        tile.compute_pixels = work
        tile.stage_compute_pixels = total


def _path_stamp(path: str) -> tuple[int, int, int, int, int] | None:
    try:
        return file_stamp(os.stat(path))
    except OSError:
        return None


class UnstableRestorationError(ValueError):
    """Raw restoration values are invalid before descriptor range clipping."""


# Device types with the tile path's own, measured paths: one-pass checks (aminmax), the core
# cropped and rounded where the output is, and safe memory's guard. Any other device type
# (DirectML, XPU) keeps the released path: the whole output copied to the host, then cropped.
_OWN_PATH_TYPES = frozenset({"cpu", "mps", "cuda"})


def _own_paths(device) -> bool:
    return getattr(device, "type", None) in _OWN_PATH_TYPES


def _value_range(values: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
    """The lowest and highest value (NaN if any is NaN), in one pass where it is measured."""
    if _own_paths(values.device):
        return torch.aminmax(values)
    return values.amin(), values.amax()


def _span_unstable(output: torch.Tensor) -> torch.Tensor:
    """Whether SPAN's raw output is unusable, as a tensor on the output's device.

    The normalized RGB contract is [0, 1]. Allow ordinary ringing/overshoot,
    but reject the extreme values reproduced on high-contrast periodic crops.
    Clamping these hides the failure as saturated coloured blocks. One pass:
    a NaN makes both ends NaN, and NaN fails both comparisons, so non-finite
    values count as out of range.
    """
    low, high = _value_range(output)
    return ~((low >= -4) & (high <= 5))


def _span_output_is_unstable(output: torch.Tensor) -> bool:
    return bool(_span_unstable(output))


def _nafnet_unstable(output: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
    """Whether NAFNet's raw output is unusable, as a tensor on the output's device.

    Some unstable crops remain inside the nominal range but introduce large
    coloured checker patterns on neutral scans. Range checks alone miss them.
    A denoiser should not invent this much colour over a coherent patch or
    replace half the SDR signal in a pixel. Averaging added chroma over a 4×4
    neighbourhood keeps catching invented colour blocks while tolerating
    isolated noisy pixels whose true colour returns after denoising. Non-finite
    values fail the range test, as in _span_unstable.
    """
    from .restore_kernels import accel_disabled

    low, high = _value_range(output)
    if not accel_disabled() and output.ndim == 4 and output.shape[1] == 3 and source.shape[1] == 3:
        o0, o1, o2 = output[:, 0], output[:, 1], output[:, 2]
        s0, s1, s2 = source[:, 0], source[:, 1], source[:, 2]
        added_chroma = (
            torch.maximum(torch.maximum(o0, o1), o2) - torch.minimum(torch.minimum(o0, o1), o2)
        ) - (torch.maximum(torch.maximum(s0, s1), s2) - torch.minimum(torch.minimum(s0, s1), s2))
    else:
        added_chroma = (output.amax(dim=1) - output.amin(dim=1)) - (
            source.amax(dim=1) - source.amin(dim=1)
        )
    kernel = (min(4, added_chroma.shape[-2]), min(4, added_chroma.shape[-1]))
    local_added_chroma = F.avg_pool2d(added_chroma.unsqueeze(1), kernel, stride=1)
    return (
        ~((low >= -0.25) & (high <= 1.25))
        | ((output - source).abs().amax() > 0.5)
        | (local_added_chroma.amax() > 0.35)
        | (_introduced_periodic_signal(output, source) > 4 / 255)
    )


def _introduced_periodic_signal(output: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
    """Measure new coherent two-pixel patterns, apart from existing texture.

    Some NAFNet failures create faint coloured checks while staying in range.
    Average the three alternating phases over 16×16 regions so isolated noise
    and ordinary edges do not dominate the check. Compare with the source;
    an existing periodic texture is not itself a restoration failure.
    """
    from .restore_kernels import accel_disabled

    height, width = (output.shape[-2] // 16 * 16, output.shape[-1] // 16 * 16)
    if not height or not width:
        return output.new_zeros(())

    if not accel_disabled() and output.ndim >= 2:
        prefix = output.shape[:-2]
        nh, nw = height // 16, width // 16

        def phases_fast(value: torch.Tensor) -> torch.Tensor:
            means = (
                value[..., :height, :width].reshape(*prefix, nh, 8, 2, nw, 8, 2).mean(dim=(-5, -2))
            )
            ma, mb = means[..., 0, :, 0], means[..., 0, :, 1]
            mc, md = means[..., 1, :, 0], means[..., 1, :, 1]
            return (
                torch.stack(
                    (
                        (ma - mb + mc - md).abs(),
                        (ma + mb - mc - md).abs(),
                        (ma - mb - mc + md).abs(),
                    )
                )
                * 0.25
            )

        return (phases_fast(output) - phases_fast(source)).amax()

    def phases(value):
        value = value[..., :height, :width]
        a, b = value[..., ::2, ::2], value[..., ::2, 1::2]
        c, d = value[..., 1::2, ::2], value[..., 1::2, 1::2]
        return torch.stack(
            [
                F.avg_pool2d(band * 0.25, 8, 8).abs()
                for band in (a - b + c - d, a + b - c - d, a - b - c + d)
            ]
        )

    return (phases(output) - phases(source)).amax()


def _clear_device_cache(device: torch.device) -> None:
    from .hardware import mps_usable

    # Only a backend that is really there: emptying the cache of an unusable Metal device
    # crashes the process.
    if device.type == "mps" and mps_usable():
        torch.mps.empty_cache()
    elif device.type == "cuda" and torch.cuda.is_available():
        torch.cuda.empty_cache()
    elif device.type == "xpu" and hasattr(torch, "xpu") and torch.xpu.is_available():
        torch.xpu.empty_cache()


def _all_finite(values: torch.Tensor) -> torch.Tensor:
    """``torch.isfinite(values).all()`` in one pass and without a mask the size of the
    output: a NaN makes both ends NaN, and an infinity is an end itself."""
    if not _own_paths(values.device):
        return torch.isfinite(values).all()
    low, high = torch.aminmax(values)
    return torch.isfinite(low) & torch.isfinite(high)


def _require_finite(finite: torch.Tensor) -> None:
    if not bool(finite):
        raise ValueError("Model produced NaN or Infinity. Precision might be unsupported.")


def _quantise_8bit(values: torch.Tensor) -> torch.Tensor:
    """8-bit levels of model output: clamped to [0, 1], times 255, rounded half to even, all in
    float32. Every device must give the CPU's bytes for this; see _quantises_like_cpu."""
    if values.device.type == "mps" and values.ndim == 3:
        pixels = quantise_core(values)
        if pixels is not None:
            return pixels
    return values.to(torch.float32, copy=True).clamp_(0, 1).mul_(255.0).round_().to(torch.uint8)


_DEVICE_QUANTISES: dict[str, bool] = {}


def _quantise_probe() -> tuple[torch.Tensor, torch.Tensor]:
    """Every finite half-precision value, and the float32 values next to each rounding boundary
    (k + 0.5) / 255 with the range ends."""
    half = torch.arange(-32768, 32768, dtype=torch.int32).to(torch.int16).view(torch.float16)
    half = half[torch.isfinite(half)]
    boundaries = torch.tensor(
        [(k + 0.5) / 255 for k in range(-1, 256)] + [0.0, 1.0, -0.0], dtype=torch.float32
    )
    single = [boundaries]
    for _ in range(8):
        single.append(torch.nextafter(single[-1], torch.full_like(boundaries, 2.0)))
    lower = [boundaries]
    for _ in range(8):
        lower.append(torch.nextafter(lower[-1], torch.full_like(boundaries, -2.0)))
    return half, torch.cat(single + lower[1:])


def _device_key(device) -> str:
    """One name per physical device: "mps" and "mps:0" are the same GPU."""
    if not isinstance(device, torch.device):
        return str(device)
    index = device.index
    if index is None:
        index = torch.cuda.current_device() if device.type == "cuda" else 0
    return f"{device.type}:{index}"


def _quantises_like_cpu(device: torch.device) -> bool:
    """Whether ``device`` rounds model output to the CPU's 8-bit levels, checked once per device.

    Rounding on the device sends a quarter of the bytes back (uint8, not float32) and only the
    tile's core. A device that rounds even one value differently keeps rounding on the CPU.
    """
    key = _device_key(device)
    known = _DEVICE_QUANTISES.get(key)
    if known is not None:
        return known
    try:
        agrees = all(
            torch.equal(_quantise_8bit(probe.to(device)).cpu(), _quantise_8bit(probe))
            for probe in _quantise_probe()
        )
    except Exception:  # noqa: BLE001 - a device that cannot run the check keeps CPU rounding
        agrees = False
    _DEVICE_QUANTISES[key] = agrees
    return agrees


# Safe memory clears the device cache and collects garbage when memory runs high, not after
# every tile: a collection alone took 50-65 ms a call on an M1 Pro, several times a fast
# model's tile. It clears when the allocator holds this share of its cap ...
SAFE_CLEAR_HIGH_WATER = 0.75
# ... or when less than this share of system memory is still available (the GPU cache of a Mac
# or an integrated GPU is system memory), and in any case every so many tiles, once this much
# time has passed since the last clear.
SAFE_CLEAR_SYSTEM_LOW = 0.15
SAFE_CLEAR_EVERY_TILES = 32
SAFE_CLEAR_MIN_SECONDS = 4.0
# Other programs can keep the system low for a whole job, so that clear comes at most once a
# second: a clear after every tile would make safe memory as slow as before.
SAFE_CLEAR_SYSTEM_LOW_SECONDS = 1.0
_monotonic = time.monotonic


def _device_memory_in_use(device: torch.device) -> int | None:
    """Bytes the device's allocator holds, its cache included, or None when unknown."""
    from .hardware import mps_usable

    try:
        if device.type == "mps" and mps_usable():
            return int(torch.mps.driver_allocated_memory())
        if device.type == "cuda":
            return int(torch.cuda.memory_reserved(device))
        if device.type == "xpu":
            return int(torch.xpu.memory_reserved(device))
    except (AttributeError, RuntimeError):
        return None
    return None


def _device_memory_cap(device: torch.device, fraction: float | None) -> int | None:
    """The allocator's ceiling in bytes (the cap _apply_gpu_memory_limit set), or None."""
    if fraction is None:
        return None
    from .hardware import mps_usable

    try:
        if device.type == "mps" and mps_usable():
            return int(torch.mps.recommended_max_memory() * fraction)
        if device.type in {"cuda", "xpu"}:
            backend = torch.cuda if device.type == "cuda" else torch.xpu
            return int(backend.mem_get_info(device)[1] * fraction)
    except (AttributeError, RuntimeError):
        return None
    return None


def _system_memory_low() -> bool:
    import psutil

    memory = psutil.virtual_memory()
    return memory.available < memory.total * SAFE_CLEAR_SYSTEM_LOW


class _SafeMemoryGuard:
    """Decides after each tile whether safe memory clears the device cache now.

    One guard per device lives on the engine, so the tile count carries over from one video
    frame to the next.
    """

    def __init__(self, device: torch.device, cap_fraction: float | None):
        self.device = device
        self.cap = _device_memory_cap(device, cap_fraction)
        self.tiles = 0
        self.last_clear = _monotonic()

    def tile_done(self) -> None:
        self.tiles += 1
        in_use = _device_memory_in_use(self.device)
        high = (
            in_use is not None
            and self.cap is not None
            and in_use >= self.cap * SAFE_CLEAR_HIGH_WATER
        )
        since = _monotonic() - self.last_clear
        due = self.tiles >= SAFE_CLEAR_EVERY_TILES and since >= SAFE_CLEAR_MIN_SECONDS
        low = since >= SAFE_CLEAR_SYSTEM_LOW_SECONDS and _system_memory_low()
        if high or due or low:
            self.clear()

    def clear(self) -> None:
        _clear_device_cache(self.device)
        gc.collect()
        self.cleared()

    def cleared(self) -> None:
        """Start counting again (the out-of-memory retry has just cleared)."""
        self.tiles = 0
        self.last_clear = _monotonic()


def _resolve_torch_device(device_str: str) -> torch.device:
    if device_str.startswith("directml:"):
        try:
            import torch_directml
        except ImportError as error:
            raise RuntimeError(
                "DirectML was selected, but this engine pack does not include torch-directml."
            ) from error
        except (OSError, RuntimeError) as error:
            raise RuntimeError(
                "The DirectML runtime could not load. Check the installed DirectML engine "
                "and graphics driver, or select CPU processing."
            ) from error
        _, _, raw_index = device_str.partition(":")
        try:
            index = int(raw_index)
        except ValueError as error:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}") from error
        if index < 0:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}")
        if not bool(getattr(torch_directml, "is_available", lambda: True)()):
            raise RuntimeError("DirectML was selected, but no compatible adapter is available.")
        count = int(torch_directml.device_count())
        if index >= count:
            raise RuntimeError(
                f"DirectML adapter {index} is no longer available. "
                "Refresh Hardware and select an available GPU or CPU."
            )
        return torch_directml.device(index)
    if device_str.startswith("qnn"):
        raise RuntimeError("QNN devices run through ONNX Runtime, not PyTorch.")
    return torch.device(device_str)


def _fixed_window(
    img_tensor: torch.Tensor, tile, shape: tuple[int, int], phase: int = 1
) -> tuple[torch.Tensor, int, int] | None:
    """Cut a fixed (height, width) input around a tile's core from real image pixels.

    Fixed-shape backends (Core ML) would otherwise pad a smaller edge tile with
    replicated pixels, which large receptive fields notice. The window keeps
    LocalSR's reflected halo at image borders and fills the rest of the shape
    with neighbouring pixels; only an image smaller than the window is padded.
    Returns the window and the core's offset inside it.
    """
    halo = tile.core_x - (tile.halo_x - tile.pad_left)
    _, height, width = img_tensor.shape
    if tile.core_h + 2 * halo > shape[0] or tile.core_w + 2 * halo > shape[1]:
        return None

    def axis(length: int, core_start: int, core_size: int, side: int):
        virtual = length + 2 * halo
        start = core_start + halo - (side - core_size) // 2
        start = max(0, min(start, virtual - side))
        # Pixel-unshuffle networks depend on the input origin modulo their
        # shuffle factor. Keep an edge window on the regular tile's grid.
        if core_start + core_size == length:
            aligned = start + (core_start - start) % phase
            if aligned <= core_start:
                start = aligned
        low, high = start - halo, start - halo + side
        reflect_before = max(0, -low)
        reflect_after = max(0, min(high, length + halo) - length)
        replicate_after = max(0, high - (length + halo))
        return (
            max(low, 0),
            min(high, length),
            reflect_before,
            reflect_after,
            replicate_after,
            core_start + halo - start,
        )

    y0, y1, top, bottom, extra_bottom, core_top = axis(height, tile.core_y, tile.core_h, shape[0])
    x0, x1, left, right, extra_right, core_left = axis(width, tile.core_x, tile.core_w, shape[1])
    window = img_tensor[:, y0:y1, x0:x1]
    if top or bottom or left or right:
        mode = (
            "replicate"
            if max(left, right) >= window.shape[2] or max(top, bottom) >= window.shape[1]
            else "reflect"
        )
        window = F.pad(window, (left, right, top, bottom), mode=mode)
    if extra_bottom or extra_right:
        window = F.pad(window, (0, extra_right, 0, extra_bottom), mode="replicate")
    return window, core_top, core_left


def _fixed_tile_pixels(
    output: torch.Tensor, tile, top: int, left: int, model_info, bit_depth: int
) -> np.ndarray | None:
    """A fixed-shape prediction's core as output pixels, rounded like _infer_tile.

    None when the normal path must render the tile instead: a value that is not
    finite, or SPAN's extreme raw values, which it retries with more context.
    """
    scale = model_info.scale
    if not _all_finite(output):
        return None
    core = output[
        0,
        :,
        top * scale : (top + tile.core_h) * scale,
        left * scale : (left + tile.core_w) * scale,
    ]
    if getattr(model_info, "architecture", "").lower() == "span" and _span_output_is_unstable(core):
        return None
    if bit_depth == 16:
        return (
            core.to(torch.float32, copy=True)
            .clamp_(0, 1)
            .mul_(65535.0)
            .round_()
            .to(torch.int32)
            .numpy()
            .astype(np.uint16, copy=False)
        )
    return _quantise_8bit(core).numpy()


def _wide_pixels(core: torch.Tensor, float_output: bool) -> np.ndarray:
    """A float32 CPU core as float output in [0, 1], or as 16-bit levels."""
    if float_output:
        return core.clamp(0, 1).numpy()
    return (
        core.clamp(0, 1)
        .mul_(65535.0)
        .round_()
        .to(torch.int32)
        .numpy()
        .astype(np.uint16, copy=False)
    )


def _write_tile_core(out_hwc: np.ndarray, out_array: np.ndarray, tile, core: np.ndarray) -> None:
    """Write one tile's output core into a frame kept as (H, W, C) memory.

    A (C, H, W) core is copied by torch from its permuted view: numpy's strided scatter runs on
    one core in the inference thread (~30 ms for a 4K frame), torch's copy is threaded and gives
    the same bytes. Other dtypes or layouts keep numpy's assignment and its casting.
    """
    rows = slice(tile.out_y, tile.out_y + tile.out_h)
    columns = slice(tile.out_x, tile.out_x + tile.out_w)
    if core.ndim == 3 and core.shape[0] == out_hwc.shape[2]:
        core_hwc = core.transpose(1, 2, 0)
        if core_hwc.flags.c_contiguous:
            out_hwc[rows, columns, :] = core_hwc
            return
        if (
            core.dtype == out_hwc.dtype
            and core.dtype in (np.uint8, np.float32)
            and core.flags.writeable
            and min(core.strides) >= 0
        ):
            torch.from_numpy(out_hwc[rows, columns, :]).copy_(torch.from_numpy(core_hwc))
            return
    out_array[:, rows, columns] = core


class _LaunchedTile:
    """A tile whose network is queued: its output core, still on the device, and the
    checks that decide whether its pixels may be used."""

    def __init__(self, core, finite, unstable, architecture):
        self.core, self.finite, self.unstable = core, finite, unstable
        self.architecture = architecture

    def require_usable(self) -> None:
        if any(bool(flag) for flag in self.unstable):
            if self.architecture == "span":
                raise UnstableRestorationError("SPAN produced extreme pixel values.")
            raise UnstableRestorationError("NAFNet produced unstable SDR values or colour changes.")
        _require_finite(self.finite)

    def pixels(
        self, float_output: bool, bit_depth: int, *, interleaved: bool = False
    ) -> np.ndarray:
        """The core's pixels, read back now."""
        core = self.core
        if float_output or bit_depth == 16:
            core = core.to(torch.float32).cpu()
            self.require_usable()
            return _wide_pixels(core, float_output)
        if core.device.type != "cpu" and _quantises_like_cpu(core.device):
            if interleaved and core.device.type == "mps" and core.ndim == 3 and core.shape[0] == 3:
                hwc = quantise_core_hwc(core)
                if hwc is not None:
                    pixels = hwc.cpu()
                    self.require_usable()
                    return pixels.numpy().transpose(2, 0, 1)
            if interleaved and core.ndim == 3 and core.shape[0] == 3:
                # Interleave on the device (CUDA, ROCm): the frame write is then one memcpy.
                pixels = _quantise_8bit(core).permute(1, 2, 0).contiguous().cpu()
                self.require_usable()
                return pixels.numpy().transpose(2, 0, 1)
            pixels = _quantise_8bit(core).cpu()
        else:
            pixels = _quantise_8bit(core.cpu())
        self.require_usable()
        return pixels.numpy()


# Enabled by default on NVIDIA CUDA sm_75+ (measured +8.3% L4 / +12% T4, bit-identical);
# set to 0 to turn off, or set to 1 to opt in on ROCm.
GPU_QUEUE_CUDA_SWITCH = "LOCALSR_GPU_QUEUE_CUDA"


class VideoFixTileCache:
    """Keep one frame of checked tiles for a single video fix stage."""

    # One RGB float32 input and its RGB8 result. This fits 1080p with room for partial tiles.
    MAX_FRAME_BYTES = 32 * 1024**2

    def __init__(self) -> None:
        self.key: tuple | None = None
        self.source: np.ndarray | None = None
        self.outputs: dict[int, np.ndarray] = {}

    def matches(
        self,
        key: tuple,
        image: torch.Tensor,
        tiles: list[TileCoordinates],
        fixed_shape: tuple[int, int] | None = None,
        phase: int = 1,
    ) -> dict[int, np.ndarray]:
        if self.key != key or self.source is None:
            return {}
        pixels = image.detach().numpy()
        previous = torch.from_numpy(self.source) if fixed_shape is not None else None
        matches = {}
        for index, tile in enumerate(tiles):
            output = self.outputs.get(index)
            if output is None:
                continue
            area = np.s_[
                :,
                tile.halo_y : tile.halo_y + tile.halo_h,
                tile.halo_x : tile.halo_x + tile.halo_w,
            ]
            if not np.array_equal(self.source[area], pixels[area]):
                continue
            if fixed_shape is not None and previous is not None:
                # A fixed window can read beyond the halo on partial edge tiles.
                old = _fixed_window(previous, tile, fixed_shape, phase)
                new = _fixed_window(image, tile, fixed_shape, phase)
                if old is None or new is None or not torch.equal(old[0], new[0]):
                    continue
            matches[index] = output
        return matches

    def remember(self, key: tuple, image: torch.Tensor, outputs: dict[int, np.ndarray]) -> None:
        if not outputs:
            self.clear()
            return
        self.source = image.detach().numpy().copy()
        self.outputs = outputs
        self.key = key

    def clear(self) -> None:
        self.key = None
        self.source = None
        self.outputs.clear()


def _queue_backend(device) -> tuple[Callable[[], Any], Callable[[], None]] | None:
    """For a GPU whose work runs in queue order: an event that marks the end of the work
    queued so far, and the wait for all of it."""
    if not isinstance(device, torch.device):
        return None
    if device.type == "mps" and hasattr(torch.mps, "Event"):

        def mark_mps():
            event = torch.mps.Event()
            event.record()
            return event

        return mark_mps, torch.mps.synchronize
    if device.type == "cuda":
        from .cuda_tuning import select_cuda_tile_queue

        if select_cuda_tile_queue(device):

            def mark_cuda():
                event = torch.cuda.Event()
                # The chosen GPU's stream: without one, the event marks the current device's,
                # which is cuda:0 whatever GPU the job runs on.
                event.record(torch.cuda.current_stream(device))
                return event

            return mark_cuda, functools.partial(torch.cuda.synchronize, device)
    return None


class _GpuAhead:
    """An image's tiles on a GPU, the next tile queued before this one is read.

    Each tile runs the tile path's own launch; only the copy back changes. It is queued
    without waiting and an event marks its end, so while tile i is checked, written and
    reported, the GPU already runs tile i + 1. The device runs the same operations in
    the same order, so the pixels are the same. A tile that fails a check goes back to
    the normal path, which raises or recovers it as before.
    """

    def __init__(
        self,
        engine,
        tiles,
        img_tensor,
        model_info,
        device,
        precision,
        model,
        halo: int,
        *,
        float_output: bool,
        bit_depth: int,
        tile_size: int | None = None,
        frame_cache: VideoFixTileCache | None = None,
        interleaved: bool = False,
    ):
        self.engine, self.tiles, self.image = engine, tiles, img_tensor
        self.info, self.device, self.precision = model_info, device, precision
        self.model, self.halo = model, halo
        self.float_output, self.bit_depth, self.tile_size = float_output, bit_depth, tile_size
        self.interleaved = interleaved
        self.wide = float_output or bit_depth == 16
        self.rounds_here = not self.wide and _quantises_like_cpu(device)
        self.mark, self.synchronize = _queue_backend(device)
        self._pinned_transfer = False
        self._upload_stream = None
        self._download_stream = None
        if isinstance(device, torch.device) and device.type == "cuda":
            from .cuda_tuning import select_cuda_frame_transfer

            transfer = select_cuda_frame_transfer(device)
            if transfer.pinned and transfer.streams >= 2:
                try:
                    self._upload_stream = torch.cuda.Stream(device=device)
                    self._download_stream = torch.cuda.Stream(device=device)
                    self._pinned_transfer = True
                except (AssertionError, AttributeError, RuntimeError):
                    self._upload_stream = None
                    self._download_stream = None
                    self._pinned_transfer = False
        self.pending: dict[int, tuple] = {}
        # Each queued upload's host memory, kept until its tile is taken or the queue is
        # closed: the copy may still read it after a failure later in the launch.
        self.sources: dict[int, list] = {}
        self.frame_cache = frame_cache
        self.cache_key = (
            (id(model), device, precision, halo, tile_size, tuple(img_tensor.shape))
            if frame_cache is not None
            else ()
        )
        self.hits = frame_cache.matches(self.cache_key, img_tensor, tiles) if frame_cache else {}
        self.checked: dict[int, np.ndarray] = {}

    def _start(self, index: int) -> None:
        if index >= len(self.tiles) or index in self.pending or index in self.hits:
            return
        tile = self.tiles[index]
        tile_input, top, left = (
            self.engine._tile_input(
                tile,
                self.image,
                self.model,
                self.halo,
                model_info=self.info,
                tile_size=self.tile_size,
            )
            if self.tile_size is not None
            else self.engine._tile_input(tile, self.image, self.model, self.halo)
        )
        launched = self.engine._launch_tile(
            tile_input,
            tile,
            self.info,
            self.device,
            self.precision,
            self.model,
            top,
            left,
            keep=self.sources.setdefault(index, []),
            pin_upload=self._pinned_transfer,
            upload_stream=self._upload_stream,
        )
        is_hwc = False
        if self.rounds_here:
            if (
                self.interleaved
                and launched.core.device.type == "mps"
                and launched.core.ndim == 3
                and launched.core.shape[0] == 3
            ):
                hwc = quantise_core_hwc(launched.core)
                if hwc is not None:
                    core = hwc
                    is_hwc = True
            if not is_hwc:
                core = _quantise_8bit(launched.core)
                if self.interleaved and core.ndim == 3 and core.shape[0] == 3:
                    # Interleave on the device (CUDA, ROCm): the frame write is then one memcpy.
                    core = core.permute(1, 2, 0).contiguous()
                    is_hwc = True
        else:
            # A queued copy needs one dense block on the device.
            core = launched.core.to(torch.float32, memory_format=torch.contiguous_format, copy=True)
        flags = torch.stack([launched.finite, *launched.unstable])
        if (
            self._pinned_transfer
            and self._download_stream is not None
            and core.device.type == "cuda"
        ):
            compute_stream = torch.cuda.current_stream(self.device)
            compute_done = torch.cuda.Event()
            compute_done.record(compute_stream)
            self._download_stream.wait_event(compute_done)
            with torch.cuda.stream(self._download_stream):
                pixels = torch.empty(core.shape, dtype=core.dtype, pin_memory=True)
                pixels.copy_(core, non_blocking=True)
                checks = torch.empty(flags.shape, dtype=flags.dtype, pin_memory=True)
                checks.copy_(flags, non_blocking=True)
                core.record_stream(self._download_stream)
                flags.record_stream(self._download_stream)
                done_event = torch.cuda.Event()
                done_event.record(self._download_stream)
            self.pending[index] = (pixels, checks, done_event, is_hwc, (launched, core, flags))
            return
        pixels = core.to("cpu", non_blocking=True)
        checks = flags.to("cpu", non_blocking=True)
        self.pending[index] = (pixels, checks, self.mark(), is_hwc, (launched, core, flags))

    def take(self, index: int) -> np.ndarray | None:
        """Tile ``index``'s pixels, or None for the normal path; queues the next tile first."""
        self._start(index)
        self._start(index + 1)
        reused = self.hits.get(index)
        if reused is not None:
            self.checked[index] = reused
            return reused.copy()
        pixels, checks, event, is_hwc, _ = self.pending.pop(index)
        event.synchronize()
        self.sources.pop(index, None)
        if not bool(checks[0]) or bool(checks[1:].any()):
            return None
        if self.wide:
            return _wide_pixels(pixels, self.float_output)
        if self.rounds_here:
            output = pixels.numpy().transpose(2, 0, 1) if is_hwc else pixels.numpy()
        else:
            output = _quantise_8bit(pixels).numpy()
        if self.frame_cache is not None:
            self.checked[index] = output.copy()
        return output

    def remember_frame(self) -> None:
        if self.frame_cache is not None:
            self.frame_cache.remember(self.cache_key, self.image, self.checked)

    def close(self) -> None:
        if self.pending or self.sources:
            # Queued copies still write into their CPU tensors and read their sources:
            # let them land first.
            self.synchronize()
        self.pending.clear()
        self.sources.clear()


class _NeuralEngineAhead:
    """One photo's tiles on two Neural Engine runners of the program the tile path uses.

    While the tile loop checks, writes and reports tile i, the other runner already
    predicts tile i + 1. Both runners run the same program on the same unit as the
    normal path's single runner, so the pixels are the same. Each runner has at most
    one call in flight. A tile they cannot finish goes back to the normal path, which
    renders or recovers it; after a failed call no further tile is started here.
    """

    def __init__(
        self,
        runners,
        tiles,
        img_tensor,
        model_info,
        shape,
        bit_depth: int,
        forget=None,
        gave_up=None,
        phase: int = 1,
    ):
        from concurrent.futures import ThreadPoolExecutor

        self.forget = forget  # drops a failed unit's runners, so the next photo loads new ones
        # Whether the normal path now runs PyTorch: the lanes then stop, so the rest of the
        # photo comes out as on one runner.
        self.gave_up = gave_up
        self.runners = runners[:2]
        self.tiles, self.image, self.info = tiles, img_tensor, model_info
        self.shape, self.bit_depth, self.phase = shape, bit_depth, phase
        self.expected = (1, model_info.out_channels, shape[0] * model_info.scale)
        self.pool = ThreadPoolExecutor(2, thread_name_prefix="localsr-neural-engine")
        self.futures: dict[int, Any] = {}
        self.failed_unit: str | None = None
        self.stopped = False

    def _render(self, runner, tile) -> np.ndarray | None:
        window = _fixed_window(self.image, tile, self.shape, self.phase)
        if window is None:
            return None
        pixels, top, left = window
        with torch.inference_mode():
            output = torch.as_tensor(
                runner.predict({"image": pixels.unsqueeze(0).contiguous().numpy()})["restored"]
            )
            if tuple(output.shape) != (*self.expected, self.shape[1] * self.info.scale):
                return None
            return _fixed_tile_pixels(output, tile, top, left, self.info, self.bit_depth)

    def _start(self, index: int) -> None:
        if (
            index < len(self.tiles)
            and index not in self.futures
            and self.failed_unit is None
            and not self.stopped
        ):
            runner = self.runners[index % 2]
            self.futures[index] = (
                runner,
                self.pool.submit(self._render, runner, self.tiles[index]),
            )

    def take(self, index: int) -> np.ndarray | None:
        """Tile ``index``'s pixels, or None for the normal path; starts the next tile first."""
        if not self.stopped and callable(self.gave_up) and self.gave_up(self.shape):
            self.stopped = True
        self._start(index)
        self._start(index + 1)
        entry = self.futures.pop(index, None)
        if entry is None:
            return None
        runner, future = entry
        if self.stopped:
            future.cancel()  # started before the normal path gave up, which renders it now
            return None
        try:
            return future.result()
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001 - the normal path renders the tile
            logging.getLogger(__name__).warning(
                "A Neural Engine lane failed; the photo continues on one runner: %s", error
            )
            self.failed_unit = str(getattr(runner, "unit", ""))
            return None

    def close(self) -> None:
        failed, self.failed_unit = self.failed_unit, ""
        for _, future in self.futures.values():
            future.cancel()
        self.pool.shutdown(wait=True)
        self.futures.clear()
        if failed and callable(self.forget):
            self.forget(failed)


def _conv3xc_branches(module) -> tuple:
    """Where and how a Conv3XC's branch weights live; a move or a cast changes it."""
    return tuple(
        (p.data_ptr(), p.dtype, p.device)
        for name, p in module.named_parameters()
        if not name.startswith("eval_conv.")
    )


def _fused_conv3xc_forward(self, x):
    if self.training:
        return type(self).forward(self, x)
    branches = _conv3xc_branches(self)
    if self.__dict__.get("_fused_from") != branches:
        # Moved or cast since the last fusion: fuse again where the weights are now.
        with torch.no_grad():
            self.update_params()
        self.__dict__["_fused_from"] = branches
    out = self.eval_conv(x)
    if self.has_relu:
        out = F.leaky_relu(out, negative_slope=0.05)
    return out


def _fuse_span_once(model) -> None:
    """Fuse SPAN's three-branch convolutions once instead of on every call.

    Spandrel's Conv3XC recomputes its fused ``eval_conv`` weights from its branches at
    every forward in eval mode: most of the kernels a SPAN tile runs. They depend on the
    weights alone, so they are computed here once, on the device and in the precision
    the model runs in, which gives every tile the weights it computed for itself before.
    A model moved or cast later fuses again at its next call.
    """
    network = getattr(model, "model", model)
    if not isinstance(network, torch.nn.Module):
        return
    with torch.no_grad():
        for module in network.modules():
            if type(module).__name__ == "Conv3XC" and callable(
                getattr(module, "update_params", None)
            ):
                module.update_params()
                module.__dict__["_fused_from"] = _conv3xc_branches(module)
                module.forward = types.MethodType(_fused_conv3xc_forward, module)


# A video frame of a network whose output pixel sees no further than the halo comes out the
# same in one piece as in tiles. On a GPU one piece is faster (no halo recomputed, one launch):
# x4 on an M1 Pro, 720p PULSE 427 -> 341 ms and SPAN 451 -> 376 ms a frame, 1080p PULSE
# 994 -> 739 ms and SPAN 1074 -> 861 ms. Only the configurations measured there run whole:
# (architecture, channels, blocks, scale) -> device memory per padded input pixel in FP16
# (1080p peaks 3.2 GB PULSE-64x8, 6.1 GB SPAN 48x6), FP32 twice as much. A frame runs whole
# only while that stays within half the allocator's cap. PULSE-96x12 sees 26 pixels, within
# the halo, but was not measured: its frames keep their tiles.
WHOLE_FRAME_MEASURED = {("PULSE", 64, 8, 4): 1536, ("SPAN", 48, 6, 4): 3072}
WHOLE_FRAME_CAP_SHARE = 0.5


@functools.cache
def _cpu_pulse_m1_pro() -> bool:
    from .hardware import _apple_chip_name

    return _apple_chip_name() == "Apple M1 Pro"


def _out_of_memory(error: BaseException) -> bool:
    if is_out_of_memory(error):
        return True
    text = str(error).lower()
    return "out of memory" in text or "not enough memory" in text or "allocate" in text


class _TilesInstead(Exception):
    """A whole video frame failed a check: the frame runs again in tiles."""


def _receptive_radius(model, architecture: str) -> int | None:
    """How far, in input pixels, an output pixel of these networks can see; None if unknown."""
    network = getattr(model, "model", model)
    if not isinstance(network, torch.nn.Module):
        return None
    if architecture == "PULSE":
        body = getattr(network, "body", None)
        # stem and head 3x3 (1 each), two 3x3 per block, Magic Kernel 5x5 alongside (2)
        return 2 + 2 * len(body) if isinstance(body, torch.nn.Sequential) else None
    if architecture == "SPAN":
        blocks = [m for m in network.modules() if type(m).__name__ == "SPAB"]
        # conv_1, three 3x3 Conv3XC per block, conv_2 and the upsampler's 3x3
        return 3 + 3 * len(blocks) if blocks else None
    return None


def _effective_halo(model, architecture: str, halo: int, min_dim: int | None = None) -> int:
    """Clamp a tiled halo to the 8-pixel-aligned receptive radius when lossless.

    A pixel inside a tile depends only on input pixels within the network's receptive radius.
    Keeping the halo on a multiple of 8 preserves 8x8 GPU convolution block alignment so
    tiles match the full-halo and whole-frame output byte-for-byte. When an image dimension
    is at most ``halo``, keep ``halo`` unchanged so border padding mode stays identical.
    """
    if halo <= 0 or os.environ.get("LOCALSR_DISABLE_MIN_HALO") == "1":
        return halo
    if min_dim is not None and min_dim <= halo:
        return halo
    radius = _receptive_radius(model, architecture)
    if radius is None:
        return halo
    aligned = ((radius + 7) // 8) * 8
    return min(halo, aligned)


def _network_config(model, architecture: str, scale: int) -> tuple | None:
    """(architecture, channels, blocks, scale) of a PULSE or SPAN network, as in
    WHOLE_FRAME_MEASURED; None for any other network."""
    network = getattr(model, "model", model)
    if architecture == "PULSE":
        channels = getattr(getattr(network, "stem", None), "out_channels", None)
        body = getattr(network, "body", None)
        blocks = len(body) if isinstance(body, torch.nn.Sequential) else None
    elif architecture == "SPAN":
        first = getattr(getattr(network, "conv_1", None), "eval_conv", None)
        channels = getattr(first, "out_channels", None)
        blocks = sum(type(m).__name__ == "SPAB" for m in network.modules()) or None
    else:
        return None
    if channels is None or blocks is None:
        return None
    return architecture, int(channels), blocks, int(scale)


# CPU video tiles (GUI test R2 B2-02). A CPU convolution unfolds its input (im2col): a 3x3
# layer with 64 channels holds 9 x 64 floats per output pixel at once. A network that
# convolves at the output size (ESRGAN's nearest-neighbour upsampling) then needs about
# 2 GB for one 256 px tile at 4x, where one that shuffles pixels at the end (SPAN, PULSE)
# needs a few hundred MB. Unlike a GPU, a CPU that runs out is not told: the system kills
# the engine, so the tile is sized before the first frame instead.
_CPU_TILE_PROBE = 32
_CPU_TILE_BUDGET_SHARE = 0.3
_CPU_TILE_BUDGET_MIN = 256 * 1024**2
_CPU_TILE_BUDGET_MAX = 1536 * 1024**2


def conv_bytes_per_input_pixel(network, in_channels: int, element_size: int = 4) -> float | None:
    """The most bytes one convolution layer of ``network`` holds per input pixel on the
    CPU: its input, its output and the unfolded input of a kernel larger than 1x1. Measured
    with one small probe; None when ``network`` is no PyTorch module or the probe fails."""
    network = getattr(network, "model", network)
    if not isinstance(network, torch.nn.Module):
        return None
    worst = 0.0
    probe_pixels = _CPU_TILE_PROBE * _CPU_TILE_PROBE

    def measure(module, inputs, output):
        nonlocal worst
        if not inputs or not isinstance(output, torch.Tensor) or output.dim() != 4:
            return
        source = inputs[0]
        if not isinstance(source, torch.Tensor) or source.dim() != 4:
            return
        out_pixels = output.shape[-1] * output.shape[-2]
        in_pixels = source.shape[-1] * source.shape[-2]
        kernel = module.kernel_size[0] * module.kernel_size[1]
        unfolded = (module.in_channels // module.groups) * kernel * out_pixels if kernel > 1 else 0
        held = module.in_channels * in_pixels + module.out_channels * out_pixels + unfolded
        worst = max(worst, held * element_size / probe_pixels)

    hooks = [
        module.register_forward_hook(measure)
        for module in network.modules()
        if isinstance(module, torch.nn.Conv2d)
    ]
    if not hooks:
        return None
    try:
        parameter = next(network.parameters(), None)
        dtype = parameter.dtype if parameter is not None else torch.float32
        with torch.inference_mode():
            network(torch.zeros(1, in_channels, _CPU_TILE_PROBE, _CPU_TILE_PROBE, dtype=dtype))
    except Exception:  # noqa: BLE001 - a network that needs other sizes keeps its tile
        return None
    finally:
        for hook in hooks:
            hook.remove()
    return worst or None


def cpu_tile_bound(network, in_channels: int, *, halo: int, budget: int) -> int | None:
    """The largest tile (a multiple of 16, at least 64) whose convolutions fit ``budget``
    bytes on the CPU; None when the network cannot be measured or needs no bound."""
    per_pixel = conv_bytes_per_input_pixel(network, in_channels)
    if per_pixel is None:
        return None
    side = int(math.sqrt(budget / per_pixel)) - 2 * max(0, halo)
    return max(64, side // 16 * 16)


def _cpu_tile_budget() -> int:
    """What one CPU tile may hold: a share of the memory available now, within bounds."""
    import psutil

    available = int(psutil.virtual_memory().available * _CPU_TILE_BUDGET_SHARE)
    return max(_CPU_TILE_BUDGET_MIN, min(_CPU_TILE_BUDGET_MAX, available))


def _indexed_device(backend, device: torch.device) -> torch.device:
    """``device`` with its index: torch's per-process memory fraction refuses a bare "cuda"."""
    if device.index is not None:
        return device
    return torch.device(device.type, backend.current_device())


def _integrated_gpu(backend, device: torch.device) -> bool:
    """Whether the device shares system memory; unknown counts as discrete, as before."""
    try:
        properties = backend.get_device_properties(device)
    except (AttributeError, AssertionError, RuntimeError):
        return False
    return bool(getattr(properties, "is_integrated", False)) or bool(
        getattr(properties, "is_integrated_gpu", False)
    )


def mps_memory_fraction(safe_memory: bool) -> float:
    """The share of the Apple GPU's recommended working set LocalSR's allocator may use."""
    return 0.52 if safe_memory else 0.62


def gpu_memory_headroom(safe_memory: bool) -> float:
    """The share of a CUDA, ROCm or XPU GPU's memory LocalSR's allocator may use at most."""
    return 0.80 if safe_memory else 0.90


def _apply_gpu_memory_limit(device: torch.device, safe_memory: bool) -> float | None:
    """Apply a hard allocator ceiling and return its fraction of device capacity."""
    if device.type in {"cuda", "xpu"}:
        backend = torch.cuda if device.type == "cuda" else torch.xpu
        device = _indexed_device(backend, device)
        if _integrated_gpu(backend, device):
            # An integrated GPU (an AMD APU under ROCm, say) reports only its BIOS
            # carve-out here, often 512 MiB, while it really allocates from shared
            # system memory. A cap against the carve-out would fail every job.
            return None
        free_memory, total_memory = backend.mem_get_info(device)
        if total_memory <= 0:
            return None
        # Cap against memory that was free immediately before model loading, while
        # also ensuring LocalSR never owns more than 90% of total visible VRAM. Blocks
        # LocalSR's allocator still holds count as used for the driver, but they are
        # LocalSR's own: without them the cap shrinks after every emptied model cache.
        reserved = getattr(backend, "memory_reserved", lambda _device: 0)(device)
        free_share = min(1.0, (free_memory + reserved) / total_memory)
        headroom = gpu_memory_headroom(safe_memory)
        fraction = max(0.01, min(0.90, free_share * headroom))
        backend.set_per_process_memory_fraction(fraction, device)
        return fraction

    if device.type == "mps":
        # MPS uses unified memory, but Metal allocations still receive a hard
        # ceiling. Non-GPU macOS memory pressure remains advisory in preflight.
        fraction = mps_memory_fraction(safe_memory)
        setter = getattr(torch.mps, "set_per_process_memory_fraction", None)
        if callable(setter):
            setter(fraction)
        return fraction

    return None


def _clear_gpu_memory_limit(device: torch.device) -> None:
    """Restore PyTorch's default allocator ceiling on ``device``."""
    if device.type == "mps":
        setter = getattr(torch.mps, "set_per_process_memory_fraction", None)
        if callable(setter):
            setter(0.0)
    elif device.type in {"cuda", "xpu"}:
        backend = torch.cuda if device.type == "cuda" else getattr(torch, "xpu", None)
        if backend is None:
            return
        device = _indexed_device(backend, device)
        if _integrated_gpu(backend, device):
            return
        setter = getattr(backend, "set_per_process_memory_fraction", None)
        if callable(setter):
            setter(1.0, device)


def _onnx_route(device_str: str):
    """The ONNX Runtime route for a DirectML, OpenVINO or QNN device id, or None for PyTorch."""
    kind, _, key = device_str.partition(":")
    if kind == "directml":
        from .onnx_runtime import OnnxRoute, directml_available

        if not directml_available():
            # Without ONNX Runtime DirectML the legacy torch-directml path decides.
            return None
        try:
            index = int(key)
        except ValueError as error:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}") from error
        if index < 0:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}")
        from .hardware import display_name
        from .windows_adapters import adapter_identities, directml_adapters

        try:
            adapters = directml_adapters()
        except (OSError, RuntimeError):
            adapters = []
        adapter_pair = next(
            (
                (entry, ident)
                for entry, ident in zip(adapters, adapter_identities(adapters), strict=True)
                if entry["index"] == index
            ),
            None,
        )
        if adapter_pair is None:
            return OnnxRoute(
                "DmlExecutionProvider",
                index,
                identity=device_str,
                label=device_str,
                persist=False,
                device=device_str,
            )
        adapter, adapter_identity = adapter_pair

        def describe(entry: dict) -> str:
            return "|".join(
                (
                    entry["name"],
                    f"{entry['vendor_id']:04x}:{entry.get('device_id', 0):04x}"
                    f":{entry.get('subsystem_id', 0):08x}",
                    str(entry.get("driver_version")),
                )
            )

        identity = describe(adapter)
        # Two identical cards cannot be told apart across restarts, so their verdicts
        # last only for this process.
        twins = sum(1 for entry in adapters if describe(entry) == identity)
        return OnnxRoute(
            "DmlExecutionProvider",
            index,
            identity=identity,
            label=f"{display_name(adapter['name'])} (DirectML)",
            persist=adapter.get("driver_version") is not None and twins == 1,
            device=device_str,
            adapter_identity=adapter_identity or "",
        )
    if kind == "openvino":
        from .hardware import display_name
        from .onnx_runtime import OnnxRoute
        from .openvino_devices import device_for

        device = device_for(key)
        if device is None:
            raise RuntimeError(
                "The selected Intel GPU or NPU is no longer available through OpenVINO. "
                "Choose another device in the Hardware settings."
            )
        kind = device.get("kind", "GPU")
        identity = "|".join(
            (
                device["key"],
                device["name"],
                device["device_id"],
                device["architecture"],
                device["plugin_version"],
                str(device.get("driver")),
            )
        )
        return OnnxRoute(
            "OpenVINOExecutionProvider",
            ep_device=device["ep_device"],
            identity=identity,
            label=f"{display_name(device['name'])} ({'NPU' if kind == 'NPU' else 'OpenVINO'})",
            persist=device.get("driver") is not None,
            device=device_str,
            kind=kind,
            integrated=bool(device.get("integrated", False)),
        )
    if kind == "qnn":
        from .hardware import display_name
        from .onnx_runtime import OnnxRoute
        from .qnn_devices import device_for

        try:
            index = int(key)
        except ValueError as error:
            raise RuntimeError(f"Invalid QNN device identifier: {device_str}") from error
        if index < 0:
            raise RuntimeError(f"Invalid QNN device identifier: {device_str}")
        device = device_for(key)
        if device is None:
            raise RuntimeError(
                "The selected Snapdragon NPU is no longer available through QNN. "
                "Choose another device in the Hardware settings."
            )
        driver = device.get("driver")
        return OnnxRoute(
            "QNNExecutionProvider",
            device_index=index,
            ep_device=device.get("ep_device"),
            identity=str(driver or ""),
            label=f"{display_name(device['name'])} (QNN)",
            persist=bool(driver),
            device=device_str,
            kind="NPU",
            backend_path=str(device.get("backend_path") or ""),
        )
    return None


def _cap_openvino_integrated_tile_size(model, tile_size: int) -> int:
    """Cap OpenVINO integrated Intel GPU tile sizes to prevent Linux i915 fence hangs."""
    route = getattr(getattr(model, "model", None), "route", None)
    if (
        route is None
        or getattr(route, "provider", None) != "OpenVINOExecutionProvider"
        or getattr(route, "kind", None) != "GPU"
        or not getattr(route, "integrated", False)
    ):
        return tile_size
    from .hardware import OPENVINO_INTEGRATED_MAX_TILE

    raw = os.environ.get("LOCALSR_OPENVINO_IGPU_MAX_TILE", "").strip()
    if raw:
        try:
            cap = int(raw)
        except ValueError:
            cap = OPENVINO_INTEGRATED_MAX_TILE
        if cap <= 0:
            return tile_size
    else:
        cap = OPENVINO_INTEGRATED_MAX_TILE
    return min(tile_size, cap)


_ACCELERATORS = frozenset({"mps", "cuda", "xpu"})
# How the engine's note about a smaller tile after an out-of-memory error starts (the
# benchmark fails a row on it: its tile size is frozen).
TILE_FALLBACK_NOTE = "Tile size reduced"
AUTO_FP16_NOTE = "Ran in FP16 on the Apple GPU (verified for this model)."
AUTO_FP16_NOTE_GPU = "Ran in FP16 on the GPU (verified for this model on this backend)."
# Models that run whole in PyTorch and have no ONNX, DirectML or OpenVINO path: on those
# devices they run on the CPU (DDColor, BiRefNet, and HVI-CIDNet for Low light).
CPU_ONLY_ON_OTHER_BACKENDS = frozenset({"DDColor", "BiRefNet", "HVI-CIDNet"})
_GATE_ARCH_ALIASES = GATE_ARCH_ALIASES

# The FP16 gate's pass bar (scripts/fp16_gate.py measures it per backend).
FP16_PASS_PSNR_DB = 45.0
# PSNR averages a few badly wrong pixels away; no output value may move further than this.
FP16_PASS_MAX_ABS_ERROR = 16
FP16_PASS_SPEEDUP = 1.15
APPLE_FP16_BACKEND = "mps-apple"
# RealESRGAN-style models were off by up to 54 levels in FP16 on ROCm (lane 362), and both
# ROCm entries fail the bar above (max error 24-25), so they stay FP32 there in Balanced. Off
# Apple they take FP16 only where their own backend's entry passed with the numbers: today
# the T4 (cuda-sm75, max error 11 over the checkpoints and the real photos). Until 0.8.0
# a separate rule kept them FP32 on every non-Apple backend even with a passed entry.
_GFX906_FP16_BACKEND = "rocm-gfx906"


def _is_nafnet_or_faces_arch(architecture: str) -> bool:
    lower = architecture.strip().lower()
    return "nafnet" in lower or "faces" in lower


def fp16_backend_key(device_type: str, device_index: int | None = None) -> str | None:
    """Name the GPU backend an FP16 gate entry belongs to, or None when it has no gate.

    ``mps-apple`` for Metal, ``rocm-<gfx arch>`` (for example ``rocm-gfx1200``) for AMD
    ROCm and ``cuda-sm<major><minor>`` (for example ``cuda-sm89``) for NVIDIA. ROCm reports
    as ``cuda`` in torch and is told apart by ``torch.version.hip``. The gate script writes
    its results under this name and the engine reads them back under it.
    """
    if device_type == "mps":
        return APPLE_FP16_BACKEND
    if device_type != "cuda":
        return None
    if getattr(torch.version, "hip", None):
        arch = rocm_gfx_arch(device_index, torch_module=torch)
        return f"rocm-{arch}" if arch is not None else None
    try:
        index = torch.cuda.current_device() if device_index is None else device_index
        properties = torch.cuda.get_device_properties(index)
    except (RuntimeError, AssertionError):
        return None
    return f"cuda-sm{properties.major}{properties.minor}"


@functools.cache
def load_fp16_gate() -> dict[str, dict[str, dict[str, Any]]]:
    """Load the committed FP16 gate table shipped with localsr.core.

    The table is keyed by backend name (``fp16_backend_key``), then by architecture.
    """
    path = Path(__file__).with_name("fp16_gate.json")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _entry_allows_fp16(entry: object, backend: str) -> bool:
    if not isinstance(entry, Mapping) or entry.get("passed") is not True:
        return False
    if backend == APPLE_FP16_BACKEND:
        return True
    # Any other backend must also show the numbers: a bare "passed" is not enough.
    psnr = entry.get("min_psnr")
    max_error = entry.get("max_abs_error")
    speedup = entry.get("speedup")
    return (
        entry.get("nan_inf") is False
        and isinstance(psnr, int | float)
        and psnr >= FP16_PASS_PSNR_DB
        and isinstance(max_error, int | float)
        and max_error <= FP16_PASS_MAX_ABS_ERROR
        and isinstance(speedup, int | float)
        and speedup >= FP16_PASS_SPEEDUP
    )


# Switch to revert CUDA restoration defaults (VRAM-gated tile sizing)
# when re-measuring on a newer PyTorch release.
DISABLE_CUDA_RESTORE_DEFAULTS_ENV = "LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS"
_CUDA_RESTORE_DEFAULT_TILE = 128
_CUDA_FBCNN_256_MIN_FREE_BYTES = 2 * 1024**3
_CUDA_FBCNN_192_MIN_FREE_BYTES = int(1.5 * 1024**3)
_CUDA_NAFNET_192_MIN_FREE_BYTES = int(2.5 * 1024**3)


def cuda_restore_defaults_disabled() -> bool:
    return os.environ.get(DISABLE_CUDA_RESTORE_DEFAULTS_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def select_cuda_restoration_tile_size(
    architecture: str,
    device: torch.device,
    requested_tile_size: int,
    *,
    free_vram_bytes: int | None = None,
) -> int:
    """Select CUDA restoration tile size from measured free VRAM when using the 128 px default.

    Verified on PyTorch 2.15 real weights across NVIDIA T4 (sm_75) and L4 (sm_89): FBCNN
    tile 256 (+37.4% T4 / +54.8% L4, <=442 MiB peak, 58.8 dB PSNR) and tile 192 (+36.6% T4 /
    +59.3% L4, <=414 MiB peak, 58.5 dB PSNR), and NAFNet tile 192 (+45.2% T4 / +56.8% L4,
    648 MiB peak, 46.5 dB PSNR). Never overrides explicit non-128 user tile sizes, never
    applies to ROCm/MPS/CPU, and is gated by free VRAM so 4-8 GB GPUs stay safe. Disable with
    ``LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS=1``.
    """
    if (
        cuda_restore_defaults_disabled()
        or device.type != "cuda"
        or getattr(torch.version, "hip", None)
    ):
        return requested_tile_size
    if requested_tile_size > 0 and requested_tile_size != _CUDA_RESTORE_DEFAULT_TILE:
        return requested_tile_size
    arch = architecture.strip().upper()
    if arch not in {"FBCNN", "NAFNET"}:
        return requested_tile_size
    if free_vram_bytes is None:
        try:
            index = torch.cuda.current_device() if device.index is None else device.index
            free_vram_bytes = int(torch.cuda.mem_get_info(index)[0])
        except (RuntimeError, AssertionError):
            return requested_tile_size
    if arch == "FBCNN":
        if free_vram_bytes >= _CUDA_FBCNN_256_MIN_FREE_BYTES:
            return 256
        if free_vram_bytes >= _CUDA_FBCNN_192_MIN_FREE_BYTES:
            return 192
    elif arch == "NAFNET":
        if free_vram_bytes >= _CUDA_NAFNET_192_MIN_FREE_BYTES:
            return 192
    return requested_tile_size if requested_tile_size > 0 else _CUDA_RESTORE_DEFAULT_TILE


def _nvidia_fp16_is_slow(device_index: int | None) -> bool:
    """Whether this NVIDIA card's FP16 is slower than its FP32 (cuda_policy.fp16_is_fast)."""
    if getattr(torch.version, "hip", None):
        return False
    try:
        index = torch.cuda.current_device() if device_index is None else device_index
        properties = torch.cuda.get_device_properties(index)
    except (RuntimeError, AssertionError, AttributeError, TypeError, ValueError):
        return False
    from .cuda_policy import fp16_is_fast

    return not fp16_is_fast((int(properties.major), int(properties.minor)))


def resolve_precision(
    precision_str: str,
    device_type: str,
    architecture: str,
    half_supported: bool,
    *,
    coreml_active: bool = False,
    gate: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    device_index: int | None = None,
    backend: str | None = None,
    speed_mode: str = "balanced",
) -> tuple[torch.dtype, bool]:
    """Resolve requested precision to a torch dtype and whether auto chose GPU FP16.

    The CPU runs FP32 whatever precision was asked for: PyTorch has no fast FP16 path
    on the CPU, and a 4x photo in FP16 there ran on one core for many minutes a tile.
    ``auto`` selects FP16 only when the architecture passed the committed gate entry of
    this very backend (``fp16_backend_key``) and ``half_supported`` is true, and not on
    MPS with Core ML. A backend with no entry, or none of its own, keeps FP32.

    ``speed_mode`` changes only ``auto`` (core/speed_modes.py): Finest keeps FP32, and Faster
    also takes FP16 where the entry's numbers meet Faster's own, looser floor.
    """
    if device_type == "cpu":
        return torch.float32, False
    if device_type == "cuda" and _nvidia_fp16_is_slow(device_index):
        # A GeForce GTX 10xx (Pascal sm_61) runs FP16 at 1/64 of its FP32 rate.
        half_supported = False
    if precision_str == "fp16":
        return (torch.float16 if half_supported else torch.float32), False
    if precision_str == "auto":
        if speed_mode == speed_modes.FINEST:
            return torch.float32, False
        if device_type in {"mps", "cuda"} and not coreml_active and half_supported:
            if backend is None:
                backend = fp16_backend_key(device_type, device_index)
            if backend and backend.startswith("rocm-"):
                from .cuda_tuning import rocm_auto_fp16_enabled

                if not rocm_auto_fp16_enabled():
                    return torch.float32, False
            # NAFNet-SIDD, NAFNet-GoPro and LocalSR Faces produce non-finite output in FP16
            # on Radeon VII (gfx906, 16 Dec 2026 measurements); never auto-select FP16 there.
            if backend == _GFX906_FP16_BACKEND and _is_nafnet_or_faces_arch(architecture):
                return torch.float32, False
            table = load_fp16_gate() if gate is None else gate
            backend_table = table.get(backend) if backend else None
            if isinstance(backend_table, Mapping):
                canonical = _GATE_ARCH_ALIASES.get(architecture, architecture)
                entry = backend_table.get(architecture) or backend_table.get(canonical)
                if _entry_allows_fp16(entry, backend):
                    return torch.float16, True
                if speed_mode == speed_modes.FASTER and speed_modes.faster_allows_fp16(entry):
                    return torch.float16, True
        return torch.float32, False
    return torch.float32, False


def speed_mode_effects(
    device_type: str,
    device_index: int | None = None,
    *,
    neural_engine: bool = False,
    gate: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    backend: str | None = None,
    tensorrt: bool | None = None,
) -> dict[str, bool]:
    """Whether Faster and Finest change anything against Balanced on a device, from the
    rules the engine runs (``resolve_precision``, the Neural Engine and the PULSE TensorRT
    pack), so the Speed row is live only where a mode does something.

    ``device_type`` is the capability report's (``mps``, ``cuda``, ``rocm``, ...). Faster
    changes something where a model's gate entry for this backend meets Faster's floor but
    not the strict bar; Finest where an entry passes the strict bar (Balanced then runs
    FP16), on a Mac with the Neural Engine, and on NVIDIA with the TensorRT pack.
    """
    none = {"faster": False, "finest": False}
    if device_type not in {"mps", "cuda", "rocm"}:
        return none
    if backend is None:
        backend = (
            APPLE_FP16_BACKEND if device_type == "mps" else fp16_backend_key("cuda", device_index)
        )
    table = load_fp16_gate() if gate is None else gate
    backend_table = table.get(backend) if backend else None
    effects = dict(none)
    for architecture in backend_table if isinstance(backend_table, Mapping) else ():
        modes = {
            mode: resolve_precision(
                "auto",
                "cuda" if device_type == "rocm" else device_type,
                architecture,
                True,
                gate=table,
                device_index=device_index,
                backend=backend,
                speed_mode=mode,
            )[0]
            for mode in speed_modes.MODES
        }
        effects["faster"] |= modes[speed_modes.FASTER] != modes[speed_modes.BALANCED]
        effects["finest"] |= modes[speed_modes.FINEST] != modes[speed_modes.BALANCED]
    if device_type == "mps" and neural_engine:
        effects["finest"] = True
    if device_type == "cuda":
        if tensorrt is None:
            from . import pulse_tensorrt

            index = 0 if device_index is None else device_index
            tensorrt = pulse_tensorrt.eligible("PULSE", torch.device("cuda", index), "auto")
        effects["finest"] |= bool(tensorrt)
    return effects


def _auto_fp16_note(device: torch.device) -> str:
    return AUTO_FP16_NOTE if device.type == "mps" else AUTO_FP16_NOTE_GPU


def _model_modules(model) -> list[torch.nn.Module]:
    """The torch modules behind a cached model: Spandrel, Core ML and DDColor wrappers
    all keep theirs in ``model`` (a Core ML wrapper's holds its PyTorch fallback)."""
    module = model if isinstance(model, torch.nn.Module) else getattr(model, "model", None)
    return [module] if isinstance(module, torch.nn.Module) else []


def _park_tensors(model, target: torch.device) -> list[tuple]:
    """Move a model's accelerator weights and buffers to ``target``; returns how to undo it.

    Each parameter keeps its identity (only its data moves), so wrappers that hold the
    module keep working once the data is back. Copies are exact in both directions.
    """
    fast_cnn.clear_runtime_caches(model)
    clear_tensorrt = getattr(model, "clear_tensorrt", None)
    if callable(clear_tensorrt):
        clear_tensorrt()
    moved: list[tuple] = []
    for module in _model_modules(model):
        for owner in module.modules():
            for name, parameter in owner._parameters.items():
                if parameter is not None and parameter.device.type in _ACCELERATORS:
                    moved.append((owner, "parameter", name, parameter.device))
                    parameter.data = parameter.data.to(target)
            for name, buffer in owner._buffers.items():
                if buffer is not None and buffer.device.type in _ACCELERATORS:
                    moved.append((owner, "buffer", name, buffer.device))
                    owner._buffers[name] = buffer.to(target)
    return moved


def _restore_tensors(moved: list[tuple]) -> None:
    for owner, kind, name, device in moved:
        if kind == "parameter":
            parameter = owner._parameters[name]
            parameter.data = parameter.data.to(device)
        else:
            owner._buffers[name] = owner._buffers[name].to(device)


def _stop(writer, finished, total: int, keep_partial) -> InterruptedError:
    """The exception a stop raises in the tile loop: TilesStopped with the finished tiles
    when the stop keeps them and there are some, else a plain InterruptedError."""
    from localsr.core.partial_image import TilesStopped

    if finished and keep_partial is not None and keep_partial():
        return TilesStopped(writer, list(finished), total)
    return InterruptedError("Cancelled")


_X86_MACHINES = frozenset({"x86_64", "amd64", "i386", "i686"})
_REALPLKSR_ARCHS = frozenset({"plksr", "realplksr"})


def _tile_mkldnn_context(architecture: str, device: torch.device, torch_route: bool):
    """Disable oneDNN for RealPLKSR on x86 CPU where im2col<float> segfaults in torch 2.13."""
    if (
        torch_route
        and architecture in _REALPLKSR_ARCHS
        and device.type == "cpu"
        and platform.machine().lower() in _X86_MACHINES
    ):
        mkldnn = getattr(torch.backends, "mkldnn", None)
        flags = getattr(mkldnn, "flags", None)
        if callable(flags):
            return flags(enabled=False)
    return contextlib.nullcontext()


class InferenceEngine:
    def __init__(self, model_adapter):
        self.model_adapter = model_adapter
        # Fewer CPU threads while other work keeps CPUs busy: see cpu_threads.
        self._cpu_threads = cpu_threads.for_engine()
        # Multi-model cache: path -> (model, device, precision).
        # The active model is the one used by process_frame / process_image.
        # Switching between cached models is instant (no torch reload).
        self._loaded_models: dict[str, tuple[object, torch.device, torch.dtype]] = {}
        self._cpu_fallbacks: dict[object, tuple[Any, Any]] = {}
        self._memory_cap_safe: dict[str, bool] = {}
        # The allocator cap's share of each device's memory, and safe memory's guard per device.
        self._memory_cap_fraction: dict[str, float | None] = {}
        self._safe_guards: dict[str, _SafeMemoryGuard] = {}
        self._whole_frames_too_large: set[tuple[str | None, int, int]] = set()
        # Video tile size per model, device, frame size, requested size and safe memory: the
        # first frame's choice and the size in use after out-of-memory fallbacks. A job ends by
        # releasing its models, which forgets them.
        self._video_tile_sizes: dict[tuple, tuple[int, int]] = {}
        # Whether whole frames gave their tiles' bytes, per device, model, precision and kind.
        self._whole_frame_verdicts: dict[tuple, bool] = {}
        self._loaded_backend_ids: dict[str, str] = {}
        self._loaded_stamps: dict[str, tuple[int, int, int, int, int] | None] = {}
        self._prepared_backends: dict[
            tuple[str, str, torch.dtype], tuple[tuple[int, int, int, int, int] | None, dict]
        ] = {}
        self._active_path: str | None = None
        self._loaded_device: torch.device | None = None
        self._loaded_precision: torch.dtype | None = None
        # On Apple silicon, supported architectures run through Core ML on the
        # Neural Engine. Jobs set this from the user's setting; benchmarks
        # measure PyTorch and turn it off.
        self.neural_engine_enabled = True
        # The running job's speed (core/speed_modes.py); the worker puts it back to Balanced
        # when the job ends, so nothing else inherits it.
        self.speed_mode = speed_modes.BALANCED
        # Jobs whose hardware was picked automatically may follow an ONNX gate's CPU verdict.
        self._automatic_device = False
        self._automatic_cpu_fallback = False
        self._automatic_devices: set[str] = set()
        # Set by photo and video jobs while they run: a model whose result differs on the
        # chosen GPU runs on the CPU, the job's other models stay. Benchmarks leave it off and
        # see the mismatch as one.
        self.cpu_on_mismatch = False
        # Detected devices from the latest capability report, used for family-scoped auto skips.
        self.available_devices: list[dict] = []
        self._announced_auto_skips: set[tuple[str, str]] = set()
        # Whether the model the last load_model call set up runs as a PyTorch model.
        self._torch_route = True
        self.status_callback: Callable[[str], None] | None = None
        # Sentences a backend wants on the finished result (a route it gave up).
        self.notes: list[str] = []
        # Weights moved to system memory while frame interpolation needs the GPU memory.
        self._parked: dict[str, list[tuple]] = {}
        self._park_lock = threading.RLock()

    def park_models(self) -> bool:
        """Move every cached model's GPU weights to system memory and free the GPU cache.

        Video frame interpolation calls this when a frame pair does not fit next to the
        models. The next model call brings them back first, with the same values, so
        only speed changes. Returns whether anything was moved.
        """
        with self._park_lock:
            moved_any = False
            devices: set[torch.device] = set()
            for path, (model, _device, _precision) in self._loaded_models.items():
                moved = _park_tensors(model, torch.device("cpu"))
                if moved:
                    self._parked.setdefault(path, []).extend(moved)
                    devices.update(device for *_, device in moved)
                    moved_any = True
            gc.collect()
            for device in devices:
                _clear_device_cache(device)
            return moved_any

    def _unpark(self) -> None:
        """Return parked weights to their devices before a model runs."""
        if not self._parked:
            return
        with self._park_lock:
            for moved in self._parked.values():
                _restore_tensors(moved)
            self._parked.clear()

    def add_note(self, message: str) -> None:
        if message not in self.notes:
            self.notes.append(message)

    def _record_tile_fallback(
        self, from_tile: int, to_tile: int, device: torch.device, error: BaseException
    ) -> None:
        detail = (str(error).strip().splitlines() or [""])[0][:200]
        logging.getLogger(__name__).warning(
            "Tile size fell back from %d to %d on %s after memory error: %s",
            from_tile,
            to_tile,
            device,
            detail,
        )
        note = f"{TILE_FALLBACK_NOTE} from {from_tile} to {to_tile} after running out of memory."
        self.add_note(note)
        if self.status_callback is not None:
            self.status_callback(note)

    def take_notes(self) -> list[str]:
        notes, self.notes = self.notes, []
        return notes

    @property
    def automatic_device(self) -> bool:
        return self._automatic_device

    @automatic_device.setter
    def automatic_device(self, enabled: bool) -> None:
        self._automatic_device = enabled
        self._automatic_cpu_fallback = False
        self._automatic_devices.clear()

    @property
    def automatic_actual_devices(self) -> list[str]:
        """Actual tiled execution devices, when a job used the automatic CPU fallback."""
        return sorted(self._automatic_devices) if self._automatic_cpu_fallback else []

    @property
    def active_model(self):
        """The currently active model, or None if nothing is loaded."""
        if self._active_path is None:
            return None
        entry = self._loaded_models.get(self._active_path)
        return entry[0] if entry is not None else None

    def loaded_model(self, path: str):
        """The cached model of ``path`` with the device and precision it was loaded for."""
        if path not in self._loaded_models:
            raise RuntimeError(f"Model {path} is not cached. Call load_model first.")
        return self._loaded_models[path]

    def load_model(
        self,
        model_path: str,
        device_str: str,
        precision_str: str,
        model_info,
        safe_memory: bool | None = None,
    ) -> tuple[torch.device, torch.dtype]:
        """Load a model and cache it. Switching to an already-cached model
        is instant — no torch reload, no VRAM spike.

        Video pipelines call this once per model before the frame loop
        and then switch between them by calling load_model with the
        desired path. Image pipelines still use process_image(), which
        calls this internally.
        """
        self._unpark()
        self.release_recover_cache(keep_path=model_path)
        architecture = str(getattr(model_info, "architecture", ""))
        if self.automatic_device and self.available_devices and len(self.available_devices) > 1:
            from . import gpu_guard, hardware

            notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
            dev_identity = hardware.device_persistent_identity(device_str, self.available_devices)
            family_crash = notes.active_crash(
                device_str, family=architecture or None, device_identity=dev_identity
            )
            if family_crash is not None:
                choice = hardware.select_automatic_device(
                    self.available_devices,
                    family=architecture or None,
                    crash_notes=notes,
                )
                picked = choice.get("device_id")
                if isinstance(picked, str) and picked and picked != device_str:
                    skipped_id = str(choice.get("skipped_device_id") or device_str)
                    skipped_name = str(choice.get("skipped_name") or device_str)
                    announce_key = (skipped_id, gpu_guard.normalize_family(architecture) or "*")
                    if announce_key not in self._announced_auto_skips:
                        self._announced_auto_skips.add(announce_key)
                        note = f"Automatic skipped {skipped_name} after it crashed last time."
                        self.add_note(note)
                        if self.status_callback is not None:
                            self.status_callback(note)
                    device_str = picked
        # Automatic on an integrated Intel GPU: a model it ran slower than the CPU runs on
        # the CPU (xpu_speed); a model not yet timed is timed once it is loaded.
        xpu_device = (
            xpu_speed.integrated_xpu(device_str, self.available_devices)
            if self.automatic_device and len(self.available_devices) > 1
            else None
        )
        xpu_key = None
        if xpu_device is not None:
            xpu_key = self._xpu_verdict_key(xpu_device, model_path, architecture)
            stored = self._xpu_verdicts().get(xpu_key)
            slower = xpu_speed.slower_than_cpu(stored)
            if slower is True:
                self._use_cpu_for_xpu(xpu_device, architecture, stored["gpu_ms"], stored["cpu_ms"])
                device_str, precision_str, xpu_device = "cpu", "fp32", None
            elif slower is False:
                xpu_device = None
        onnx_route = _onnx_route(device_str)
        if onnx_route is None and device_str.startswith("cuda"):
            from .cuda_tuning import detect_cuda_device_info, select_cuda_onnx_provider

            cuda_info = detect_cuda_device_info(device_str)
            cuda_provider = select_cuda_onnx_provider(
                architecture,
                device_str,
                precision=precision_str,
                info=cuda_info,
            )
            if cuda_provider == "CUDAExecutionProvider" and cuda_info is not None:
                from .onnx_runtime import OnnxRoute

                onnx_route = OnnxRoute(
                    "CUDAExecutionProvider",
                    device_index=cuda_info.device_index,
                    identity=f"cuda:{cuda_info.device_index}:{cuda_info.capability}",
                    label=f"CUDA:{cuda_info.device_index} (ONNX Runtime)",
                    # Capability alone does not identify the driver or physical card.
                    # Recheck the model's first tile in every worker.
                    persist=False,
                    device="",
                )
        if onnx_route is not None and (
            architecture in CPU_ONLY_ON_OTHER_BACKENDS or onnx_route.kind == "NPU"
        ):
            from .onnx_runtime import NPU_ARCHITECTURES

            if architecture in CPU_ONLY_ON_OTHER_BACKENDS or architecture not in NPU_ARCHITECTURES:
                if self.status_callback is not None:
                    self.status_callback(
                        f"{architecture} does not run on {onnx_route.label}, so it runs on the CPU."
                    )
                onnx_route = None
                device_str = "cpu"
                # The CPU runs FP32 whatever the accelerator route was asked for.
                precision_str = "fp32"
        if (
            architecture in CPU_ONLY_ON_OTHER_BACKENDS
            and onnx_route is None
            and device_str.startswith(("directml:", "openvino:", "qnn"))
        ):
            if self.status_callback is not None:
                self.status_callback(
                    f"{architecture} does not run on {device_str}, so it runs on the CPU."
                )
            device_str = "cpu"
            precision_str = "fp32"
        # ONNX owns the GPU tensors. PyTorch stages tiles and validates returned
        # pixels on CPU; the selected execution backend is tracked separately.
        device = (
            torch.device("cpu") if onnx_route is not None else _resolve_torch_device(device_str)
        )
        configure_rocm_env_for_device(
            device.type,
            getattr(device, "index", None),
            torch_module=torch,
            model=architecture,
        )
        coreml_units: tuple[str, ...] = ()
        scoped_compact_auto = False
        if (
            onnx_route is None
            and device.type == "mps"
            and speed_modes.uses_neural_engine(self.neural_engine_enabled, self.speed_mode)
        ):
            from .coreml_runtime import (
                NEURAL_ENGINE,
                compact_sustained_auto_load_eligible,
                coreml_units_for_checkpoint,
            )
            from .model_catalog import CATALOG_BY_FILENAME

            # A model that shares the photo's statistics runs on PyTorch: a compiled program
            # cannot take them.
            catalog_entry = CATALOG_BY_FILENAME.get(os.path.basename(model_path))
            coreml_units = coreml_units_for_checkpoint(
                getattr(catalog_entry, "model_id", None),
                architecture,
                shared_tile_statistics=bool(getattr(model_info, "shared_tile_statistics", False)),
            )
            if (
                not coreml_units
                and not getattr(model_info, "shared_tile_statistics", False)
                and compact_sustained_auto_load_eligible(
                    architecture, int(getattr(model_info, "scale", 0) or 0)
                )
            ):
                coreml_units = (NEURAL_ENGINE,)
                scoped_compact_auto = True
            if not coreml_units and architecture == "DDColor" and self.status_callback is not None:
                self.status_callback(
                    "DDColor does not run on the Neural Engine, so it runs on the Apple GPU."
                )
        # Only a PyTorch model's group norms can be steered (not an ONNX or Core ML program).
        self._torch_route = onnx_route is None and not coreml_units
        precision, auto_fp16 = resolve_precision(
            precision_str,
            "cpu" if onnx_route is not None else device.type,
            architecture,
            bool(model_info.half_supported),
            coreml_active=bool(coreml_units),
            device_index=getattr(device, "index", None),
            speed_mode=self.speed_mode,
        )
        torch_precision = precision
        if coreml_units:
            torch_precision, _ = resolve_precision(
                precision_str,
                device.type,
                architecture,
                bool(model_info.half_supported),
                coreml_active=False,
                device_index=getattr(device, "index", None),
                speed_mode=self.speed_mode,
            )
            if (
                precision_str in ("auto", "fp16")
                and device.type == "mps"
                and engine_architecture(architecture) in APPLE_GPU_FP16
            ):
                torch_precision = torch.float16
        from . import pulse_tensorrt

        # TensorRT builds FP16 engines, so Finest (FP32) stays on PyTorch.
        use_tensorrt = (
            onnx_route is None
            and not coreml_units
            and self.speed_mode != speed_modes.FINEST
            and pulse_tensorrt.eligible(architecture, device, precision_str)
        )
        backend_id = (
            f"{device_str}+ort-cuda"
            if (onnx_route is not None and onnx_route.provider == "CUDAExecutionProvider")
            else (
                f"{device_str}+coreml-auto"
                if scoped_compact_auto
                else (f"{device_str}+coreml" if coreml_units else device_str)
            )
        )

        if use_tensorrt:
            backend_id = f"{device_str}+tensorrt"

        # Apply the memory cap once per device, shared by its cached models, and again
        # when the safe-memory choice changes, also for a model that is already cached.
        # Video passes the choice inside model_info.
        safe = getattr(model_info, "safe_memory", True) if safe_memory is None else safe_memory
        if (
            not any(d == device for _, d, _ in self._loaded_models.values())
            or self._memory_cap_safe.get(str(device)) != safe
        ):
            self._memory_cap_fraction[str(device)] = _apply_gpu_memory_limit(device, safe)
            self._memory_cap_safe[str(device)] = safe
            self._safe_guards.pop(str(device), None)

        normalized_path = os.path.abspath(model_path)
        stamp = _path_stamp(normalized_path)
        if model_path in self._loaded_models:
            cached_model, cached_device, cached_precision = self._loaded_models[model_path]
            stamp_matches = (
                model_path not in self._loaded_stamps or self._loaded_stamps[model_path] == stamp
            )
            if (
                stamp_matches
                and cached_device == device
                and cached_precision == precision
                and self._loaded_backend_ids.get(model_path) == backend_id
            ):
                self._active_path = model_path
                self._sync_legacy_fields()
                self._attach_status(cached_model)
                if coreml_units:
                    setter = getattr(cached_model, "set_fallback_fast_dtype", None)
                    if callable(setter):
                        setter(torch_precision)
                if auto_fp16:
                    self.add_note(_auto_fp16_note(device))
                return device, precision
            if not stamp_matches:
                self._drop_prepared_backends(normalized_path)
            del self._loaded_models[model_path]
            self._loaded_stamps.pop(model_path, None)
            gc.collect()

        from .coreml_runtime import wait_for_background_compile

        # A photo's background Core ML conversion ends before another model is read.
        wait_for_background_compile(getattr(self.model_adapter, "cancel_event", None))
        if onnx_route is not None:
            model, _ = self.model_adapter.load(model_path, device, precision, onnx_route=onnx_route)
        elif coreml_units:
            load_kwargs = {"coreml_units": coreml_units}
            if scoped_compact_auto:
                load_kwargs["scoped_compact_auto"] = True
            model, _ = self.model_adapter.load(model_path, device, precision, **load_kwargs)
            setter = getattr(model, "set_fallback_fast_dtype", None)
            if callable(setter):
                setter(torch_precision)
        else:
            try:
                model, _ = self.model_adapter.load(model_path, device, precision)
                if architecture == "SPAN":
                    _fuse_span_once(model)
                else:
                    from .restore_kernels import accelerate_restoration_model

                    accelerate_restoration_model(model, architecture)
                fast_cnn.optimize_model(model, architecture)
                from .xpu_group_norm import configure_xpu_group_norm

                configure_xpu_group_norm(model, enabled=(device.type == "xpu"))
                if use_tensorrt:
                    from . import nvidia_pack

                    model = pulse_tensorrt.PulseTensorRT(model, nvidia_pack.pack_root())
                if xpu_device is not None and xpu_key is not None and device.type == "xpu":
                    timing = self._time_xpu_against_cpu(
                        model, model_path, model_info, device, precision, architecture
                    )
                    if timing is not None:
                        xpu_speed.record(
                            self._xpu_verdicts(), xpu_key, xpu_device, architecture, *timing
                        )
                        if timing[0] > timing[1]:
                            del model
                            _clear_device_cache(device)
                            gc.collect()
                            self._use_cpu_for_xpu(xpu_device, architecture, *timing)
                            return self.load_model(
                                model_path, "cpu", "fp32", model_info, safe_memory=safe_memory
                            )
            except Exception as error:
                failure = self._route_failure(device, error, device_id=device_str)
                if failure is not None:
                    raise failure from error
                raise

        backend_key = (normalized_path, backend_id, precision)
        cached_backend = self._prepared_backends.get(backend_key)
        if cached_backend is not None:
            cached_stamp, backend_state = cached_backend
            if cached_stamp == stamp:
                restorer = getattr(model, "restore_backend_state", None)
                if callable(restorer):
                    restorer(backend_state)
            else:
                self._drop_prepared_backends(normalized_path)
        exporter = getattr(model, "export_backend_state", None)
        if callable(exporter):
            self._prepared_backends[backend_key] = (stamp, exporter())

        self._loaded_models[model_path] = (model, device, precision)
        self._loaded_backend_ids[model_path] = backend_id
        self._loaded_stamps[model_path] = stamp
        self._active_path = model_path
        self._sync_legacy_fields()
        self._attach_status(model)
        if auto_fp16:
            self.add_note(_auto_fp16_note(device))
        return device, precision

    def _xpu_verdicts(self):
        from .gpu_guard import gate_cache_directory
        from .onnx_runtime import _Verdicts

        return _Verdicts(gate_cache_directory())

    def _xpu_verdict_key(self, device: dict, model_path: str, architecture: str) -> str:
        from .hardware import _xpu_driver_version

        return xpu_speed.verdict_key(
            device,
            _xpu_driver_version(str(device["id"])),
            os.path.basename(model_path),
            architecture,
        )

    def _use_cpu_for_xpu(self, device: dict, architecture: str, gpu_ms, cpu_ms) -> None:
        """Run this model on the CPU instead of a slower integrated XPU device, and say so."""
        self._automatic_cpu_fallback = True
        message = xpu_speed.fallback_message(architecture, device, float(gpu_ms), float(cpu_ms))
        logging.getLogger(__name__).info(message)
        if self.status_callback is not None:
            self.status_callback(message)

    def _cpu_timing_adapter(self):
        from .model_adapter import ModelAdapter

        adapter = self.model_adapter
        if isinstance(adapter, ModelAdapter):
            cpu_adapter = ModelAdapter(
                allow_unverified_checkpoints=adapter.allow_unverified_checkpoints
            )
            cpu_adapter.approved_checkpoint = adapter.approved_checkpoint
            cpu_adapter.cancel_event = adapter.cancel_event
            cpu_adapter.status_callback = adapter.status_callback
            return cpu_adapter
        try:
            return type(adapter)()
        except TypeError:
            import copy

            cpu_adapter = copy.copy(adapter)
            cpu_adapter.parsed = None
            cpu_adapter.parsed_path = None
            return cpu_adapter

    def _time_xpu_against_cpu(
        self, model, model_path: str, model_info, device, precision, architecture: str
    ) -> tuple[float, float] | None:
        """Time the live XPU model and an independent CPU copy of the checkpoint."""
        from . import gpu_fallback
        from .memory_errors import is_device_out_of_memory

        sample = xpu_speed.probe_input()
        cpu_adapter = cpu_model = None
        try:
            gpu_ms = xpu_speed.time_run(
                model, sample, device, precision, synchronize=xpu_speed.synchronize_xpu
            )
            cpu_adapter = self._cpu_timing_adapter()
            cpu_model, _ = cpu_adapter.load(model_path, torch.device("cpu"), torch.float32)
            if architecture == "SPAN":
                _fuse_span_once(cpu_model)
            else:
                from .restore_kernels import accelerate_restoration_model

                accelerate_restoration_model(cpu_model, architecture)
            fast_cnn.optimize_model(cpu_model, architecture)
            governor = getattr(self, "_cpu_threads", None)
            if governor is not None:
                governor.refresh()
            cpu_ms = xpu_speed.time_run(cpu_model, sample, torch.device("cpu"), torch.float32)
        except Exception as error:
            from localsr.worker.server import _sticky_gpu_error

            if (
                isinstance(error, InterruptedError)
                or is_device_out_of_memory(error)
                or gpu_fallback.is_native_route_failure(error, _sticky_gpu_error)
            ):
                raise
            logging.getLogger(__name__).warning(
                "Could not time %s on %s against the CPU", architecture, device, exc_info=True
            )
            return None
        finally:
            release = getattr(cpu_adapter, "release", None)
            if callable(release):
                release()
            del cpu_model
            gc.collect()
        logging.getLogger(__name__).info(
            "XPU check %s on %s: %.0f ms vs CPU %.0f ms per %d px tile",
            architecture,
            device,
            gpu_ms,
            cpu_ms,
            xpu_speed.PROBE_SIZE,
        )
        return gpu_ms, cpu_ms

    def keep_loaded(
        self, path: str, model, device: torch.device, precision: torch.dtype, backend_id: str
    ) -> None:
        """Cache a model LocalSR loaded itself (a bundle such as Kandinsky ImageSR's) under
        ``path`` as the active one, so the cache's release rules cover it as a checkpoint's."""
        self.release_recover_cache(keep_path=path)
        self._loaded_models[path] = (model, device, precision)
        self._loaded_backend_ids[path] = backend_id
        self._loaded_stamps[path] = None
        self._active_path = path
        self._sync_legacy_fields()

    def release_recover_cache(self, *, keep_path: str | None = None) -> int:
        """Evict any cached SeedVR2 Recover runner unless its key matches ``keep_path``."""
        paths = [
            path
            for path, backend in list(self._loaded_backend_ids.items())
            if backend.startswith("seedvr2-") and path != keep_path
        ]
        for path in paths:
            self.release_model(path)
        return len(paths)

    def loaded_entry(self, path: str) -> tuple[object, torch.device, torch.dtype] | None:
        """The cached (model, device, precision) under ``path``, or None."""
        return self._loaded_models.get(path)

    def release_gpu_memory_limit(self, device: torch.device) -> None:
        """Lift a Spandrel allocator ceiling set for ``device`` before a self-admitted model
        runs; the next ``load_model`` call applies it again."""
        key = str(device)
        if key not in self._memory_cap_safe:
            return
        _clear_gpu_memory_limit(device)
        self._memory_cap_safe.pop(key, None)

    def after_tile(self, device: torch.device, safe_memory: bool) -> None:
        """In safe memory, clear the device cache and collect garbage when memory runs high
        (see _SafeMemoryGuard); normal mode keeps the cache for the next tile."""
        if not safe_memory:
            return
        if not _own_paths(device):
            # The guard was not measured here: clear after every tile, as released.
            _clear_device_cache(device)
            gc.collect()
            return
        key = str(device)
        guard = self._safe_guards.get(key)
        if guard is None:
            guard = _SafeMemoryGuard(device, self._memory_cap_fraction.get(key))
            self._safe_guards[key] = guard
        guard.tile_done()

    def _cleared_after_out_of_memory(self, device: torch.device) -> None:
        _clear_device_cache(device)
        gc.collect()
        guard = self._safe_guards.get(str(device))
        if guard is not None:
            guard.cleared()

    def _attach_status(self, model) -> None:
        automatic = getattr(model, "set_automatic_device", None)
        if callable(automatic):
            automatic(self.automatic_device)
        mismatch = getattr(model, "set_cpu_on_mismatch", None)
        if callable(mismatch):
            mismatch(self.cpu_on_mismatch)
        setter = getattr(model, "set_status_callback", None)
        if callable(setter):
            setter(self.status_callback)
        note_setter = getattr(model, "set_note_callback", None)
        if callable(note_setter):
            note_setter(self.add_note)

    def prepare_tiles(
        self,
        tile_size: int,
        halo: int,
        path: str | None = None,
        frame: tuple[int, int] | None = None,
        picture: tuple[int, int] | None = None,
    ) -> None:
        """Tell a fixed-shape backend the largest tile (or whole frame) it will receive, and
        the (height, width) of a video, whose frames all get the same tiles."""
        entry = self._loaded_models.get(path or self._active_path or "")
        set_picture = getattr(entry[0], "set_picture", None) if entry is not None else None
        if callable(set_picture):
            set_picture(picture)
        prepare = getattr(entry[0], "prepare_tiles", None) if entry is not None else None
        if callable(prepare):
            prepare(tile_size, halo, frame)

    def backend_of(self, path: str) -> tuple[str, str] | None:
        """The backend and precision a loaded model runs on, for the speed table."""
        entry = self._loaded_models.get(path)
        backend = self._loaded_backend_ids.get(path)
        if entry is None or backend is None:
            return None
        if getattr(entry[0], "using_cpu_fallback", False) is True:
            backend = "cpu"
        elif backend.endswith("+tensorrt") and not entry[0].last_tile_used_tensorrt:
            backend = backend.removesuffix("+tensorrt")
        elif backend.endswith("+coreml-auto"):
            runtime = getattr(entry[0], "model", None)
            if getattr(runtime, "_scoped_active", True) is False:
                # Scoped Core ML was off for this job: it ran on the GPU's fast fallback.
                dtype = getattr(runtime, "fallback_fast_dtype", None) or entry[2]
                return backend.removesuffix("+coreml-auto"), str(dtype).removeprefix("torch.")
        return backend, str(entry[2]).removeprefix("torch.")

    @property
    def active_backend_id(self):
        if getattr(self.active_model, "using_cpu_fallback", False) is True:
            return "cpu"
        backend = self._loaded_backend_ids.get(self._active_path)
        if (
            backend
            and backend.endswith("+tensorrt")
            and not self.active_model.last_tile_used_tensorrt
        ):
            return backend.removesuffix("+tensorrt")
        return backend

    def _sync_legacy_fields(self) -> None:
        """Synchronize active-model fields with the cache."""
        if self._active_path is not None:
            entry = self._loaded_models.get(self._active_path)
            if entry is not None:
                self._loaded_device = entry[1]
                self._loaded_precision = entry[2]
        else:
            self._loaded_device = None
            self._loaded_precision = None

    def _drop_prepared_backends(self, path: str) -> None:
        normalized = os.path.abspath(path)
        for key in [k for k in self._prepared_backends if k[0] == normalized or k[0] == path]:
            self._prepared_backends.pop(key, None)

    def release_model(self, path: str | None = None, *, memory_pressure: bool = False) -> None:
        """Release one cached model, or all of them when path is None.

        When ``path`` is None and ``memory_pressure`` is False, prepared backend
        states (such as loaded Core ML runners) remain cached for the next job
        with the same checkpoint, shape, and precision. Passing ``memory_pressure=True``
        or naming a specific ``path`` drops prepared backends too.
        """
        if path is not None:
            for key in [key for key in self._video_tile_sizes if key[0] == path]:
                del self._video_tile_sizes[key]
            self._parked.pop(path, None)
            entry = self._loaded_models.pop(path, None)
            self._release_cpu_fallback(path)
            if entry is not None:
                self._release_cpu_fallback(id(entry[0]))
            devices = [] if entry is None else [entry[1]]
            self._loaded_backend_ids.pop(path, None)
            self._loaded_stamps.pop(path, None)
            self._drop_prepared_backends(path)
            if entry is not None:
                close = getattr(entry[0], "close", None)
                if callable(close):
                    close()
            del entry
            # The adapter's parsed descriptor is the loaded module itself (moved in place).
            self._release_parsed(path)
            if self._active_path == path:
                self._active_path = next(iter(self._loaded_models), None)
            self._sync_legacy_fields()
            gc.collect()
            self._clear_device_caches(devices)
        else:
            self._video_tile_sizes.clear()
            self._parked.clear()
            self._release_all_cpu_fallbacks()
            entries = list(self._loaded_models.values())
            devices = [device for _, device, _ in entries]
            self._loaded_models.clear()
            for loaded_model, _, _ in entries:
                close = getattr(loaded_model, "close", None)
                if callable(close):
                    close()
            del entries
            self._release_parsed()
            self._loaded_backend_ids.clear()
            self._loaded_stamps.clear()
            if memory_pressure:
                self._prepared_backends.clear()
            self._active_path = None
            self._sync_legacy_fields()
            gc.collect()
            self._clear_device_caches(devices)

    def _release_parsed(self, path: str | None = None) -> None:
        release = getattr(self.model_adapter, "release_parsed", None)
        if release is not None:
            release(path)

    def _release_cpu_fallback(self, key: object) -> None:
        fallback = self._cpu_fallbacks.pop(key, None)
        if fallback is None:
            return
        cpu_model, cpu_adapter = fallback
        close = getattr(cpu_model, "close", None)
        if callable(close):
            close()
        release = getattr(cpu_adapter, "release", None)
        if callable(release):
            release()

    def _release_all_cpu_fallbacks(self) -> None:
        for key in list(self._cpu_fallbacks):
            self._release_cpu_fallback(key)

    def _cpu_fp32_fallback_model(self, model: Any, model_info: Any) -> Any:
        active_path = self._active_path
        has_file = bool(active_path and os.path.isfile(active_path))
        key: object = active_path if has_file else id(model)
        cached = self._cpu_fallbacks.get(key)
        if cached is not None:
            return cached[0]
        if has_file and self.model_adapter is not None:
            assert active_path is not None
            cpu_adapter = self._cpu_timing_adapter()
            try:
                cpu_model, _ = cpu_adapter.load(active_path, torch.device("cpu"), torch.float32)
                arch_upper = str(getattr(model_info, "architecture", "") or "").upper()
                if arch_upper == "SPAN":
                    _fuse_span_once(cpu_model)
                else:
                    from .restore_kernels import accelerate_restoration_model

                    accelerate_restoration_model(cpu_model, arch_upper)
                fast_cnn.optimize_model(cpu_model, arch_upper)
            except BaseException:
                release = getattr(cpu_adapter, "release", None)
                if callable(release):
                    release()
                raise
            self._cpu_fallbacks[key] = (cpu_model, cpu_adapter)
            return cpu_model
        import copy

        cloned = copy.deepcopy(model)
        raw = getattr(cloned, "model", cloned)
        if isinstance(raw, torch.nn.Module):
            raw.to(device=torch.device("cpu"), dtype=torch.float32)
            raw.eval()
        self._cpu_fallbacks[key] = (cloned, None)
        return cloned

    @staticmethod
    def _clear_device_caches(devices) -> None:
        """Hand the freed weights back to the driver, once per kind of device."""
        for kind in {device.type: device for device in devices}.values():
            try:
                _clear_device_cache(kind)
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug(
                    "Could not empty the %s cache", kind.type, exc_info=True
                )

    def release_under_memory_pressure(self) -> None:
        """Release all loaded models and prepared backend caches under memory pressure."""
        self.release_model(memory_pressure=True)

    def release_models_except(self, keep: Collection[str]) -> None:
        """Release every cached model whose path is not in keep."""
        keep_set = set(keep)
        keep_normalized = {os.path.abspath(path) for path in keep_set} | keep_set
        for path in [path for path in self._loaded_models if path not in keep_set]:
            self.release_model(path)
        for key in [k for k in self._prepared_backends if k[0] not in keep_normalized]:
            self._prepared_backends.pop(key, None)

    def release_all(self) -> None:
        """Release every cached model. Alias for release_model(path=None)."""
        self.release_model(path=None)

    def switch_model(self, path: str) -> None:
        """Switch the active model to an already-cached one. No reload.

        This is the fast path for per-tile model selection in the
        face-aware pipeline: call load_model once per model at start,
        then switch_model per tile.
        """
        if path not in self._loaded_models:
            raise RuntimeError(f"Model {path} is not cached. Call load_model first.")
        self._active_path = path
        self._sync_legacy_fields()

    def run_tile(
        self,
        tile,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        model,
        *,
        float_output: bool = False,
        bit_depth: int = 8,
        cancel_event: threading.Event | None = None,
        tile_size: int | None = None,
        on_direct_output: Callable[[np.ndarray], None] | None = None,
        interleaved: bool = False,
    ) -> np.ndarray:
        """Render a tile, recovering unstable regions with more real context.

        NAFNet and SPAN can produce extreme finite values on some small crops. The
        descriptor clips those into colourful blocks. Retry only that region
        on a larger aligned crop, with the same weights, precision and device.
        If more context does not help, retry it mirrored left-right, then rotated
        180 degrees: the failure can sit on a few pixels and depend on orientation.
        Never publish the damaged tile or substitute an unprocessed source.
        """

        architecture = getattr(model_info, "architecture", "Model")
        self._unpark()
        governor = getattr(self, "_cpu_threads", None)
        if governor is not None and device.type == "cpu":
            governor.refresh()

        def run(region, image=img_tensor):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled")
            set_cancel = getattr(model, "set_cancel_event", None)
            if callable(set_cancel):
                set_cancel(cancel_event)
            return self._run_tile_once(
                region,
                image,
                model_info,
                device,
                precision,
                halo,
                model,
                float_output=float_output,
                bit_depth=bit_depth,
                tile_size=tile_size,
                **({"interleaved": True} if interleaved else {}),
            )

        try:
            output = run(tile)
        except UnstableRestorationError:
            pass
        else:
            if on_direct_output is not None:
                on_direct_output(output)
            return output
        _, height, width = img_tensor.shape
        attempted = {(tile.core_x, tile.core_y, tile.core_w, tile.core_h)}
        for size, fill_edges in ((512, False), (512, True), (1024, False), (1024, True)):
            if size <= max(tile.core_w, tile.core_h):
                continue
            # Preserve alignment, including a partial region at the image's
            # right/bottom edges. Non-power-of-two user tile sizes also fit.
            x = max(tile.core_x // size * size, tile.core_x + tile.core_w - size)
            y = max(tile.core_y // size * size, tile.core_y + tile.core_h - size)
            if fill_edges:
                # A partial border crop may still be almost entirely flat
                # paper/black. Fill the context window inward with real pixels.
                x, y = min(x, max(0, width - size)), min(y, max(0, height - size))
            region = make_tile(
                width,
                height,
                x,
                y,
                min(size, width - x),
                min(size, height - y),
                halo,
                model_info.scale,
            )
            key = (region.core_x, region.core_y, region.core_w, region.core_h)
            if key in attempted:
                continue
            attempted.add(key)
            try:
                output = run(region)
            except UnstableRestorationError:
                continue
            except (RuntimeError, MemoryError) as error:
                if _out_of_memory(error):
                    # The outer OOM loop must not shrink this region back to
                    # the known-bad crop and keep retrying indefinitely.
                    raise UnstableRestorationError(
                        f"{architecture} needs more image context for this region, but the device has "
                        "insufficient memory. No damaged output was saved. Try CPU or another model."
                    ) from error
                raise
            scale = model_info.scale
            ox, oy = (tile.core_x - x) * scale, (tile.core_y - y) * scale
            logging.getLogger(__name__).warning(
                "Recovered %s region (%s, %s) using %s-pixel context on %s.",
                architecture,
                tile.core_x,
                tile.core_y,
                size,
                device,
            )
            return output[:, oy : oy + tile.out_h, ox : ox + tile.out_w].copy()
        # Cut out the tile's real pixels (core and halo, clamped to the image) and mirror
        # them. A tile at the image edge keeps the padding it had, mirrored with the rest,
        # so the output is the same region at the same coordinates.
        window = img_tensor[
            :, tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
        ]
        for name, flip_rows in (("mirrored left-right", False), ("rotated 180 degrees", True)):
            axes = (-2, -1) if flip_rows else (-1,)
            mirrored = make_tile(
                tile.halo_w,
                tile.halo_h,
                tile.halo_w - (tile.core_x - tile.halo_x) - tile.core_w,
                (tile.halo_h - (tile.core_y - tile.halo_y) - tile.core_h)
                if flip_rows
                else tile.core_y - tile.halo_y,
                tile.core_w,
                tile.core_h,
                halo,
                model_info.scale,
            )
            try:
                output = run(mirrored, window.flip(axes).contiguous())
            except UnstableRestorationError:
                continue
            logging.getLogger(__name__).warning(
                "Recovered %s region (%s, %s) %s on %s.",
                architecture,
                tile.core_x,
                tile.core_y,
                name,
                device,
            )
            return np.ascontiguousarray(np.flip(output, axis=axes))
        if device.type != "cpu" or precision != torch.float32:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled")
            cpu_model = None
            try:
                cpu_model = self._cpu_fp32_fallback_model(model, model_info)
            except InterruptedError:
                raise
            except Exception:  # noqa: BLE001 - fall through to the standard refusal
                logging.getLogger(__name__).debug(
                    "Could not prepare CPU FP32 fallback for %s", architecture, exc_info=True
                )
            if cpu_model is not None:
                try:
                    cpu_output = self.run_tile(
                        tile,
                        img_tensor,
                        model_info,
                        torch.device("cpu"),
                        torch.float32,
                        halo,
                        cpu_model,
                        float_output=float_output,
                        bit_depth=bit_depth,
                        cancel_event=cancel_event,
                        tile_size=tile_size,
                        interleaved=interleaved,
                    )
                except UnstableRestorationError:
                    pass
                else:
                    if self.automatic_device:
                        self._automatic_cpu_fallback = True
                        self._automatic_devices.add("cpu")
                    logging.getLogger(__name__).warning(
                        "Recovered %s region (%s, %s) on CPU FP32 after unstable values on %s (%s).",
                        architecture,
                        tile.core_x,
                        tile.core_y,
                        device,
                        precision,
                    )
                    self.add_note(
                        f"{architecture} ran unstable GPU region(s) on the CPU in FP32 to avoid damaged pixels."
                    )
                    return cpu_output
        lower_name = str(getattr(model_info, "filename", "") or "").lower()
        if architecture == "NAFNet" and "sidd" in lower_name:
            suggestion = "Try Noise at Light (SCUNet)."
        elif architecture == "NAFNet" and "reds" in lower_name:
            suggestion = "Try NAFNet GoPro Deblur, or lower the Blur strength on sharp images."
        else:
            suggestion = "Try another model."
        raise UnstableRestorationError(
            f"{architecture} produced unstable values in this image region even with more context. "
            f"No damaged output was saved. {suggestion}"
        )

    def _whole_frame_on_gpu(
        self,
        model,
        model_info,
        device,
        height: int,
        width: int,
        tile_size: int,
        halo: int,
        precision: torch.dtype,
        safe_memory: bool,
    ) -> bool:
        """Whether a video frame runs in one piece on an Apple GPU: the same pixels as
        tiles, because the network sees no further than the halo, a measured configuration
        that fits well within the memory cap (WHOLE_FRAME_MEASURED).

        The GPU's convolutions work in small blocks, so a pixel's value can depend on
        where it sits in the input: tile origins on a multiple of 8 keep every pixel at
        the place it has in the whole frame.
        """
        architecture = str(getattr(model_info, "architecture", ""))
        radius = _receptive_radius(model, architecture)
        if (
            safe_memory
            or radius is None
            or radius > halo
            or not isinstance(device, torch.device)
            or device.type != "mps"
        ):
            return False
        per_pixel = WHOLE_FRAME_MEASURED.get(_network_config(model, architecture, model_info.scale))
        if per_pixel is None:
            return False
        cap = _device_memory_cap(device, self._memory_cap_fraction.get(str(device)))
        need = per_pixel * (height + 2 * halo) * (width + 2 * halo)
        if precision != torch.float16:
            need *= 2
        return (
            cap is not None
            and need <= cap * WHOLE_FRAME_CAP_SHARE
            and tile_size % 8 == 0
            # Core ML and ONNX runners pick their own frame shapes.
            and not hasattr(model, "whole_frame_shape")
            and not hasattr(model, "fixed_input_shape")
            and (self._active_path, height, width) not in self._whole_frames_too_large
        )

    def _whole_frame_on_cpu(
        self,
        model,
        model_info,
        device,
        height: int,
        width: int,
        tile_size: int,
        halo: int,
        precision: torch.dtype,
        safe_memory: bool,
        *,
        expected_frames: int | None = None,
    ) -> bool:
        """PULSE whole frames, bounded memory and the same byte probe as MPS."""
        setting = os.environ.get("LOCALSR_CPU_PULSE_WHOLE", "auto")
        if (
            setting not in ("1", "auto")
            or safe_memory
            or device.type != "cpu"
            or precision != torch.float32
            or height * width > 1280 * 720
            or max(height, width) > 1280
            or tile_size % 8 != 0
            or hasattr(model, "fixed_input_shape")
            or hasattr(model, "whole_frame_shape")
            or (self._active_path, height, width) in self._whole_frames_too_large
        ):
            return False
        architecture = str(getattr(model_info, "architecture", ""))
        if _network_config(model, architecture, model_info.scale) != ("PULSE", 64, 8, 4):
            return False
        radius = _receptive_radius(model, architecture)
        if radius is None or radius > halo:
            return False
        import psutil

        memory = psutil.virtual_memory()
        if setting == "auto":
            # Real PULSE Photo S, 640x360, FP32 on M1 Pro: 1.195 -> 1.053s at
            # 4 threads, 0.842 -> 0.809s at 8, both byte-identical. The initial
            # equality probe costs ~2.17/1.70s, so amortize over a known clip.
            minimum_frames = {4: 30, 8: 120}.get(torch.get_num_threads())
            if (
                (height, width) != (360, 640)
                or tile_size != 256
                or self._active_path is None
                or os.path.basename(self._active_path) != "4xLocalSRPhoto_PULSE-64x8.safetensors"
                or expected_frames is None
                or minimum_frames is None
                or expected_frames < minimum_frames
                or not _cpu_pulse_m1_pro()
                or memory.total < 16 * 1024**3
            ):
                return False
        # The 720p candidate reached 3.9 GiB process footprint; leave headroom.
        need = max(4 * 1024**3, (height + 2 * halo) * (width + 2 * halo) * 6144)
        return memory.available >= need

    def _whole_frames_match_tiles(
        self,
        model,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        img_tensor: torch.Tensor,
        tile_size: int,
        halo: int,
        float_output: bool,
        cancel_event: threading.Event,
    ) -> bool:
        """Whether this device gives a whole frame its tiles' bytes: probed once per device,
        model, precision and output kind, on the frame's top-left 2 x 2 tiles, run once in one
        piece and once in tiles. Any difference, or any failure, keeps the tiles."""
        key = (_device_key(device), self._active_path, str(precision), bool(float_output))
        known = self._whole_frame_verdicts.get(key)
        if known is not None:
            return known
        _, height, width = img_tensor.shape
        crop = img_tensor[:, : min(height, 2 * tile_size), : min(width, 2 * tile_size)]
        _, crop_h, crop_w = crop.shape
        scale = model_info.scale

        def render(size: int) -> np.ndarray:
            out = np.zeros(
                (model_info.out_channels, crop_h * scale, crop_w * scale),
                dtype=np.float32 if float_output else np.uint8,
            )
            for tile in generate_tiles(crop_w, crop_h, size, halo, scale):
                if cancel_event.is_set():
                    raise InterruptedError("Cancelled")
                out[
                    :, tile.out_y : tile.out_y + tile.out_h, tile.out_x : tile.out_x + tile.out_w
                ] = self._run_tile_once(
                    tile,
                    crop,
                    model_info,
                    device,
                    precision,
                    halo,
                    model,
                    float_output=float_output,
                )
            return out

        log = logging.getLogger(__name__)
        started = time.perf_counter()
        try:
            matches = bool(np.array_equal(render(max(crop_h, crop_w)), render(tile_size)))
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001 - out of memory or unstable values: tiles
            log.warning("Whole video frames keep their tiles: the probe failed: %s", error)
            if _out_of_memory(error):
                self._cleared_after_out_of_memory(device)
            matches = False
        log.info(
            "Whole video frames on %s %s (probe of %dx%d px, %.0f ms).",
            device,
            "give the tiles' bytes" if matches else "differ from the tiles: tiles",
            crop_w,
            crop_h,
            (time.perf_counter() - started) * 1000,
        )
        self._whole_frame_verdicts[key] = matches
        return matches

    def _tiles_ahead(
        self,
        model,
        tiles,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        *,
        safe_memory: bool,
        float_output: bool = False,
        bit_depth: int = 8,
        photo: bool = False,
        tile_size: int | None = None,
        frame_cache: VideoFixTileCache | None = None,
        interleaved: bool = False,
    ) -> "_GpuAhead | _NeuralEngineAhead | None":
        """The next tile's work, started while the loop handles this one, where the backend
        allows it: two Neural Engine runners for a ``photo``, or a GPU's queue (Apple; CUDA
        and ROCm behind GPU_QUEUE_CUDA_SWITCH). Safe mode keeps one tile at a time."""
        if len(tiles) < 2:
            return None
        if callable(getattr(model, "batch_lanes", None)) and (
            getattr(model, "fixed_input_shape", None) is not None
        ):
            # Video frames keep one runner: lanes per frame would load and announce them again.
            if float_output or safe_memory or not photo:
                return None
            return self._neural_engine_ahead(model, tiles, img_tensor, model_info, bit_depth)
        if (
            safe_memory
            or _queue_backend(device) is None
            or getattr(model, "fixed_input_shape", None) is not None
            or getattr(model, "input_device", None) is not None
        ):
            return None
        return _GpuAhead(
            self,
            tiles,
            img_tensor,
            model_info,
            device,
            precision,
            model,
            halo,
            float_output=float_output,
            bit_depth=bit_depth,
            tile_size=tile_size,
            frame_cache=frame_cache,
            interleaved=interleaved,
        )

    def _neural_engine_ahead(
        self, model, tiles, img_tensor: torch.Tensor, model_info, bit_depth: int
    ) -> "_NeuralEngineAhead | None":
        """Two Neural Engine runners for one photo, when its backend offers them."""
        lanes = getattr(model, "batch_lanes", None)
        shape = getattr(model, "fixed_input_shape", None)
        if shape is None:
            return None
        phase = getattr(model, "window_phase", 1)
        window = _fixed_window(img_tensor, tiles[0], shape, phase)
        if window is None:
            return None
        try:
            with torch.inference_mode():
                runners = lanes(window[0].unsqueeze(0).contiguous(), shape, gpu=False)
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001 - the normal path runs the photo
            logging.getLogger(__name__).warning(
                "Neural Engine lanes are unavailable; using one runner: %s", error
            )
            return None
        if len(runners) < 2:
            return None
        return _NeuralEngineAhead(
            runners,
            tiles,
            img_tensor,
            model_info,
            shape,
            bit_depth,
            forget=getattr(model, "forget_batch_unit", None),
            gave_up=getattr(model, "normal_path_gave_up", None),
            phase=phase,
        )

    def _tile_input(
        self,
        tile,
        img_tensor: torch.Tensor,
        model,
        halo: int,
        *,
        model_info=None,
        tile_size: int | None = None,
    ) -> tuple[torch.Tensor, int, int]:
        """A tile's network input and the core's offset inside it: a fixed window for a
        fixed-shape backend, else the tile with its halo and edge padding (none for
        EDGE_CUT_ARCHITECTURES: their edge tiles stop at the picture's edge)."""
        fixed_shape = getattr(model, "fixed_input_shape", None)
        phase = getattr(model, "window_phase", 1)
        # Match the better-context fixed window on PyTorch's partial ESRGAN
        # edges too, without changing any full tiles.
        if (
            not fixed_shape
            and tile_size is not None
            and getattr(model_info, "architecture", "") in {"ESRGAN", "RealESRGAN"}
            and (tile.core_w < tile_size or tile.core_h < tile_size)
        ):
            from .coreml_runtime import (
                MAXIMUM_PIXELS,
                MAXIMUM_PIXELS_BY_ARCHITECTURE,
                SIDE_ALIGNMENT,
            )

            multiple = math.lcm(SIDE_ALIGNMENT, max(1, model_info.size_requirements_mult))
            side = max(tile_size + 2 * halo, model_info.size_requirements_min, 1)
            side = ((side + multiple - 1) // multiple) * multiple
            limit = MAXIMUM_PIXELS_BY_ARCHITECTURE.get(model_info.architecture, MAXIMUM_PIXELS)
            if side * side <= limit:
                fixed_shape = (side, side)
                factor = getattr(getattr(model, "model", model), "shuffle_factor", phase)
                phase = factor if isinstance(factor, int) and factor > 0 else 1
        if fixed_shape:
            window = _fixed_window(img_tensor, tile, fixed_shape, phase)
            if window is not None:
                return window

        tile_input = img_tensor[
            :, tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
        ]
        if _cuts_edges(model_info):
            return tile_input, halo - tile.pad_top, halo - tile.pad_left

        if tile.pad_left > 0 or tile.pad_right > 0 or tile.pad_top > 0 or tile.pad_bottom > 0:
            if (
                tile.pad_left >= tile_input.shape[2]
                or tile.pad_right >= tile_input.shape[2]
                or tile.pad_top >= tile_input.shape[1]
                or tile.pad_bottom >= tile_input.shape[1]
            ):
                tile_input = F.pad(
                    tile_input,
                    (tile.pad_left, tile.pad_right, tile.pad_top, tile.pad_bottom),
                    mode="replicate",
                )
            else:
                tile_input = F.pad(
                    tile_input,
                    (tile.pad_left, tile.pad_right, tile.pad_top, tile.pad_bottom),
                    mode="reflect",
                )
        return tile_input, halo, halo

    def _run_tile_once(
        self,
        tile,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        model,
        *,
        float_output: bool = False,
        bit_depth: int = 8,
        tile_size: int | None = None,
        interleaved: bool = False,
    ) -> np.ndarray:
        """Run inference on a single tile and return the core output as uint8 or uint16 (C, H, W).

        This is the shared per-tile logic used by process_frame, process_image,
        and the face-aware pipeline. It handles halo extraction, padding,
        divisibility, inference, and halo/padding stripping.
        """
        tile_input, core_top, core_left = self._tile_input(
            tile, img_tensor, model, halo, model_info=model_info, tile_size=tile_size
        )
        return self._infer_tile(
            tile_input,
            tile,
            model_info,
            device,
            precision,
            model,
            core_top,
            core_left,
            float_output=float_output,
            bit_depth=bit_depth,
            **({"interleaved": True} if interleaved else {}),
        )

    def _infer_tile(
        self,
        tile_input: torch.Tensor,
        tile,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        model,
        core_top: int,
        core_left: int,
        *,
        float_output: bool = False,
        bit_depth: int = 8,
        interleaved: bool = False,
    ) -> np.ndarray:
        """Run one prepared tile input and return its core output.

        ``core_top``/``core_left`` locate the tile's core inside the input; the
        halo on the regular grid, or a larger offset inside a fixed window.
        """
        launched = self._launch_tile(
            tile_input, tile, model_info, device, precision, model, core_top, core_left
        )
        return launched.pixels(float_output, bit_depth, interleaved=interleaved)

    def _launch_tile(
        self,
        tile_input: torch.Tensor,
        tile,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        model,
        core_top: int,
        core_left: int,
        *,
        keep: list | None = None,
        pin_upload: bool = False,
        upload_stream: Any = None,
    ) -> "_LaunchedTile":
        """Queue one prepared tile's network; its core and checks stay on the device.

        With ``keep``, the upload is queued without waiting and its host memory is added
        to ``keep``, which the caller holds until the device has run the copy.
        """
        mult = model_info.size_requirements_mult
        min_size = model_info.size_requirements_min
        square = getattr(model_info, "size_requirements_square", False)

        th, tw = tile_input.shape[1], tile_input.shape[2]
        target_w = max(tw, min_size)
        target_h = max(th, min_size)
        target_w = ((target_w + mult - 1) // mult) * mult
        target_h = ((target_h + mult - 1) // mult) * mult
        if square:
            target_w = target_h = max(target_w, target_h)
        pad_w = target_w - tw
        pad_h = target_h - th

        if pad_w > 0 or pad_h > 0:
            tile_input = F.pad(tile_input, (0, pad_w, 0, pad_h), mode="replicate")

        staging = getattr(model, "input_device", None)
        source = tile_input.unsqueeze(0)
        if staging is not None:
            # Core ML reads CPU memory; skip the round trip through the GPU.
            tile_input_device = source.to(staging, torch.float32)
        elif keep is not None:
            source = source.contiguous()
            if pin_upload and device.type == "cuda":
                try:
                    source = source.pin_memory()
                except (AssertionError, AttributeError, RuntimeError):
                    pass
            keep.append(source)
            if upload_stream is not None and device.type == "cuda":
                compute_stream = torch.cuda.current_stream(device)
                with torch.cuda.stream(upload_stream):
                    uploaded = source.to(device, non_blocking=True)
                    upload_done = torch.cuda.Event()
                    upload_done.record(upload_stream)
                compute_stream.wait_event(upload_done)
                uploaded.record_stream(compute_stream)
                tile_input_device = uploaded.to(precision)
            else:
                tile_input_device = source.to(device, non_blocking=True).to(precision)
        else:
            tile_input_device = source.to(device).to(precision)

        hook = None
        unstable: list[torch.Tensor] = []
        architecture = getattr(model_info, "architecture", "").lower()
        if architecture in {"nafnet", "span"}:
            # Check the network output before Spandrel clamps it. NAFNet and
            # SPAN use separate limits so normal sharpening overshoot is allowed.
            # The verdict stays on the device and is read with the tile's pixels,
            # so the check does not stop the network halfway.
            raw_model = getattr(model, "model", model)

            def validate_raw(_module, _args, output):
                scale = model_info.scale
                core = output[
                    ...,
                    core_top * scale : (core_top + tile.core_h) * scale,
                    core_left * scale : (core_left + tile.core_w) * scale,
                ]
                if architecture == "span":
                    unstable.append(_span_unstable(core))
                    return
                source_core = _args[0][
                    ...,
                    core_top : core_top + tile.core_h,
                    core_left : core_left + tile.core_w,
                ]
                unstable.append(_nafnet_unstable(core, source_core))

            hook = raw_model.register_forward_hook(validate_raw)
        try:
            with (
                torch.no_grad(),
                _tile_mkldnn_context(architecture, device, self._torch_route),
            ):
                out_device = model(tile_input_device)
        finally:
            if hook is not None:
                hook.remove()

        if self.automatic_device:
            if getattr(model, "using_cpu_fallback", False) is True:
                self._automatic_cpu_fallback = True
            backend = (
                (self._loaded_backend_ids.get(self._active_path) or str(device)).split("+", 1)[0]
                if getattr(model, "last_tile_used_gpu", False) is True
                else str(device)
            )
            self._automatic_devices.add(backend)

        scale = model_info.scale
        output = out_device.squeeze(0)
        if not _own_paths(out_device.device):
            output = output.to(torch.float32).cpu()
        # Only the core leaves the device; the halo and the size padding stay behind.
        core = output[
            :,
            core_top * scale : (core_top + tile.core_h) * scale,
            core_left * scale : (core_left + tile.core_w) * scale,
        ]
        # Checked on the whole output, read once its pixels are back: no wait of its own.
        return _LaunchedTile(core, _all_finite(out_device), unstable, architecture)

    def _watch_torch_gpu(self, device: torch.device, model_info):
        """Leave a running note around a PyTorch GPU call so native crashes record the device."""
        if not self._torch_route or device.type == "cpu":
            return contextlib.nullcontext()
        from . import gpu_guard, hardware

        raw = self.active_backend_id or str(device)
        device_id = raw.split("+", 1)[0]
        family = str(getattr(model_info, "architecture", "") or "") or None
        matched_device = next(
            (entry for entry in self.available_devices if entry.get("id") == device_id),
            None,
        )
        driver = (
            hardware.device_driver_fingerprint(matched_device)
            if matched_device is not None
            else hardware.device_driver_fingerprint({"id": device_id, "type": device.type})
        )
        dev_identity = hardware.device_persistent_identity(
            matched_device or device_id, self.available_devices
        )
        key = gpu_guard.device_crash_key(
            device_id, driver=driver or "", family=family, device_identity=dev_identity
        )
        return gpu_guard.CrashNotes(gpu_guard.gate_cache_directory()).watch(
            key,
            device_id=device_id,
            device_identity=dev_identity,
            device_name=str(matched_device.get("name") or device_id)
            if matched_device is not None
            else device_id,
            family=family,
            driver=driver,
            app_version=gpu_guard.current_app_version(),
        )

    def _route_failure(
        self, device: torch.device, error: BaseException, *, device_id: str | None = None
    ) -> Exception | None:
        """On a Windows XPU or ROCm engine, a native runtime error on that route is recorded
        for the GPU, so Automatic takes its DirectML device from the next run, and the job's
        error says so (core/gpu_fallback.py). None for every other error and route."""
        from . import gpu_fallback, hardware

        if not self._torch_route or device.type == "cpu" or not gpu_fallback.applies():
            return None
        resolved_id = (device_id or self.active_backend_id or str(device)).split("+", 1)[0]
        matched = next(
            (entry for entry in self.available_devices if entry.get("id") == resolved_id), None
        )
        route = str(matched.get("type") or "") if matched else ""
        if route not in gpu_fallback.FALLBACK_ROUTES:
            route = gpu_fallback.job_route(resolved_id) or device.type
        if route not in gpu_fallback.FALLBACK_ROUTES:
            return None
        name = str(matched.get("name") or resolved_id) if matched else resolved_id
        driver = hardware.device_driver_fingerprint(matched or {"id": resolved_id, "type": route})
        from localsr.worker.server import _sticky_gpu_error

        if not gpu_fallback.record_runtime_failure(
            route, resolved_id, name, error, driver=driver, sticky=_sticky_gpu_error
        ):
            return None
        return gpu_fallback.RouteFailure(
            gpu_fallback.runtime_failure_message(
                route,
                name,
                error,
                device_id=resolved_id,
                devices=self.available_devices or None,
            )
        )

    def _clear_crash_on_success(self, model, model_info, device_str: str | None = None) -> None:
        """Clear a recorded crash for the device and model family after a successful run."""
        if getattr(model, "using_cpu_fallback", False) is True:
            return
        raw = (
            device_str
            or self.active_backend_id
            or (str(self._loaded_device) if self._loaded_device is not None else "")
        )
        device_id = raw.split("+", 1)[0]
        if not device_id:
            return
        from . import gpu_guard, hardware

        family = str(getattr(model_info, "architecture", "") or "") or None
        dev_identity = hardware.device_persistent_identity(device_id, self.available_devices)
        try:
            gpu_guard.CrashNotes(gpu_guard.gate_cache_directory()).clear_device(
                device_id, family=family, device_identity=dev_identity
            )
        except OSError:
            pass

    def process_frame(
        self,
        img_tensor: torch.Tensor,
        model_info,
        tile_size: int,
        halo: int,
        cancel_event: threading.Event,
        progress_callback: Callable[[int, int, int], None],
        safe_memory: bool = True,
        device: torch.device | None = None,
        precision: torch.dtype | None = None,
        tile_callback: Callable[..., None] | None = None,
        float_output: bool = False,
        whole_frame: bool = False,
        frame_cache: VideoFixTileCache | None = None,
        expected_video_frames: int | None = None,
        pinned_tile: bool = False,
    ) -> np.ndarray:
        """Process a single frame using the already-loaded model.

        ``whole_frame`` lets a fixed-shape backend that supports it run the frame
        in one call instead of tiles; video frames share one size, so a single
        program serves the whole job.

        ``pinned_tile`` keeps ``tile_size`` on the CPU where the free memory would
        otherwise cut it (a benchmark's output and time must not depend on it).

        Returns a uint8 (C, H*scale, W*scale) numpy array. Memory-mapped
        OutputWriter is avoided here because video frames are transient —
        the encoder streams them straight out.
        """
        self._unpark()
        if device is None:
            device = self._loaded_device
        if precision is None:
            precision = self._loaded_precision
        model = self.active_model
        if device is None or precision is None or model is None:
            raise RuntimeError("Model is not loaded. Call load_model() first.")

        _, h, w = img_tensor.shape
        if getattr(model_info, "architecture", "") == "DDColor" and not float_output:
            # DDColor predicts colour for the whole picture; tiling it as an upscaler
            # would feed its two colour channels into an RGB tile.
            from localsr.image_models.ddcolor import colorize_tensor

            result = colorize_tensor(model, img_tensor, device=device, cancel_event=cancel_event)
            progress_callback(1, 1, max(w, h))
            return result.rgb
        scale = model_info.scale
        if frame_cache is not None and (
            scale != 1
            or float_output
            or safe_memory
            or img_tensor.device.type != "cpu"
            or img_tensor.dtype != torch.float32
            or img_tensor.numel() * (img_tensor.element_size() + 1)
            > VideoFixTileCache.MAX_FRAME_BYTES
        ):
            frame_cache.clear()
            frame_cache = None
        out_channels = model_info.out_channels
        output_dtype = np.float32 if float_output else np.uint8

        interleaved_8bit = not float_output and out_channels == 3

        def new_output() -> tuple[np.ndarray, np.ndarray]:
            # A (C, H, W) view of (H, W, C) memory: video encoders want
            # interleaved pixels, which then need no transposing copy. Every
            # tile overwrites its core before the frame is returned.
            hwc = np.empty((h * scale, w * scale, out_channels), dtype=output_dtype)
            return hwc, hwc.transpose(2, 0, 1)

        out_hwc, out_array = new_output()

        from .cuda_tuning import select_cuda_tile_size

        # Decided on a job's first frame and kept: the automatic CUDA/ROCm size reads free VRAM,
        # which counts PyTorch's own cached blocks as used, so it could change between frames.
        # A size that ran out of memory is not tried again on later frames.
        tile_key = (self._active_path, str(device), h, w, tile_size, safe_memory, pinned_tile)
        decided = self._video_tile_sizes.get(tile_key)
        if decided is None:
            chosen = select_cuda_tile_size(
                getattr(model_info, "architecture", ""),
                tile_size,
                device,
                workload="video",
                safe_memory=safe_memory,
            )
            if not pinned_tile:
                chosen = _cap_openvino_integrated_tile_size(model, chosen)
            # The bound is never under 64 px, so a smaller tile needs no probe.
            if device.type == "cpu" and self._torch_route and chosen > 64 and not pinned_tile:
                bound = cpu_tile_bound(
                    model,
                    int(getattr(model_info, "in_channels", 3) or 3),
                    halo=halo,
                    budget=_cpu_tile_budget(),
                )
                if bound is not None and bound < chosen:
                    logging.getLogger(__name__).info(
                        "CPU video tile %d -> %d px: the network's convolutions would not fit",
                        chosen,
                        bound,
                    )
                    chosen = bound
            decided = self._video_tile_sizes[tile_key] = (chosen, chosen)
        configured_tile_size = decided[1]
        current_tile_size = configured_tile_size
        min_tile_size = min(decided[0], 64) if safe_memory else 4
        frame_shape = getattr(model, "whole_frame_shape", None)
        whole = False
        coreml_whole = False
        pulse_whole_auto = False
        if whole_frame and callable(frame_shape):
            from .coreml_runtime import NEURAL_ENGINE, CoreMLImageDescriptor

            if isinstance(model, CoreMLImageDescriptor):
                measured_frames = (
                    expected_video_frames
                    if tile_size == 256 and not safe_memory and not float_output
                    else None
                )
                whole = bool(frame_shape(h, w, halo, expected_frames=measured_frames))
                coreml_whole = whole
                pulse_whole_auto = (
                    whole
                    and model_info.architecture == "PULSE"
                    and os.environ.get("LOCALSR_COREML_PULSE_WHOLE", "auto") == "auto"
                )
            else:
                whole = bool(frame_shape(h, w, halo))
        whole_on_device = (
            whole_frame
            and not whole
            and (
                self._whole_frame_on_gpu(
                    model, model_info, device, h, w, tile_size, halo, precision, safe_memory
                )
                or (
                    not float_output
                    and self._whole_frame_on_cpu(
                        model,
                        model_info,
                        device,
                        h,
                        w,
                        tile_size,
                        halo,
                        precision,
                        safe_memory,
                        expected_frames=expected_video_frames,
                    )
                )
            )
            and self._whole_frames_match_tiles(
                model,
                model_info,
                device,
                precision,
                img_tensor,
                tile_size,
                halo,
                float_output,
                cancel_event,
            )
        )
        if whole or whole_on_device:
            current_tile_size = max(w, h)
        elif self._torch_route and getattr(model, "fixed_input_shape", None) is None:
            halo = _effective_halo(
                model, str(getattr(model_info, "architecture", "")), halo, min(h, w)
            )

        ahead: _GpuAhead | _NeuralEngineAhead | None = None
        gpu_watch = self._watch_torch_gpu(device, model_info)
        gpu_watch.__enter__()
        try:
            while whole or whole_on_device or current_tile_size >= min_tile_size:
                try:
                    tiles = list(generate_tiles(w, h, current_tile_size, halo, scale))
                    total_tiles = len(tiles)
                    configure_scope = getattr(model, "configure_video_scope", None)
                    if callable(configure_scope):
                        configure_scope(
                            height=h,
                            width=w,
                            tile_size=current_tile_size,
                            halo=halo,
                            safe_memory=safe_memory,
                            float_output=float_output,
                            expected_frames=expected_video_frames,
                        )
                    self.prepare_tiles(
                        current_tile_size,
                        halo,
                        frame=(h, w) if whole else None,
                        picture=(h, w) if whole_frame else None,
                    )
                    if whole and coreml_whole:
                        model.set_cancel_event(cancel_event)
                        if not model.prepare_whole_frame():
                            raise _TilesInstead
                    _assign_tile_work(tiles, model_info, self.active_model or model)
                    checked_runner = (
                        getattr(model, "checked_tile_runner", None)
                        if frame_cache is not None
                        else None
                    )
                    runner = checked_runner() if callable(checked_runner) else None
                    if frame_cache is not None and callable(checked_runner) and runner is None:
                        frame_cache.clear()
                    fixed_shape = (
                        getattr(model, "fixed_input_shape", None) if runner is not None else None
                    )
                    phase = getattr(model, "window_phase", 1) if fixed_shape is not None else 1
                    coreml_key = (runner, fixed_shape, phase, h, w, current_tile_size, halo)
                    coreml_hits = (
                        frame_cache.matches(coreml_key, img_tensor, tiles, fixed_shape, phase)
                        if frame_cache is not None and fixed_shape is not None
                        else {}
                    )
                    coreml_outputs: dict[int, np.ndarray] = {}

                    def remember_direct(
                        index: int,
                        pixels: np.ndarray,
                        check=checked_runner,
                        accepted=runner,
                        outputs=coreml_outputs,
                    ) -> None:
                        if callable(check) and check() is accepted:
                            outputs[index] = pixels.copy()

                    if ahead is not None:
                        ahead.close()
                    ahead = self._tiles_ahead(
                        model,
                        tiles,
                        img_tensor,
                        model_info,
                        device,
                        precision,
                        halo,
                        safe_memory=safe_memory,
                        float_output=float_output,
                        tile_size=current_tile_size,
                        interleaved=interleaved_8bit,
                        **({"frame_cache": frame_cache} if frame_cache is not None else {}),
                    )

                    for i, t in enumerate(tiles):
                        if cancel_event.is_set():
                            raise InterruptedError("Cancelled")

                        if tile_callback is not None:
                            tile_callback(
                                "started",
                                t,
                                None,
                                i,
                                total_tiles,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        out_core_np = ahead.take(i) if ahead is not None else None
                        reused = coreml_hits.get(i)
                        if reused is not None and checked_runner() is runner:
                            coreml_outputs[i] = reused
                            out_core_np = reused.copy()
                        if out_core_np is None and whole_on_device:
                            try:
                                out_core_np = self._run_tile_once(
                                    t,
                                    img_tensor,
                                    model_info,
                                    device,
                                    precision,
                                    halo,
                                    model,
                                    float_output=float_output,
                                    interleaved=interleaved_8bit,
                                )
                            except UnstableRestorationError:
                                # Recovered tile by tile, as before: a whole frame
                                # can only be retried whole.
                                raise _TilesInstead from None
                            except (RuntimeError, MemoryError) as error:
                                if _out_of_memory(error):
                                    raise
                                # Another refusal of the large buffers (a size limit):
                                # tiles from now on for this frame size, as before.
                                self._whole_frames_too_large.add((self._active_path, h, w))
                                raise _TilesInstead from None
                        if out_core_np is None:
                            out_core_np = self.run_tile(
                                t,
                                img_tensor,
                                model_info,
                                device,
                                precision,
                                halo,
                                model,
                                cancel_event=cancel_event,
                                tile_size=current_tile_size,
                                **({"interleaved": True} if interleaved_8bit else {}),
                                **({"float_output": True} if float_output else {}),
                                **(
                                    {"on_direct_output": functools.partial(remember_direct, i)}
                                    if fixed_shape is not None
                                    else {}
                                ),
                            )

                        if whole and coreml_whole:
                            if (
                                pulse_whole_auto
                                and getattr(model.checked_tile_runner(), "unit", None)
                                != NEURAL_ENGINE
                            ) or (
                                model.model.shape is not None
                                and model.normal_path_gave_up(model.model.shape)
                            ):
                                # A rejected or unavailable whole-frame Core ML program must
                                # use the ordinary tiled route for this frame.
                                raise _TilesInstead

                        _write_tile_core(out_hwc, out_array, t, out_core_np)

                        if tile_callback is not None:
                            tile_callback(
                                "completed",
                                t,
                                out_core_np,
                                i + 1,
                                total_tiles,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        progress_callback(i + 1, total_tiles, current_tile_size)
                        self.after_tile(device, safe_memory)

                    if isinstance(ahead, _GpuAhead):
                        ahead.remember_frame()
                    if frame_cache is not None and fixed_shape is not None:
                        if checked_runner() is runner:
                            frame_cache.remember(coreml_key, img_tensor, coreml_outputs)
                        else:
                            frame_cache.clear()
                    self._clear_crash_on_success(model, model_info)
                    return out_array

                except _TilesInstead:
                    whole = False
                    whole_on_device = False
                    current_tile_size = configured_tile_size
                    if tile_callback is not None:
                        tile_callback(
                            "reset", None, None, 0, 0, w * scale, h * scale, current_tile_size
                        )
                    out_hwc, out_array = new_output()
                    continue

                except (RuntimeError, MemoryError) as e:
                    if _out_of_memory(e):
                        if ahead is not None:
                            ahead.close()  # its queued tile holds device memory
                            ahead = None
                        if frame_cache is not None:
                            frame_cache.clear()
                            frame_cache = None
                        if self._active_path is not None:
                            self._drop_prepared_backends(self._active_path)
                        self._cleared_after_out_of_memory(device)

                        was_whole = whole or whole_on_device
                        if was_whole:
                            if whole_on_device:
                                # Remembered: later frames of this size go straight to tiles.
                                self._whole_frames_too_large.add((self._active_path, h, w))
                            whole = False
                            whole_on_device = False
                            current_tile_size = configured_tile_size
                        else:
                            previous_tile_size = current_tile_size
                            current_tile_size = current_tile_size // 2
                        if current_tile_size < min_tile_size:
                            self.release_model(memory_pressure=True)
                            raise DeviceOutOfMemoryError(
                                "Out of memory. Reduced tile size to minimum and still failed.",
                                device_type=device.type,
                            ) from e
                        if not was_whole and current_tile_size < previous_tile_size:
                            self._record_tile_fallback(
                                previous_tile_size, current_tile_size, device, e
                            )
                            self._video_tile_sizes[tile_key] = (decided[0], current_tile_size)

                        if tile_callback is not None:
                            tile_callback(
                                "reset",
                                None,
                                None,
                                0,
                                0,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )
                        out_hwc, out_array = new_output()
                        continue
                    raise

            raise RuntimeError("Failed to process frame.")
        except Exception as error:
            failure = self._route_failure(device, error)
            if failure is not None:
                raise failure from error
            raise
        finally:
            gpu_watch.__exit__(None, None, None)
            if ahead is not None:
                ahead.close()

    def _process_ddcolor_image(
        self,
        img_tensor: torch.Tensor,
        model_info,
        model,
        device: torch.device,
        cancel_event: threading.Event,
        progress_callback: Callable[[int, int, int], None],
        *,
        safe_memory: bool = True,
        tile_callback: Callable[..., None] | None = None,
        temporary_directory: str | None = None,
        bit_depth: int = 8,
        expected_scratch_dir_identity: dict[str, int] | None = None,
    ) -> OutputWriter:
        from localsr.image_models.ddcolor import colorize_tensor

        _, h, w = img_tensor.shape
        full_tile = make_tile(w, h, 0, 0, w, h, 0, 1)
        active_size = max(w, h)
        writer = OutputWriter(
            (model_info.out_channels, h, w),
            dtype=np.uint16 if bit_depth == 16 else np.uint8,
            temporary_directory=temporary_directory,
            expected_dir_identity=expected_scratch_dir_identity,
        )
        try:
            if tile_callback is not None:
                tile_callback("started", full_tile, None, 0, 1, w, h, active_size)
            result = colorize_tensor(
                model,
                img_tensor,
                device=device,
                cancel_event=cancel_event,
                compute_output_chroma=False,
                **({"bit_depth": 16} if bit_depth == 16 else {}),
            )
            if result.already_colorful and result.note:
                self.add_note(result.note)
                if self.status_callback is not None:
                    self.status_callback(result.note)
            writer.mmap[:] = result.rgb
            writer.mmap.flush()
            if tile_callback is not None:
                tile_callback("completed", full_tile, result.rgb, 1, 1, w, h, active_size)
            progress_callback(1, 1, active_size)
            if safe_memory:
                _clear_device_cache(device)
                gc.collect()
            self._clear_crash_on_success(model, model_info)
            return writer
        except Exception:
            writer.cleanup()
            raise

    def _group_statistics(self, model, model_info) -> TileStatistics | None:
        """The statistics holder of a model that shares the photo's statistics across tiles
        (the catalog says so) and runs on PyTorch, where its group norms can be steered."""
        torch_model = model if isinstance(model, torch.nn.Module) else getattr(model, "model", None)
        if (
            not self._torch_route
            or not getattr(model_info, "shared_tile_statistics", False)
            or not isinstance(torch_model, torch.nn.Module)
            or not has_group_norm(torch_model)
        ):
            return None
        return TileStatistics(torch_model)

    def _read_group_statistics(
        self,
        statistics: TileStatistics,
        tiles: list,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        model,
        cancel_event: threading.Event,
    ) -> None:
        """Run tiles spread over the photo to read its group-norm statistics, then let every
        tile of the real run use them. The pictures of these tiles are discarded."""
        statistics.collect()
        try:
            for tile in sample_tiles(tiles):
                if cancel_event.is_set():
                    raise InterruptedError("Cancelled")
                try:
                    self.run_tile(
                        tile,
                        img_tensor,
                        model_info,
                        device,
                        precision,
                        halo,
                        model,
                        cancel_event=cancel_event,
                    )
                except InterruptedError:
                    raise InterruptedError("Cancelled") from None
            statistics.freeze()
        except BaseException:
            statistics.local()
            raise

    def process_image(
        self,
        img_data: dict,
        model_info,
        model_path: str,
        device_str: str,
        precision_str: str,
        tile_size: int,
        halo: int,
        cancel_event: threading.Event,
        progress_callback: Callable[[int, int, int], None],
        safe_memory: bool = True,
        tile_callback: Callable[..., None] | None = None,
        temporary_directory: str | None = None,
        keep_partial: Callable[[], bool] | None = None,
        output_bit_depth: int = 8,
        expected_scratch_dir_identity: dict[str, int] | None = None,
        strip_precompressor: Any = None,
        pinned_tile: bool = False,
    ) -> OutputWriter:
        """Run the model over the image in tiles.

        A stop raises InterruptedError; when ``keep_partial`` says the finished part is kept
        and a tile is finished, it raises TilesStopped with the output and those tiles.
        """
        from localsr.core.partial_image import TilesStopped

        device, precision = self.load_model(
            model_path, device_str, precision_str, model_info, safe_memory=safe_memory
        )
        model = self.active_model

        img_tensor = img_data["tensor"]
        _, h, w = img_tensor.shape
        if getattr(model_info, "architecture", "") == "DDColor":
            return self._process_ddcolor_image(
                img_tensor,
                model_info,
                model,
                device,
                cancel_event,
                progress_callback,
                safe_memory=safe_memory,
                tile_callback=tile_callback,
                temporary_directory=temporary_directory,
                bit_depth=output_bit_depth,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
            )
        scale = model_info.scale
        out_dtype = np.uint16 if output_bit_depth == 16 else np.uint8

        from .cuda_tuning import select_cuda_tile_size

        current_tile_size = select_cuda_tile_size(
            getattr(model_info, "architecture", ""),
            tile_size,
            device,
            workload="photo",
            safe_memory=safe_memory,
        )
        if not pinned_tile:
            current_tile_size = _cap_openvino_integrated_tile_size(model, current_tile_size)
        min_tile_size = min(current_tile_size, 64) if safe_memory else 4

        if self._torch_route and getattr(model, "fixed_input_shape", None) is None:
            halo = _effective_halo(
                model, str(getattr(model_info, "architecture", "")), halo, min(h, w)
            )

        writer = OutputWriter(
            (model_info.out_channels, h * scale, w * scale),
            dtype=out_dtype,
            temporary_directory=temporary_directory,
            expected_dir_identity=expected_scratch_dir_identity,
        )
        statistics = self._group_statistics(model, model_info)
        ahead: _GpuAhead | _NeuralEngineAhead | None = None
        gpu_watch = self._watch_torch_gpu(device, model_info)
        gpu_watch.__enter__()
        try:
            while current_tile_size >= min_tile_size:
                try:
                    tiles = list(generate_tiles(w, h, current_tile_size, halo, scale))
                    total_tiles = len(tiles)
                    configure_scope = getattr(model, "configure_video_scope", None)
                    if callable(configure_scope):
                        configure_scope(
                            height=h,
                            width=w,
                            tile_size=current_tile_size,
                            halo=halo,
                            safe_memory=safe_memory,
                            float_output=bool(out_dtype == np.float32),
                            expected_frames=None,
                        )
                    self.prepare_tiles(current_tile_size, halo)
                    # A photo never waits for its model's first Core ML conversion (lane 395).
                    defer_compile = getattr(self.active_model or model, "defer_compile", None)
                    if callable(defer_compile):
                        defer_compile()
                    _assign_tile_work(tiles, model_info, self.active_model or model)
                    run_model = model
                    if self._torch_route and device.type == "cuda" and statistics is None:
                        from .cuda_tuning import safe_compile_fixed_tile, select_cuda_compile_mode

                        uniform_tiles = len({(t.core_w, t.core_h) for t in tiles}) == 1
                        compile_mode = select_cuda_compile_mode(
                            getattr(model_info, "architecture", ""),
                            device,
                            fixed_shape=uniform_tiles,
                            expected_calls=total_tiles,
                        )
                        if compile_mode is not None:
                            run_model, _ = safe_compile_fixed_tile(
                                model,
                                device=device,
                                fixed_shape=uniform_tiles,
                                expected_calls=total_tiles,
                                mode=compile_mode,
                            )
                    finished: list[tuple[int, int, int, int]] = []
                    if ahead is not None:
                        ahead.close()
                    ahead = (
                        self._tiles_ahead(
                            run_model,
                            tiles,
                            img_tensor,
                            model_info,
                            device,
                            precision,
                            halo,
                            safe_memory=safe_memory,
                            bit_depth=output_bit_depth,
                            photo=True,
                            tile_size=current_tile_size,
                        )
                        if statistics is None
                        else None
                    )
                    if statistics is not None and total_tiles > 1:
                        self._read_group_statistics(
                            statistics,
                            tiles,
                            img_tensor,
                            model_info,
                            device,
                            precision,
                            halo,
                            model,
                            cancel_event,
                        )
                        from .restore_kernels import accel_disabled

                        if not accel_disabled():
                            ahead = self._tiles_ahead(
                                model,
                                tiles,
                                img_tensor,
                                model_info,
                                device,
                                precision,
                                halo,
                                safe_memory=safe_memory,
                                bit_depth=output_bit_depth,
                                photo=True,
                                tile_size=current_tile_size,
                            )

                    for i, t in enumerate(tiles):
                        if cancel_event.is_set():
                            raise _stop(writer, finished, total_tiles, keep_partial)

                        if tile_callback is not None:
                            tile_callback(
                                "started",
                                t,
                                None,
                                i,
                                total_tiles,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        try:
                            out_core_np = ahead.take(i) if ahead is not None else None
                            if out_core_np is None:
                                out_core_np = self.run_tile(
                                    t,
                                    img_tensor,
                                    model_info,
                                    device,
                                    precision,
                                    halo,
                                    run_model,
                                    cancel_event=cancel_event,
                                    tile_size=current_tile_size,
                                    **({"bit_depth": 16} if output_bit_depth == 16 else {}),
                                )
                        except InterruptedError:
                            raise _stop(writer, finished, total_tiles, keep_partial) from None

                        writer.write_tile(out_core_np, t.out_x, t.out_y)
                        finished.append((t.out_x, t.out_y, t.out_w, t.out_h))
                        if strip_precompressor is not None:
                            strip_precompressor.on_tile_completed(
                                writer.mmap, t, w * scale, h * scale
                            )

                        if tile_callback is not None:
                            tile_callback(
                                "completed",
                                t,
                                out_core_np,
                                i + 1,
                                total_tiles,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        progress_callback(i + 1, total_tiles, current_tile_size)
                        self.after_tile(device, safe_memory)

                    if strip_precompressor is not None:
                        writer.strip_precompressor = strip_precompressor
                    self._clear_crash_on_success(model, model_info)
                    # Now that the tiles are done, the Core ML conversion this photo did not
                    # wait for starts in the background (lane 395).
                    compile_deferred = getattr(model, "compile_deferred", None)
                    if callable(compile_deferred):
                        compile_deferred()
                    return writer

                except (RuntimeError, MemoryError) as e:
                    if _out_of_memory(e):
                        if ahead is not None:
                            ahead.close()  # its queued tile holds device memory
                            ahead = None
                        if self._active_path is not None:
                            self._drop_prepared_backends(self._active_path)
                        self._cleared_after_out_of_memory(device)

                        previous_tile_size = current_tile_size
                        current_tile_size = current_tile_size // 2
                        if current_tile_size < min_tile_size:
                            if strip_precompressor is not None:
                                strip_precompressor.close(cancel=True)
                            writer.cleanup()
                            self.release_model(memory_pressure=True)
                            raise DeviceOutOfMemoryError(
                                "Out of memory. Reduced tile size to minimum and still failed.",
                                device_type=device.type,
                            ) from e
                        if current_tile_size < previous_tile_size:
                            self._record_tile_fallback(
                                previous_tile_size, current_tile_size, device, e
                            )

                        if tile_callback is not None:
                            tile_callback(
                                "reset",
                                None,
                                None,
                                0,
                                0,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        if strip_precompressor is not None:
                            strip_precompressor.reset()
                        writer.cleanup()
                        writer = OutputWriter(
                            (model_info.out_channels, h * scale, w * scale),
                            dtype=out_dtype,
                            temporary_directory=temporary_directory,
                            expected_dir_identity=expected_scratch_dir_identity,
                        )
                        continue
                    else:
                        if strip_precompressor is not None:
                            strip_precompressor.close(cancel=True)
                        writer.cleanup()
                        raise

            if strip_precompressor is not None:
                strip_precompressor.close(cancel=True)
            writer.cleanup()
            raise RuntimeError("Failed to process image.")
        except TilesStopped:
            if strip_precompressor is not None and writer.strip_precompressor is None:
                strip_precompressor.close(cancel=True)
            raise  # the caller saves the finished tiles, then cleans the writer up
        except Exception as error:
            # A Stop (InterruptedError) or any other error: the full-size output goes too.
            if strip_precompressor is not None and writer.strip_precompressor is None:
                strip_precompressor.close(cancel=True)
            writer.cleanup()
            failure = self._route_failure(device, error)
            if failure is not None:
                raise failure from error
            raise
        except BaseException:
            if strip_precompressor is not None and writer.strip_precompressor is None:
                strip_precompressor.close(cancel=True)
            raise
        finally:
            gpu_watch.__exit__(None, None, None)
            if ahead is not None:
                ahead.close()
            if statistics is not None:
                statistics.local()
