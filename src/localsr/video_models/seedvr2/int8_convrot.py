"""INT8 ConvRot linears for ComfyUI's SeedVR2 INT8 checkpoints.

Comfy-Org/SeedVR2 (Apache-2.0) ships ``seedvr2_3b_int8_convrot.safetensors``:
each eligible DiT linear stores int8 codes of ``W @ H^T`` (H a block-diagonal
regular Hadamard matrix of 256 x 256 blocks), one FP32 scale per output row and
a ``<layer>.comfy_quant`` JSON tag. Since H is orthogonal and symmetric,
``x @ W^T == (x @ H) @ (W @ H^T)^T``, so the layer can quantize the rotated
activation per row and multiply int8 by int8.

With an explicit opt-in, NVIDIA GPUs from Turing (sm_75) on run that product with ``torch._int_mm``
after a probe on the selected device. Every other device, and a failed probe,
dequantizes the weight for an ordinary linear in the activation's dtype.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path

import torch
import torch.nn.functional as F
from torch import nn

QUANT_SUFFIX = ".comfy_quant"
INT8_MM_ENV = "LSR_SEEDVR2_INT8_MM"
INT8_3B_FILENAME = "seedvr2_3b_old_int8_convrot.safetensors"
# ComfyUI's checkpoints also embed text conditioning, which LocalSR loads itself.
_UNUSED_KEYS = ("positive_conditioning", "negative_conditioning")
# Keep each FP32 product chunk near 128 MiB: the INT32 result and its FP32
# rescale are the largest temporaries of the INT8 route.
_CHUNK_BYTES = 128 * 2**20
# Rows are scaled to at most this magnitude before the FP16 rotation, so a
# 256-wide Hadamard block (entries +-1/16) stays within 16 * 2048 = 32768.
_ROTATION_RANGE = 2048.0

_hadamard_cache: dict[tuple[int, str, torch.dtype], torch.Tensor] = {}
_int8_mm_probe: dict[str, bool] = {}


def hadamard(size: int, device: torch.device | str, dtype: torch.dtype) -> torch.Tensor:
    """The normalized regular Hadamard matrix ComfyUI's converter rotates with."""
    key = (size, str(device), dtype)
    if key not in _hadamard_cache:
        if size < 4 or size & (size - 1) or (size.bit_length() - 1) % 2:
            raise ValueError(f"ConvRot group size must be a power of 4, got {size}")
        h4 = torch.tensor(
            [[1, 1, 1, -1], [1, 1, -1, 1], [1, -1, 1, 1], [-1, 1, 1, 1]], dtype=torch.float64
        )
        matrix = h4
        while matrix.shape[0] < size:
            matrix = torch.kron(matrix, h4)
        _hadamard_cache[key] = (matrix / size**0.5).to(device=device, dtype=dtype)
    return _hadamard_cache[key]


