# Copyright (c) 2021 hzwer. MIT License (see NOTICE.md in this directory).
#
# IFNet from Practical-RIFE v4.26 (train_log/IFNet_HDv3.py and model/warplayer.py of the
# official 4.26 release, https://github.com/hzwer/Practical-RIFE). v4.25 uses the same
# network and the same files.
#
# Modified for LocalSR: inference only (the training branches, the unused conv_bn helper
# and the module-level CUDA device are removed); the encoder features of a frame pair can
# be passed in so several timesteps reuse them; IFNet.forward downsamples each block input
# on its own instead of concatenating 15 to 32 full-resolution planes first.
#
# Two execution paths share the same weights and match within float rounding (<= 1e-5 on
# CPU FP32):
# - Per-plane (low memory): warps, resizes, updates flow, and blends one channel at a time
#   without keeping a persistent 2-D sampling grid. Added in 0.6.1-beta (bba301949) and
#   tightened for 4K host RAM in e5e8137ae so 4320 x 5760 frames no longer need 1.4 to
#   3 GiB blocks that overflow a 16 GB Mac's graphics memory alongside other models.
# - Vectorized: batches all channels in warp, the 8-channel feature double-resize, the
#   4-channel flow update, and the final blend, caches the FP32 base sampling grid per
#   (H, W, device, dtype), and broadcasts timestep from a (1, 1, 1, 1) tensor instead of
#   allocating torch.full buffers. Chosen per job from frame size and free memory.

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F

RIFE_VECTORIZED_ENV = "LOCALSR_RIFE_VECTORIZED"
_LEGACY_BATCHED_ENV = "LOCALSR_RIFE_BATCHED_IFNET"

# CUDA/ROCm default ON behind the memory gate: RC2 (73f58c412) already ships partial
# batching on every device, and vectorized is bit-identical and a strict superset of it
# while dropping to per-plane whenever free VRAM is below required_free_bytes_for_vectorized.
# The L4 / RTX PRO 6000 cuda_kit cells (rife-vectorize-720p, rife-vectorize-1080p) will
# confirm or flip this default and evaluate regional compile.
RIFE_VECTORIZED_CUDA_DEFAULT: bool = True
# MPS default ON: M1 Pro real-weights FP32 (n=7 interleaved, LOCALSR_RIFE_MLX=0) measured
# -14.5% vs RC2 partial-batched (0.1056 -> 0.0903 s/f, +0.7 MiB, 0.0 diff / inf dB;
# -21.3% vs per-plane) at 720p and -16.1% vs RC2 (0.2119 -> 0.1778 s/f, -0.4 MiB, 0.0 diff;
# -25.0% vs per-plane) at 1080p, with automatic per-plane fallback on short memory.
RIFE_VECTORIZED_MPS_DEFAULT: bool = True
# CPU default ON behind the memory gate: ties RC2 partial-batched (1.00x, 0.0 diff) and
# stays 1.37-1.40x faster than per-plane while stepping down to per-plane on low RAM / 5K+.
RIFE_VECTORIZED_CPU_DEFAULT: bool = True

# Extra peak full-resolution planes held transiently by the vectorized path vs per-plane:
# 2-plane cached FP32 base sampling grid + up to 4 FP32 warped planes in grid_sample, plus
# 8-plane feature double-resize and batched flow/blend intermediates in compute dtype.
RIFE_VECTORIZED_EXTRA_FP32_PLANES: int = 6
RIFE_VECTORIZED_EXTRA_DTYPE_PLANES: int = 10
# Minimum absolute free memory floor and safety multiplier applied to estimated extra bytes
# before selecting the vectorized path automatically.
RIFE_VECTORIZED_MIN_FREE_BYTES: int = 512 * 1024 * 1024
RIFE_VECTORIZED_MEMORY_SAFETY_FACTOR: float = 4.0

_GRID_AXIS_CACHE: dict[tuple[str, int, torch.dtype], torch.Tensor] = {}
_GRID_AXIS_CACHE_MAX = 16

