"""Host-RAM-safe pread streaming safetensors reader and in-process Q8_0-style quantisation.

Never uses ``from_pretrained`` or ``safetensors.safe_open`` (mmap) on multi-GB checkpoints:
parsing the JSON header directly and reading each tensor into ONE reused buffer via
``os.preadv`` (followed by ``posix_fadvise(POSIX_FADV_DONTNEED)`` where the OS provides it)
keeps host anon memory bounded to a single tensor at a time.
"""

from __future__ import annotations

import json
import os
import struct
from collections.abc import Mapping
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

# Q8_0-style symmetric per-32-weight block quantisation with FP16 scales.
Q8_BLOCK = 32
DEFAULT_QUANT_CHUNK_ROWS = 2048
METAL_Q8_ENV = "LOCALSR_KANDINSKY_METAL_Q8"
_METAL_Q8_MODES = frozenset({"fused", "expand", "off"})

# Runtime-compiled Metal shaders for Q8Linear on Apple Silicon MPS:
# - expand_q8_vec4: bit-exact BF16 weight expansion (4 int8 weights per thread, 0.0 max error).
# - fused_q8_gemm_f16_{64x64,32x64}: fused Q8 dequantize + simdgroup_half8x8 GEMM with FP32
#   accumulation (no temporary BF16 weight allocation; 1.4-2.2x faster than PyTorch MPS).
_METAL_Q8_SOURCE = r"""
#include <metal_stdlib>
#include <metal_simdgroup_matrix>
using namespace metal;

kernel void expand_q8_vec4(device const char4* q [[buffer(0)]],
                           device const half* d [[buffer(1)]],
                           device bfloat4* out [[buffer(2)]],
                           uint i [[thread_position_in_grid]]) {
    float s = float(d[i >> 3]);
    out[i] = bfloat4(float4(q[i]) * s);
}

kernel void fused_q8_gemm_f16_64x64(
    device const bfloat* X [[buffer(0)]],
    device const char*   Q [[buffer(1)]],
    device const half*   S [[buffer(2)]],
    device bfloat*       Y [[buffer(3)]],
    device const uint*   dims [[buffer(4)]],
    device const bfloat* bias [[buffer(5)]],
    uint2 tgid [[threadgroup_position_in_grid]],
    uint  tid  [[thread_index_in_threadgroup]],
    uint  sgid [[simdgroup_index_in_threadgroup]],
    uint  lane [[thread_index_in_simdgroup]]
) {
    const uint M = dims[0];
    const uint N = dims[1];
    const uint K = dims[2];
    const uint has_bias = dims[3];
    const uint K_blocks = K >> 5;

    const uint m0 = tgid.y * 64;
    const uint n0 = tgid.x * 64;

    constexpr uint STRIDE = 40;
    threadgroup half As[64 * STRIDE];
    threadgroup half Bs[64 * STRIDE];

    simdgroup_float8x8 acc[4][4];
    #pragma unroll
    for (uint i = 0; i < 4; ++i)
        #pragma unroll
        for (uint j = 0; j < 4; ++j)
            acc[i][j] = make_filled_simdgroup_matrix<float, 8, 8>(0.0f);

    const uint sg_m = (sgid >> 1) * 32;
    const uint sg_n = (sgid & 1) * 32;
    const uint load_row = tid >> 1;
    const uint load_k0  = (tid & 1) * 16;

    for (uint bk = 0; bk < K_blocks; ++bk) {
        const uint k0 = bk << 5;
        const uint gm = m0 + load_row;
        threadgroup half4* aptr = (threadgroup half4*)(As + load_row * STRIDE + load_k0);
        if (gm < M) {
            device const bfloat4* xptr = (device const bfloat4*)(X + gm * K + k0 + load_k0);
            #pragma unroll
            for (uint v = 0; v < 4; ++v) aptr[v] = half4(float4(xptr[v]));
        } else {
            #pragma unroll
            for (uint v = 0; v < 4; ++v) aptr[v] = half4(0.0h);
        }

        const uint gn = n0 + load_row;
        threadgroup half4* bptr = (threadgroup half4*)(Bs + load_row * STRIDE + load_k0);
        if (gn < N) {
            half sc = S[gn * K_blocks + bk];
            device const char4* qptr = (device const char4*)(Q + gn * K + k0 + load_k0);
            #pragma unroll
            for (uint v = 0; v < 4; ++v) bptr[v] = half4(qptr[v]) * sc;
        } else {
            #pragma unroll
            for (uint v = 0; v < 4; ++v) bptr[v] = half4(0.0h);
        }

        threadgroup_barrier(mem_flags::mem_threadgroup);

        #pragma unroll
        for (uint ks = 0; ks < 32; ks += 8) {
            simdgroup_half8x8 a_frag[4];
            simdgroup_half8x8 b_frag[4];
            #pragma unroll
            for (uint i = 0; i < 4; ++i)
                simdgroup_load(a_frag[i], As + (sg_m + i * 8) * STRIDE + ks, STRIDE);
            #pragma unroll
            for (uint j = 0; j < 4; ++j)
                simdgroup_load(b_frag[j], Bs + (sg_n + j * 8) * STRIDE + ks, STRIDE, ulong2(0, 0), true);
            #pragma unroll
            for (uint i = 0; i < 4; ++i)
                #pragma unroll
                for (uint j = 0; j < 4; ++j)
                    simdgroup_multiply_accumulate(acc[i][j], a_frag[i], b_frag[j], acc[i][j]);
        }

        threadgroup_barrier(mem_flags::mem_threadgroup);
    }

    threadgroup float* stage_all = (threadgroup float*)As;
    for (uint i = 0; i < 4; ++i) {
        threadgroup float* stage = stage_all + sgid * 8 * 32;
        #pragma unroll
        for (uint j = 0; j < 4; ++j)
            simdgroup_store(acc[i][j], stage + j * 8, 32);
        const uint row_in_8 = lane >> 2;
        const uint col_in_32 = (lane & 3) * 8;
        const uint gm = m0 + sg_m + i * 8 + row_in_8;
        if (gm < M) {
            const uint gn_base = n0 + sg_n + col_in_32;
            #pragma unroll
            for (uint c = 0; c < 8; ++c) {
                uint gn = gn_base + c;
                if (gn < N) {
                    float val = stage[row_in_8 * 32 + col_in_32 + c];
                    if (has_bias) val += float(bias[gn]);
                    Y[gm * N + gn] = bfloat(val);
                }
            }
        }
    }
}

kernel void fused_q8_gemm_f16_32x64(
    device const bfloat* X [[buffer(0)]],
    device const char*   Q [[buffer(1)]],
    device const half*   S [[buffer(2)]],
    device bfloat*       Y [[buffer(3)]],
    device const uint*   dims [[buffer(4)]],
    device const bfloat* bias [[buffer(5)]],
    uint2 tgid [[threadgroup_position_in_grid]],
    uint  tid  [[thread_index_in_threadgroup]],
    uint  sgid [[simdgroup_index_in_threadgroup]],
    uint  lane [[thread_index_in_simdgroup]]
) {
    const uint M = dims[0];
    const uint N = dims[1];
    const uint K = dims[2];
    const uint has_bias = dims[3];
    const uint K_blocks = K >> 5;

    const uint m0 = tgid.y * 32;
    const uint n0 = tgid.x * 64;

    constexpr uint STRIDE = 40;
    threadgroup half As[32 * STRIDE];
    threadgroup half Bs[64 * STRIDE];

    simdgroup_float8x8 acc[2][4];
    #pragma unroll
    for (uint i = 0; i < 2; ++i)
        #pragma unroll
        for (uint j = 0; j < 4; ++j)
            acc[i][j] = make_filled_simdgroup_matrix<float, 8, 8>(0.0f);

    const uint sg_m = (sgid >> 1) * 16;
    const uint sg_n = (sgid & 1) * 32;
    const uint load_row_a = tid >> 2;
    const uint load_k0_a  = (tid & 3) * 8;
    const uint load_row_b = tid >> 1;
    const uint load_k0_b  = (tid & 1) * 16;

    for (uint bk = 0; bk < K_blocks; ++bk) {
        const uint k0 = bk << 5;
        const uint gm = m0 + load_row_a;
        threadgroup half4* aptr = (threadgroup half4*)(As + load_row_a * STRIDE + load_k0_a);
        if (gm < M) {
            device const bfloat4* xptr = (device const bfloat4*)(X + gm * K + k0 + load_k0_a);
            aptr[0] = half4(float4(xptr[0]));
            aptr[1] = half4(float4(xptr[1]));
        } else {
            aptr[0] = half4(0.0h);
            aptr[1] = half4(0.0h);
        }

        const uint gn = n0 + load_row_b;
        threadgroup half4* bptr = (threadgroup half4*)(Bs + load_row_b * STRIDE + load_k0_b);
        if (gn < N) {
            half sc = S[gn * K_blocks + bk];
            device const char4* qptr = (device const char4*)(Q + gn * K + k0 + load_k0_b);
            #pragma unroll
            for (uint v = 0; v < 4; ++v) bptr[v] = half4(qptr[v]) * sc;
        } else {
            #pragma unroll
            for (uint v = 0; v < 4; ++v) bptr[v] = half4(0.0h);
        }

        threadgroup_barrier(mem_flags::mem_threadgroup);

        #pragma unroll
        for (uint ks = 0; ks < 32; ks += 8) {
            simdgroup_half8x8 a_frag[2];
            simdgroup_half8x8 b_frag[4];
            #pragma unroll
            for (uint i = 0; i < 2; ++i)
                simdgroup_load(a_frag[i], As + (sg_m + i * 8) * STRIDE + ks, STRIDE);
            #pragma unroll
            for (uint j = 0; j < 4; ++j)
                simdgroup_load(b_frag[j], Bs + (sg_n + j * 8) * STRIDE + ks, STRIDE, ulong2(0, 0), true);
            #pragma unroll
            for (uint i = 0; i < 2; ++i)
                #pragma unroll
                for (uint j = 0; j < 4; ++j)
                    simdgroup_multiply_accumulate(acc[i][j], a_frag[i], b_frag[j], acc[i][j]);
        }

        threadgroup_barrier(mem_flags::mem_threadgroup);
    }

    threadgroup float* stage_all = (threadgroup float*)Bs;
    for (uint i = 0; i < 2; ++i) {
        threadgroup float* stage = stage_all + sgid * 8 * 32;
        #pragma unroll
        for (uint j = 0; j < 4; ++j)
            simdgroup_store(acc[i][j], stage + j * 8, 32);
        const uint row_in_8 = lane >> 2;
        const uint col_in_32 = (lane & 3) * 8;
        const uint gm = m0 + sg_m + i * 8 + row_in_8;
        if (gm < M) {
            const uint gn_base = n0 + sg_n + col_in_32;
            #pragma unroll
            for (uint c = 0; c < 8; ++c) {
                uint gn = gn_base + c;
                if (gn < N) {
                    float val = stage[row_in_8 * 32 + col_in_32 + c];
                    if (has_bias) val += float(bias[gn]);
                    Y[gm * N + gn] = bfloat(val);
                }
            }
        }
    }
}
"""