def _rotate(values: torch.Tensor, h: torch.Tensor) -> torch.Tensor:
    """Apply the block-diagonal rotation to the last dimension (``values @ H``)."""
    group = h.shape[0]
    return torch.matmul(values.reshape(-1, values.shape[-1] // group, group), h).reshape(
        values.shape
    )


def int8_mm_eligible(device: torch.device) -> bool:
    """Whether the INT8 GEMM route may be probed for this device."""
    if os.getenv(INT8_MM_ENV) != "1" or device.type != "cuda" or not hasattr(torch, "_int_mm"):
        return False
    if torch.version.hip is not None:
        # This kernel contract is scoped to NVIDIA CUDA.
        return False
    try:
        return torch.cuda.get_device_capability(device) >= (7, 5)
    except (RuntimeError, AssertionError):
        return False


def int8_mm_available(device: torch.device) -> bool:
    """Eligible and verified: one small ``torch._int_mm`` in the layer's layout."""
    if not int8_mm_eligible(device):
        return False
    key = str(device)
    if key not in _int8_mm_probe:
        try:
            generator = torch.Generator().manual_seed(0)
            lhs = torch.randint(-127, 128, (32, 64), dtype=torch.int8, generator=generator)
            weight = torch.randint(-127, 128, (64, 64), dtype=torch.int8, generator=generator)
            expected = lhs.int() @ weight.int().t()
            actual = torch._int_mm(lhs.to(device), weight.to(device).t())
            _int8_mm_probe[key] = bool(torch.equal(actual.cpu(), expected))
        except (RuntimeError, NotImplementedError):
            _int8_mm_probe[key] = False
    return _int8_mm_probe[key]


def _output_dtype(x: torch.Tensor) -> torch.dtype:
    if x.device.type == "cuda" and torch.is_autocast_enabled("cuda"):
        return torch.get_autocast_dtype("cuda")
    return x.dtype


def int8_convrot_linear(
    x: torch.Tensor,
    weight: torch.Tensor,
    weight_scale: torch.Tensor,
    bias: torch.Tensor | None,
    group_size: int,
    out_dtype: torch.dtype,
) -> torch.Tensor:
    """``x @ W^T + b`` with per-row INT8 activations and ``torch._int_mm``."""
    in_features, out_features = x.shape[-1], weight.shape[0]
    rows = x.reshape(-1, in_features)
    h = hadamard(group_size, x.device, torch.float16)
    # A transposed view: cuBLASLt reads the row-major [N, K] codes as [K, N].
    weight_t = weight.t()
    column_scale = weight_scale.reshape(1, -1).float()
    out = torch.empty((rows.shape[0], out_features), device=x.device, dtype=out_dtype)
    step = max(32, _CHUNK_BYTES // (4 * max(out_features, in_features)) // 32 * 32)
    for start in range(0, rows.shape[0], step):
        chunk = rows[start : start + step]
        count = chunk.shape[0]
        peak = chunk.abs().amax(dim=1, keepdim=True).float().clamp_min_(1e-30)
        rotated = _rotate((chunk.float() * (_ROTATION_RANGE / peak)).to(torch.float16), h)
        rotated_peak = rotated.abs().amax(dim=1, keepdim=True).float().clamp_min_(1e-30)
        codes = (rotated.float() * (127.0 / rotated_peak)).round_().clamp_(-127, 127)
        codes = codes.to(torch.int8)
        if count % 32:
            # cuBLASLt needs more than 16 rows; Turing also rejects ragged row counts.
            codes = F.pad(codes, (0, 0, 0, 32 - count % 32))
        product = torch._int_mm(codes, weight_t)[:count].float()
        row_scale = peak * rotated_peak / (_ROTATION_RANGE * 127.0)
        product.mul_(row_scale).mul_(column_scale)
        if bias is not None:
            product.add_(bias.float())
        out[start : start + count] = product
    return out.reshape(*x.shape[:-1], out_features)


class Int8ConvRotLinear(nn.Module):
    """Drop-in for ``nn.Linear`` holding ComfyUI INT8 ConvRot weights."""

    def __init__(self, in_features: int, out_features: int, bias: bool, group_size: int) -> None:
        super().__init__()
        if group_size < 4 or group_size & (group_size - 1) or (group_size.bit_length() - 1) % 2:
            raise ValueError(f"ConvRot group size must be a power of 4, got {group_size}")
        if in_features % group_size:
            raise ValueError(
                f"ConvRot group size {group_size} does not divide {in_features} features"
            )
        self.in_features = in_features
        self.out_features = out_features
        self.group_size = group_size
        self.weight = nn.Parameter(
            torch.empty((out_features, in_features), dtype=torch.int8), requires_grad=False
        )
        self.register_buffer("weight_scale", torch.empty((out_features, 1), dtype=torch.float32))
        self.bias = nn.Parameter(torch.empty(out_features)) if bias else None

    def extra_repr(self) -> str:
        return (
            f"in_features={self.in_features}, out_features={self.out_features}, "
            f"bias={self.bias is not None}, group_size={self.group_size}"
        )

    def dequantize(self, dtype: torch.dtype) -> torch.Tensor:
        """The original-basis weight ``(q * scale) @ H`` in ``dtype``."""
        with torch.autocast(self.weight.device.type, enabled=False):
            rotated = self.weight.float() * self.weight_scale.float()
            h = hadamard(self.group_size, rotated.device, torch.float32)
            return _rotate(rotated, h).to(dtype)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out_dtype = _output_dtype(x)
        if x.device.type == "cuda" and int8_mm_available(x.device):
            # BF16 autocast would round the FP16 rotation before quantization.
            with torch.autocast("cuda", enabled=False):
                try:
                    return int8_convrot_linear(
                        x, self.weight, self.weight_scale, self.bias, self.group_size, out_dtype
                    )
                except torch.OutOfMemoryError:
                    raise
                except (RuntimeError, NotImplementedError):
                    # A small GEMM probe cannot prove every production shape.
                    _int8_mm_probe[str(x.device)] = False
        bias = None if self.bias is None else self.bias.to(out_dtype)
        return F.linear(x.to(out_dtype), self.dequantize(out_dtype), bias)


def fp32_checkpoint_bytes(checkpoint: Path) -> int:
    """Account for dense FP16 tensors that widen alongside packed INT8 codes."""
    from safetensors import safe_open

    size = checkpoint.stat().st_size
    with safe_open(str(checkpoint), framework="pt", device="cpu") as header:
        for key in header.keys():
            tensor = header.get_slice(key)
            if tensor.get_dtype() in ("F16", "BF16"):
                size += 2 * math.prod(tensor.get_shape())
    return size


def is_int8_convrot_state(state: dict) -> bool:
    return any(key.endswith(QUANT_SUFFIX) for key in state)


def prepare_int8_convrot(model: nn.Module, state: dict) -> int:
    """Swap the tagged linears for INT8 layers and drop the tags from ``state``.

    Raises ValueError for any quantization format other than INT8 ConvRot, so
    an unknown checkpoint fails at load instead of computing with raw codes.
    """
    for key in _UNUSED_KEYS:
        state.pop(key, None)
    tags = [key for key in state if key.endswith(QUANT_SUFFIX)]
    for key in tags:
        prefix = key[: -len(QUANT_SUFFIX)]
        config = json.loads(bytes(state.pop(key).tolist()).decode("utf-8"))
        if config.get("format") != "int8_tensorwise" or not config.get("convrot"):
            raise ValueError(
                f"Unsupported SeedVR2 quantization for {prefix}: {config}. "
                "Only ComfyUI INT8 ConvRot checkpoints are supported."
            )
        weight = state.get(f"{prefix}.weight")
        scale = state.get(f"{prefix}.weight_scale")
        if weight is None or weight.dtype != torch.int8 or scale is None:
            raise ValueError(f"INT8 ConvRot layer {prefix} lacks int8 weight or weight_scale")
        parent_name, _, child = prefix.rpartition(".")
        parent = model.get_submodule(parent_name) if parent_name else model
        linear = getattr(parent, child)
        if not isinstance(linear, nn.Linear) or tuple(weight.shape) != (
            linear.out_features,
            linear.in_features,
        ):
            raise ValueError(f"INT8 ConvRot layer {prefix} does not match the model's linear")
        if scale.numel() != linear.out_features:
            raise ValueError(f"INT8 ConvRot layer {prefix} needs one scale per output row")
        group = int(config.get("convrot_groupsize", 256))
        # Allocate on the linear's device: the vendored loader builds on meta.
        with torch.device(linear.weight.device):
            replacement = Int8ConvRotLinear(
                linear.in_features, linear.out_features, linear.bias is not None, group
            )
        setattr(parent, child, replacement)
        state[f"{prefix}.weight_scale"] = scale.float().reshape(-1, 1)
    return len(tags)