_BASE_GRID_CACHE: dict[tuple[int, int, str, torch.dtype], torch.Tensor] = {}
_FLOW_HALF_SPAN_CACHE: dict[tuple[int, int, str, torch.dtype], torch.Tensor] = {}
_BASE_GRID_CACHE_MAX = 4


def _cached_axis(
    device: torch.device, length: int, dtype: torch.dtype = torch.float32
) -> torch.Tensor:
    key = (str(device), length, dtype)
    cached = _GRID_AXIS_CACHE.get(key)
    if cached is not None:
        return cached
    axis = torch.linspace(-1.0, 1.0, length, device=device, dtype=dtype)
    if len(_GRID_AXIS_CACHE) >= _GRID_AXIS_CACHE_MAX:
        _GRID_AXIS_CACHE.clear()
    _GRID_AXIS_CACHE[key] = axis
    return axis


def _cached_base_grid(
    height: int,
    width: int,
    device: torch.device,
    dtype: torch.dtype = torch.float32,
) -> torch.Tensor:
    """Return a cached ``(1, height, width, 2)`` base sampling grid in ``[-1, 1]``."""
    key = (height, width, str(device), dtype)
    cached = _BASE_GRID_CACHE.get(key)
    if cached is not None:
        return cached
    horizontal = (
        torch.linspace(-1.0, 1.0, width, device=device, dtype=dtype)
        .view(1, 1, width)
        .expand(1, height, width)
    )
    vertical = (
        torch.linspace(-1.0, 1.0, height, device=device, dtype=dtype)
        .view(1, height, 1)
        .expand(1, height, width)
    )
    grid = torch.stack((horizontal, vertical), dim=-1).contiguous()
    if len(_BASE_GRID_CACHE) >= _BASE_GRID_CACHE_MAX:
        _BASE_GRID_CACHE.clear()
    _BASE_GRID_CACHE[key] = grid
    return grid


def _cached_flow_half_span(
    height: int,
    width: int,
    device: torch.device,
    dtype: torch.dtype = torch.float32,
) -> torch.Tensor:
    """Return a cached ``(1, 1, 1, 2)`` tensor holding ``[(W - 1) / 2, (H - 1) / 2]``."""
    key = (height, width, str(device), dtype)
    cached = _FLOW_HALF_SPAN_CACHE.get(key)
    if cached is not None:
        return cached
    half_span = torch.tensor(
        [(width - 1.0) / 2.0, (height - 1.0) / 2.0], device=device, dtype=dtype
    ).view(1, 1, 1, 2)
    if len(_FLOW_HALF_SPAN_CACHE) >= _GRID_AXIS_CACHE_MAX:
        _FLOW_HALF_SPAN_CACHE.clear()
    _FLOW_HALF_SPAN_CACHE[key] = half_span
    return half_span


def clear_grid_cache() -> None:
    """Release cached base sampling grids and coordinate axes."""
    _BASE_GRID_CACHE.clear()
    _FLOW_HALF_SPAN_CACHE.clear()
    _GRID_AXIS_CACHE.clear()


def estimate_vectorized_extra_bytes(
    padded_height: int,
    padded_width: int,
    dtype: torch.dtype = torch.float32,
) -> int:
    """Estimate peak extra bytes needed by the vectorized path over per-plane."""
    pixels = max(1, int(padded_height)) * max(1, int(padded_width))
    elem_size = torch.empty((), dtype=dtype).element_size()
    return pixels * (
        RIFE_VECTORIZED_EXTRA_FP32_PLANES * 4 + RIFE_VECTORIZED_EXTRA_DTYPE_PLANES * elem_size
    )


def required_free_bytes_for_vectorized(
    padded_height: int,
    padded_width: int,
    dtype: torch.dtype = torch.float32,
) -> int:
    """Minimum free memory required before selecting the vectorized path automatically."""
    extra = estimate_vectorized_extra_bytes(padded_height, padded_width, dtype)
    return max(
        RIFE_VECTORIZED_MIN_FREE_BYTES,
        int(extra * RIFE_VECTORIZED_MEMORY_SAFETY_FACTOR),
    )