_METAL_Q8_LIB: object | None = None
_METAL_Q8_FAILED = False
_METAL_DUMMY_BIAS: torch.Tensor | None = None
_METAL_DIMS_CACHE: dict[tuple[int, int, int, int, torch.device], torch.Tensor] = {}


def metal_q8_mode(env: Mapping[str, str] | None = None) -> str:
    """Select MPS Q8Linear kernel mode via ``LOCALSR_KANDINSKY_METAL_Q8`` (fused|expand|off)."""
    source = os.environ if env is None else env
    raw = source.get(METAL_Q8_ENV, "fused").strip().lower()
    if raw in _METAL_Q8_MODES:
        return raw
    if raw in {"0", "false", "no", "disabled"}:
        return "off"
    return "fused"


def _get_metal_q8_lib() -> object | None:
    global _METAL_Q8_LIB, _METAL_Q8_FAILED
    if _METAL_Q8_LIB is not None:
        return _METAL_Q8_LIB
    if _METAL_Q8_FAILED:
        return None
    compile_shader = getattr(getattr(torch, "mps", None), "compile_shader", None)
    if compile_shader is None:
        _METAL_Q8_FAILED = True
        return None
    try:
        _METAL_Q8_LIB = compile_shader(_METAL_Q8_SOURCE)
    except (RuntimeError, OSError):
        _METAL_Q8_FAILED = True
        return None
    return _METAL_Q8_LIB


