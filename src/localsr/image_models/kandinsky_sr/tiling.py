# Copyright (c) 2026 kandinskylab
# Copyright (c) 2026 gen-ai-team
# SPDX-License-Identifier: MIT
#
# Adapted from kandinsky-image-sr 1.1.1, src/kandinsky_image_sr/tiling.py (commit 968896e3).
# Modified for LocalSR: the tile weight is built from the two 1-D windows of
# `boundary_aware_window`, on the CPU; NOTICE.md lists the changes.
"""Boundary-aware Hanning tiling of the ImageSR pipeline."""

from __future__ import annotations

import math

import torch
import torch.nn.functional as F


def tile_positions(length: int, tile: int, stride: int) -> list[int]:
    """Tile starts along one axis: every ``stride``, the last flush with the end."""
    if length <= tile:
        return [0]
    positions = list(range(0, length - tile, stride))
    if positions[-1] + tile < length:
        positions.append(length - tile)
    return positions


def pad_to_min_tile(image: torch.Tensor, tile: int) -> tuple[torch.Tensor, int, int]:
    """``image`` (1, C, H, W) replicate-padded to at least ``tile`` on each side."""
    _, _, height, width = image.shape
    pad_h = max(0, tile - height)
    pad_w = max(0, tile - width)
    if pad_h == 0 and pad_w == 0:
        return image, height, width
    return F.pad(image, (0, pad_w, 0, pad_h), mode="replicate"), height, width


def edge_window(length: int, *, first: bool, last: bool) -> torch.Tensor:
    """A Hanning window over ``length`` samples whose halves at an image edge stay 1."""
    window = 0.5 - 0.5 * torch.cos(2 * math.pi * torch.arange(length) / length)
    if first:
        window[: length // 2] = 1.0
    if last:
        window[length // 2 :] = 1.0
    return window