def _query_free_memory_bytes(device: torch.device) -> int | None:
    """Return currently free memory on ``device`` in bytes, or ``None`` if unavailable."""
    try:
        if device.type == "cuda":
            if not torch.cuda.is_available():
                return None
            index = device.index if device.index is not None else torch.cuda.current_device()
            return max(0, int(torch.cuda.mem_get_info(index)[0]))
        if device.type == "xpu":
            if not hasattr(torch, "xpu") or not torch.xpu.is_available():
                return None
            index = device.index if device.index is not None else torch.xpu.current_device()
            return max(0, int(torch.xpu.mem_get_info(index)[0]))
        if device.type == "mps":
            import psutil

            recommended = int(torch.mps.recommended_max_memory())
            allocated = int(torch.mps.driver_allocated_memory())
            metal_free = max(0, recommended - allocated)
            ram_free = max(0, int(psutil.virtual_memory().available))
            return min(metal_free, ram_free)
        import psutil

        return max(0, int(psutil.virtual_memory().available))
    except (AssertionError, AttributeError, ImportError, OSError, RuntimeError):
        return None


def should_vectorize_rife(
    device: torch.device | str,
    padded_height: int,
    padded_width: int,
    *,
    dtype: torch.dtype = torch.float32,
    free_bytes: int | None = None,
    env: Mapping[str, str] | None = None,
    cuda_default: bool = RIFE_VECTORIZED_CUDA_DEFAULT,
    mps_default: bool = RIFE_VECTORIZED_MPS_DEFAULT,
    cpu_default: bool = RIFE_VECTORIZED_CPU_DEFAULT,
) -> tuple[bool, str]:
    """Choose between vectorized and per-plane IFNet execution for a job."""
    target_env = os.environ if env is None else env
    raw = target_env.get(RIFE_VECTORIZED_ENV, "").strip().lower()
    if raw == "":
        legacy = target_env.get(_LEGACY_BATCHED_ENV, "").strip().lower()
        if legacy in ("0", "false", "no", "off"):
            return False, "disabled_by_legacy_env"
        if legacy in ("1", "true", "yes", "on"):
            return True, "forced_by_legacy_env"
    if raw in ("0", "false", "no", "off", "per-plane", "per_plane"):
        return False, "disabled_by_env"
    if raw in ("1", "true", "yes", "on", "vectorized"):
        return True, "forced_by_env"
    if raw not in ("", "auto"):
        raise ValueError(f"{RIFE_VECTORIZED_ENV} must be 0, 1, or auto, got {raw!r}")

    dev = torch.device(device)
    if raw == "":
        if dev.type == "cuda" and not cuda_default:
            return False, "cuda_default_per_plane"
        if dev.type == "mps" and not mps_default:
            return False, "mps_default_per_plane"
        if dev.type == "cpu" and not cpu_default:
            return False, "cpu_default_per_plane"

    available = _query_free_memory_bytes(dev) if free_bytes is None else int(free_bytes)
    if available is None:
        return False, "unknown_free_memory"
    required = required_free_bytes_for_vectorized(padded_height, padded_width, dtype)
    if available < required:
        return False, "insufficient_free_memory"
    return True, "memory_threshold_met"


def conv(in_planes, out_planes, kernel_size=3, stride=1, padding=1, dilation=1):
    return nn.Sequential(
        nn.Conv2d(
            in_planes,
            out_planes,
            kernel_size=kernel_size,
            stride=stride,
            padding=padding,
            dilation=dilation,
            bias=True,
        ),
        nn.LeakyReLU(0.2, True),
    )


class Head(nn.Module):
    def __init__(self):
        super().__init__()
        self.cnn0 = nn.Conv2d(3, 16, 3, 2, 1)
        self.cnn1 = nn.Conv2d(16, 16, 3, 1, 1)
        self.cnn2 = nn.Conv2d(16, 16, 3, 1, 1)
        self.cnn3 = nn.ConvTranspose2d(16, 4, 4, 2, 1)
        self.relu = nn.LeakyReLU(0.2, True)

    def forward(self, x):
        x = self.relu(self.cnn0(x))
        x = self.relu(self.cnn1(x))
        x = self.relu(self.cnn2(x))
        return self.cnn3(x)


