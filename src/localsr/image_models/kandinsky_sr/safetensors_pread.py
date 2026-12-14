"""Host-RAM-safe streaming safetensors reader using pread into one reused buffer.

``safetensors.safe_open`` maps the file and copies tensors through anon host memory,
which was OOM-killed under a 6 GB host-RAM cap while loading Kandinsky ImageSR's 7.9 GB
BF16 transformer on ROCm. Parsing the 8-byte header + JSON directly, reading each tensor
into a single reused buffer via ``os.preadv`` (or ``seek``/``readinto`` on Windows), and
advising ``POSIX_FADV_DONTNEED`` where available keeps peak host RAM bounded by one
tensor plus the runtime baseline.
"""

from __future__ import annotations

import json
import math
import os
import struct
import sys
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import torch

# Safetensors specification caps header size at 100 MB.
_MAX_HEADER_BYTES = 100 * 1024 * 1024

_SAFETENSORS_DTYPES: dict[str, torch.dtype] = {
    "F64": torch.float64,
    "F32": torch.float32,
    "F16": torch.float16,
    "BF16": torch.bfloat16,
    "I64": torch.int64,
    "I32": torch.int32,
    "I16": torch.int16,
    "I8": torch.int8,
    "U8": torch.uint8,
    "BOOL": torch.bool,
}
for _st_name, _torch_name in (
    ("F8_E4M3", "float8_e4m3fn"),
    ("F8_E5M2", "float8_e5m2"),
    ("U16", "uint16"),
    ("U32", "uint32"),
    ("U64", "uint64"),
):
    _dtype = getattr(torch, _torch_name, None)
    if _dtype is not None:
        _SAFETENSORS_DTYPES[_st_name] = _dtype


@dataclass(frozen=True)
class SafetensorsTensorInfo:
    """Header metadata for one tensor inside a safetensors file."""

    name: str
    dtype: torch.dtype
    shape: tuple[int, ...]
    offset: int
    nbytes: int


def _fadvise_dontneed(fd: int, offset: int, length: int) -> None:
    """Drop read file pages from the OS page cache where POSIX ``posix_fadvise`` exists."""
    fadvise = getattr(os, "posix_fadvise", None)
    dontneed = getattr(os, "POSIX_FADV_DONTNEED", None)
    if fadvise is None or dontneed is None:
        return
    try:
        fadvise(fd, offset, length, dontneed)
    except OSError:
        pass


def _disable_macos_file_cache(fd: int) -> None:
    """Ask macOS not to keep streamed multi-GB weight files in the unified-memory file cache."""
    try:
        import fcntl
    except ImportError:
        return
    nocache = getattr(fcntl, "F_NOCACHE", None)
    if nocache is None:
        return
    try:
        fcntl.fcntl(fd, nocache, 1)
    except OSError:
        pass


