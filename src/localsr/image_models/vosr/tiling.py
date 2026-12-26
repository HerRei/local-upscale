"""VOSR latent tile grid and Gaussian blending (adapted from cswry/VOSR, Apache-2.0)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

import torch

AE_FACTOR = 8
DIT_TILE = 512
OVERLAP = 64


@dataclass(frozen=True)
class Grid:
    edge: int
    overlap: int
    tops: tuple[int, ...]
    lefts: tuple[int, ...]

    @property
    def count(self) -> int:
        return len(self.tops) * len(self.lefts)


def positions(length: int, edge: int, overlap: int) -> tuple[int, ...]:
    last = length - edge
    starts = tuple(range(0, last, edge - overlap))
    return (*starts, last)


def latent_tiles(height: int, width: int, tile: int = DIT_TILE, *, dit: bool = True) -> Grid:
    patch = 2 if dit else 1
    # The 512-pixel cap keeps the DiT inside its training resolution.
    limit = min(tile, DIT_TILE) if dit else tile
    edge = max(limit // AE_FACTOR // patch, 1) * patch
    edge = min(edge, height, width)
    overlap = min(max(OVERLAP // AE_FACTOR, edge // 8), edge - 1)
    return Grid(edge, overlap, positions(height, edge, overlap), positions(width, edge, overlap))


def gaussian(edge: int, device: torch.device) -> torch.Tensor:
    coordinates = torch.arange(edge, dtype=torch.float32)
    axis = torch.exp(-((coordinates - (edge - 1) / 2) / edge).square() / 0.02)
    return (axis[:, None] * axis[None, :]).to(device=device)[None, None]


def tiled_map(
    grid: Grid,
    scale: int,
    shape: tuple[int, ...],
    device: torch.device,
    predict: Callable[[int, int], torch.Tensor],
) -> torch.Tensor:
    if grid.count == 1:
        return predict(0, 0)
    edge = grid.edge * scale
    target = torch.zeros(shape, device=device, dtype=torch.float32)
    weight = gaussian(edge, device)
    count = torch.zeros_like(target[:, :1])
    for top in grid.tops:
        for left in grid.lefts:
            y, x = top * scale, left * scale
            target[:, :, y : y + edge, x : x + edge] += predict(top, left) * weight
            count[:, :, y : y + edge, x : x + edge] += weight
    return target.div_(count)