class ResConv(nn.Module):
    def __init__(self, c, dilation=1):
        super().__init__()
        self.conv = nn.Conv2d(c, c, 3, 1, dilation, dilation=dilation, groups=1)
        self.beta = nn.Parameter(torch.ones((1, c, 1, 1)), requires_grad=True)
        self.relu = nn.LeakyReLU(0.2, True)

    def forward(self, x):
        return self.relu(self.conv(x) * self.beta + x)


class IFBlock(nn.Module):
    def __init__(self, in_planes, c=64):
        super().__init__()
        self.conv0 = nn.Sequential(
            conv(in_planes, c // 2, 3, 2, 1),
            conv(c // 2, c, 3, 2, 1),
        )
        self.convblock = nn.Sequential(*(ResConv(c) for _ in range(8)))
        self.lastconv = nn.Sequential(nn.ConvTranspose2d(c, 4 * 13, 4, 2, 1), nn.PixelShuffle(2))

    def low(self, inputs, flow=None, scale=1):
        """``forward`` before its final upsampling, from inputs already downsampled by ``scale``.

        ``forward`` concatenates its inputs and then downsamples them. Bilinear resizing
        treats every channel on its own, so downsampling each input first gives the same
        values without the full-resolution concatenation.
        """
        if flow is not None:
            inputs = [
                *inputs,
                F.interpolate(flow, scale_factor=1.0 / scale, mode="bilinear", align_corners=False)
                * 1.0
                / scale,
            ]
        feat = self.conv0(torch.cat(inputs, 1))
        feat = self.convblock(feat)
        return self.lastconv(feat)

    def forward(self, x, flow=None, scale=1):
        x = F.interpolate(x, scale_factor=1.0 / scale, mode="bilinear", align_corners=False)
        if flow is not None:
            flow = (
                F.interpolate(flow, scale_factor=1.0 / scale, mode="bilinear", align_corners=False)
                * 1.0
                / scale
            )
            x = torch.cat((x, flow), 1)
        feat = self.conv0(x)
        feat = self.convblock(feat)
        tmp = self.lastconv(feat)
        tmp = F.interpolate(tmp, scale_factor=scale, mode="bilinear", align_corners=False)
        flow = tmp[:, :4] * scale
        mask = tmp[:, 4:5]
        feat = tmp[:, 5:]
        return flow, mask, feat


class IFNet(nn.Module):
    def __init__(self):
        super().__init__()
        self.block0 = IFBlock(7 + 8, c=192)
        self.block1 = IFBlock(8 + 4 + 8 + 8, c=128)
        self.block2 = IFBlock(8 + 4 + 8 + 8, c=96)
        self.block3 = IFBlock(8 + 4 + 8 + 8, c=64)
        self.block4 = IFBlock(8 + 4 + 8 + 8, c=32)
        self.encode = Head()
        # Optional per-job override set by RifeSynthesizer (None resolves via should_vectorize_rife).
        self.vectorized: bool | None = None

    def _use_vectorized(self, image: torch.Tensor, vectorized: bool | None) -> bool:
        if vectorized is not None:
            return bool(vectorized)
        if self.vectorized is not None:
            return bool(self.vectorized)
        enabled, _reason = should_vectorize_rife(
            image.device, image.shape[2], image.shape[3], dtype=image.dtype
        )
        return enabled

    @staticmethod
    def _sampler(image, flow, *, vectorized: bool = False):
        """A function that samples channels of ``image`` along ``flow``.

        Sampled in FP32, as vs-rife does: half-precision grid coordinates in [-1, 1] are
        only good to about a pixel across a 4K frame. The vectorized path reuses a cached
        ``(1, H, W, 2)`` base grid per ``(H, W, device, dtype)``; the per-plane path builds
        the sample grid from 1-D axes so no full-resolution base grid is pinned in low memory.
        """
        dtype = image.dtype
        flow_f = flow.float()
        height, width = flow_f.shape[2], flow_f.shape[3]
        if vectorized:
            base_grid = _cached_base_grid(height, width, flow_f.device, flow_f.dtype)
            half_span = _cached_flow_half_span(
                image.shape[2], image.shape[3], flow_f.device, flow_f.dtype
            )
            sample = flow_f.permute(0, 2, 3, 1) / half_span
            sample = sample + base_grid if torch.jit.is_tracing() else sample.add_(base_grid)
        else:
            across = flow_f[:, 0] / ((image.shape[3] - 1.0) / 2.0)
            across.add_(_cached_axis(flow_f.device, width, flow_f.dtype).view(1, 1, width))
            down = flow_f[:, 1] / ((image.shape[2] - 1.0) / 2.0)
            down.add_(_cached_axis(flow_f.device, height, flow_f.dtype).view(1, height, 1))
            sample = torch.stack([across, down], -1)
            del across, down

        def sampled(planes):
            return F.grid_sample(
                input=planes.float(),
                grid=sample,
                mode="bilinear",
                padding_mode="border",
                align_corners=True,
            ).to(dtype)

        return sampled

    def warp(self, image, flow, factor=None, *, vectorized: bool | None = None):
        """``image`` sampled along ``flow``; resized by ``factor`` if given."""
        use_vec = self._use_vectorized(image, vectorized)
        sampled = self._sampler(image, flow, vectorized=use_vec)
        if factor is None:
            return sampled(image)
        if use_vec:
            return _resize(sampled(image), factor)
        return torch.cat([_resize(sampled(plane), factor) for plane in image.split(1, 1)], 1)

    def forward(
        self,
        img0,
        img1,
        timestep,
        scale_list,
        f0=None,
        f1=None,
        *,
        vectorized: bool | None = None,
    ):
        """Return the frame at ``timestep`` (a scalar in (0, 1)) between img0 and img1.

        In per-plane mode (low memory), every block input is warped/resized one channel at a
        time and flow/blend updates run in place per channel. In vectorized mode, all
        channels are batched in warp, the 8-channel feature double-resize, flow update, and
        final blend, using a cached base sampling grid and broadcast timestep tensor.
        """
        use_vec = self._use_vectorized(img0, vectorized)
        owns_f0 = f0 is None
        owns_f1 = f1 is None
        if owns_f0:
            f0 = self.encode(img0[:, :3])
        if owns_f1:
            f1 = self.encode(img1[:, :3])
        blocks = [self.block0, self.block1, self.block2, self.block3, self.block4]
        height, width = img0.shape[2], img0.shape[3]
        if torch.is_tensor(timestep):
            t_scalar = timestep.to(dtype=img0.dtype, device=img0.device).reshape(1, 1, 1, 1)
        else:
            t_scalar = torch.tensor(float(timestep), dtype=img0.dtype, device=img0.device).reshape(
                1, 1, 1, 1
            )
        timesteps = [
            t_scalar.expand(1, 1, max(1, int(height / scale)), max(1, int(width / scale)))
            for scale in scale_list[: len(blocks)]
        ]
        flow = None
        mask = None
        tmp = None
        low_img0 = low_img1 = None
        previous_scale = 1
        for i, block in enumerate(blocks):
            scale = scale_list[i]
            if flow is None:
                inputs = [
                    _resize(img0[:, :3], 1.0 / scale),
                    _resize(img1[:, :3], 1.0 / scale),
                    _resize(f0, 1.0 / scale),
                    _resize(f1, 1.0 / scale),
                    timesteps[i],
                ]
                tmp = block.low(inputs, None, scale=scale)
                del inputs
                flow = _resize(tmp[:, :4], scale).mul_(scale)
            else:
                # The previous block's features, at full resolution in the original, are
                # only ever downsampled for this block.
                if use_vec:
                    feat = _resize(_resize(tmp[:, 5:], previous_scale), 1.0 / scale)
                else:
                    feat = torch.cat(
                        [
                            _resize(_resize(plane, previous_scale), 1.0 / scale)
                            for plane in tmp[:, 5:].split(1, 1)
                        ],
                        1,
                    )
                inputs = [
                    low_img0,
                    low_img1,
                    self.warp(f0, flow[:, :2], 1.0 / scale, vectorized=use_vec),
                    self.warp(f1, flow[:, 2:4], 1.0 / scale, vectorized=use_vec),
                    timesteps[i],
                    _resize(mask, 1.0 / scale),
                    feat,
                ]
                low_img0 = low_img1 = None
                tmp = block.low(inputs, flow, scale=scale)
                del inputs, feat
                if use_vec:
                    flow.add_(_resize(tmp[:, :4], scale).mul_(scale))
                else:
                    # flow + upsampled update, one plane at a time and in place.
                    for plane in range(4):
                        flow[:, plane : plane + 1].add_(
                            _resize(tmp[:, plane : plane + 1], scale).mul_(scale)
                        )
            mask = _resize(tmp[:, 4:5], scale)
            previous_scale = scale
            if i + 1 < len(blocks):
                # Before the last block the warped frames only feed the next block.
                following = 1.0 / scale_list[i + 1]
                low_img0 = self.warp(img0, flow[:, :2], following, vectorized=use_vec)[:, :3]
                low_img1 = self.warp(img1, flow[:, 2:4], following, vectorized=use_vec)[:, :3]
            else:
                tmp = None
                if owns_f0:
                    f0 = None
                if owns_f1:
                    f1 = None
        del timesteps
        # warped_img0 * mask + warped_img1 * (1 - mask).
        mask = torch.sigmoid_(mask)
        if use_vec:
            sampled0 = self._sampler(img0, flow[:, :2], vectorized=True)
            merged = sampled0(img0).mul_(mask)
            del sampled0
            inverse = 1.0 - mask
            del mask
            sampled1 = self._sampler(img1, flow[:, 2:4], vectorized=True)
            del flow
            merged.add_(sampled1(img1).mul_(inverse))
            del sampled1, inverse
            return merged
        merged = torch.empty_like(img0)
        sampled0 = self._sampler(img0, flow[:, :2], vectorized=False)
        for plane in range(merged.shape[1]):
            merged[:, plane : plane + 1].copy_(sampled0(img0[:, plane : plane + 1]).mul_(mask))
        del sampled0
        inverse = 1.0 - mask
        del mask
        sampled1 = self._sampler(img1, flow[:, 2:4], vectorized=False)
        del flow
        for plane in range(merged.shape[1]):
            merged[:, plane : plane + 1].add_(sampled1(img1[:, plane : plane + 1]).mul_(inverse))
        del sampled1, inverse
        return merged


def compile_ifnet_regional(
    model: IFNet,
    *,
    mode: str = "default",
    compile_fn: Callable[..., Any] | None = None,
) -> int:
    """Compile ``Head`` (``encode``) and ``block0..block4.low`` while keeping ``grid_sample`` eager.

    Lane 153 showed Inductor's Triton lowering of ``aten::grid_sampler_2d`` is >4x slower
    than PyTorch's native CUDA kernel at 720p; regional compilation restricts Inductor to
    the convolutional encoder and blocks while leaving ``_sampler`` and ``warp`` eager.
    """
    compiler = torch.compile if compile_fn is None else compile_fn
    model.encode.forward = compiler(model.encode.forward, mode=mode, dynamic=False)
    compiled = 1
    for name in ("block0", "block1", "block2", "block3", "block4"):
        block = getattr(model, name)
        block.low = compiler(block.low, mode=mode, dynamic=False)
        compiled += 1
    return compiled


def _resize(tensor, factor):
    return F.interpolate(tensor, scale_factor=factor, mode="bilinear", align_corners=False)


__all__ = [
    "Head",
    "IFBlock",
    "IFNet",
    "RIFE_VECTORIZED_CPU_DEFAULT",
    "RIFE_VECTORIZED_CUDA_DEFAULT",
    "RIFE_VECTORIZED_ENV",
    "RIFE_VECTORIZED_EXTRA_DTYPE_PLANES",
    "RIFE_VECTORIZED_EXTRA_FP32_PLANES",
    "RIFE_VECTORIZED_MEMORY_SAFETY_FACTOR",
    "RIFE_VECTORIZED_MIN_FREE_BYTES",
    "RIFE_VECTORIZED_MPS_DEFAULT",
    "ResConv",
    "clear_grid_cache",
    "compile_ifnet_regional",
    "conv",
    "estimate_vectorized_extra_bytes",
    "required_free_bytes_for_vectorized",
    "should_vectorize_rife",
]
