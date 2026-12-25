"""RealPLKSR rewritten for the Apple Neural Engine, with the same output.

RealPLKSR's partial large-kernel convolution is a 17x17 convolution on a quarter of the
channels. The Neural Engine on an M1 Pro (macOS 27.2) runs odd kernels up to 13x13 and
sends 15x15 and 17x17 to the CPU, so a converted RealPLKSR splits into 28 CPU islands and
ran slower there than on the GPU.

A KxK convolution is the sum of n x n smaller convolutions, each over the input shifted by
the offset of its block of the kernel. Stacking the shifted copies along the channels makes
that one TxT convolution with n*n times the input channels (the last block is zero-padded
to T), which the Neural Engine runs. The weights are only rearranged, not retrained or
cropped, so the result is the original model's in exact arithmetic.

Measurements: Notes/080-work/moonshots-1222/ane-realplksr-best/REPORT.md.
"""

from __future__ import annotations

import torch
import torch.nn.functional as F
from torch import nn

# Largest odd kernel the Neural Engine ran on an M1 Pro (13x13 ran there, 15x15 and 17x17
# went to the CPU). Newer chips may take more. 9x9 blocks: 221 ms per 288x288 tile on the M1 Pro
# Neural Engine; 5x5 blocks: 315 ms.
NEURAL_ENGINE_MAX_KERNEL = 13
BLOCK = 9


class SplitLargeKernel(nn.Module):
    """``PLKConv2d`` (convolve the first ``idx`` channels, keep the rest) as one BLOCK-sized
    convolution over shifted copies of those channels."""

    def __init__(self, conv: nn.Conv2d, idx: int, block: int = BLOCK):
        super().__init__()
        weight = conv.weight.detach()
        kernel = weight.shape[-1]
        if weight.shape[-2] != kernel or conv.stride != (1, 1) or conv.dilation != (1, 1):
            raise ValueError("only square, unstrided, undilated kernels")
        if conv.padding != (kernel // 2, kernel // 2) or kernel % 2 == 0:
            raise ValueError("only odd kernels with same padding")
        self.idx = idx
        self.kernel = kernel
        self.block = block
        self.blocks = -(-kernel // block)
        padded = torch.zeros(
            *weight.shape[:2], self.blocks * block, self.blocks * block, dtype=weight.dtype
        )
        padded[..., :kernel, :kernel] = weight
        parts = [
            padded[..., row * block : (row + 1) * block, col * block : (col + 1) * block]
            for row in range(self.blocks)
            for col in range(self.blocks)
        ]
        self.conv = nn.Conv2d(idx * self.blocks**2, conv.out_channels, block, 1, 0)
        self.conv.weight.data.copy_(torch.cat(parts, dim=1))
        if conv.bias is not None:
            self.conv.bias.data.copy_(conv.bias.detach())
        else:
            self.conv.bias.data.zero_()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        part, rest = x[:, : self.idx], x[:, self.idx :]
        height, width = part.shape[-2:]
        half = self.kernel // 2
        extra = self.blocks * self.block - self.kernel
        padded = F.pad(part, (half, half + extra, half, half + extra))
        span_h, span_w = height + self.block - 1, width + self.block - 1
        shifted = [
            padded[
                :,
                :,
                row * self.block : row * self.block + span_h,
                col * self.block : col * self.block + span_w,
            ]
            for row in range(self.blocks)
            for col in range(self.blocks)
        ]
        return torch.cat([self.conv(torch.cat(shifted, dim=1)), rest], dim=1)


class RepeatAsConv(nn.Module):
    """``repeat_interleave`` of the input channels as a fixed 0/1 1x1 convolution (exact)."""

    def __init__(self, channels: int, repeats: int):
        super().__init__()
        weight = torch.zeros(channels * repeats, channels, 1, 1)
        for out in range(channels * repeats):
            weight[out, out // repeats] = 1.0
        self.register_buffer("weight", weight)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.conv2d(x, self.weight)


def prepare_for_neural_engine(model: nn.Module) -> bool:
    """Rewrite a RealPLKSR network in place for the Neural Engine; True when it changed.

    Only kernels the Neural Engine refuses are split; the shifted-copy form is exact, so the
    caller's accuracy gate still compares against the untouched PyTorch model.
    """
    changed = False
    for module in list(model.modules()):
        lk = getattr(module, "lk", None)
        conv = getattr(lk, "conv", None)
        if type(lk).__name__ != "PLKConv2d" or not isinstance(conv, nn.Conv2d):
            continue
        if conv.kernel_size[0] <= NEURAL_ENGINE_MAX_KERNEL:
            continue
        module.lk = SplitLargeKernel(conv, int(lk.idx))
        changed = True
    repeat = getattr(model, "repeat_op", None)
    repeats = getattr(repeat, "keywords", {}).get("repeats")
    if (
        changed
        and isinstance(repeats, int)
        and getattr(repeat, "func", None) is torch.repeat_interleave
    ):
        first = getattr(model, "feats", [None])[0]
        channels = getattr(first, "in_channels", 3)
        model.repeat_op = RepeatAsConv(channels, repeats)
    return changed
