"""Shared Triton fused normalization kernels for Linux CUDA and ROCm GPUs.

Every entry point returns ``None`` whenever Triton is unavailable, unsupported on the
active GPU (e.g. ROCm ``gfx906``, CUDA < ``sm_70``, missing C compiler), disabled by
environment variable, or given an unsupported tensor layout/dtype, so callers always
retain the stock PyTorch reference fallback.

Environment switches:
- ``LOCALSR_DISABLE_TRITON=1``: disable all Triton kernels and Inductor caches.
- ``LOCALSR_ENABLE_TRITON_KERNELS=1``: opt into custom Triton kernels on production paths
  (Phase 1 keeps production dispatch opt-in pending Phase 2 AMD/CUDA real-weight numbers).
- ``LOCALSR_DISABLE_TRITON_RMS_SILU=1``: disable fused channelwise RMSNorm(+SiLU).
- ``LOCALSR_DISABLE_TRITON_GROUP_SILU=1``: disable fused 4D/5D GroupNorm+SiLU.
- ``LOCALSR_DISABLE_TRITON_RMSNORM=1``: disable fused last-dim RMSNorm.
"""

from __future__ import annotations

import os
from functools import lru_cache

import torch

from localsr.core.triton_runtime import (
    is_triton_disabled,
    is_triton_usable_for_device,
    triton_kernels_opted_in,
)

DISABLE_TRITON_RMS_SILU_ENV = "LOCALSR_DISABLE_TRITON_RMS_SILU"
DISABLE_TRITON_GROUP_SILU_ENV = "LOCALSR_DISABLE_TRITON_GROUP_SILU"
DISABLE_TRITON_RMSNORM_ENV = "LOCALSR_DISABLE_TRITON_RMSNORM"


