"""Bounded host and device staging for Kandinsky I2I visual blocks."""

from __future__ import annotations

import copy
import tempfile
from collections.abc import Iterator
from pathlib import Path

import torch
from torch import nn

from .pread_loader import _read_exact_at


def _tensors(block: nn.Module) -> dict[str, torch.Tensor]:
    return dict(block.named_parameters()) | dict(block.named_buffers())


def _bytes(tensor: torch.Tensor) -> memoryview:
    return memoryview(tensor.detach().reshape(-1).view(torch.uint8).numpy())


class StreamedVisualBlocks(nn.Module):
    """Reuse device slots while keeping converted weights in an anonymous spill file.

    On CUDA/ROCm two slots overlap disk staging and host-to-device copies with the
    previous block. A single slot uses synchronous copies and needs no pinned pool.
    """

    def __init__(self, device: torch.device, slots: int, scratch_dir: Path) -> None:
        super().__init__()
        self.device = device
        self.slot_count = slots
        self.spill = tempfile.TemporaryFile(mode="w+b", buffering=0, dir=scratch_dir)
        self.offsets: list[int] = []
        self.tensor_spec: list[tuple[str, tuple[int, ...], torch.dtype]] = []
        self.slots = nn.ModuleList()
        self.targets: list[dict[str, torch.Tensor]] = []
        self.staging: list[dict[str, torch.Tensor]] = []
        self.copier = (
            torch.cuda.Stream(device=device) if device.type == "cuda" and slots > 1 else None
        )

    def append(self, block: nn.Module) -> None:
        tensors = _tensors(block)
        spec = [(name, tuple(value.shape), value.dtype) for name, value in tensors.items()]
        if not self.tensor_spec:
            self.tensor_spec = spec
        elif spec != self.tensor_spec:
            raise ValueError("Streamed visual blocks must all have the same tensors and signature.")
        self.offsets.append(self.spill.tell())
        for name, _, _ in self.tensor_spec:
            value = tensors[name]
            data = _bytes(value.detach().cpu().contiguous())
            while data:
                written = self.spill.write(data)
                if not written:
                    raise OSError("Writing the Kandinsky I2I block spill made no progress.")
                data = data[written:]
        if not self.slots:
            template = block.to("meta")
            self.slots.extend(
                copy.deepcopy(template).to_empty(device=self.device) for _ in range(self.slot_count)
            )
            self.targets = [_tensors(slot) for slot in self.slots]
            self.staging = [
                {
                    name: torch.empty_like(tensor, device="cpu", pin_memory=self.copier is not None)
                    for name, tensor in self.targets[0].items()
                }
                for _ in self.slots
            ]

    def close(self) -> None:
        self.spill.close()

    def _stage(self, index: int, slot: int) -> None:
        position = self.offsets[index]
        for value in self.staging[slot].values():
            data = _bytes(value)
            _read_exact_at(self.spill.fileno(), data, position)
            position += len(data)

    def _copy(self, slot: int) -> None:
        with torch.no_grad():
            for name, value in self.staging[slot].items():
                self.targets[slot][name].copy_(value, non_blocking=self.copier is not None)

    def __iter__(self) -> Iterator[nn.Module]:
        count = len(self.offsets)
        if self.copier is None:
            for index in range(count):
                self._stage(index, 0)
                self._copy(0)
                yield self.slots[0]
            return

        compute = torch.cuda.current_stream(self.device)
        ready = [torch.cuda.Event() for _ in self.slots]
        self.copier.wait_stream(compute)
        try:
            for index in range(min(self.slot_count, count)):
                self._stage(index, index)
                with torch.cuda.stream(self.copier):
                    self._copy(index)
                    ready[index].record(self.copier)
            for index in range(count):
                slot = index % self.slot_count
                compute.wait_event(ready[slot])
                yield self.slots[slot]
                following = index + self.slot_count
                if following < count:
                    # Reuse the pinned CPU buffers after their previous upload. Reuse the
                    # device slot only after the caller has queued its last compute use.
                    ready[slot].synchronize()
                    self._stage(following, slot)
                    self.copier.wait_stream(compute)
                    with torch.cuda.stream(self.copier):
                        self._copy(slot)
                        ready[slot].record(self.copier)
        finally:
            self.copier.synchronize()
