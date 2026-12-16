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
from pathlib import Path

import torch
import torch.nn as nn
import torch.nn.functional as F

# Q8_0-style symmetric per-32-weight block quantisation with FP16 scales.
Q8_BLOCK = 32
DEFAULT_QUANT_CHUNK_ROWS = 2048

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

# Upstream Kandinsky5Transformer3DModel._keep_in_fp32_modules matched against dotted name parts.
DIT_FP32_NAME_PARTS: frozenset[str] = frozenset(
    {"time_embeddings", "modulation", "visual_modulation", "text_modulation"}
)


def dit_keeps_fp32(name: str) -> bool:
    """Whether a Kandinsky 5 DiT tensor must stay in FP32 and never be quantised."""
    return any(part in DIT_FP32_NAME_PARTS for part in name.split("."))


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
        chunk = weight[row0:row1].to(device=device, dtype=torch.float32)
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
