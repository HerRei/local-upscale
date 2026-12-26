"""Whole-photo group-norm statistics for tiled runs.

A group norm (RealPLKSR has one in each of its blocks) divides a layer's output by the mean
and spread of everything in the input it was given. Run tile by tile, every tile is divided
by its own statistics, so two tiles that differ a little in brightness or noise come out
with different tones and the picture shows a step on every tile border. A larger halo does
not help: the statistics belong to the whole input, not to its edge.

The tiled run therefore reads the statistics once, from tiles spread over the photo, and
every tile is normalised with those. The network is then a plain convolutional one, and
the halo only has to cover its (finite) receptive field.
"""

from __future__ import annotations

from collections.abc import Sequence

import torch
from torch import nn

from .xpu_group_norm import group_norm_primitive

# How many tiles the statistics are read from. Each is one forward pass of the model, so a
# photo of more tiles than this costs a fixed few extra tiles, not a second pass.
STATISTICS_TILES = 12

LOCAL, COLLECTING, FROZEN = "local", "collecting", "frozen"


class _SharedGroupNorm(nn.GroupNorm):
    """A ``GroupNorm`` that can take its statistics from the whole photo.

    ``local`` (the default) is the plain layer, so video, face and untiled runs behave as
    before. ``collecting`` records each call's mean and variance per group and still
    normalises with them; ``frozen`` normalises with the combined statistics.
    """

    stat_mode = LOCAL
    _folded: dict = {}

    def forward(self, input: torch.Tensor) -> torch.Tensor:  # noqa: A002 - torch's name
        mode = self.stat_mode
        use_primitive = bool(getattr(self, "_xpu_group_norm", False)) or input.device.type == "xpu"
        if mode == LOCAL:
            if use_primitive:
                return group_norm_primitive(
                    input, self.num_groups, self.weight, self.bias, self.eps
                )
            return super().forward(input)
        if mode == COLLECTING:
            grouped = input.reshape(input.shape[0], self.num_groups, -1)
            if grouped.dtype in (torch.float16, torch.bfloat16):
                grouped = grouped.float()
            mean = grouped.mean(dim=(0, 2))
            variance = (grouped - mean.view(1, self.num_groups, 1)).square().mean(dim=(0, 2))
            # Read back once, when the statistics are combined: no wait on the device here.
            self._calls.append((grouped.shape[0] * grouped.shape[2], mean, variance))
            if use_primitive:
                return group_norm_primitive(
                    input, self.num_groups, self.weight, self.bias, self.eps
                )
            return super().forward(input)
        key = (input.device, input.dtype)
        folded = self._folded.get(key)
        if folded is None:
            folded = self._folded[key] = self._fold(input.device, input.dtype, input.dim())
        scale, shift = folded
        return torch.addcmul(shift, input, scale)

    def _fold(self, device: torch.device, dtype: torch.dtype, dims: int):
        """The frozen layer as one multiply and one add per channel."""
        per_group = self.num_channels // self.num_groups
        scale = (self._variance + self.eps).rsqrt()
        scale = scale.repeat_interleave(per_group)
        mean = self._mean.repeat_interleave(per_group)
        if self.affine:
            scale = scale * self.weight.detach().cpu().double()
            shift = self.bias.detach().cpu().double() - mean * scale
        else:
            shift = -mean * scale
        shape = (1, -1) + (1,) * (dims - 2)
        return (
            scale.to(device=device, dtype=dtype).view(shape),
            shift.to(device=device, dtype=dtype).view(shape),
        )


def group_norms(model: nn.Module) -> list[nn.GroupNorm]:
    """Every group norm in ``model``, in the order the layers appear."""
    return [layer for layer in model.modules() if isinstance(layer, nn.GroupNorm)]


def has_group_norm(model: nn.Module | None) -> bool:
    return model is not None and any(isinstance(layer, nn.GroupNorm) for layer in model.modules())


class TileStatistics:
    """Reads and holds the group-norm statistics of one photo for a model."""

    def __init__(self, model: nn.Module):
        self.layers: list[_SharedGroupNorm] = []
        for layer in group_norms(model):
            if not isinstance(layer, _SharedGroupNorm):
                layer.__class__ = _SharedGroupNorm
                layer.stat_mode = LOCAL
            self.layers.append(layer)  # type: ignore[arg-type]

    def local(self) -> None:
        """Every layer uses its own input's statistics again."""
        for layer in self.layers:
            layer.stat_mode = LOCAL

    def collect(self) -> None:
        for layer in self.layers:
            layer._calls = []
            layer._folded = {}
            layer.stat_mode = COLLECTING

    def freeze(self) -> bool:
        """Combine what the collecting tiles saw into the photo's statistics and use them.

        False, with every layer back to its own statistics, when nothing was collected.
        """
        for layer in self.layers:
            calls = getattr(layer, "_calls", [])
            if not calls:
                self.local()
                return False
            weights = torch.tensor([count for count, _, _ in calls], dtype=torch.float64)
            weights = (weights / weights.sum()).view(-1, 1)
            means = torch.stack([mean.cpu().double() for _, mean, _ in calls])
            variances = torch.stack([variance.cpu().double() for _, _, variance in calls])
            mean = (weights * means).sum(dim=0)
            # Total variance: the spread inside each tile plus the spread of the tile means.
            layer._variance = (
                (weights * (variances + means.square())).sum(dim=0) - mean.square()
            ).clamp_min(0)
            layer._mean = mean
            layer._calls = []
        for layer in self.layers:
            layer.stat_mode = FROZEN
        return True


def sample_tiles(tiles: Sequence, count: int = STATISTICS_TILES) -> list:
    """``count`` tiles spread over the list (all of them when there are fewer).

    The golden-ratio step keeps the pick from landing on one column or row of the grid.
    """
    if len(tiles) <= count:
        return list(tiles)
    picked: list[int] = []
    index = 0
    while len(picked) < count:
        candidate = int(((index + 0.5) * 0.6180339887498949 % 1.0) * len(tiles))
        if candidate not in picked:
            picked.append(candidate)
        index += 1
    return [tiles[i] for i in sorted(picked)]
