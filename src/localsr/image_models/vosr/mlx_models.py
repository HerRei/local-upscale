"""Native Apple Silicon MLX implementation of VOSR 2.0 (LightningDiT, DINOv2-L/14, QwenVAE).

Matches the PyTorch modules in ``dit.py``, ``dino.py``, and ``vae.py`` and uses MLX fused
SDPA, RMSNorm, LayerNorm, NHWC Conv2d, and compiled blocks. Controlled via
``LOCALSR_VOSR_MLX`` (default on Apple Silicon when MLX is available) and
``LOCALSR_VOSR_MLX_VAE_DTYPE`` (``fp32`` default for reference parity, or ``bf16``).
"""

from __future__ import annotations

import math
import os
from functools import lru_cache
from typing import Any

import mlx.core as mx
import mlx.nn as nn
import numpy as np
import torch

MLX_CACHE_LIMIT = 256 * 2**20


def mlx_vosr_enabled() -> bool:
    return os.environ.get("LOCALSR_VOSR_MLX", "1") != "0"


def mlx_vosr_dtype(default: torch.dtype = torch.bfloat16) -> mx.Dtype:
    override = os.environ.get("LOCALSR_VOSR_MLX_DTYPE", "").strip().lower()
    if override == "fp16":
        return mx.float16
    if override == "bf16":
        return mx.bfloat16
    if override == "fp32":
        return mx.float32
    return mx.float16 if default == torch.float16 else mx.bfloat16


def mlx_vosr_vae_dtype() -> mx.Dtype:
    override = os.environ.get("LOCALSR_VOSR_MLX_VAE_DTYPE", "fp32").strip().lower()
    if override == "bf16":
        return mx.bfloat16
    return mx.float32


def mlx_vosr_vae_enabled() -> bool:
    raw = os.environ.get("LOCALSR_VOSR_MLX_VAE")
    if raw is not None:
        return raw != "0"
    # On PyTorch 2.15 MPS, PyTorch FP32 QwenVAE beats MLX FP32 QwenVAE (+19.9% total,
    # +30.5% decode), so default to PyTorch MPS FP32 VAE unless opting into bf16 VAE.
    return mlx_vosr_vae_dtype() != mx.float32


def _to_mx(t: torch.Tensor, dtype: mx.Dtype) -> mx.array:
    return mx.array(t.detach().cpu().float().numpy()).astype(dtype)


def _conv_w(t: torch.Tensor, dtype: mx.Dtype) -> mx.array:
    # PyTorch Conv2d weight: (O, I, kH, kW) -> MLX NHWC Conv2d weight: (O, kH, kW, I)
    arr = t.detach().cpu().float().permute(0, 2, 3, 1).contiguous().numpy()
    return mx.array(arr).astype(dtype)


def _linear(x: mx.array, w: mx.array, b: mx.array | None = None) -> mx.array:
    if b is None:
        return x @ w.T
    return mx.addmm(b, x, w.T)


