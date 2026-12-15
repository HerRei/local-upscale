"""Benchmark wrappers around the shared Triton kernels in ``localsr.core.triton_kernels``."""

from __future__ import annotations

import torch

from localsr.core.triton_kernels import (
    triton_group_silu as _triton_group_silu,
)
from localsr.core.triton_kernels import (
    triton_rms_silu as _triton_rms_silu,
)
from localsr.core.triton_kernels import (
    triton_rmsnorm_lastdim as _triton_rmsnorm_lastdim,
)


def triton_rms_silu(
    x: torch.Tensor, gamma: torch.Tensor, scale: float, *, apply_silu: bool = True
) -> torch.Tensor | None:
    return _triton_rms_silu(x, gamma, scale, apply_silu=apply_silu, force=True)


def triton_group_silu(
    x: torch.Tensor,
    weight: torch.Tensor | None,
    bias: torch.Tensor | None,
    groups: int,
    eps: float = 1e-6,
) -> torch.Tensor | None:
    return _triton_group_silu(x, weight, bias, groups, eps, force=True)


def triton_rmsnorm_lastdim(
    x: torch.Tensor, weight: torch.Tensor, eps: float = 1e-6
) -> torch.Tensor | None:
    return _triton_rmsnorm_lastdim(x, weight, eps, force=True)
