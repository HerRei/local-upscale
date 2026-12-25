"""Pure-arithmetic GroupNorm for Intel XPU.

PyTorch XPU's ``aten::native_group_norm`` SYCL kernel bundle embeds BFloat16
conversion instructions (``GNFusedForwardSmallFunctor<c10::BFloat16, ...>``)
that fail JIT compilation on Intel iGPUs without native BF16 conversion
(e.g. Arrow Lake-S ``8086:7d67``), even when the model runs in FP32.

Replacing ``nn.GroupNorm`` execution with primitive tensor arithmetic in FP32
bypasses ``aten::native_group_norm`` while matching ``F.group_norm`` numerically.
"""

from __future__ import annotations

import torch
from torch import nn


def group_norm_primitive(
    input: torch.Tensor,  # noqa: A002 - matches torch.nn.functional.group_norm
    num_groups: int,
    weight: torch.Tensor | None = None,
    bias: torch.Tensor | None = None,
    eps: float = 1e-5,
) -> torch.Tensor:
    """Compute GroupNorm using primitive tensor ops, bypassing ``aten::native_group_norm``."""
    if input.dim() < 2:
        raise ValueError(
            f"Expected input with at least 2 dimensions, got shape {tuple(input.shape)}"
        )
    n, c = input.shape[0], input.shape[1]
    if c % num_groups != 0:
        raise ValueError(f"num_channels ({c}) must be divisible by num_groups ({num_groups})")

    orig_dtype = input.dtype
    acc_dtype = torch.float32 if orig_dtype in (torch.float16, torch.bfloat16) else orig_dtype
    grouped = input.reshape(n, num_groups, -1)
    if grouped.dtype != acc_dtype:
        grouped = grouped.to(acc_dtype)
    mean = grouped.mean(dim=-1, keepdim=True)
    centered = grouped - mean
    var = centered.square().mean(dim=-1, keepdim=True)
    normalized = centered * torch.rsqrt(var + eps)
    out = normalized.reshape(input.shape)
    if weight is not None or bias is not None:
        param_shape = (1, c) + (1,) * (input.dim() - 2)
        if weight is not None:
            w = weight if weight.dtype == acc_dtype else weight.to(acc_dtype)
            out = out * w.view(param_shape)
        if bias is not None:
            b = bias if bias.dtype == acc_dtype else bias.to(acc_dtype)
            out = out + b.view(param_shape)
    if out.dtype != orig_dtype:
        out = out.to(orig_dtype)
    return out


class _XpuGroupNorm(nn.GroupNorm):
    """``nn.GroupNorm`` subclass that executes via primitive arithmetic on XPU."""

    def forward(self, input: torch.Tensor) -> torch.Tensor:  # noqa: A002 - torch's name
        if torch.onnx.is_in_onnx_export():
            return super().forward(input)
        return group_norm_primitive(input, self.num_groups, self.weight, self.bias, self.eps)


def _unwrap_module(model: object) -> nn.Module | None:
    if isinstance(model, nn.Module):
        return model
    inner = getattr(model, "model", None)
    return inner if isinstance(inner, nn.Module) else None


def configure_xpu_group_norm(model: object, *, enabled: bool) -> int:
    """Enable or disable primitive GroupNorm on every ``nn.GroupNorm`` in ``model``.

    Returns the number of ``nn.GroupNorm`` layers configured.
    """
    network = _unwrap_module(model)
    if network is None:
        return 0
    touched = 0
    for module in network.modules():
        if not isinstance(module, nn.GroupNorm):
            continue
        if enabled:
            module._xpu_group_norm = True
            if type(module) is nn.GroupNorm:
                module.__class__ = _XpuGroupNorm
        else:
            if hasattr(module, "_xpu_group_norm"):
                module._xpu_group_norm = False
            if type(module) is _XpuGroupNorm:
                module.__class__ = nn.GroupNorm
        touched += 1
    return touched