# ---------------------------------------------------------------------------
# 1. MLX Qwen-Image 2D VAE
# ---------------------------------------------------------------------------
class MLXQwenVAE:
    """NHWC MLX port of ``QwenVAE`` (Encoder + Decoder)."""

    def __init__(self, weights: dict[str, mx.array], dtype: mx.Dtype = mx.float32) -> None:
        self.w = weights
        self.dtype = dtype

    def _rms_norm(self, x: mx.array, prefix: str) -> mx.array:
        gamma = self.w[f"{prefix}.gamma"]
        # F.normalize(x, dim=1) * sqrt(C) * gamma  ==  rms_norm(x, gamma, eps=1e-12)
        return mx.fast.rms_norm(x.astype(mx.float32), gamma.astype(mx.float32), 1e-12).astype(
            x.dtype
        )

    def _conv2d(self, x: mx.array, prefix: str, *, stride: int = 1, padding: int = 0) -> mx.array:
        y = mx.conv2d(x, self.w[f"{prefix}.weight"], stride=stride, padding=padding)
        b = self.w.get(f"{prefix}.bias")
        return y + b if b is not None else y

    def _resblock(self, x: mx.array, prefix: str) -> mx.array:
        h = self._conv2d(
            nn.silu(self._rms_norm(x, f"{prefix}.norm1")), f"{prefix}.conv1", padding=1
        )
        h = self._conv2d(
            nn.silu(self._rms_norm(h, f"{prefix}.norm2")), f"{prefix}.conv2", padding=1
        )
        if f"{prefix}.conv_shortcut.weight" in self.w:
            x = self._conv2d(x, f"{prefix}.conv_shortcut")
        return h + x

    def _spatial_attn(self, x: mx.array, prefix: str) -> mx.array:
        b, h, w, c = x.shape
        qkv = self._conv2d(self._rms_norm(x, f"{prefix}.norm"), f"{prefix}.to_qkv")
        qkv = qkv.reshape(b, h * w, 3, c)
        q = qkv[:, :, 0, :][:, None, :, :]
        k = qkv[:, :, 1, :][:, None, :, :]
        v = qkv[:, :, 2, :][:, None, :, :]
        scale = c**-0.5
        # Chunk queries if spatial tokens > 4096 to match bounded memory behavior
        if h * w > 4096:
            parts = [
                mx.fast.scaled_dot_product_attention(q[:, :, s : s + 1024, :], k, v, scale=scale)
                for s in range(0, h * w, 1024)
            ]
            out = mx.concatenate(parts, axis=2)
        else:
            out = mx.fast.scaled_dot_product_attention(q, k, v, scale=scale)
        out = out.reshape(b, h, w, c)
        return self._conv2d(out, f"{prefix}.proj") + x

    def _mid_block(self, x: mx.array, prefix: str) -> mx.array:
        x = self._resblock(x, f"{prefix}.resnets.0")
        x = self._spatial_attn(x, f"{prefix}.attentions.0")
        return self._resblock(x, f"{prefix}.resnets.1")

    def _downsample(self, x: mx.array, prefix: str) -> mx.array:
        x = mx.pad(x, [(0, 0), (0, 1), (0, 1), (0, 0)])
        return self._conv2d(x, f"{prefix}.resample.1", stride=2, padding=0)

    def _upsample(self, x: mx.array, prefix: str) -> mx.array:
        b, h, w, c = x.shape
        x = mx.broadcast_to(x[:, :, None, :, None, :], (b, h, 2, w, 2, c)).reshape(
            b, h * 2, w * 2, c
        )
        return self._conv2d(x, f"{prefix}.resample.1", stride=1, padding=1)

    def encode(self, x_nchw: mx.array) -> mx.array:
        x = x_nchw.transpose(0, 2, 3, 1).astype(self.dtype)
        x = self._conv2d(x, "encoder.conv_in", padding=1)
        idx = 0
        while True:
            if f"encoder.down_blocks.{idx}.conv1.weight" in self.w:
                x = self._resblock(x, f"encoder.down_blocks.{idx}")
            elif f"encoder.down_blocks.{idx}.resample.1.weight" in self.w:
                x = self._downsample(x, f"encoder.down_blocks.{idx}")
                mx.eval(x)
            else:
                break
            idx += 1
        x = self._mid_block(x, "encoder.mid_block")
        x = self._conv2d(
            nn.silu(self._rms_norm(x, "encoder.norm_out")), "encoder.conv_out", padding=1
        )
        x = self._conv2d(x, "quant_conv")
        mean = mx.split(x, 2, axis=-1)[0]
        return mean.transpose(0, 3, 1, 2).astype(mx.float32)

    def decode(self, z_nchw: mx.array) -> mx.array:
        x = z_nchw.transpose(0, 2, 3, 1).astype(self.dtype)
        x = self._conv2d(x, "post_quant_conv")
        x = self._conv2d(x, "decoder.conv_in", padding=1)
        x = self._mid_block(x, "decoder.mid_block")
        mx.eval(x)
        up_idx = 0
        while f"decoder.up_blocks.{up_idx}.resnets.0.conv1.weight" in self.w:
            r_idx = 0
            while f"decoder.up_blocks.{up_idx}.resnets.{r_idx}.conv1.weight" in self.w:
                x = self._resblock(x, f"decoder.up_blocks.{up_idx}.resnets.{r_idx}")
                r_idx += 1
            if f"decoder.up_blocks.{up_idx}.upsamplers.0.resample.1.weight" in self.w:
                x = self._upsample(x, f"decoder.up_blocks.{up_idx}.upsamplers.0")
            mx.eval(x)
            up_idx += 1
        x = self._conv2d(
            nn.silu(self._rms_norm(x, "decoder.norm_out")), "decoder.conv_out", padding=1
        )
        return mx.clip(x.transpose(0, 3, 1, 2).astype(mx.float32), -1.0, 1.0)

    @classmethod
    def from_torch(cls, vae: torch.nn.Module, dtype: mx.Dtype = mx.float32) -> MLXQwenVAE:
        weights: dict[str, mx.array] = {}
        for name, param in vae.state_dict().items():
            if param.ndim == 4:
                weights[name] = _conv_w(param, dtype)
            elif name.endswith(".gamma"):
                weights[name] = mx.array(param.detach().cpu().float().reshape(-1).numpy()).astype(
                    dtype
                )
            else:
                weights[name] = _to_mx(param, dtype)
        mx.eval(*weights.values())
        return cls(weights, dtype=dtype)