@lru_cache(maxsize=1)
def _load_triton_kernels():
    """Lazily define Triton JIT kernels when ``triton`` is importable."""
    try:
        import triton
        import triton.language as tl
    except ImportError:
        return None

    @triton.jit
    def _rms_norm_channel_kernel(
        x_ptr,
        gamma_ptr,
        out_ptr,
        pixels,
        channels: tl.constexpr,
        scale: tl.constexpr,
        apply_silu: tl.constexpr,
        round_norm: tl.constexpr,
        pixel_tile: tl.constexpr,
        channel_tile: tl.constexpr,
    ):
        pixel = tl.program_id(0) * pixel_tile + tl.arange(0, pixel_tile)
        channel = tl.arange(0, channel_tile)
        pos = (tl.program_id(1) * channels + channel[:, None]) * pixels + pixel[None, :]
        mask = (channel[:, None] < channels) & (pixel[None, :] < pixels)
        value = tl.load(x_ptr + pos, mask=mask, other=0.0).to(tl.float32)
        length = tl.sqrt(tl.sum(value * value, axis=0))
        length = tl.maximum(length, 1e-12)
        normed = value / length[None, :]
        if round_norm:
            normed = normed.to(out_ptr.dtype.element_ty).to(tl.float32)
        gain = tl.load(gamma_ptr + channel, mask=channel < channels, other=0.0).to(tl.float32)
        scaled = normed * scale * gain[:, None]
        if apply_silu:
            if round_norm:
                scaled = scaled.to(out_ptr.dtype.element_ty).to(tl.float32)
            out_val = scaled / (1.0 + tl.exp(-scaled))
        else:
            out_val = scaled
        tl.store(out_ptr + pos, out_val.to(out_ptr.dtype.element_ty), mask=mask)

    @triton.jit
    def _group_5d_partials_kernel(
        x_ptr,
        sums_ptr,
        squares_ptr,
        cpg,
        t_dim,
        spatial,
        groups,
        blocks: tl.constexpr,
        tile: tl.constexpr,
    ):
        btg = tl.program_id(0)
        block = tl.program_id(1)
        g = btg % groups
        bt = btg // groups
        t = bt % t_dim
        b = bt // t_dim
        c0 = g * cpg
        plane_stride = t_dim * spatial
        base_bt = (b * (groups * cpg) + c0) * plane_stride + t * spatial
        anchor = tl.load(x_ptr + base_bt).to(tl.float32)

        group_size = cpg * spatial
        offset = block * tile + tl.arange(0, tile)
        valid = offset < group_size
        lc = offset // spatial
        p = offset % spatial
        addr = base_bt + lc * plane_stride + p
        delta = tl.load(x_ptr + addr, mask=valid, other=0.0).to(tl.float32) - anchor
        delta = tl.where(valid, delta, 0.0)
        tl.store(sums_ptr + btg * blocks + block, tl.sum(delta, axis=0))
        tl.store(squares_ptr + btg * blocks + block, tl.sum(delta * delta, axis=0))

    @triton.jit
    def _group_5d_apply_kernel(
        x_ptr,
        weight_ptr,
        bias_ptr,
        sums_ptr,
        squares_ptr,
        out_ptr,
        cpg,
        t_dim,
        spatial,
        groups,
        eps: tl.constexpr,
        blocks: tl.constexpr,
        tile: tl.constexpr,
        reduction_size: tl.constexpr,
    ):
        btg = tl.program_id(0)
        block = tl.program_id(1)
        g = btg % groups
        bt = btg // groups
        t = bt % t_dim
        b = bt // t_dim
        c0 = g * cpg
        plane_stride = t_dim * spatial
        base_bt = (b * (groups * cpg) + c0) * plane_stride + t * spatial
        group_size = cpg * spatial

        parts = tl.arange(0, reduction_size)
        total = tl.load(sums_ptr + btg * blocks + parts, mask=parts < blocks, other=0.0)
        total_sq = tl.load(squares_ptr + btg * blocks + parts, mask=parts < blocks, other=0.0)
        mean = tl.sum(total, axis=0) / group_size
        var = tl.maximum(0.0, tl.sum(total_sq, axis=0) / group_size - mean * mean)
        inv_std = tl.rsqrt(var + eps)
        anchor = tl.load(x_ptr + base_bt).to(tl.float32)

        offset = block * tile + tl.arange(0, tile)
        valid = offset < group_size
        lc = offset // spatial
        p = offset % spatial
        addr = base_bt + lc * plane_stride + p
        ch = c0 + lc
        val = tl.load(x_ptr + addr, mask=valid, other=0.0).to(tl.float32)
        gain = tl.load(weight_ptr + ch, mask=valid, other=0.0).to(tl.float32)
        shift = tl.load(bias_ptr + ch, mask=valid, other=0.0).to(tl.float32)
        norm = (val - anchor - mean) * inv_std * gain + shift
        rounded = norm.to(out_ptr.dtype.element_ty).to(tl.float32)
        silu = rounded / (1.0 + tl.exp(-rounded))
        tl.store(out_ptr + addr, silu.to(out_ptr.dtype.element_ty), mask=valid)

    @triton.jit
    def _rmsnorm_lastdim_kernel(
        x_ptr,
        w_ptr,
        out_ptr,
        dim,
        eps: tl.constexpr,
        block_size: tl.constexpr,
    ):
        row = tl.program_id(0)
        cols = tl.arange(0, block_size)
        mask = cols < dim
        x_val = tl.load(x_ptr + row * dim + cols, mask=mask, other=0.0).to(tl.float32)
        w_val = tl.load(w_ptr + cols, mask=mask, other=0.0).to(tl.float32)
        inv_rms = tl.rsqrt(tl.sum(x_val * x_val, axis=0) / dim + eps)
        normed = (x_val * inv_rms).to(out_ptr.dtype.element_ty).to(tl.float32)
        tl.store(
            out_ptr + row * dim + cols, (normed * w_val).to(out_ptr.dtype.element_ty), mask=mask
        )

    return (
        triton,
        _rms_norm_channel_kernel,
        _group_5d_partials_kernel,
        _group_5d_apply_kernel,
        _rmsnorm_lastdim_kernel,
    )


def _triton_allowed(device: torch.device, disable_env: str, *, force: bool) -> bool:
    if device.type != "cuda" or torch.is_grad_enabled():
        return False
    if is_triton_disabled() or os.getenv(disable_env) == "1":
        return False
    if not force and not triton_kernels_opted_in():
        return False
    return is_triton_usable_for_device(device)