def _get_metal_dummy_bias(device: torch.device) -> torch.Tensor:
    global _METAL_DUMMY_BIAS
    if _METAL_DUMMY_BIAS is None or _METAL_DUMMY_BIAS.device != device:
        _METAL_DUMMY_BIAS = torch.empty(1, dtype=torch.bfloat16, device=device)
    return _METAL_DUMMY_BIAS


def _get_metal_dims(m: int, n: int, k: int, has_bias: int, device: torch.device) -> torch.Tensor:
    key = (m, n, k, has_bias, device)
    dims = _METAL_DIMS_CACHE.get(key)
    if dims is None:
        if len(_METAL_DIMS_CACHE) >= 64:
            _METAL_DIMS_CACHE.clear()
        dims = torch.tensor([m, n, k, has_bias], dtype=torch.int32, device=device)
        _METAL_DIMS_CACHE[key] = dims
    return dims


# Safetensors dtype tags -> (torch.dtype, element_size, raw_frombuffer_dtype).
# torch.frombuffer supports bfloat16 directly in modern PyTorch, and we view from uint16
# if a build does not.
_SAFETENSORS_DTYPES: dict[str, tuple[torch.dtype, int]] = {
    "F64": (torch.float64, 8),
    "F32": (torch.float32, 4),
    "F16": (torch.float16, 2),
    "BF16": (torch.bfloat16, 2),
    "I64": (torch.int64, 8),
    "I32": (torch.int32, 4),
    "I16": (torch.int16, 2),
    "I8": (torch.int8, 1),
    "U8": (torch.uint8, 1),
    "BOOL": (torch.bool, 1),
}

