"""Tensor-by-tensor materialization of the published VOSR bundle."""

from __future__ import annotations

import mmap
import os
from collections import defaultdict
from pathlib import Path
from threading import Event

import torch
from torch import nn

from localsr.image_models.kandinsky_sr.safetensors_pread import (
    SafetensorsTensorInfo,
    _disable_macos_file_cache,
    _fadvise_dontneed,
    _parse_header_from_handle,
    _read_exact,
    assign_module_tensor,
    iter_safetensors_pread,
    read_safetensors_header,
)

if os.environ.get("LOCALSR_VOSR_LIGHT_IMPORTS", "1").strip() == "0":
    from localsr.image_models.kandinsky_sr.engine import _assign
else:
    _assign = assign_module_tensor


def validate_safetensors(model: nn.Module, path: Path) -> list[SafetensorsTensorInfo]:
    expected = model.state_dict()
    entries = read_safetensors_header(path)
    if {entry.name for entry in entries} != expected.keys():
        raise ValueError(f"The tensor names in {path.name} do not match its VOSR component.")
    for entry in entries:
        if entry.shape != expected[entry.name].shape:
            raise ValueError(f"The tensor {entry.name!r} in {path.name} has the wrong shape.")
    return entries


def load_safetensors(
    model: nn.Module,
    path: Path,
    device: torch.device,
    dtype: torch.dtype,
    cancel_event: Event | None = None,
) -> None:
    validate_safetensors(model, path)
    for name, value in iter_safetensors_pread(path, cancel_event=cancel_event):
        # The iterator reuses its backing store, so a tensor staying on the CPU needs a copy.
        concrete = value.to(device=device, dtype=dtype, copy=device.type == "cpu")
        _assign(model, name, concrete)
        del value, concrete


def load_safetensors_subset(
    model: nn.Module,
    path: Path,
    names: set[str],
    device: torch.device,
    dtype: torch.dtype,
    cancel_event: Event | None = None,
) -> None:
    """Materialise only ``names`` from ``path`` onto ``device`` using pread."""
    for name, value in iter_safetensors_pread(path, names=names, cancel_event=cancel_event):
        concrete = value.to(device=device, dtype=dtype, copy=device.type == "cpu")
        _assign(model, name, concrete)
        del value, concrete


class SafetensorsBlockStreamer:
    """Stream ``blocks.<index>.*`` tensors from a safetensors file into one device block slot.

    Uses ``pread`` with ``F_NOCACHE`` on macOS (or ``mmap`` when ``use_mmap=True``) so reading
    multi-GB FP32 checkpoints does not fill unified memory or push active pages to swap.
    """

    def __init__(self, path: Path, *, use_mmap: bool = False) -> None:
        self.path = path
        self.use_mmap = use_mmap
        self._fh = None
        self._fd = -1
        self._mm: mmap.mmap | None = None
        self._buf: bytearray | None = None
        self._buf_view: memoryview | None = None
        self._blocks: dict[int, list[tuple[str, SafetensorsTensorInfo]]] = {}

    def __enter__(self) -> SafetensorsBlockStreamer:
        self._fh = open(self.path, "rb", buffering=0)
        self._fd = self._fh.fileno()
        _disable_macos_file_cache(self._fd)
        entries = _parse_header_from_handle(self._fh)
        grouped: dict[int, list[tuple[str, SafetensorsTensorInfo]]] = defaultdict(list)
        max_nbytes = 0
        for entry in entries:
            if not entry.name.startswith("blocks."):
                continue
            rest = entry.name[len("blocks.") :]
            idx_str, dot, subname = rest.partition(".")
            if not dot or not idx_str.isdigit():
                continue
            grouped[int(idx_str)].append((subname, entry))
            if entry.nbytes > max_nbytes:
                max_nbytes = entry.nbytes
        self._blocks = dict(grouped)
        if self.use_mmap:
            self._mm = mmap.mmap(self._fd, 0, access=mmap.ACCESS_READ)
        else:
            self._buf = bytearray(max_nbytes)
            self._buf_view = memoryview(self._buf)
        return self

    def __exit__(self, *_exc) -> None:
        if self._mm is not None:
            self._mm.close()
            self._mm = None
        if self._buf_view is not None:
            self._buf_view.release()
            self._buf_view = None
        self._buf = None
        if self._fh is not None:
            _fadvise_dontneed(self._fd, 0, 0)
            self._fh.close()
            self._fh = None
            self._fd = -1

    def load_block(
        self,
        index: int,
        slot_tensors: dict[str, torch.Tensor],
        dtype: torch.dtype,
        cancel_event: Event | None = None,
    ) -> None:
        entries = self._blocks.get(index)
        if not entries:
            raise ValueError(f"Safetensors file {self.path.name} has no tensors for block {index}.")
        if self._mm is not None:
            page = mmap.PAGESIZE
            min_off = entries[0][1].offset
            max_end = max(e.offset + e.nbytes for _, e in entries)
            for subname, entry in entries:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Cancelled during VOSR inference.")
                view = memoryview(self._mm)[entry.offset : entry.offset + entry.nbytes]
                try:
                    src = torch.frombuffer(view, dtype=entry.dtype).reshape(entry.shape)
                    target = slot_tensors[subname]
                    if src.dtype == dtype:
                        target.copy_(src)
                    else:
                        target.copy_(src.to(dtype=dtype))
                    del src
                finally:
                    view.release()
            if hasattr(self._mm, "madvise") and hasattr(mmap, "MADV_DONTNEED"):
                aligned_start = (min_off // page) * page
                aligned_len = max_end - aligned_start
                if aligned_len > 0:
                    try:
                        self._mm.madvise(mmap.MADV_DONTNEED, aligned_start, aligned_len)
                    except OSError:
                        pass
            return

        assert self._fh is not None and self._buf_view is not None
        for subname, entry in entries:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled during VOSR inference.")
            slice_view = self._buf_view[: entry.nbytes]
            _read_exact(self._fh, self._fd, entry.offset, slice_view, entry.name)
            _fadvise_dontneed(self._fd, entry.offset, entry.nbytes)
            src = torch.frombuffer(slice_view, dtype=entry.dtype).reshape(entry.shape)
            target = slot_tensors[subname]
            if src.dtype == dtype:
                target.copy_(src)
            else:
                target.copy_(src.to(dtype=dtype))
            del src, slice_view


def load_encoder(
    model: nn.Module,
    path: Path,
    device: torch.device,
    dtype: torch.dtype,
    cancel_event: Event | None = None,
) -> None:
    checkpoint = torch.load(path, map_location="cpu", weights_only=True, mmap=True)
    for name, target in model.state_dict().items():
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled while loading the VOSR visual encoder.")
        value = checkpoint.pop(name, None)
        if not isinstance(value, torch.Tensor) or value.shape != target.shape:
            raise ValueError(
                f"The visual encoder weight {name!r} is missing or has the wrong shape."
            )
        _assign(model, name, value.to(device=device, dtype=dtype, copy=device.type == "cpu"))
    checkpoint.clear()
    del checkpoint
