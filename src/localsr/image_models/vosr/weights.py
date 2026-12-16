"""Tensor-by-tensor materialization of the published VOSR bundle."""

from __future__ import annotations

import os
from pathlib import Path
from threading import Event

import torch
from torch import nn

from localsr.image_models.kandinsky_sr.safetensors_pread import (
    assign_module_tensor,
    iter_safetensors_pread,
    read_safetensors_header,
)

if os.environ.get("LOCALSR_VOSR_LIGHT_IMPORTS", "1").strip() == "0":
    from localsr.image_models.kandinsky_sr.engine import _assign
else:
    _assign = assign_module_tensor


def load_safetensors(
    model: nn.Module,
    path: Path,
    device: torch.device,
    dtype: torch.dtype,
    cancel_event: Event | None = None,
) -> None:
    expected = model.state_dict()
    entries = read_safetensors_header(path)
    if {entry.name for entry in entries} != expected.keys():
        raise ValueError(f"The tensor names in {path.name} do not match its VOSR component.")
    for entry in entries:
        if entry.shape != expected[entry.name].shape:
            raise ValueError(f"The tensor {entry.name!r} in {path.name} has the wrong shape.")
    for name, value in iter_safetensors_pread(path, cancel_event=cancel_event):
        # The iterator reuses its backing store, so a tensor staying on the CPU needs a copy.
        concrete = value.to(device=device, dtype=dtype, copy=device.type == "cpu")
        _assign(model, name, concrete)
        del value, concrete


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