def _parse_header_from_handle(fh) -> list[SafetensorsTensorInfo]:
    if sys.byteorder != "little":
        raise RuntimeError("Safetensors pread loader requires a little-endian host.")
    file_size = os.fstat(fh.fileno()).st_size
    if file_size < 8:
        raise ValueError("Invalid safetensors file: shorter than the 8-byte header length.")
    fh.seek(0)
    raw_len = fh.read(8)
    if len(raw_len) != 8:
        raise ValueError("Invalid safetensors file: could not read header length.")
    (header_len,) = struct.unpack("<Q", raw_len)
    if header_len == 0 or header_len > _MAX_HEADER_BYTES or 8 + header_len > file_size:
        raise ValueError(f"Invalid safetensors header length: {header_len}.")
    raw_header = fh.read(header_len)
    if len(raw_header) != header_len:
        raise ValueError("Invalid safetensors file: truncated header.")
    try:
        header = json.loads(raw_header.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"Invalid safetensors JSON header: {error}") from error
    if not isinstance(header, dict):
        raise ValueError("Invalid safetensors header: expected a JSON object.")

    data_start = 8 + header_len
    data_size = file_size - data_start
    entries: list[SafetensorsTensorInfo] = []
    for name, meta in header.items():
        if name == "__metadata__":
            continue
        if not isinstance(meta, dict):
            raise ValueError(f"Invalid safetensors entry for {name!r}.")
        dtype_name = meta.get("dtype")
        dtype = _SAFETENSORS_DTYPES.get(str(dtype_name))
        if dtype is None:
            raise ValueError(f"Unsupported safetensors dtype {dtype_name!r} for {name!r}.")
        raw_shape = meta.get("shape")
        if not isinstance(raw_shape, list) or any(
            isinstance(dim, bool) or not isinstance(dim, int) or dim < 0 for dim in raw_shape
        ):
            raise ValueError(f"Invalid safetensors shape for {name!r}.")
        shape = tuple(raw_shape)
        offsets = meta.get("data_offsets")
        if (
            not isinstance(offsets, list)
            or len(offsets) != 2
            or any(isinstance(v, bool) or not isinstance(v, int) for v in offsets)
        ):
            raise ValueError(f"Invalid safetensors data_offsets for {name!r}.")
        begin, end = offsets
        if begin < 0 or end < begin or end > data_size:
            raise ValueError(f"Safetensors byte range out of bounds for {name!r}.")
        nbytes = end - begin
        expected_nbytes = math.prod(shape) * dtype.itemsize
        if nbytes != expected_nbytes:
            raise ValueError(
                f"Safetensors byte count mismatch for {name!r}: {nbytes} != {expected_nbytes}."
            )
        entries.append(
            SafetensorsTensorInfo(
                name=str(name),
                dtype=dtype,
                shape=shape,
                offset=data_start + begin,
                nbytes=nbytes,
            )
        )
    entries.sort(key=lambda item: item.offset)
    return entries


def read_safetensors_header(path: str | Path) -> list[SafetensorsTensorInfo]:
    """Read and validate tensor metadata from ``path`` in ascending file-offset order."""
    with open(path, "rb", buffering=0) as fh:
        return _parse_header_from_handle(fh)


def _read_exact(fh, fd: int, offset: int, view: memoryview, name: str) -> None:
    nbytes = len(view)
    preadv = getattr(os, "preadv", None)
    done = 0
    if preadv is not None:
        while done < nbytes:
            got = preadv(fd, (view[done:],), offset + done)
            if got <= 0:
                raise ValueError(f"Unexpected end of safetensors file while reading {name!r}.")
            done += got
        return
    fh.seek(offset)
    while done < nbytes:
        got = fh.readinto(view[done:])
        if not got:
            raise ValueError(f"Unexpected end of safetensors file while reading {name!r}.")
        done += got


def iter_safetensors_pread(
    path: str | Path,
    *,
    names: set[str] | None = None,
    cancel_event: threading.Event | None = None,
) -> Iterator[tuple[str, torch.Tensor]]:
    """Yield ``(name, cpu_tensor_view)`` from ``path`` using one reused buffer.

    The yielded CPU tensor aliases the internal reusable buffer and is overwritten on the
    next step; callers must copy it to the target device (or clone on CPU) before advancing.
    """
    with open(path, "rb", buffering=0) as fh:
        fd = fh.fileno()
        _disable_macos_file_cache(fd)
        entries = _parse_header_from_handle(fh)
        if names is not None:
            entries = [entry for entry in entries if entry.name in names]
        max_nbytes = max((entry.nbytes for entry in entries), default=0)
        buf = bytearray(max_nbytes)
        buf_view = memoryview(buf)
        try:
            for entry in entries:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Cancelled while reading safetensors weights.")
                if entry.nbytes == 0:
                    yield entry.name, torch.empty(entry.shape, dtype=entry.dtype)
                    continue
                slice_view = buf_view[: entry.nbytes]
                _read_exact(fh, fd, entry.offset, slice_view, entry.name)
                _fadvise_dontneed(fd, entry.offset, entry.nbytes)
                tensor = torch.frombuffer(slice_view, dtype=entry.dtype).reshape(entry.shape)
                yield entry.name, tensor
                del tensor, slice_view
        finally:
            _fadvise_dontneed(fd, 0, 0)
            buf_view.release()