FP32_QKNORM_ENV = "LOCALSR_KANDINSKY_FP32_QKNORM"
# Upstream Kandinsky5Transformer3DModel._keep_in_fp32_modules plus QK RMSNorms (Diffusers
# passes query.float()/key.float() into query_norm/key_norm, so BF16 weights miss PyTorch's
# fused rms_norm dispatch on both 2.13 and 2.15; keeping the 128-element norm weights in
# FP32 adds ~52 KB total and wins +3.0-5.6% on Torch 2.15 MPS).
_DIT_BASE_FP32_NAME_PARTS: frozenset[str] = frozenset(
    {"time_embeddings", "modulation", "visual_modulation", "text_modulation"}
)
DIT_FP32_NAME_PARTS: frozenset[str] = _DIT_BASE_FP32_NAME_PARTS | frozenset(
    {"query_norm", "key_norm"}
)


def fp32_qknorm_enabled() -> bool:
    return os.environ.get(FP32_QKNORM_ENV, "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def dit_keeps_fp32(name: str) -> bool:
    """Whether a Kandinsky 5 DiT tensor must stay in FP32 and never be quantised."""
    parts = DIT_FP32_NAME_PARTS if fp32_qknorm_enabled() else _DIT_BASE_FP32_NAME_PARTS
    return any(part in parts for part in name.split("."))


def should_quantize_dit_linear(weight_name: str) -> bool:
    """Whether a DiT ``*.weight`` parameter is quantised to INT8 blocks in process.

    Quantises every attention and feed-forward Linear inside the 50 visual and 2 text blocks
    (including their ``out_layer`` projections). Leaves top-level embeddings, the final
    ``out_layer``, and every FP32 modulation / time-embedding layer unquantised.
    """
    if not weight_name.endswith(".weight"):
        return False
    if dit_keeps_fp32(weight_name):
        return False
    if not (
        weight_name.startswith("visual_transformer_blocks.")
        or weight_name.startswith("text_transformer_blocks.")
    ):
        return False
    # Inside each block, attention (to_query/to_key/to_value/out_layer) and feed_forward
    # (in_layer/out_layer) are 2-D Linears; norms are 1-D.
    parts = weight_name.split(".")
    return (
        len(parts) >= 4
        and parts[2]
        in {
            "self_attention",
            "cross_attention",
            "feed_forward",
        }
        and parts[3] in {"to_query", "to_key", "to_value", "out_layer", "in_layer"}
    )


def _read_exact_at(fd: int, buf: memoryview, offset: int) -> None:
    """Read ``len(buf)`` bytes from ``fd`` at ``offset`` into ``buf`` without changing fd pos."""
    remaining = len(buf)
    pos = 0
    preadv = getattr(os, "preadv", None)
    pread = getattr(os, "pread", None)
    while remaining > 0:
        view = buf[pos : pos + remaining]
        if preadv is not None:
            n = preadv(fd, [view], offset + pos)
        elif pread is not None:
            chunk = pread(fd, remaining, offset + pos)
            n = len(chunk)
            if n:
                view[:n] = chunk
        else:
            os.lseek(fd, offset + pos, os.SEEK_SET)
            chunk = os.read(fd, remaining)
            n = len(chunk)
            if n:
                view[:n] = chunk
        if n <= 0:
            raise EOFError("Unexpected EOF while reading safetensors tensor data.")
        pos += n
        remaining -= n


def _fadvise_dontneed(fd: int, offset: int, length: int) -> None:
    """Drop page-cache pages for ``[offset, offset + length)`` where Linux exposes posix_fadvise."""
    fadvise = getattr(os, "posix_fadvise", None)
    dontneed = getattr(os, "POSIX_FADV_DONTNEED", None)
    if fadvise is None or dontneed is None or length <= 0:
        return
    try:
        fadvise(fd, offset, length, dontneed)
    except OSError:
        pass


class PreadSafetensorsReader:
    """Read tensors from a safetensors file through ONE reused host buffer via ``os.preadv``."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0)
        self._fd: int | None = os.open(str(self.path), flags)
        self._buffer = bytearray()
        try:
            size_buf = bytearray(8)
            _read_exact_at(self._fd, memoryview(size_buf), 0)
            header_len = struct.unpack("<Q", size_buf)[0]
            if header_len <= 0 or header_len > 128 * 1024 * 1024:
                raise ValueError(f"Invalid safetensors header length {header_len} in {self.path}.")
            header_buf = bytearray(header_len)
            _read_exact_at(self._fd, memoryview(header_buf), 8)
            raw_header = json.loads(header_buf.decode("utf-8"))
            self._data_offset = 8 + header_len
            self._entries: dict[str, tuple[torch.dtype, tuple[int, ...], int, int]] = {}
            for key, meta in raw_header.items():
                if key == "__metadata__":
                    continue
                dtype_tag = meta["dtype"]
                if dtype_tag not in _SAFETENSORS_DTYPES:
                    raise ValueError(f"Unsupported safetensors dtype {dtype_tag!r} for {key!r}.")
                dtype, _ = _SAFETENSORS_DTYPES[dtype_tag]
                start, end = int(meta["data_offsets"][0]), int(meta["data_offsets"][1])
                self._entries[key] = (dtype, tuple(int(d) for d in meta["shape"]), start, end)
        except BaseException:
            self.close()
            raise

    def __enter__(self) -> PreadSafetensorsReader:
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            finally:
                self._fd = None
        self._buffer = bytearray()

    def keys(self) -> list[str]:
        if os.environ.get("LOCALSR_SAFETENSORS_COALESCE_MB", "0").strip() != "0":
            return [name for name, _ in sorted(self._entries.items(), key=lambda item: item[1][2])]
        return list(self._entries.keys())

    def tensor_shape(self, name: str) -> tuple[int, ...]:
        return self._entries[name][1]

    def get_rows(self, name: str, indices: torch.Tensor) -> torch.Tensor:
        """Read selected rows of a 2-D tensor, preserving the order and duplicates."""
        if self._fd is None:
            raise RuntimeError("PreadSafetensorsReader is closed.")
        dtype, (rows, width), start, _ = self._entries[name]
        unique, inverse = indices.cpu().unique(return_inverse=True)
        if torch.any((unique < 0) | (unique >= rows)):
            raise IndexError(f"Row index is outside {name!r}.")
        values = torch.empty((len(unique), width), dtype=dtype, device="cpu")
        raw = memoryview(values.view(torch.uint8).numpy()).cast("B")
        row_bytes = width * values.element_size()
        for index, row in enumerate(unique.tolist()):
            offset = self._data_offset + start + row * row_bytes
            _read_exact_at(self._fd, raw[index * row_bytes : (index + 1) * row_bytes], offset)
        return values[inverse]

    def get_tensor(self, name: str, *, clone: bool = True) -> torch.Tensor:
        """Read ``name`` into the reused buffer and return a CPU tensor.

        Pass ``clone=False`` only when the caller copies the tensor into independent storage
        before calling ``get_tensor`` again. A same-device, same-dtype ``.to()`` needs ``copy=True``.
        """
        if self._fd is None:
            raise RuntimeError("PreadSafetensorsReader is closed.")
        dtype, shape, start, end = self._entries[name]
        nbytes = end - start
        if nbytes == 0:
            return torch.empty(shape, dtype=dtype)
        if len(self._buffer) < nbytes:
            self._buffer = bytearray(nbytes)
        file_offset = self._data_offset + start
        view = memoryview(self._buffer)[:nbytes]
        _read_exact_at(self._fd, view, file_offset)
        _fadvise_dontneed(self._fd, file_offset, nbytes)
        if dtype == torch.bfloat16:
            tensor = torch.frombuffer(view, dtype=torch.uint16).view(torch.bfloat16).reshape(shape)
        else:
            tensor = torch.frombuffer(view, dtype=dtype).reshape(shape)
        return tensor.clone() if clone else tensor


class Q8Linear(nn.Module):
    """Linear layer keeping weights as per-32-element INT8 blocks with FP16 scales."""

    def __init__(
        self,
        in_features: int,
        out_features: int,
        compute_dtype: torch.dtype,
        *,
        has_bias: bool = False,
    ) -> None:
        super().__init__()
        if in_features % Q8_BLOCK != 0:
            raise ValueError(
                f"Q8Linear requires in_features divisible by {Q8_BLOCK}, got {in_features}"
            )
        self.in_features = in_features
        self.out_features = out_features
        self.compute_dtype = compute_dtype
        self.register_buffer(
            "qweight", torch.empty(out_features, in_features, dtype=torch.int8, device="meta")
        )
        self.register_buffer(
            "scales",
            torch.empty(out_features, in_features // Q8_BLOCK, dtype=torch.float16, device="meta"),
        )
        if has_bias:
            self.bias = nn.Parameter(
                torch.empty(out_features, dtype=compute_dtype, device="meta"), requires_grad=False
            )
        else:
            self.register_parameter("bias", None)

    def dequantize(self) -> torch.Tensor:
        if (
            self.qweight.device.type == "mps"
            and self.compute_dtype == torch.bfloat16
            and self.in_features % Q8_BLOCK == 0
            and metal_q8_mode() != "off"
        ):
            lib = _get_metal_q8_lib()
            if lib is not None:
                out = torch.empty(
                    (self.out_features, self.in_features),
                    dtype=torch.bfloat16,
                    device=self.qweight.device,
                )
                lib.expand_q8_vec4(
                    self.qweight.contiguous(),
                    self.scales.contiguous(),
                    out,
                    threads=(out.numel() // 4,),
                    group_size=(256,),
                )
                return out
        out = torch.empty(
            (self.out_features, self.in_features),
            dtype=self.compute_dtype,
            device=self.qweight.device,
        )
        torch.mul(
            self.qweight.view(self.out_features, -1, Q8_BLOCK),
            self.scales.to(torch.float32).unsqueeze(-1),
            out=out.view(self.out_features, -1, Q8_BLOCK),
        )
        return out

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if (
            self.qweight.device.type == "mps"
            and self.compute_dtype == torch.bfloat16
            and self.in_features % Q8_BLOCK == 0
            and metal_q8_mode() == "fused"
        ):
            lib = _get_metal_q8_lib()
            if lib is not None:
                orig_shape = x.shape
                x2d = x.to(torch.bfloat16).reshape(-1, self.in_features).contiguous()
                m = int(x2d.shape[0])
                if m > 0:
                    n = self.out_features
                    k = self.in_features
                    has_bias = 1 if self.bias is not None else 0
                    if self.bias is None:
                        bias = _get_metal_dummy_bias(self.qweight.device)
                    elif self.bias.dtype == torch.bfloat16 and self.bias.is_contiguous():
                        bias = self.bias
                    else:
                        bias = self.bias.to(torch.bfloat16).contiguous()
                    y = torch.empty((m, n), dtype=torch.bfloat16, device=self.qweight.device)
                    dims = _get_metal_dims(m, n, k, has_bias, self.qweight.device)
                    qw = self.qweight if self.qweight.is_contiguous() else self.qweight.contiguous()
                    sc = self.scales if self.scales.is_contiguous() else self.scales.contiguous()
                    gx = ((n + 63) // 64) * 128
                    if m <= 160:
                        gy = (m + 31) // 32
                        lib.fused_q8_gemm_f16_32x64(
                            x2d,
                            qw,
                            sc,
                            y,
                            dims,
                            bias,
                            threads=(gx, gy, 1),
                            group_size=(128, 1, 1),
                        )
                    else:
                        gy = (m + 63) // 64
                        lib.fused_q8_gemm_f16_64x64(
                            x2d,
                            qw,
                            sc,
                            y,
                            dims,
                            bias,
                            threads=(gx, gy, 1),
                            group_size=(128, 1, 1),
                        )
                    return y.reshape(*orig_shape[:-1], n)
        weight = self.dequantize()
        bias = None if self.bias is None else self.bias.to(weight.dtype)
        return F.linear(x.to(weight.dtype), weight, bias)


@torch.no_grad()
def quantize_linear_q8(
    weight: torch.Tensor,
    *,
    device: torch.device,
    compute_dtype: torch.dtype,
    bias: torch.Tensor | None = None,
    chunk_rows: int = DEFAULT_QUANT_CHUNK_ROWS,
) -> Q8Linear:
    """Quantise a 2-D weight matrix to Q8_0-style per-32-weight INT8 + FP16 scales in row chunks."""
    if weight.ndim != 2:
        raise ValueError(f"Expected 2-D Linear weight, got shape {tuple(weight.shape)}")
    out_features, in_features = int(weight.shape[0]), int(weight.shape[1])
    if in_features % Q8_BLOCK != 0:
        raise ValueError(f"in_features ({in_features}) must be a multiple of {Q8_BLOCK}")
    n_blocks = in_features // Q8_BLOCK
    qweight = torch.empty((out_features, in_features), dtype=torch.int8, device=device)
    scales = torch.empty((out_features, n_blocks), dtype=torch.float16, device=device)
    step = max(1, int(chunk_rows))
    for row0 in range(0, out_features, step):
        row1 = min(out_features, row0 + step)
        chunk = weight[row0:row1].to(device=device).float()
        blocks = chunk.view(row1 - row0, n_blocks, Q8_BLOCK)
        max_abs = blocks.abs().amax(dim=-1)
        scale = (max_abs / 127.0).clamp(min=1e-8)
        scale_fp16 = scale.to(torch.float16)
        # Quantise using the stored FP16 scale so dequantisation error is minimized.
        inv_scale = torch.where(scale_fp16 > 0, 1.0 / scale_fp16.to(torch.float32), 0.0)
        q = torch.clamp(torch.round(blocks * inv_scale.unsqueeze(-1)), -127.0, 127.0).to(torch.int8)
        qweight[row0:row1] = q.view(row1 - row0, in_features)
        scales[row0:row1] = scale_fp16
        del chunk, blocks, max_abs, scale, scale_fp16, inv_scale, q

    layer = Q8Linear(in_features, out_features, compute_dtype, has_bias=bias is not None)
    layer.qweight = qweight
    layer.scales = scales
    if bias is not None:
        layer.bias = nn.Parameter(bias.to(device=device, dtype=compute_dtype), requires_grad=False)
    return layer


def assign_tensor(model: nn.Module, name: str, tensor: torch.Tensor) -> None:
    """Assign ``tensor`` to an existing parameter or buffer on ``model`` without implicit casts."""
    owner_name, _, attribute = name.rpartition(".")
    owner = model.get_submodule(owner_name) if owner_name else model
    if attribute in owner._parameters:
        owner._parameters[attribute] = nn.Parameter(tensor, requires_grad=False)
    elif attribute in owner._buffers:
        owner._buffers[attribute] = tensor
    else:
        raise ValueError(f"Model has no parameter or buffer named {name!r}.")


def replace_linear_with_q8(
    model: nn.Module,
    weight_name: str,
    weight: torch.Tensor,
    *,
    device: torch.device,
    compute_dtype: torch.dtype,
    chunk_rows: int = DEFAULT_QUANT_CHUNK_ROWS,
) -> None:
    """Replace ``nn.Linear`` at ``weight_name[:-7]`` with a ``Q8Linear``, keeping any loaded bias."""
    owner_name, _, attribute = weight_name.rpartition(".")
    if attribute != "weight":
        raise ValueError(f"Expected a .weight name, got {weight_name!r}")
    original = model.get_submodule(owner_name)
    if not isinstance(original, nn.Linear):
        raise ValueError(f"Module {owner_name!r} is not nn.Linear ({type(original).__name__})")
    existing_bias = original.bias
    bias_tensor = (
        None
        if existing_bias is None or existing_bias.device.type == "meta"
        else existing_bias.detach()
    )
    q_layer = quantize_linear_q8(
        weight,
        device=device,
        compute_dtype=compute_dtype,
        bias=bias_tensor,
        chunk_rows=chunk_rows,
    )
    # Preserve placeholder bias parameter when bias weight arrives later in the file.
    if existing_bias is not None and existing_bias.device.type == "meta":
        q_layer.bias = existing_bias
    parent_name, _, child = owner_name.rpartition(".")
    parent = model.get_submodule(parent_name) if parent_name else model
    setattr(parent, child, q_layer)


def assert_no_meta_tensors(model: nn.Module, label: str) -> None:
    """Fail immediately if any parameter or persistent buffer is still on the ``meta`` device."""
    left = [name for name, tensor in model.state_dict().items() if tensor.device.type == "meta"]
    if left:
        raise RuntimeError(
            f"{label} left {len(left)} tensors on meta after loading, e.g. {left[0]!r}."
        )