# ---------------------------------------------------------------------------
# 2. MLX DINOv2 ViT-L/14 (18 blocks)
# ---------------------------------------------------------------------------
class MLXDinoVisionTransformer:
    """MLX port of ``DinoVisionTransformer`` with cached interpolated pos_embed."""

    def __init__(
        self,
        weights: dict[str, mx.array],
        *,
        patch_size: int = 14,
        num_heads: int = 16,
        depth: int = 18,
        dtype: mx.Dtype = mx.bfloat16,
        pos_embed_torch: torch.Tensor | None = None,
    ) -> None:
        self.w = weights
        self.patch_size = patch_size
        self.num_heads = num_heads
        self.depth = depth
        self.dtype = dtype
        self._pos_embed_torch = pos_embed_torch
        self._pos_cache: dict[tuple[int, int], mx.array] = {}

    def _pos_embed_for(self, h: int, w: int) -> mx.array:
        key = (h, w)
        cached = self._pos_cache.get(key)
        if cached is not None:
            return cached
        pos = self._pos_embed_torch
        assert pos is not None
        npatch = (h // self.patch_size) * (w // self.patch_size)
        n_orig = pos.shape[1] - 1
        if npatch == n_orig and h == w:
            arr = _to_mx(pos, self.dtype)
        else:
            pf = pos.float()
            cls_pe = pf[:, 0]
            patch_pe = pf[:, 1:]
            dim = pf.shape[-1]
            side = int(math.sqrt(n_orig))
            w0 = h // self.patch_size + 0.1
            h0 = w // self.patch_size + 0.1
            interp = torch.nn.functional.interpolate(
                patch_pe.reshape(1, side, side, dim).permute(0, 3, 1, 2),
                scale_factor=(w0 / side, h0 / side),
                mode="bicubic",
            )
            interp = interp.permute(0, 2, 3, 1).reshape(1, -1, dim)
            full = torch.cat((cls_pe.unsqueeze(0), interp), dim=1)
            arr = _to_mx(full, self.dtype)
        mx.eval(arr)
        self._pos_cache[key] = arr
        return arr

    def _block(self, x: mx.array, idx: int) -> mx.array:
        p = f"blocks.{idx}"
        b, n, c = x.shape
        head_dim = c // self.num_heads
        h1 = mx.fast.layer_norm(x, self.w[f"{p}.norm1.weight"], self.w[f"{p}.norm1.bias"], 1e-6)
        qkv = _linear(h1, self.w[f"{p}.attn.qkv.weight"], self.w[f"{p}.attn.qkv.bias"])
        qkv = qkv.reshape(b, n, 3, self.num_heads, head_dim)
        q = qkv[:, :, 0].transpose(0, 2, 1, 3)
        k = qkv[:, :, 1].transpose(0, 2, 1, 3)
        v = qkv[:, :, 2].transpose(0, 2, 1, 3)
        attn = mx.fast.scaled_dot_product_attention(q, k, v, scale=head_dim**-0.5)
        attn = attn.transpose(0, 2, 1, 3).reshape(b, n, c)
        attn = _linear(attn, self.w[f"{p}.attn.proj.weight"], self.w[f"{p}.attn.proj.bias"])
        x = x + attn * self.w[f"{p}.ls1.gamma"]

        h2 = mx.fast.layer_norm(x, self.w[f"{p}.norm2.weight"], self.w[f"{p}.norm2.bias"], 1e-6)
        mlp = nn.gelu(_linear(h2, self.w[f"{p}.mlp.fc1.weight"], self.w[f"{p}.mlp.fc1.bias"]))
        mlp = _linear(mlp, self.w[f"{p}.mlp.fc2.weight"], self.w[f"{p}.mlp.fc2.bias"])
        return x + mlp * self.w[f"{p}.ls2.gamma"]

    def __call__(self, x_nchw: mx.array) -> mx.array:
        b, _, h, w = x_nchw.shape
        x = x_nchw.transpose(0, 2, 3, 1).astype(self.dtype)
        x = (
            mx.conv2d(
                x,
                self.w["patch_embed.proj.weight"],
                stride=self.patch_size,
                padding=0,
            )
            + self.w["patch_embed.proj.bias"]
        )
        x = x.reshape(b, -1, x.shape[-1])
        cls_tok = mx.broadcast_to(self.w["cls_token"], (b, 1, x.shape[-1]))
        x = mx.concatenate([cls_tok, x], axis=1)
        x = x + self._pos_embed_for(h, w)
        for idx in range(self.depth):
            x = self._block(x, idx)
        return x[:, 1:, :]

    @classmethod
    def from_torch(
        cls, encoder: torch.nn.Module, dtype: mx.Dtype = mx.bfloat16
    ) -> MLXDinoVisionTransformer:
        weights: dict[str, mx.array] = {}
        pos_torch = encoder.pos_embed.detach().cpu().clone()
        for name, param in encoder.state_dict().items():
            if name == "pos_embed":
                continue
            if name == "patch_embed.proj.weight":
                weights[name] = _conv_w(param, dtype)
            else:
                weights[name] = _to_mx(param, dtype)
        mx.eval(*weights.values())
        return cls(
            weights,
            patch_size=int(encoder.patch_size),
            num_heads=int(encoder.blocks[0].attn.num_heads),
            depth=len(encoder.blocks),
            dtype=dtype,
            pos_embed_torch=pos_torch,
        )


# ---------------------------------------------------------------------------
# 3. MLX LightningDiT (36 blocks, 1.4B)
# ---------------------------------------------------------------------------
@lru_cache(maxsize=8)
def _dit_rotary_angles(side: int, half_head: int, train_side: int) -> tuple[mx.array, mx.array]:
    freq = 1.0 / (10000.0 ** (np.arange(0, half_head, 2, dtype=np.float32) / half_head))
    pos = np.arange(side, dtype=np.float32) / side * train_side
    axes = np.repeat(np.outer(pos, freq), 2, axis=-1)
    h_grid = np.broadcast_to(axes[:, None, :], (side, side, half_head))
    w_grid = np.broadcast_to(axes[None, :, :], (side, side, half_head))
    angles = np.concatenate([h_grid, w_grid], axis=-1).reshape(1, 1, side * side, 2 * half_head)
    cos = mx.array(np.cos(angles))
    sin = mx.array(np.sin(angles))
    mx.eval(cos, sin)
    return cos, sin


def _dit_rotate(x: mx.array, cos: mx.array, sin: mx.array) -> mx.array:
    pairs = x.reshape(*x.shape[:-1], -1, 2)
    even, odd = pairs[..., 0], pairs[..., 1]
    swapped = mx.stack((-odd, even), axis=-1).reshape(x.shape)
    return x * cos + swapped * sin


def _dit_rms_norm(x: mx.array, weight: mx.array) -> mx.array:
    return mx.fast.rms_norm(x.astype(mx.float32), weight.astype(mx.float32), 1e-6).astype(x.dtype)


class MLXLightningDiT:
    """MLX port of VOSR 2.0 ``LightningDiT`` with precomputed constant t=1 modulation."""

    def __init__(
        self,
        weights: dict[str, mx.array],
        *,
        dim: int = 1536,
        heads: int = 24,
        depth: int = 36,
        channels: int = 16,
        train_side: int = 32,
        dtype: mx.Dtype = mx.bfloat16,
    ) -> None:
        self.w = weights
        self.dim = dim
        self.heads = heads
        self.head_dim = dim // heads
        self.half_head = self.head_dim // 2
        self.depth = depth
        self.channels = channels
        self.train_side = train_side
        self.dtype = dtype
        self._precompute_t1()

    def _precompute_t1(self) -> None:
        # VOSR is strictly 1-step at t=1: precompute c, cond, per-block modulation, and final shift/scale.
        freqs = np.exp(-math.log(10000.0) * np.arange(128, dtype=np.float32) / 128.0)
        angles = freqs[None, :]  # t = 1.0
        t_in = mx.array(np.concatenate([np.cos(angles), np.sin(angles)], axis=-1)).astype(
            self.dtype
        )
        c = _linear(
            nn.silu(
                _linear(t_in, self.w["t_embedder.mlp.0.weight"], self.w["t_embedder.mlp.0.bias"])
            ),
            self.w["t_embedder.mlp.2.weight"],
            self.w["t_embedder.mlp.2.bias"],
        )
        cond = _linear(nn.silu(c), self.w["t_block.1.weight"], self.w["t_block.1.bias"]).reshape(
            1, 6, self.dim
        )
        self._block_mods: list[tuple[mx.array, ...]] = []
        for idx in range(self.depth):
            table = self.w[f"blocks.{idx}.scale_shift_table"][None, :, :] + cond
            s1, sc1, g1, s2, sc2, g2 = [t for t in mx.split(table, 6, axis=1)]
            self._block_mods.append((s1, 1.0 + sc1, g1, s2, 1.0 + sc2, g2))
        fin = _linear(
            nn.silu(c),
            self.w["final_layer.adaLN_modulation.1.weight"],
            self.w["final_layer.adaLN_modulation.1.bias"],
        )[:, None, :]
        fin_shift, fin_scale = mx.split(fin, 2, axis=-1)
        self._fin_shift = fin_shift
        self._fin_scale_plus1 = 1.0 + fin_scale
        mx.eval(
            *[t for mod in self._block_mods for t in mod],
            self._fin_shift,
            self._fin_scale_plus1,
        )

    def _block(self, x: mx.array, z: mx.array, idx: int, cos: mx.array, sin: mx.array) -> mx.array:
        p = f"blocks.{idx}"
        b, length, dim = x.shape
        s1, sc1, g1, s2, sc2, g2 = self._block_mods[idx]

        # Self-attention
        h = _dit_rms_norm(x, self.w[f"{p}.norm1.weight"]) * sc1 + s1
        qkv = _linear(h, self.w[f"{p}.attn.qkv.weight"], self.w[f"{p}.attn.qkv.bias"])
        qkv = qkv.reshape(b, length, 3, self.heads, self.head_dim)
        q = _dit_rotate(
            _dit_rms_norm(qkv[:, :, 0].transpose(0, 2, 1, 3), self.w[f"{p}.attn.q_norm.weight"]),
            cos,
            sin,
        )
        k = _dit_rotate(
            _dit_rms_norm(qkv[:, :, 1].transpose(0, 2, 1, 3), self.w[f"{p}.attn.k_norm.weight"]),
            cos,
            sin,
        )
        v = qkv[:, :, 2].transpose(0, 2, 1, 3)
        attn_out = mx.fast.scaled_dot_product_attention(q, k, v, scale=self.head_dim**-0.5)
        attn_out = _linear(
            attn_out.transpose(0, 2, 1, 3).reshape(b, length, dim),
            self.w[f"{p}.attn.proj.weight"],
            self.w[f"{p}.attn.proj.bias"],
        )
        x = x + g1 * attn_out

        # Cross-attention
        cq = _linear(
            x, self.w[f"{p}.cross_attn.q_linear.weight"], self.w[f"{p}.cross_attn.q_linear.bias"]
        )
        ck = _linear(
            z, self.w[f"{p}.cross_attn.k_linear.weight"], self.w[f"{p}.cross_attn.k_linear.bias"]
        )
        cv = _linear(
            z, self.w[f"{p}.cross_attn.v_linear.weight"], self.w[f"{p}.cross_attn.v_linear.bias"]
        )
        cq = _dit_rms_norm(
            cq.reshape(b, length, self.heads, self.head_dim).transpose(0, 2, 1, 3),
            self.w[f"{p}.cross_attn.q_norm.weight"],
        )
        ck = _dit_rms_norm(
            ck.reshape(b, z.shape[1], self.heads, self.head_dim).transpose(0, 2, 1, 3),
            self.w[f"{p}.cross_attn.k_norm.weight"],
        )
        cv = cv.reshape(b, z.shape[1], self.heads, self.head_dim).transpose(0, 2, 1, 3)
        ca_out = mx.fast.scaled_dot_product_attention(cq, ck, cv, scale=self.head_dim**-0.5)
        ca_out = _linear(
            ca_out.transpose(0, 2, 1, 3).reshape(b, length, dim),
            self.w[f"{p}.cross_attn.proj.weight"],
            self.w[f"{p}.cross_attn.proj.bias"],
        )
        x = x + ca_out

        # SwiGLU MLP
        hm = _dit_rms_norm(x, self.w[f"{p}.norm2.weight"]) * sc2 + s2
        ab = _linear(hm, self.w[f"{p}.mlp.w12.weight"], self.w[f"{p}.mlp.w12.bias"])
        a, b_part = mx.split(ab, 2, axis=-1)
        mlp_out = _linear(
            nn.silu(a) * b_part, self.w[f"{p}.mlp.w3.weight"], self.w[f"{p}.mlp.w3.bias"]
        )
        return x + g2 * mlp_out

    def __call__(self, x_nchw: mx.array, z_cond: mx.array) -> mx.array:
        b, _, height, width = x_nchw.shape
        side = height // 2
        if height != width or height % 2:
            raise ValueError("VOSR DiT tiles must be square with even latent dimensions.")
        # PatchEmbed (Conv2d k=2, s=2)
        x = x_nchw.transpose(0, 2, 3, 1).astype(self.dtype)
        x = (
            mx.conv2d(x, self.w["x_embedder.proj.weight"], stride=2, padding=0)
            + self.w["x_embedder.proj.bias"]
        )
        x = x.reshape(b, side * side, self.dim)

        # Vision projection: LayerNorm -> fc1 -> gelu(tanh) -> fc2
        z = mx.fast.layer_norm(
            z_cond.astype(self.dtype), self.w["layer_norm.weight"], self.w["layer_norm.bias"], 1e-5
        )
        z = nn.gelu_approx(_linear(z, self.w["mlp_ca.fc1.weight"], self.w["mlp_ca.fc1.bias"]))
        z = _linear(z, self.w["mlp_ca.fc2.weight"], self.w["mlp_ca.fc2.bias"])

        cos, sin = _dit_rotary_angles(side, self.half_head, self.train_side)
        cos_d, sin_d = cos.astype(self.dtype), sin.astype(self.dtype)

        for idx in range(self.depth):
            x = self._block(x, z, idx, cos_d, sin_d)
            if (idx + 1) % 6 == 0:
                mx.eval(x)

        out = (
            _dit_rms_norm(x, self.w["final_layer.norm_final.weight"]) * self._fin_scale_plus1
            + self._fin_shift
        )
        out = _linear(out, self.w["final_layer.linear.weight"], self.w["final_layer.linear.bias"])
        out = out.reshape(b, side, side, 2, 2, self.channels)
        out = out.transpose(0, 5, 1, 3, 2, 4).reshape(b, self.channels, height, width)
        return out.astype(mx.float32)

    @classmethod
    def from_torch(cls, dit: torch.nn.Module, dtype: mx.Dtype = mx.bfloat16) -> MLXLightningDiT:
        weights: dict[str, mx.array] = {}
        for name, param in dit.state_dict().items():
            if name.startswith("feat_rope."):
                continue
            if name == "x_embedder.proj.weight":
                weights[name] = _conv_w(param, dtype)
            else:
                weights[name] = _to_mx(param, dtype)
        mx.eval(*weights.values())
        return cls(
            weights,
            dim=int(dit.x_embedder.proj.out_channels),
            heads=int(dit.blocks[0].attn.heads),
            depth=len(dit.blocks),
            channels=int(dit.channels),
            train_side=int(dit.train_side),
            dtype=dtype,
        )


class MLXVosrBackend:
    """Drop-in MLX execution helper attached to ``Vosr`` on Apple Silicon."""

    def __init__(
        self,
        dit: MLXLightningDiT,
        encoder: MLXDinoVisionTransformer,
        vae: MLXQwenVAE | None,
        dtype: mx.Dtype = mx.bfloat16,
    ) -> None:
        self.dit = dit
        self.encoder = encoder
        self.vae = vae
        self.dtype = dtype

    def encode_vae(self, crop: torch.Tensor) -> torch.Tensor:
        assert self.vae is not None
        with mx.stream(mx.gpu):
            arr = mx.array(crop.detach().cpu().float().numpy())
            out = self.vae.encode(arr)
            mx.eval(out)
            return torch.from_numpy(np.array(out)).to(device=crop.device, dtype=torch.float32)

    def decode_vae(self, latent: torch.Tensor) -> torch.Tensor:
        assert self.vae is not None
        with mx.stream(mx.gpu):
            arr = mx.array(latent.detach().cpu().float().numpy())
            out = self.vae.decode(arr)
            mx.eval(out)
            return torch.from_numpy(np.array(out))

    def encode_vision(self, norm_rgb: torch.Tensor) -> torch.Tensor:
        with mx.stream(mx.gpu):
            arr = mx.array(norm_rgb.detach().cpu().float().numpy())
            out = self.encoder(arr).astype(mx.float32)
            mx.eval(out)
            return torch.from_numpy(np.array(out)).to(device=norm_rgb.device)

    def run_dit(self, x_cat: torch.Tensor, cond: torch.Tensor) -> torch.Tensor:
        with mx.stream(mx.gpu):
            x_mx = mx.array(x_cat.detach().cpu().float().numpy())
            z_mx = mx.array(cond.detach().cpu().float().numpy())
            out = self.dit(x_mx, z_mx)
            mx.eval(out)
            out_np = np.array(out)
            if not np.isfinite(out_np).all():
                raise RuntimeError("VOSR MLX DiT produced non-finite values.")
            return torch.from_numpy(out_np).to(device=x_cat.device, dtype=torch.float32)

    def run_vision_and_dit(self, norm_rgb: torch.Tensor, x_cat: torch.Tensor) -> torch.Tensor:
        """Run DINOv2 + LightningDiT together in MLX with zero host bounce between them."""
        with mx.stream(mx.gpu):
            rgb_mx = mx.array(norm_rgb.detach().cpu().float().numpy())
            x_mx = mx.array(x_cat.detach().cpu().float().numpy())
            cond_mx = self.encoder(rgb_mx)
            out = self.dit(x_mx, cond_mx)
            mx.eval(out)
            out_np = np.array(out)
            if not np.isfinite(out_np).all():
                raise RuntimeError("VOSR MLX produced non-finite values.")
            return torch.from_numpy(out_np).to(device=x_cat.device, dtype=torch.float32)

    def clear_cache(self) -> None:
        mx.clear_cache()

    @property
    def nbytes(self) -> int:
        total = 0
        for part in (self.dit, self.encoder, self.vae):
            if part is None:
                continue
            for arr in part.w.values():
                total += int(arr.nbytes)
        return total

    @classmethod
    def from_vosr(
        cls,
        dit: torch.nn.Module,
        encoder: torch.nn.Module,
        vae: torch.nn.Module | None,
        *,
        dtype: mx.Dtype = mx.bfloat16,
        vae_dtype: mx.Dtype = mx.float32,
    ) -> MLXVosrBackend:
        prev = mx.set_cache_limit(MLX_CACHE_LIMIT)
        if prev < MLX_CACHE_LIMIT:
            mx.set_cache_limit(prev)
        mlx_dit = MLXLightningDiT.from_torch(dit, dtype=dtype)
        mlx_enc = MLXDinoVisionTransformer.from_torch(encoder, dtype=dtype)
        mlx_vae = MLXQwenVAE.from_torch(vae, dtype=vae_dtype) if vae is not None else None
        return cls(mlx_dit, mlx_enc, mlx_vae, dtype=dtype)

    @classmethod
    def from_bundle_paths(
        cls,
        paths: dict[str, Any],
        *,
        dtype: mx.Dtype = mx.bfloat16,
        vae_dtype: mx.Dtype = mx.float32,
        load_vae: bool = True,
        cancel_event: Any = None,
    ) -> MLXVosrBackend:
        """Load VOSR safetensors and DINOv2 directly into MLX with zero duplicate PyTorch weights."""
        from localsr.image_models.kandinsky_sr.safetensors_pread import (
            iter_safetensors_pread,
            read_safetensors_header,
        )

        from .dino import DinoVisionTransformer
        from .dit import LightningDiT
        from .vae import QwenVAE

        prev = mx.set_cache_limit(MLX_CACHE_LIMIT)
        if prev < MLX_CACHE_LIMIT:
            mx.set_cache_limit(prev)

        def _load_st(meta_mod: torch.nn.Module, path: Any, dt: mx.Dtype, *, is_vae: bool = False):
            expected = meta_mod.state_dict()
            entries = read_safetensors_header(path)
            if {e.name for e in entries} != expected.keys():
                raise ValueError(
                    f"The tensor names in {path.name} do not match its VOSR component."
                )
            for e in entries:
                if e.shape != expected[e.name].shape:
                    raise ValueError(f"The tensor {e.name!r} in {path.name} has the wrong shape.")
            weights: dict[str, mx.array] = {}
            for name, val in iter_safetensors_pread(path, cancel_event=cancel_event):
                if name.startswith("feat_rope."):
                    del val
                    continue
                if is_vae and name.endswith(".gamma"):
                    arr = mx.array(val.float().reshape(-1).numpy()).astype(dt)
                elif val.ndim == 4:
                    arr = _conv_w(val, dt)
                else:
                    arr = _to_mx(val, dt)
                mx.eval(arr)
                weights[name] = arr
                del val
            return weights

        with torch.device("meta"):
            vae_meta = QwenVAE() if load_vae else None
            enc_meta = DinoVisionTransformer()
            dit_meta = LightningDiT()

        if vae_meta is not None:
            vae_w = _load_st(vae_meta, paths["vae"], vae_dtype, is_vae=True)
            mlx_vae: MLXQwenVAE | None = MLXQwenVAE(vae_w, dtype=vae_dtype)
        else:
            mlx_vae = None

        checkpoint = torch.load(paths["encoder"], map_location="cpu", weights_only=True, mmap=True)
        enc_w: dict[str, mx.array] = {}
        pos_torch: torch.Tensor | None = None
        for name, target in enc_meta.state_dict().items():
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled while loading the VOSR visual encoder.")
            value = checkpoint.pop(name, None)
            if not isinstance(value, torch.Tensor) or value.shape != target.shape:
                raise ValueError(
                    f"The visual encoder weight {name!r} is missing or has the wrong shape."
                )
            if name == "pos_embed":
                pos_torch = value.detach().cpu().clone()
            elif name == "patch_embed.proj.weight":
                arr = _conv_w(value, dtype)
                mx.eval(arr)
                enc_w[name] = arr
            else:
                arr = _to_mx(value, dtype)
                mx.eval(arr)
                enc_w[name] = arr
            del value
        del checkpoint
        mlx_enc = MLXDinoVisionTransformer(
            enc_w,
            patch_size=int(enc_meta.patch_size),
            num_heads=int(enc_meta.blocks[0].attn.num_heads),
            depth=len(enc_meta.blocks),
            dtype=dtype,
            pos_embed_torch=pos_torch,
        )

        dit_w = _load_st(dit_meta, paths["transformer"], dtype, is_vae=False)
        mlx_dit = MLXLightningDiT(
            dit_w,
            dim=int(dit_meta.x_embedder.proj.out_channels),
            heads=int(dit_meta.blocks[0].attn.heads),
            depth=len(dit_meta.blocks),
            channels=int(dit_meta.channels),
            train_side=int(dit_meta.train_side),
            dtype=dtype,
        )
        mx.clear_cache()
        return cls(mlx_dit, mlx_enc, mlx_vae, dtype=dtype)