def triton_rms_silu(
    x: torch.Tensor,
    gamma: torch.Tensor,
    scale: float,
    *,
    apply_silu: bool = True,
    force: bool = False,
) -> torch.Tensor | None:
    """Fused channelwise RMSNorm (+ optional SiLU) for 4D NCHW or 5D NCTHW on CUDA/ROCm."""
    if (
        not _triton_allowed(x.device, DISABLE_TRITON_RMS_SILU_ENV, force=force)
        or x.ndim not in (4, 5)
        or x.dtype not in (torch.float32, torch.float16, torch.bfloat16)
        or not x.is_contiguous()
        or not gamma.is_contiguous()
        or gamma.dtype != x.dtype
        or gamma.device != x.device
    ):
        return None
    batch = x.shape[0]
    channels = x.shape[1]
    pixels = x.numel() // (batch * channels)
    if pixels <= 0 or gamma.numel() != channels or channels > 1024:
        return None
    loaded = _load_triton_kernels()
    if loaded is None:
        return None
    triton, kernel, _, _, _ = loaded
    out = torch.empty_like(x)
    pixel_tile = 16
    round_norm = x.dtype != torch.float32
    try:
        kernel[(triton.cdiv(pixels, pixel_tile), batch)](
            x,
            gamma,
            out,
            pixels,
            channels,
            float(scale),
            apply_silu,
            round_norm,
            pixel_tile,
            triton.next_power_of_2(channels),
            num_warps=4,
        )
    except Exception:  # noqa: BLE001
        return None
    return out


def triton_group_silu(
    x: torch.Tensor,
    weight: torch.Tensor | None,
    bias: torch.Tensor | None,
    num_groups: int,
    eps: float = 1e-6,
    *,
    force: bool = False,
) -> torch.Tensor | None:
    """Fused 4D NCHW or 5D NCTHW per-frame GroupNorm + SiLU on CUDA/ROCm.

    Operates directly on 5D ``(B, C, T, H, W)`` without intermediate ``rearrange`` copies.
    """
    if (
        not _triton_allowed(x.device, DISABLE_TRITON_GROUP_SILU_ENV, force=force)
        or x.ndim not in (4, 5)
        or x.dtype not in (torch.float32, torch.float16, torch.bfloat16)
        or not x.is_contiguous()
        or weight is None
        or bias is None
        or not weight.is_contiguous()
        or not bias.is_contiguous()
        or weight.dtype != x.dtype
        or bias.dtype != x.dtype
        or weight.device != x.device
        or bias.device != x.device
    ):
        return None
    if x.ndim == 4:
        batch, channels, height, width = x.shape
        t_dim = 1
    else:
        batch, channels, t_dim, height, width = x.shape
    if num_groups <= 0 or channels % num_groups != 0 or height <= 0 or width <= 0 or t_dim <= 0:
        return None
    if weight.numel() != channels or bias.numel() != channels:
        return None
    loaded = _load_triton_kernels()
    if loaded is None:
        return None
    triton, _, partials_kernel, apply_kernel, _ = loaded
    cpg = channels // num_groups
    spatial = height * width
    group_size = cpg * spatial
    tile = 1024
    blocks = triton.cdiv(group_size, tile)
    btg_total = batch * t_dim * num_groups
    sums = x.new_empty((btg_total * blocks,), dtype=torch.float32)
    squares = x.new_empty(sums.shape, dtype=torch.float32)
    out = torch.empty_like(x)
    grid = (btg_total, blocks)
    try:
        partials_kernel[grid](
            x, sums, squares, cpg, t_dim, spatial, num_groups, blocks, tile, num_warps=4
        )
        apply_kernel[grid](
            x,
            weight,
            bias,
            sums,
            squares,
            out,
            cpg,
            t_dim,
            spatial,
            num_groups,
            float(eps),
            blocks,
            tile,
            triton.next_power_of_2(blocks),
            num_warps=4,
        )
    except Exception:  # noqa: BLE001
        return None
    return out


def triton_rmsnorm_lastdim(
    x: torch.Tensor,
    weight: torch.Tensor,
    eps: float = 1e-6,
    *,
    force: bool = False,
) -> torch.Tensor | None:
    """Fused last-dimension RMSNorm for DiT token tensors on CUDA/ROCm."""
    if (
        not _triton_allowed(x.device, DISABLE_TRITON_RMSNORM_ENV, force=force)
        or x.ndim < 2
        or x.dtype not in (torch.float32, torch.float16, torch.bfloat16)
        or not x.is_contiguous()
        or not weight.is_contiguous()
        or weight.dtype != x.dtype
        or weight.device != x.device
    ):
        return None
    dim = x.shape[-1]
    if weight.numel() != dim or dim <= 0 or dim > 8192:
        return None
    loaded = _load_triton_kernels()
    if loaded is None:
        return None
    triton, _, _, _, kernel = loaded
    rows = x.numel() // dim
    out = torch.empty_like(x)
    block_size = triton.next_power_of_2(dim)
    num_warps = 4 if block_size <= 2048 else 8
    try:
        kernel[(rows,)](x, weight, out, dim, float(eps), block_size, num_warps=num_warps)
    except Exception:  # noqa: BLE001
        return None
    return out
