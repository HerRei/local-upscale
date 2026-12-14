"""Qwen-Image 2D VAE used by VOSR 2.0.

Copyright 2025 The Qwen-Image Team, Wan Team and The HuggingFace Team.
Apache-2.0. Adapted from cswry/VOSR, with only the inference layers and
deterministic posterior mean retained.
"""

from __future__ import annotations

import torch
from torch import nn
from torch.nn import functional as F


class RMSNorm2D(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.scale = dim**0.5
        self.gamma = nn.Parameter(torch.ones(dim, 1, 1))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        out = F.normalize(x, dim=1)
        if not torch.is_grad_enabled():
            return out.mul_(self.scale).mul_(self.gamma)
        return out * self.scale * self.gamma


class ResidualBlock(nn.Module):
    def __init__(self, in_dim: int, out_dim: int):
        super().__init__()
        self.norm1 = RMSNorm2D(in_dim)
        self.conv1 = nn.Conv2d(in_dim, out_dim, 3, padding=1)
        self.norm2 = RMSNorm2D(out_dim)
        self.conv2 = nn.Conv2d(out_dim, out_dim, 3, padding=1)
        self.conv_shortcut = nn.Conv2d(in_dim, out_dim, 1) if in_dim != out_dim else nn.Identity()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if not torch.is_grad_enabled():
            h = self.conv1(F.silu(self.norm1(x), inplace=True))
            h = self.conv2(F.silu(self.norm2(h), inplace=True))
            return h.add_(self.conv_shortcut(x))
        h = self.conv1(F.silu(self.norm1(x)))
        return self.conv2(F.silu(self.norm2(h))) + self.conv_shortcut(x)


class SpatialAttention(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.norm = RMSNorm2D(dim)
        self.to_qkv = nn.Conv2d(dim, 3 * dim, 1)
        self.proj = nn.Conv2d(dim, dim, 1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        batch, channels, height, width = x.shape
        q, k, v = (
            self.to_qkv(self.norm(x))
            .reshape(batch, 3, channels, height * width)
            .permute(0, 1, 3, 2)
            .contiguous()
            .unbind(dim=1)
        )
        if x.device.type == "mps" and q.shape[1] > 4096:
            # Bound the Metal score allocation for a whole-image VAE pass.
            # Each query still attends to every spatial token.
            h = torch.cat(
                [
                    F.scaled_dot_product_attention(part[:, None], k[:, None], v[:, None])
                    for part in q.split(1024, dim=1)
                ],
                dim=2,
            )
        else:
            h = F.scaled_dot_product_attention(q[:, None], k[:, None], v[:, None])
        return self.proj(h.squeeze(1).transpose(1, 2).reshape(x.shape)) + x


class MidBlock(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.resnets = nn.ModuleList((ResidualBlock(dim, dim), ResidualBlock(dim, dim)))
        self.attentions = nn.ModuleList((SpatialAttention(dim),))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.resnets[1](self.attentions[0](self.resnets[0](x)))


class Resample(nn.Module):
    def __init__(self, dim: int, up: bool):
        super().__init__()
        if up:
            self.resample = nn.Sequential(
                nn.Upsample(scale_factor=2.0, mode="nearest"),
                nn.Conv2d(dim, dim // 2, 3, padding=1),
            )
        else:
            self.resample = nn.Sequential(
                nn.ZeroPad2d((0, 1, 0, 1)),
                nn.Conv2d(dim, dim, 3, stride=2),
            )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.resample(x)


class Encoder(nn.Module):
    def __init__(self, dims: tuple[int, ...], channels: int, blocks: int):
        super().__init__()
        self.conv_in = nn.Conv2d(3, dims[0], 3, padding=1)
        self.down_blocks = nn.ModuleList()
        in_dim = dims[0]
        for index, dim in enumerate(dims):
            self.down_blocks.append(ResidualBlock(in_dim, dim))
            self.down_blocks.extend(ResidualBlock(dim, dim) for _ in range(blocks - 1))
            if index < len(dims) - 1:
                self.down_blocks.append(Resample(dim, up=False))
            in_dim = dim
        self.mid_block = MidBlock(dims[-1])
        self.norm_out = RMSNorm2D(dims[-1])
        self.conv_out = nn.Conv2d(dims[-1], 2 * channels, 3, padding=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.conv_in(x)
        for layer in self.down_blocks:
            x = layer(x)
        return self.conv_out(
            F.silu(self.norm_out(self.mid_block(x)), inplace=not torch.is_grad_enabled())
        )


class UpBlock(nn.Module):
    def __init__(self, in_dim: int, out_dim: int, blocks: int, up: bool):
        super().__init__()
        self.resnets = nn.ModuleList((ResidualBlock(in_dim, out_dim),))
        self.resnets.extend(ResidualBlock(out_dim, out_dim) for _ in range(blocks))
        self.upsamplers = nn.ModuleList((Resample(out_dim, up=True),)) if up else nn.ModuleList()

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        for layer in self.resnets:
            x = layer(x)
        for layer in self.upsamplers:
            x = layer(x)
        return x


class Decoder(nn.Module):
    def __init__(self, dims: tuple[int, ...], channels: int, blocks: int):
        super().__init__()
        self.conv_in = nn.Conv2d(channels, dims[-1], 3, padding=1)
        self.mid_block = MidBlock(dims[-1])
        self.up_blocks = nn.ModuleList()
        in_dim = dims[-1]
        for index, dim in enumerate(reversed(dims)):
            up = index < len(dims) - 1
            self.up_blocks.append(UpBlock(in_dim, dim, blocks, up))
            in_dim = dim // 2
        self.norm_out = RMSNorm2D(dims[0])
        self.conv_out = nn.Conv2d(dims[0], 3, 3, padding=1)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        x = self.mid_block(self.conv_in(x))
        for layer in self.up_blocks:
            x = layer(x)
        return self.conv_out(F.silu(self.norm_out(x), inplace=not torch.is_grad_enabled()))


class QwenVAE(nn.Module):
    def __init__(self, base: int = 96, channels: int = 16, blocks: int = 2):
        super().__init__()
        dims = (base, base * 2, base * 4, base * 4)
        self.encoder = Encoder(dims, channels, blocks)
        self.quant_conv = nn.Conv2d(2 * channels, 2 * channels, 1)
        self.post_quant_conv = nn.Conv2d(channels, channels, 1)
        self.decoder = Decoder(dims, channels, blocks)

    def encode(self, x: torch.Tensor) -> torch.Tensor:
        return self.quant_conv(self.encoder(x)).chunk(2, dim=1)[0]

    def decode(self, x: torch.Tensor) -> torch.Tensor:
        return self.decoder(self.post_quant_conv(x)).clamp(-1, 1)
