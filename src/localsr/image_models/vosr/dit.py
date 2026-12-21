"""Inference layers for the VOSR 2.0 LightningDiT checkpoint.

Adapted from cswry/VOSR (Apache-2.0), whose LightningDiT credits Jingfeng Yao,
DiT and SiT. Keeps the 1.4B one-step layers and their checkpoint names.
"""

from __future__ import annotations

import math
import os
from functools import partial

import torch
from torch import nn
from torch.nn import functional as F


class RMSNorm(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.weight = nn.Parameter(torch.ones(dim))

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return F.rms_norm(x.float(), (x.shape[-1],), eps=1e-6).type_as(x) * self.weight


class PatchEmbed(nn.Module):
    def __init__(self, channels: int, dim: int):
        super().__init__()
        self.proj = nn.Conv2d(channels, dim, 2, stride=2)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.proj(x).flatten(2).transpose(1, 2)


class SwiGLU(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        inner = int(2 / 3 * (4 * dim))
        self.w12 = nn.Linear(dim, 2 * inner)
        self.w3 = nn.Linear(inner, dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        a, b = self.w12(x).chunk(2, dim=-1)
        return self.w3(F.silu(a) * b)


class VisionProjection(nn.Module):
    def __init__(self, vision_dim: int, dim: int):
        super().__init__()
        self.fc1 = nn.Linear(vision_dim, dim * 3)
        self.fc2 = nn.Linear(dim * 3, dim)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.fc2(F.gelu(self.fc1(x), approximate="tanh"))


def rotary_angles(side: int, half_head: int, train_side: int, device=None) -> tuple:
    freq = 1 / (10000 ** (torch.arange(0, half_head, 2, device=device).float() / half_head))
    pos = torch.arange(side, device=device).float() / side * train_side
    axes = torch.outer(pos, freq).repeat_interleave(2, dim=-1)
    angles = torch.cat(
        (axes[:, None, :].expand(-1, side, -1), axes[None, :, :].expand(side, -1, -1)),
        dim=-1,
    ).flatten(0, 1)
    return angles.cos(), angles.sin()


def rotate(x: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor) -> torch.Tensor:
    even, odd = x.unflatten(-1, (-1, 2)).unbind(-1)
    swapped = torch.stack((-odd, even), dim=-1).flatten(-2)
    c = cos if cos.dtype == x.dtype else cos.to(x.dtype)
    s = sin if sin.dtype == x.dtype else sin.to(x.dtype)
    return (x * c + swapped * s).contiguous()


class Rotary(nn.Module):
    def __init__(self, side: int, half_head: int):
        super().__init__()
        if (
            os.environ.get("LOCALSR_VOSR_LIGHT_IMPORTS", "1").strip() != "0"
            and torch.empty(0).device.type == "meta"
        ):
            # Avoid meta-tensor pow/cos/sin decompositions (which lazily import torch._dynamo/sympy);
            # load_safetensors materializes freqs_cos and freqs_sin from the checkpoint.
            cos = torch.empty((side * side, half_head * 2), dtype=torch.float32)
            sin = torch.empty((side * side, half_head * 2), dtype=torch.float32)
        else:
            cos, sin = rotary_angles(side, half_head, side)
        self.register_buffer("freqs_cos", cos)
        self.register_buffer("freqs_sin", sin)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return rotate(x, self.freqs_cos, self.freqs_sin)


class Attention(nn.Module):
    def __init__(self, dim: int, heads: int):
        super().__init__()
        self.heads = heads
        self.qkv = nn.Linear(dim, 3 * dim)
        self.q_norm = RMSNorm(dim // heads)
        self.k_norm = RMSNorm(dim // heads)
        self.proj = nn.Linear(dim, dim)
        self.attend = F.scaled_dot_product_attention

    def forward(self, x: torch.Tensor, rope) -> torch.Tensor:
        batch, length, dim = x.shape
        q, k, v = (
            self.qkv(x)
            .reshape(batch, length, 3, self.heads, dim // self.heads)
            .permute(2, 0, 3, 1, 4)
            .unbind(0)
        )
        x = self.attend(rope(self.q_norm(q)), rope(self.k_norm(k)), v)
        return self.proj(x.transpose(1, 2).reshape(batch, length, dim))


class CrossAttention(nn.Module):
    def __init__(self, dim: int, heads: int):
        super().__init__()
        self.heads = heads
        self.q_linear = nn.Linear(dim, dim)
        self.k_linear = nn.Linear(dim, dim)
        self.v_linear = nn.Linear(dim, dim)
        self.q_norm = RMSNorm(dim // heads)
        self.k_norm = RMSNorm(dim // heads)
        self.proj = nn.Linear(dim, dim)
        self.attend = F.scaled_dot_product_attention

    def forward(self, x: torch.Tensor, cond: torch.Tensor) -> torch.Tensor:
        q = self.q_linear(x).unflatten(-1, (self.heads, -1)).transpose(1, 2)
        k = self.k_linear(cond).unflatten(-1, (self.heads, -1)).transpose(1, 2)
        v = self.v_linear(cond).unflatten(-1, (self.heads, -1)).transpose(1, 2)
        x = self.attend(self.q_norm(q), self.k_norm(k), v)
        return self.proj(x.transpose(1, 2).flatten(-2))


class DiTBlock(nn.Module):
    def __init__(self, dim: int, heads: int):
        super().__init__()
        self.norm1 = RMSNorm(dim)
        self.norm2 = RMSNorm(dim)
        self.attn = Attention(dim, heads)
        self.mlp = SwiGLU(dim)
        if (
            os.environ.get("LOCALSR_VOSR_LIGHT_IMPORTS", "1").strip() != "0"
            and torch.empty(0).device.type == "meta"
        ):
            self.scale_shift_table = nn.Parameter(torch.empty(6, dim))
        else:
            self.scale_shift_table = nn.Parameter(torch.randn(6, dim) / dim**0.5)
        self.cross_attn = CrossAttention(dim, heads)

    def forward(self, x: torch.Tensor, c: torch.Tensor, z: torch.Tensor, rope) -> torch.Tensor:
        shift1, scale1, gate1, shift2, scale2, gate2 = (
            self.scale_shift_table[None] + c.unflatten(-1, (6, -1))
        ).chunk(6, dim=1)
        x = x + gate1 * self.attn(self.norm1(x) * (1 + scale1) + shift1, rope)
        x = x + self.cross_attn(x, z)
        return x + gate2 * self.mlp(self.norm2(x) * (1 + scale2) + shift2)


class Timestep(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.mlp = nn.Sequential(nn.Linear(256, dim), nn.SiLU(), nn.Linear(dim, dim))

    def forward(self, time: torch.Tensor) -> torch.Tensor:
        freqs = torch.exp(-math.log(10000) * torch.arange(128, dtype=torch.float32) / 128)
        angles = time[:, None].float() * freqs.to(time.device)[None]
        return self.mlp(torch.cat((angles.cos(), angles.sin()), dim=-1))


class FinalLayer(nn.Module):
    def __init__(self, dim: int, channels: int):
        super().__init__()
        self.norm_final = RMSNorm(dim)
        self.linear = nn.Linear(dim, 4 * channels)
        self.adaLN_modulation = nn.Sequential(nn.SiLU(), nn.Linear(dim, 2 * dim))

    def forward(self, x: torch.Tensor, c: torch.Tensor) -> torch.Tensor:
        shift, scale = self.adaLN_modulation(c).unsqueeze(1).chunk(2, dim=-1)
        return self.linear(self.norm_final(x) * (1 + scale) + shift)


class LightningDiT(nn.Module):
    def __init__(
        self,
        dim: int = 1536,
        heads: int = 24,
        depth: int = 36,
        vision_dim: int = 1024,
        channels: int = 16,
        train_side: int = 32,
    ):
        super().__init__()
        self.train_side = train_side
        self.half_head = dim // heads // 2
        self.channels = channels
        self.x_embedder = PatchEmbed(2 * channels, dim)
        self.t_embedder = Timestep(dim)
        self.feat_rope = Rotary(train_side, self.half_head)
        self.t_block = nn.Sequential(nn.SiLU(), nn.Linear(dim, 6 * dim))
        self.blocks = nn.ModuleList(DiTBlock(dim, heads) for _ in range(depth))
        self.final_layer = FinalLayer(dim, channels)
        self.layer_norm = nn.LayerNorm(vision_dim)
        self.mlp_ca = VisionProjection(vision_dim, dim)
        self._t1_cache: (
            tuple[tuple[int, torch.device, torch.dtype, int], tuple[torch.Tensor, torch.Tensor]]
            | None
        ) = None

    def forward(self, x: torch.Tensor, z: torch.Tensor) -> torch.Tensor:
        batch, _, height, width = x.shape
        side = height // 2
        if height != width or height % 2:
            raise ValueError("VOSR DiT tiles must be square with even latent dimensions.")
        x = self.x_embedder(x)
        t_param = self.t_embedder.mlp[0].weight
        t_key = (batch, x.device, x.dtype, id(t_param))
        cached_t = getattr(self, "_t1_cache", None)
        if not torch.is_grad_enabled() and cached_t is not None and cached_t[0] == t_key:
            c, cond = cached_t[1]
        else:
            c = self.t_embedder(torch.ones(batch, device=x.device))
            cond = self.t_block(c)
            if not torch.is_grad_enabled():
                self._t1_cache = (t_key, (c, cond))
        z = self.mlp_ca(self.layer_norm(z))
        if side != self.train_side:
            cos, sin = rotary_angles(side, self.half_head, self.train_side, x.device)
            rope = partial(rotate, cos=cos.to(x.dtype), sin=sin.to(x.dtype))
        else:
            rope = partial(
                rotate,
                cos=self.feat_rope.freqs_cos.to(x.dtype),
                sin=self.feat_rope.freqs_sin.to(x.dtype),
            )
        for block in self.blocks:
            x = block(x, cond, z, rope)
        x = self.final_layer(x, c).reshape(batch, side, side, 2, 2, self.channels)
        return x.permute(0, 5, 1, 3, 2, 4).reshape(batch, self.channels, height, width)
