"""The official INT8 ConvRot transformer of Kandinsky ImageSR 2.0 on AMD graphics.

kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot (MIT) stores the 300 linear layers of the
visual blocks in ComfyUI's ``int8_tensorwise`` ConvRot layout: per layer the int8 codes of
``W @ H^T`` (H the normalized regular Hadamard matrix, block-diagonal in groups of 256 input
features), one FP32 scale per output row and a ``<layer>.comfy_quant`` JSON tag. Every other
tensor is the release's own BF16 or FP32 tensor. H is orthogonal, so
``x @ W^T == (x @ H) @ (W @ H^T)^T``: a layer rotates its input the same way and then multiplies.

LocalSR runs the format with its own code and PyTorch's integer GEMM, without the upstream
runtime or comfy-kitchen (NOTICE.md):

- The INT8 route (ROCm, measured on a Radeon RX 9060 XT): one Triton kernel rotates each
  activation row and quantizes it to int8 with one scale per row, ``torch._int_mm`` multiplies
  the codes with INT32 sums, and a second Triton kernel applies both scales and the bias in the
  compute dtype. It is probed once per device against the dequantized route.
- The dequantized route everywhere else, and automatically when the probe or a kernel fails:
  the layer rotates its input in the compute dtype and multiplies with ``codes * scale``
  expanded per call, like the Q8_0 layers. Same weights, same result within rounding; slower.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from functools import lru_cache
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

logger = logging.getLogger(__name__)

QUANT_SUFFIX = ".comfy_quant"
CONFIG_METADATA_KEY = "kandinsky-imagesr.transformer_config"
CONVROT_GROUP = 256
# Forces the dequantized route (A/B runs, or a device whose INT8 route misbehaves).
INT8_KERNELS_ENV = "LOCALSR_KANDINSKY_INT8_KERNELS"
_FALSY = {"0", "false", "no", "off"}
# torch._int_mm wants more than 16 rows; padded row counts stay on the GEMM's fast shapes.
_ROW_ALIGN = 32

_hadamard_cache: dict[tuple[int, str, torch.dtype], torch.Tensor] = {}
_route: dict[str, tuple[bool, str]] = {}
_route_lock = threading.Lock()


def hadamard(size: int, device: torch.device | str, dtype: torch.dtype) -> torch.Tensor:
    """The normalized regular Hadamard matrix the ConvRot converter rotated the weights with."""
    key = (size, str(device), dtype)
    cached = _hadamard_cache.get(key)
    if cached is None:
        if size < 4 or size & (size - 1) or (size.bit_length() - 1) % 2:
            raise ValueError(f"ConvRot group size must be a power of 4, got {size}")
        h4 = torch.tensor(
            [[1, 1, 1, -1], [1, 1, -1, 1], [1, -1, 1, 1], [-1, 1, 1, 1]], dtype=torch.float64
        )
        matrix = h4
        while matrix.shape[0] < size:
            matrix = torch.kron(matrix, h4)
        cached = (matrix / size**0.5).to(device=device, dtype=dtype)
        _hadamard_cache[key] = cached
    return cached


def rotate(values: torch.Tensor, group: int = CONVROT_GROUP) -> torch.Tensor:
    """``values @ H`` block by block along the last dimension, in ``values``' dtype."""
    h = hadamard(group, values.device, values.dtype)
    shape = values.shape
    return torch.matmul(values.reshape(-1, shape[-1] // group, group), h).reshape(shape)


@lru_cache(maxsize=1)
def _kernels():
    """The two Triton kernels, defined on first use (None when Triton cannot be imported)."""
    try:
        import triton
        import triton.language as tl
    except ImportError:
        return None

    @triton.jit
    def _rotate_quantize(
        x_ptr,
        h_ptr,
        codes_ptr,
        scales_ptr,
        rows,
        features,
        group: tl.constexpr,
        block_rows: tl.constexpr,
        block_out: tl.constexpr,
        block_in: tl.constexpr,
    ):
        # One program owns block_rows rows: a first sweep finds each rotated row's largest
        # magnitude, a second recomputes the rotation and stores the rounded int8 codes.
        row = tl.program_id(0) * block_rows + tl.arange(0, block_rows)
        live = row < rows
        k = tl.arange(0, block_in)
        n = tl.arange(0, block_out)
        peak = tl.zeros([block_rows], dtype=tl.float32)
        for start in range(0, features, group):
            for out0 in tl.static_range(0, group, block_out):
                acc = tl.zeros([block_rows, block_out], dtype=tl.float32)
                for in0 in tl.static_range(0, group, block_in):
                    x = tl.load(
                        x_ptr + row[:, None] * features + (start + in0 + k)[None, :],
                        mask=live[:, None],
                        other=0.0,
                    )
                    h = tl.load(h_ptr + (in0 + k)[:, None] * group + (out0 + n)[None, :])
                    acc = tl.dot(x, h, acc)
                peak = tl.maximum(peak, tl.max(tl.abs(acc), axis=1))
        peak = tl.maximum(peak, 1e-30)
        inverse = 127.0 / peak
        for start in range(0, features, group):
            for out0 in tl.static_range(0, group, block_out):
                acc = tl.zeros([block_rows, block_out], dtype=tl.float32)
                for in0 in tl.static_range(0, group, block_in):
                    x = tl.load(
                        x_ptr + row[:, None] * features + (start + in0 + k)[None, :],
                        mask=live[:, None],
                        other=0.0,
                    )
                    h = tl.load(h_ptr + (in0 + k)[:, None] * group + (out0 + n)[None, :])
                    acc = tl.dot(x, h, acc)
                scaled = tl.minimum(tl.maximum(acc * inverse[:, None], -127.0), 127.0)
                code = (scaled + tl.where(scaled >= 0, 0.5, -0.5)).to(tl.int8)
                tl.store(
                    codes_ptr + row[:, None] * features + (start + out0 + n)[None, :],
                    code,
                    mask=live[:, None],
                )
        tl.store(scales_ptr + row, peak / 127.0, mask=live)

    @triton.jit
    def _rescale(
        sums_ptr,
        row_scale_ptr,
        col_scale_ptr,
        bias_ptr,
        out_ptr,
        rows,
        cols,
        has_bias: tl.constexpr,
        block_rows: tl.constexpr,
        block_cols: tl.constexpr,
    ):
        row = tl.program_id(0) * block_rows + tl.arange(0, block_rows)
        col = tl.program_id(1) * block_cols + tl.arange(0, block_cols)
        mask = (row < rows)[:, None] & (col < cols)[None, :]
        sums = tl.load(sums_ptr + row[:, None] * cols + col[None, :], mask=mask, other=0)
        row_scale = tl.load(row_scale_ptr + row, mask=row < rows, other=0.0)
        col_scale = tl.load(col_scale_ptr + col, mask=col < cols, other=0.0)
        value = sums.to(tl.float32) * row_scale[:, None] * col_scale[None, :]
        if has_bias:
            value += tl.load(bias_ptr + col, mask=col < cols, other=0.0).to(tl.float32)[None, :]
        tl.store(
            out_ptr + row[:, None] * cols + col[None, :],
            value.to(out_ptr.dtype.element_ty),
            mask=mask,
        )

    return triton, _rotate_quantize, _rescale


def quantize_rows(x: torch.Tensor, group: int = CONVROT_GROUP) -> tuple[torch.Tensor, torch.Tensor]:
    """Triton: rotate the rows of contiguous 2-D ``x`` and quantize them, one FP32 scale each."""
    loaded = _kernels()
    if loaded is None:
        raise RuntimeError("Triton is not available")
    triton, rotate_quantize, _ = loaded
    rows, features = x.shape
    codes = torch.empty((rows, features), device=x.device, dtype=torch.int8)
    scales = torch.empty((rows,), device=x.device, dtype=torch.float32)
    # Tiles tuned on the RX 9060 XT (gfx1200) over 160 configurations: 64 rows, the whole
    # 256-wide group as outputs, 32 inputs per dot, 8 warps (0.28 ms at 4096 x 2560).
    block_rows = 64
    rotate_quantize[(triton.cdiv(rows, block_rows),)](
        x,
        hadamard(group, x.device, x.dtype),
        codes,
        scales,
        rows,
        features,
        group=group,
        block_rows=block_rows,
        block_out=group,
        block_in=32,
        num_warps=8,
        num_stages=1,
    )
    return codes, scales


def rescale(
    sums: torch.Tensor,
    row_scale: torch.Tensor,
    col_scale: torch.Tensor,
    bias: torch.Tensor | None,
    dtype: torch.dtype,
) -> torch.Tensor:
    """Triton: ``sums * row_scale * col_scale + bias`` in ``dtype``."""
    loaded = _kernels()
    if loaded is None:
        raise RuntimeError("Triton is not available")
    triton, _, rescale_kernel = loaded
    rows, cols = sums.shape
    out = torch.empty((rows, cols), device=sums.device, dtype=dtype)
    rescale_kernel[(triton.cdiv(rows, 64), triton.cdiv(cols, 128))](
        sums,
        row_scale,
        col_scale,
        row_scale if bias is None else bias,
        out,
        rows,
        cols,
        has_bias=bias is not None,
        block_rows=64,
        block_cols=128,
        # Within 5 % of the memory-bandwidth floor on the RX 9060 XT at 4096 x 2560.
        num_warps=8,
    )
    return out


def int8_linear(
    x: torch.Tensor,
    codes: torch.Tensor,
    scale: torch.Tensor,
    bias: torch.Tensor | None,
    dtype: torch.dtype,
    group: int = CONVROT_GROUP,
) -> torch.Tensor:
    """The INT8 route: ``x @ W^T + b`` from int8 activations, ``torch._int_mm`` and rescaling."""
    out_features, in_features = codes.shape
    rows = x.reshape(-1, in_features).to(dtype).contiguous()
    count = rows.shape[0]
    pad = (-count) % _ROW_ALIGN
    if pad:
        rows = F.pad(rows, (0, 0, 0, pad))
    activation, row_scale = quantize_rows(rows, group)
    # A transposed view: hipBLASLt reads the row-major [N, K] codes as column-major [K, N],
    # which measured 3-4x faster on gfx1200 than a contiguous [K, N] copy.
    sums = torch._int_mm(activation, codes.t())
    out = rescale(sums, row_scale, scale, bias, dtype)
    return out[:count].reshape(*x.shape[:-1], out_features)


def _kernels_wanted() -> bool:
    return os.environ.get(INT8_KERNELS_ENV, "").strip().lower() not in _FALSY


def _probe(device: torch.device) -> tuple[bool, str]:
    if device.type != "cuda":
        return False, f"no INT8 kernels on {device.type}"
    if not getattr(torch.version, "hip", None):
        # Measured on AMD only; NVIDIA keeps the dequantized route until it is measured there.
        return False, "INT8 kernels are measured on AMD ROCm only"
    if not hasattr(torch, "_int_mm"):
        return False, "this PyTorch has no integer GEMM"
    from localsr.core.triton_runtime import is_triton_usable_for_device

    if not is_triton_usable_for_device(device):
        return False, "Triton is not usable on this GPU"
    try:
        generator = torch.Generator().manual_seed(0)
        lhs = torch.randint(-127, 128, (64, 512), dtype=torch.int8, generator=generator)
        rhs = torch.randint(-127, 128, (64, 512), dtype=torch.int8, generator=generator)
        exact = torch._int_mm(lhs.to(device), rhs.to(device).t()).cpu()
        if not torch.equal(exact, lhs.int() @ rhs.int().t()):
            return False, "the integer GEMM returned wrong sums"
        x = torch.randn((40, 512), generator=generator).to(device, torch.bfloat16)
        codes = torch.randint(-127, 128, (64, 512), dtype=torch.int8, generator=generator)
        scale = (torch.rand((64,), generator=generator) * 0.01 + 1e-3).to(device)
        bias = torch.randn((64,), generator=generator).to(device, torch.bfloat16)
        codes = codes.to(device)
        fast = int8_linear(x, codes, scale, bias, torch.bfloat16).float()
        reference = F.linear(rotate(x.float()), codes.float() * scale[:, None], bias.float())
        error = (fast - reference).norm() / reference.norm().clamp_min(1e-12)
        if not bool(torch.isfinite(fast).all()) or float(error) > 0.03:
            return False, f"the INT8 kernels missed the reference ({float(error):.3g})"
    except Exception as error:  # noqa: BLE001 - any compiler or driver failure means: fall back
        return False, f"the INT8 kernels failed ({type(error).__name__}: {error})"
    return True, "INT8 kernels"


def int8_route(device: torch.device) -> tuple[bool, str]:
    """Whether ``device`` runs the INT8 route, and why (probed once per device)."""
    if not _kernels_wanted():
        return False, f"{INT8_KERNELS_ENV}=0"
    key = str(device)
    with _route_lock:
        if key not in _route:
            _route[key] = _probe(device)
            ok, reason = _route[key]
            log = logger.info if ok else logger.warning
            log(
                "Kandinsky ImageSR INT8 on %s: %s", key, reason if ok else f"dequantized ({reason})"
            )
        return _route[key]


def _disable_route(device: torch.device, error: BaseException) -> None:
    with _route_lock:
        _route[str(device)] = (False, f"the INT8 kernels failed ({type(error).__name__}: {error})")
    logger.warning("Kandinsky ImageSR INT8 switched to the dequantized route: %s", error)


class Int8ConvRotLinear(nn.Module):
    """A linear layer holding INT8 ConvRot codes, one FP32 scale per output row and a bias."""

    def __init__(self, in_features: int, out_features: int, group: int = CONVROT_GROUP) -> None:
        super().__init__()
        if in_features % group:
            raise ValueError(f"ConvRot group {group} does not divide {in_features} features")
        self.in_features = in_features
        self.out_features = out_features
        self.group = group
        self.register_buffer(
            "qweight", torch.empty(out_features, in_features, dtype=torch.int8, device="meta")
        )
        self.register_buffer(
            "weight_scale", torch.empty(out_features, dtype=torch.float32, device="meta")
        )
        self.register_parameter("bias", None)

    def extra_repr(self) -> str:
        return (
            f"in_features={self.in_features}, out_features={self.out_features}, "
            f"bias={self.bias is not None}, group={self.group}"
        )

    def dequantized(self, dtype: torch.dtype) -> torch.Tensor:
        """The rotated-basis weight ``codes * scale`` in ``dtype`` (expanded per call)."""
        out = torch.empty(
            (self.out_features, self.in_features), dtype=dtype, device=self.qweight.device
        )
        torch.mul(self.qweight, self.weight_scale.unsqueeze(1), out=out)
        return out

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        dtype = x.dtype
        if x.device.type == "cuda" and torch.is_autocast_enabled("cuda"):
            dtype = torch.get_autocast_dtype("cuda")
        if dtype in (torch.bfloat16, torch.float16) and int8_route(x.device)[0]:
            try:
                with torch.autocast(x.device.type, enabled=False):
                    return int8_linear(
                        x, self.qweight, self.weight_scale, self.bias, dtype, self.group
                    )
            except torch.OutOfMemoryError:
                raise
            except Exception as error:  # noqa: BLE001 - a kernel that fails here falls back
                _disable_route(x.device, error)
        with torch.autocast(x.device.type, enabled=False):
            bias = None if self.bias is None else self.bias.to(dtype)
            return F.linear(rotate(x.to(dtype), self.group), self.dequantized(dtype), bias)


def read_layer_tag(raw: torch.Tensor, layer: str) -> int:
    """The ConvRot group of a ``.comfy_quant`` tag; refuses every other quantization."""
    if raw.dtype != torch.uint8 or raw.ndim != 1 or raw.numel() > 4096:
        raise ValueError(f"The INT8 tag of {layer!r} is not a ConvRot tag.")
    try:
        config = json.loads(bytes(raw.tolist()).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as error:
        raise ValueError(f"The INT8 tag of {layer!r} is not a ConvRot tag.") from error
    group = config.get("convrot_groupsize", CONVROT_GROUP) if isinstance(config, dict) else None
    if (
        not isinstance(config, dict)
        or config.get("format") != "int8_tensorwise"
        or config.get("convrot") is not True
        or type(group) is not int
        or group < 4
        or group & (group - 1)
        or (group.bit_length() - 1) % 2
    ):
        raise ValueError(f"Layer {layer!r} uses an unsupported quantization: {config}.")
    return group


def config_matches(metadata: dict[str, str] | None, expected: dict) -> bool:
    """Whether the file's stored transformer configuration names the pinned architecture."""
    raw = (metadata or {}).get(CONFIG_METADATA_KEY)
    if raw is None:
        return False
    try:
        stored = json.loads(raw)
    except ValueError:
        return False
    return all(stored.get(key) == value for key, value in expected.items())


def read_metadata(path: str | Path) -> dict[str, str]:
    """The ``__metadata__`` strings of a Safetensors file (empty when it has none)."""
    with open(path, "rb") as fh:
        raw = fh.read(8)
        if len(raw) != 8:
            raise ValueError(f"{Path(path).name} is not a Safetensors file.")
        size = int.from_bytes(raw, "little")
        if size <= 0 or size > 100 * 1024 * 1024:
            raise ValueError(f"{Path(path).name} is not a Safetensors file.")
        try:
            header = json.loads(fh.read(size).decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as error:
            raise ValueError(f"{Path(path).name} is not a Safetensors file.") from error
    metadata = header.get("__metadata__") if isinstance(header, dict) else None
    return {str(k): str(v) for k, v in metadata.items()} if isinstance(metadata, dict) else {}


def is_int8_convrot_file(path: str | Path) -> bool:
    """An INT8 ConvRot transformer is the Safetensors file of a quantized bundle."""
    return Path(path).suffix.lower() == ".safetensors"
