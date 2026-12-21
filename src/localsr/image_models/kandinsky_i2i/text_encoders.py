"""Pure-PyTorch Qwen2.5-VL-7B and CLIP ViT-L/14 text encoders for Kandinsky 5.0 I2I Lite.

Requires zero ``transformers`` or ``accelerate`` imports: uses only ``torch``, ``numpy``,
``regex``, ``PIL``, and ``PreadSafetensorsReader``. Supports both in-process INT8 linear
quantisation and disk-streamed BF16 decoder layers (loading one layer at a time through
pread so host RAM stays <= 3.3 GB and VRAM stays <= 4.4 GiB during Phase 1).
"""

from __future__ import annotations

import html
import json
import math
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np
import regex as re
import torch
import torch.nn as nn
import torch.nn.functional as F
from PIL import Image

from .pread_loader import (
    DEFAULT_QUANT_CHUNK_ROWS,
    Q8_BLOCK,
    PreadSafetensorsReader,
    assert_no_meta_tensors,
    assign_tensor,
    replace_linear_with_q8,
)

# Exact Kandinsky5I2IPipeline prompt template (diffusers/pipelines/kandinsky5/pipeline_kandinsky_i2i.py).
KANDINSKY_I2I_PROMPT_TEMPLATE = (
    "<|im_start|>system\n"
    "You are a prompt engineer. Based on the provided source image (first image) and target "
    "image (second image), create an interesting text prompt that can be used together with "
    "the source image to create the target image:<|im_end|>"
    "<|im_start|>user{}<|vision_start|><|image_pad|><|vision_end|><|im_end|>"
)
KANDINSKY_I2I_ENCODE_START_IDX = 54

# Environment switches for Qwen2.5-VL encoder optimizations (re-measured on PyTorch 2.15.0 MPS):
# defaults keep only wins whose 95% CI excludes zero on Torch 2.15; 2.13-only or neutral
# paths remain opt-in switches.
FUSED_RMSNORM_ENV = "LOCALSR_KANDINSKY_FUSED_RMSNORM"
LINEAR_PATCH_EMBED_ENV = "LOCALSR_KANDINSKY_LINEAR_PATCH_EMBED"
ZERO_SYNC_VISION_ENV = "LOCALSR_KANDINSKY_ZERO_SYNC_VISION"
BATCHED_WINDOW_SDPA_ENV = "LOCALSR_KANDINSKY_BATCHED_WINDOW_SDPA"
SDPA_GQA_ENV = "LOCALSR_KANDINSKY_SDPA_GQA"
SHARED_CFG_ENCODE_ENV = "LOCALSR_KANDINSKY_SHARED_CFG_ENCODE"


def _env_flag(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in {"0", "false", "no", "off", ""}


def _fused_rmsnorm_enabled() -> bool:
    return _env_flag(FUSED_RMSNORM_ENV, default=True)


def _linear_patch_embed_enabled() -> bool:
    return _env_flag(LINEAR_PATCH_EMBED_ENV, default=False)


def _zero_sync_vision_enabled() -> bool:
    return _env_flag(ZERO_SYNC_VISION_ENV, default=True)


def _batched_window_sdpa_enabled() -> bool:
    return _env_flag(BATCHED_WINDOW_SDPA_ENV, default=False)


def _sdpa_gqa_enabled() -> bool:
    return _env_flag(SDPA_GQA_ENV, default=False)


def _shared_cfg_encode_enabled() -> bool:
    return _env_flag(SHARED_CFG_ENCODE_ENV, default=True)


# Qwen2 BPE pre-tokenisation regex (matching Qwen2TokenizerFast).
_QWEN2_PAT = re.compile(
    r"""(?i:'s|'t|'re|'ve|'m|'ll|'d)|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}| ?[^\s\p{L}\p{N}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+"""
)
# CLIP BPE pre-tokenisation regex (matching OpenAI CLIP SimpleTokenizer).
_CLIP_PAT = re.compile(
    r"""<\|startoftext\|>|<\|endoftext\|>|'s|'t|'re|'ve|'m|'ll|'d|[\p{L}]+|[\p{N}]|[^\s\p{L}\p{N}]+""",
    re.IGNORECASE,
)

QWEN2_SPECIAL_TOKENS: dict[str, int] = {
    "<|endoftext|>": 151643,
    "<|im_start|>": 151644,
    "<|im_end|>": 151645,
    "<|vision_start|>": 151652,
    "<|vision_end|>": 151653,
    "<|vision_pad|>": 151654,
    "<|image_pad|>": 151655,
    "<|video_pad|>": 151656,
}

CLIP_IMAGE_MEAN = (0.48145466, 0.4578275, 0.40821073)
CLIP_IMAGE_STD = (0.26862954, 0.26130258, 0.27577711)


def prompt_clean(text: str) -> str:
    """Clean prompt text as ``Kandinsky5I2IPipeline`` does (unescape HTML twice, collapse spaces)."""
    cleaned = html.unescape(html.unescape(text)).strip()
    return re.sub(r"\s+", " ", cleaned).strip()


@lru_cache(maxsize=1)
def bytes_to_unicode() -> dict[int, str]:
    """GPT-2 / Qwen2 / CLIP reversible byte-to-unicode table."""
    bs = (
        list(range(ord("!"), ord("~") + 1))
        + list(range(ord("¡"), ord("¬") + 1))
        + list(range(ord("®"), ord("ÿ") + 1))
    )
    cs = bs[:]
    n = 0
    for b in range(256):
        if b not in bs:
            bs.append(b)
            cs.append(256 + n)
            n += 1
    return dict(zip(bs, (chr(c) for c in cs), strict=True))


def _load_bpe_ranks(merges_path: str | Path) -> dict[tuple[str, str], int]:
    ranks: dict[tuple[str, str], int] = {}
    with Path(merges_path).open("r", encoding="utf-8") as handle:
        idx = 0
        for line in handle:
            line = line.rstrip("\r\n")
            if not line or line.startswith("#version"):
                continue
            parts = line.split(" ")
            if len(parts) == 2:
                ranks[(parts[0], parts[1])] = idx
                idx += 1
    return ranks


def _bpe_merge(word: tuple[str, ...], ranks: dict[tuple[str, str], int]) -> tuple[str, ...]:
    if len(word) <= 1:
        return word
    while True:
        best_pair: tuple[str, str] | None = None
        best_rank = 10**18
        for i in range(len(word) - 1):
            pair = (word[i], word[i + 1])
            rank = ranks.get(pair)
            if rank is not None and rank < best_rank:
                best_rank = rank
                best_pair = pair
        if best_pair is None:
            break
        first, second = best_pair
        merged: list[str] = []
        i = 0
        n = len(word)
        while i < n:
            if i < n - 1 and word[i] == first and word[i + 1] == second:
                merged.append(first + second)
                i += 2
            else:
                merged.append(word[i])
                i += 1
        word = tuple(merged)
        if len(word) == 1:
            break
    return word


class Qwen2BPE:
    """Byte-level BPE tokenizer matching Qwen2.5-VL's ``vocab.json`` and ``merges.txt``."""

    def __init__(
        self,
        vocab_path: str | Path,
        merges_path: str | Path,
        special_tokens: dict[str, int] | None = None,
    ) -> None:
        self.vocab: dict[str, int] = json.loads(Path(vocab_path).read_text(encoding="utf-8"))
        self.ranks = _load_bpe_ranks(merges_path)
        self.special: dict[str, int] = dict(special_tokens or {})
        for tok, default_id in QWEN2_SPECIAL_TOKENS.items():
            if tok in self.vocab:
                self.special.setdefault(tok, self.vocab[tok])
            elif special_tokens is None:
                self.special.setdefault(tok, default_id)
        for tok, tid in self.special.items():
            self.vocab.setdefault(tok, tid)
        self.byte_encoder = bytes_to_unicode()
        self._cache: dict[str, list[int]] = {}
        escaped = "|".join(re.escape(k) for k in sorted(self.special, key=len, reverse=True))
        self._special_re = re.compile(f"({escaped})") if escaped else None

    def _encode_chunk(self, token: str) -> list[int]:
        cached = self._cache.get(token)
        if cached is not None:
            return cached
        encoded = "".join(self.byte_encoder[b] for b in token.encode("utf-8"))
        pieces = _bpe_merge(tuple(encoded), self.ranks)
        ids = [self.vocab[p] for p in pieces if p in self.vocab]
        self._cache[token] = ids
        return ids

    def encode(self, text: str) -> list[int]:
        ids: list[int] = []
        segments = self._special_re.split(text) if self._special_re is not None else [text]
        for seg in segments:
            if not seg:
                continue
            if seg in self.special:
                ids.append(self.special[seg])
            else:
                for piece in _QWEN2_PAT.findall(seg):
                    ids.extend(self._encode_chunk(piece))
        return ids


class CLIPBPE:
    """OpenAI CLIP BPE tokenizer matching ``openai/clip-vit-large-patch14``."""

    def __init__(
        self,
        vocab_path: str | Path,
        merges_path: str | Path,
        *,
        bos_token_id: int | None = None,
        eos_token_id: int | None = None,
        pad_token_id: int | None = None,
    ) -> None:
        self.vocab: dict[str, int] = json.loads(Path(vocab_path).read_text(encoding="utf-8"))
        self.ranks = _load_bpe_ranks(merges_path)
        self.byte_encoder = bytes_to_unicode()
        self.bos_token_id = (
            self.vocab.get("<|startoftext|>", 49406) if bos_token_id is None else bos_token_id
        )
        self.eos_token_id = (
            self.vocab.get("<|endoftext|>", 49407) if eos_token_id is None else eos_token_id
        )
        self.pad_token_id = self.eos_token_id if pad_token_id is None else pad_token_id
        self._cache: dict[str, list[int]] = {}

    def _encode_word(self, word: str) -> list[int]:
        cached = self._cache.get(word)
        if cached is not None:
            return cached
        encoded = "".join(self.byte_encoder[b] for b in word.encode("utf-8"))
        if not encoded:
            return []
        symbols = tuple(encoded[:-1]) + (encoded[-1] + "</w>",)
        pieces = _bpe_merge(symbols, self.ranks)
        ids = [self.vocab[p] for p in pieces if p in self.vocab]
        self._cache[word] = ids
        return ids

    def encode_padded(self, text: str, max_length: int = 77) -> torch.Tensor:
        cleaned = re.sub(r"\s+", " ", html.unescape(html.unescape(text))).strip().lower()
        tokens = [self.bos_token_id]
        for match in _CLIP_PAT.findall(cleaned):
            if match == "<|startoftext|>":
                tokens.append(self.bos_token_id)
            elif match == "<|endoftext|>":
                tokens.append(self.eos_token_id)
            else:
                tokens.extend(self._encode_word(match))
        if len(tokens) > max_length - 1:
            tokens = tokens[: max_length - 1]
        tokens.append(self.eos_token_id)
        if len(tokens) < max_length:
            tokens.extend([self.pad_token_id] * (max_length - len(tokens)))
        return torch.tensor([tokens], dtype=torch.long)


# ---------------------------------------------------------------------------
# Qwen2.5-VL image preprocessing
# ---------------------------------------------------------------------------


def smart_resize(
    height: int,
    width: int,
    *,
    factor: int = 28,
    min_pixels: int = 3136,
    max_pixels: int = 12845056,
) -> tuple[int, int]:
    """Qwen2VLImageProcessor ``smart_resize``: align to ``factor`` within pixel bounds."""
    h_bar = max(factor, round(height / factor) * factor)
    w_bar = max(factor, round(width / factor) * factor)
    if h_bar * w_bar > max_pixels:
        beta = math.sqrt((height * width) / max_pixels)
        h_bar = max(factor, math.floor(height / beta / factor) * factor)
        w_bar = max(factor, math.floor(width / beta / factor) * factor)
    elif h_bar * w_bar < min_pixels:
        beta = math.sqrt(min_pixels / (height * width))
        h_bar = math.ceil(height * beta / factor) * factor
        w_bar = math.ceil(width * beta / factor) * factor
    return int(h_bar), int(w_bar)


def preprocess_qwen_image(
    image: Image.Image,
    *,
    patch_size: int = 14,
    temporal_patch_size: int = 2,
    merge_size: int = 2,
    min_pixels: int = 3136,
    max_pixels: int = 12845056,
) -> tuple[torch.Tensor, torch.Tensor]:
    """Preprocess an RGB PIL image into Qwen2.5-VL ``pixel_values`` and ``image_grid_thw``.

    Follows ``Kandinsky5I2IPipeline._encode_prompt_qwen`` (which halves the source image
    before passing it to ``Qwen2VLProcessor``).
    """
    rgb = image.convert("RGB")
    half_w = max(1, rgb.width // 2)
    half_h = max(1, rgb.height // 2)
    halved = rgb.resize((half_w, half_h))
    factor = patch_size * merge_size
    resized_h, resized_w = smart_resize(
        halved.height,
        halved.width,
        factor=factor,
        min_pixels=min_pixels,
        max_pixels=max_pixels,
    )
    resized = halved.resize((resized_w, resized_h), Image.Resampling.BICUBIC)
    arr = np.asarray(resized, dtype=np.float32) / 255.0
    mean = np.asarray(CLIP_IMAGE_MEAN, dtype=np.float32)
    std = np.asarray(CLIP_IMAGE_STD, dtype=np.float32)
    arr = (arr - mean) / std
    # (H, W, C) -> (T=temporal_patch_size, C, H, W)
    chw = np.transpose(arr, (2, 0, 1))
    patches = np.repeat(chw[None, ...], temporal_patch_size, axis=0)
    grid_t = patches.shape[0] // temporal_patch_size
    grid_h = resized_h // patch_size
    grid_w = resized_w // patch_size
    channel = patches.shape[1]
    patches = patches.reshape(
        grid_t,
        temporal_patch_size,
        channel,
        grid_h // merge_size,
        merge_size,
        patch_size,
        grid_w // merge_size,
        merge_size,
        patch_size,
    )
    patches = patches.transpose(0, 3, 6, 4, 7, 2, 1, 5, 8)
    flat = patches.reshape(
        grid_t * grid_h * grid_w,
        channel * temporal_patch_size * patch_size * patch_size,
    )
    pixel_values = torch.from_numpy(np.ascontiguousarray(flat))
    grid_thw = torch.tensor([[grid_t, grid_h, grid_w]], dtype=torch.long)
    return pixel_values, grid_thw


# ---------------------------------------------------------------------------
# Qwen2.5-VL-7B-Instruct pure-PyTorch encoder (no lm_head)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Qwen2_5_VLConfig:
    vocab_size: int = 152064
    hidden_size: int = 3584
    intermediate_size: int = 18944
    num_hidden_layers: int = 28
    num_attention_heads: int = 28
    num_key_value_heads: int = 4
    rms_norm_eps: float = 1e-6
    rope_theta: float = 1_000_000.0
    mrope_section: tuple[int, int, int] = (16, 24, 24)
    # Vision tower
    vision_depth: int = 32
    vision_hidden_size: int = 1280
    vision_intermediate_size: int = 3420
    vision_num_heads: int = 16
    vision_in_chans: int = 3
    vision_out_hidden_size: int = 3584
    vision_patch_size: int = 14
    vision_temporal_patch_size: int = 2
    vision_spatial_merge_size: int = 2
    vision_window_size: int = 112
    vision_fullatt_block_indexes: tuple[int, ...] = (7, 15, 23, 31)
    # Special tokens
    image_token_id: int = 151655
    vision_start_token_id: int = 151652
    vision_end_token_id: int = 151653
    eos_token_id: int = 151645
    pad_token_id: int = 151643
    prompt_template_encode_start_idx: int = KANDINSKY_I2I_ENCODE_START_IDX


class _RMSNorm(nn.Module):
    def __init__(self, hidden_size: int, eps: float = 1e-6) -> None:
        super().__init__()
        self.weight = nn.Parameter(torch.ones(hidden_size))
        self.eps = eps

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        if _fused_rmsnorm_enabled() and x.dtype == self.weight.dtype and hasattr(F, "rms_norm"):
            return F.rms_norm(x, (x.shape[-1],), self.weight, self.eps)
        dtype = x.dtype
        x_f = x.float()
        variance = x_f.pow(2).mean(-1, keepdim=True)
        out = x_f * torch.rsqrt(variance + self.eps)
        return (self.weight.float() * out).to(dtype)


def _rotate_half(x: torch.Tensor) -> torch.Tensor:
    x1 = x[..., : x.shape[-1] // 2]
    x2 = x[..., x.shape[-1] // 2 :]
    return torch.cat((-x2, x1), dim=-1)


def _apply_rotary_pos_emb_vision(
    q: torch.Tensor, k: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor
) -> tuple[torch.Tensor, torch.Tensor]:
    orig_q_dtype, orig_k_dtype = q.dtype, k.dtype
    q_f, k_f = q.float(), k.float()
    cos_f = cos.unsqueeze(-2).float()
    sin_f = sin.unsqueeze(-2).float()
    q_embed = (q_f * cos_f) + (_rotate_half(q_f) * sin_f)
    k_embed = (k_f * cos_f) + (_rotate_half(k_f) * sin_f)
    return q_embed.to(orig_q_dtype), k_embed.to(orig_k_dtype)


class _QwenVisionPatchEmbed(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.patch_size = cfg.vision_patch_size
        self.temporal_patch_size = cfg.vision_temporal_patch_size
        self.in_channels = cfg.vision_in_chans
        self.embed_dim = cfg.vision_hidden_size
        kernel = (self.temporal_patch_size, self.patch_size, self.patch_size)
        self.proj = nn.Conv3d(
            self.in_channels, self.embed_dim, kernel_size=kernel, stride=kernel, bias=False
        )

    def forward(self, hidden_states: torch.Tensor) -> torch.Tensor:
        target_dtype = self.proj.weight.dtype
        if _linear_patch_embed_enabled():
            # Opt-in GEMM equivalent for Torch 2.13 MPS Conv3d (pytorch#155060); Torch 2.15
            # runs Conv3d natively on Metal so the full-tower gain vanishes (CI crosses 0).
            flat = hidden_states.reshape(-1, self.proj.weight[0].numel()).to(dtype=target_dtype)
            return F.linear(flat, self.proj.weight.flatten(1))
        patches = hidden_states.view(
            -1, self.in_channels, self.temporal_patch_size, self.patch_size, self.patch_size
        )
        return self.proj(patches.to(dtype=target_dtype)).view(-1, self.embed_dim)


class _QwenVisionAttention(nn.Module):
    def __init__(self, dim: int, num_heads: int) -> None:
        super().__init__()
        self.num_heads = num_heads
        self.head_dim = dim // num_heads
        self.qkv = nn.Linear(dim, dim * 3, bias=True)
        self.proj = nn.Linear(dim, dim, bias=True)

    def forward(
        self,
        hidden_states: torch.Tensor,
        cu_seqlens: torch.Tensor | None,
        rotary_pos_emb: tuple[torch.Tensor, torch.Tensor],
        *,
        lengths: tuple[int, ...] | None = None,
        window_groups: tuple[tuple[int, int, int], ...] | None = None,
    ) -> torch.Tensor:
        seq_length = hidden_states.shape[0]
        q, k, v = (
            self.qkv(hidden_states)
            .reshape(seq_length, 3, self.num_heads, self.head_dim)
            .permute(1, 0, 2, 3)
            .unbind(0)
        )
        cos, sin = rotary_pos_emb
        q, k = _apply_rotary_pos_emb_vision(q, k, cos, sin)
        if window_groups is not None:
            if len(window_groups) == 1 and window_groups[0][1] == 1:
                attn_out = (
                    F.scaled_dot_product_attention(
                        q.transpose(0, 1).unsqueeze(0),
                        k.transpose(0, 1).unsqueeze(0),
                        v.transpose(0, 1).unsqueeze(0),
                        is_causal=False,
                    )
                    .squeeze(0)
                    .transpose(0, 1)
                    .reshape(seq_length, -1)
                )
            else:
                parts = []
                for offset, count, win_len in window_groups:
                    end = offset + count * win_len
                    qg = (
                        q[offset:end]
                        .reshape(count, win_len, self.num_heads, self.head_dim)
                        .transpose(1, 2)
                    )
                    kg = (
                        k[offset:end]
                        .reshape(count, win_len, self.num_heads, self.head_dim)
                        .transpose(1, 2)
                    )
                    vg = (
                        v[offset:end]
                        .reshape(count, win_len, self.num_heads, self.head_dim)
                        .transpose(1, 2)
                    )
                    og = F.scaled_dot_product_attention(qg, kg, vg, is_causal=False)
                    parts.append(og.transpose(1, 2).reshape(count * win_len, -1))
                attn_out = torch.cat(parts, dim=0)
            return self.proj(attn_out)
        q = q.transpose(0, 1).unsqueeze(0)
        k = k.transpose(0, 1).unsqueeze(0)
        v = v.transpose(0, 1).unsqueeze(0)
        # Split per window / sequence segment via precomputed lengths (or cu_seqlens fallback).
        if lengths is None:
            assert cu_seqlens is not None
            lengths = tuple((cu_seqlens[1:] - cu_seqlens[:-1]).tolist())
        if len(lengths) == 1:
            attn_out = F.scaled_dot_product_attention(q, k, v, is_causal=False)
        else:
            qs = torch.split(q, lengths, dim=2)
            ks = torch.split(k, lengths, dim=2)
            vs = torch.split(v, lengths, dim=2)
            parts = [
                F.scaled_dot_product_attention(qi, ki, vi, is_causal=False)
                for qi, ki, vi in zip(qs, ks, vs, strict=True)
            ]
            attn_out = torch.cat(parts, dim=2)
        attn_out = attn_out.squeeze(0).transpose(0, 1).reshape(seq_length, -1)
        return self.proj(attn_out)


class _QwenVisionMLP(nn.Module):
    def __init__(self, dim: int, hidden_dim: int) -> None:
        super().__init__()
        self.gate_proj = nn.Linear(dim, hidden_dim, bias=True)
        self.up_proj = nn.Linear(dim, hidden_dim, bias=True)
        self.down_proj = nn.Linear(hidden_dim, dim, bias=True)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.down_proj(F.silu(self.gate_proj(x)) * self.up_proj(x))


class _QwenVisionBlock(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.norm1 = _RMSNorm(cfg.vision_hidden_size, eps=cfg.rms_norm_eps)
        self.norm2 = _RMSNorm(cfg.vision_hidden_size, eps=cfg.rms_norm_eps)
        self.attn = _QwenVisionAttention(cfg.vision_hidden_size, cfg.vision_num_heads)
        self.mlp = _QwenVisionMLP(cfg.vision_hidden_size, cfg.vision_intermediate_size)

    def forward(
        self,
        hidden_states: torch.Tensor,
        cu_seqlens: torch.Tensor | None,
        rotary_pos_emb: tuple[torch.Tensor, torch.Tensor],
        *,
        lengths: tuple[int, ...] | None = None,
        window_groups: tuple[tuple[int, int, int], ...] | None = None,
    ) -> torch.Tensor:
        hidden_states = hidden_states + self.attn(
            self.norm1(hidden_states),
            cu_seqlens=cu_seqlens,
            rotary_pos_emb=rotary_pos_emb,
            lengths=lengths,
            window_groups=window_groups,
        )
        hidden_states = hidden_states + self.mlp(self.norm2(hidden_states))
        return hidden_states


class _QwenPatchMerger(nn.Module):
    def __init__(self, dim: int, context_dim: int, spatial_merge_size: int) -> None:
        super().__init__()
        self.hidden_size = context_dim * (spatial_merge_size**2)
        self.ln_q = _RMSNorm(context_dim, eps=1e-6)
        self.mlp = nn.Sequential(
            nn.Linear(self.hidden_size, self.hidden_size, bias=True),
            nn.GELU(),
            nn.Linear(self.hidden_size, dim, bias=True),
        )

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.mlp(self.ln_q(x).view(-1, self.hidden_size))


class _QwenVisionTower(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.cfg = cfg
        self.spatial_merge_size = cfg.vision_spatial_merge_size
        self.patch_size = cfg.vision_patch_size
        self.fullatt_block_indexes = set(cfg.vision_fullatt_block_indexes)
        self.window_size = cfg.vision_window_size
        self.spatial_merge_unit = self.spatial_merge_size * self.spatial_merge_size
        self.patch_embed = _QwenVisionPatchEmbed(cfg)
        self.blocks = nn.ModuleList([_QwenVisionBlock(cfg) for _ in range(cfg.vision_depth)])
        self.merger = _QwenPatchMerger(
            cfg.vision_out_hidden_size, cfg.vision_hidden_size, cfg.vision_spatial_merge_size
        )

    @staticmethod
    def _group_contiguous_lengths(lengths: list[int]) -> tuple[tuple[int, int, int], ...]:
        groups: list[tuple[int, int, int]] = []
        offset = 0
        idx = 0
        total = len(lengths)
        while idx < total:
            win_len = lengths[idx]
            end = idx + 1
            while end < total and lengths[end] == win_len:
                end += 1
            groups.append((offset, end - idx, win_len))
            offset += (end - idx) * win_len
            idx = end
        return tuple(groups)

    def _rot_pos_emb(self, grid_list: list[list[int]], device: torch.device) -> torch.Tensor:
        head_dim = self.cfg.vision_hidden_size // self.cfg.vision_num_heads
        rotary_dim = head_dim // 2
        inv_freq = 1.0 / (
            10000.0
            ** (torch.arange(0, rotary_dim, 2, dtype=torch.float32, device=device) / rotary_dim)
        )
        pos_ids = []
        max_grid = 0
        for t, h, w in grid_list:
            max_grid = max(max_grid, h, w)
            hpos = torch.arange(h, device=device).unsqueeze(1).expand(-1, w)
            hpos = (
                hpos.reshape(
                    h // self.spatial_merge_size,
                    self.spatial_merge_size,
                    w // self.spatial_merge_size,
                    self.spatial_merge_size,
                )
                .permute(0, 2, 1, 3)
                .flatten()
            )
            wpos = torch.arange(w, device=device).unsqueeze(0).expand(h, -1)
            wpos = (
                wpos.reshape(
                    h // self.spatial_merge_size,
                    self.spatial_merge_size,
                    w // self.spatial_merge_size,
                    self.spatial_merge_size,
                )
                .permute(0, 2, 1, 3)
                .flatten()
            )
            pos_ids.append(torch.stack([hpos, wpos], dim=-1).repeat(t, 1))
        pos = torch.cat(pos_ids, dim=0)
        seq = torch.arange(max_grid, device=device, dtype=torch.float32)
        freqs_table = torch.outer(seq, inv_freq)
        return freqs_table[pos].flatten(1)

    def _get_window_index(
        self, grid_list: list[list[int]], device: torch.device
    ) -> tuple[torch.Tensor, list[int], list[int]]:
        window_indices: list[torch.Tensor] = []
        win_lengths: list[int] = []
        full_lengths: list[int] = []
        window_index_id = 0
        vit_merger_window_size = max(
            1, self.window_size // self.spatial_merge_size // self.patch_size
        )
        for grid_t, grid_h, grid_w in grid_list:
            for _ in range(grid_t):
                full_lengths.append(grid_h * grid_w)
            llm_h = grid_h // self.spatial_merge_size
            llm_w = grid_w // self.spatial_merge_size
            index = torch.arange(grid_t * llm_h * llm_w).reshape(grid_t, llm_h, llm_w)
            pad_h = (
                vit_merger_window_size - llm_h % vit_merger_window_size
            ) % vit_merger_window_size
            pad_w = (
                vit_merger_window_size - llm_w % vit_merger_window_size
            ) % vit_merger_window_size
            num_win_h = (llm_h + pad_h) // vit_merger_window_size
            num_win_w = (llm_w + pad_w) // vit_merger_window_size
            index_padded = F.pad(index, (0, pad_w, 0, pad_h), "constant", -100)
            index_padded = (
                index_padded.reshape(
                    grid_t, num_win_h, vit_merger_window_size, num_win_w, vit_merger_window_size
                )
                .permute(0, 1, 3, 2, 4)
                .reshape(
                    grid_t, num_win_h * num_win_w, vit_merger_window_size, vit_merger_window_size
                )
            )
            seqlens = (index_padded != -100).sum([2, 3]).reshape(-1).tolist()
            valid = index_padded.reshape(-1)
            valid = valid[valid != -100]
            window_indices.append(valid + window_index_id)
            for seq_len in seqlens:
                if seq_len > 0:
                    win_lengths.append(int(seq_len) * self.spatial_merge_unit)
            window_index_id += grid_t * llm_h * llm_w
        return torch.cat(window_indices, dim=0).to(device), win_lengths, full_lengths

    def forward(self, pixel_values: torch.Tensor, grid_thw: torch.Tensor) -> torch.Tensor:
        device = pixel_values.device
        # Read the tiny (N, 3) grid metadata once on CPU so the 32 vision blocks perform
        # zero device-to-host readbacks.
        grid_list = grid_thw.tolist()
        hidden_states = self.patch_embed(pixel_values)
        rotary = self._rot_pos_emb(grid_list, device)
        window_index, win_lengths, full_lengths = self._get_window_index(grid_list, device)
        use_zero_sync = _zero_sync_vision_enabled()
        use_bwin = use_zero_sync and _batched_window_sdpa_enabled()
        win_groups = self._group_contiguous_lengths(win_lengths) if use_bwin else None
        full_groups = self._group_contiguous_lengths(full_lengths) if use_bwin else None
        win_lens_tuple = tuple(win_lengths) if (use_zero_sync and not use_bwin) else None
        full_lens_tuple = tuple(full_lengths) if (use_zero_sync and not use_bwin) else None
        cu_win_dev = (
            None
            if use_zero_sync
            else F.pad(
                torch.tensor(win_lengths, device=device, dtype=torch.int32).cumsum(0),
                (1, 0),
                value=0,
            )
        )
        cu_full_dev = (
            None
            if use_zero_sync
            else F.pad(
                torch.tensor(full_lengths, device=device, dtype=torch.int32).cumsum(0),
                (1, 0),
                value=0,
            )
        )

        seq_len = hidden_states.shape[0]
        hidden_states = hidden_states.reshape(
            seq_len // self.spatial_merge_unit, self.spatial_merge_unit, -1
        )[window_index, :, :].reshape(seq_len, -1)
        rotary = rotary.reshape(seq_len // self.spatial_merge_unit, self.spatial_merge_unit, -1)[
            window_index, :, :
        ].reshape(seq_len, -1)
        emb = torch.cat((rotary, rotary), dim=-1)
        position_embeddings = (emb.cos(), emb.sin())

        for idx, block in enumerate(self.blocks):
            is_full = idx in self.fullatt_block_indexes
            hidden_states = block(
                hidden_states,
                cu_seqlens=cu_full_dev if is_full else cu_win_dev,
                rotary_pos_emb=position_embeddings,
                lengths=full_lens_tuple if is_full else win_lens_tuple,
                window_groups=full_groups if is_full else win_groups,
            )

        hidden_states = self.merger(hidden_states)
        reverse_indices = torch.argsort(window_index)
        return hidden_states[reverse_indices, :]


class _QwenAttention(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.num_heads = cfg.num_attention_heads
        self.num_kv_heads = cfg.num_key_value_heads
        self.head_dim = cfg.hidden_size // cfg.num_attention_heads
        self.num_kv_groups = self.num_heads // self.num_kv_heads
        self.q_proj = nn.Linear(cfg.hidden_size, self.num_heads * self.head_dim, bias=True)
        self.k_proj = nn.Linear(cfg.hidden_size, self.num_kv_heads * self.head_dim, bias=True)
        self.v_proj = nn.Linear(cfg.hidden_size, self.num_kv_heads * self.head_dim, bias=True)
        self.o_proj = nn.Linear(self.num_heads * self.head_dim, cfg.hidden_size, bias=False)

    def forward(
        self,
        hidden_states: torch.Tensor,
        position_embeddings: tuple[torch.Tensor, torch.Tensor],
    ) -> torch.Tensor:
        bsz, seq_len, _ = hidden_states.shape
        q = (
            self.q_proj(hidden_states)
            .view(bsz, seq_len, self.num_heads, self.head_dim)
            .transpose(1, 2)
        )
        k = (
            self.k_proj(hidden_states)
            .view(bsz, seq_len, self.num_kv_heads, self.head_dim)
            .transpose(1, 2)
        )
        v = (
            self.v_proj(hidden_states)
            .view(bsz, seq_len, self.num_kv_heads, self.head_dim)
            .transpose(1, 2)
        )
        cos, sin = position_embeddings
        # cos, sin: (bsz, 1, seq_len, head_dim)
        q = (q.float() * cos + _rotate_half(q.float()) * sin).to(q.dtype)
        k = (k.float() * cos + _rotate_half(k.float()) * sin).to(k.dtype)
        if self.num_kv_groups > 1:
            if _sdpa_gqa_enabled():
                try:
                    out = F.scaled_dot_product_attention(q, k, v, is_causal=True, enable_gqa=True)
                except TypeError:
                    k = k.repeat_interleave(self.num_kv_groups, dim=1)
                    v = v.repeat_interleave(self.num_kv_groups, dim=1)
                    out = F.scaled_dot_product_attention(q, k, v, is_causal=True)
            else:
                k = k.repeat_interleave(self.num_kv_groups, dim=1)
                v = v.repeat_interleave(self.num_kv_groups, dim=1)
                out = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        else:
            out = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        out = out.transpose(1, 2).contiguous().view(bsz, seq_len, self.num_heads * self.head_dim)
        return self.o_proj(out)


class _QwenMLP(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.gate_proj = nn.Linear(cfg.hidden_size, cfg.intermediate_size, bias=False)
        self.up_proj = nn.Linear(cfg.hidden_size, cfg.intermediate_size, bias=False)
        self.down_proj = nn.Linear(cfg.intermediate_size, cfg.hidden_size, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.down_proj(F.silu(self.gate_proj(x)) * self.up_proj(x))


class _QwenDecoderLayer(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.self_attn = _QwenAttention(cfg)
        self.mlp = _QwenMLP(cfg)
        self.input_layernorm = _RMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)
        self.post_attention_layernorm = _RMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)

    def forward(
        self,
        hidden_states: torch.Tensor,
        position_embeddings: tuple[torch.Tensor, torch.Tensor],
    ) -> torch.Tensor:
        hidden_states = self.attend(hidden_states, position_embeddings)
        return self.feed_forward(hidden_states)

    def attend(self, hidden_states, position_embeddings):
        return hidden_states + self.self_attn(
            self.input_layernorm(hidden_states), position_embeddings
        )

    def feed_forward(self, hidden_states):
        return hidden_states + self.mlp(self.post_attention_layernorm(hidden_states))


class _QwenLanguageModel(nn.Module):
    def __init__(self, cfg: Qwen2_5_VLConfig) -> None:
        super().__init__()
        self.embed_tokens = nn.Embedding(cfg.vocab_size, cfg.hidden_size)
        self.layers = nn.ModuleList([_QwenDecoderLayer(cfg) for _ in range(cfg.num_hidden_layers)])
        self.norm = _RMSNorm(cfg.hidden_size, eps=cfg.rms_norm_eps)


class Qwen2_5_VLTextEncoder(nn.Module):
    """Qwen2.5-VL-7B encoder with upstream checkpoint key layout (``visual.*`` and ``model.*``)."""

    def __init__(self, cfg: Qwen2_5_VLConfig | None = None) -> None:
        super().__init__()
        self.cfg = cfg or Qwen2_5_VLConfig()
        self.visual = _QwenVisionTower(self.cfg)
        self.model = _QwenLanguageModel(self.cfg)
        self._stream_layer_sources: (
            dict[int, list[tuple[PreadSafetensorsReader, str, str]]] | None
        ) = None
        self._stream_device: torch.device | None = None
        self._stream_dtype: torch.dtype | None = None
        self._stream_int8 = False
        self._embedding_source: PreadSafetensorsReader | None = None

    def _compute_mrope(
        self,
        input_ids: torch.Tensor,
        image_grid_thw: torch.Tensor,
        device: torch.device,
    ) -> tuple[torch.Tensor, torch.Tensor]:
        """Compute 3-D multimodal RoPE ``(cos, sin)`` matching Qwen2.5-VL ``get_rope_index``."""
        ids = input_ids[0].tolist()
        seq_len = len(ids)
        pos_t = [0] * seq_len
        pos_h = [0] * seq_len
        pos_w = [0] * seq_len
        merge = self.cfg.vision_spatial_merge_size
        grid_t, grid_h, grid_w = image_grid_thw[0].tolist()
        llm_h, llm_w = grid_h // merge, grid_w // merge

        idx = 0
        cur_pos = 0
        while idx < seq_len:
            if ids[idx] == self.cfg.image_token_id:
                img_tokens = grid_t * llm_h * llm_w
                for k in range(img_tokens):
                    if idx + k >= seq_len:
                        break
                    t_i = k // (llm_h * llm_w)
                    rem = k % (llm_h * llm_w)
                    h_i = rem // llm_w
                    w_i = rem % llm_w
                    pos_t[idx + k] = cur_pos + t_i
                    pos_h[idx + k] = cur_pos + h_i
                    pos_w[idx + k] = cur_pos + w_i
                cur_pos += max(grid_t, llm_h, llm_w)
                idx += img_tokens
            else:
                pos_t[idx] = cur_pos
                pos_h[idx] = cur_pos
                pos_w[idx] = cur_pos
                cur_pos += 1
                idx += 1

        position_ids = torch.tensor(
            [pos_t, pos_h, pos_w], dtype=torch.float32, device=device
        )  # (3, S)
        head_dim = self.cfg.hidden_size // self.cfg.num_attention_heads
        inv_freq = 1.0 / (
            self.cfg.rope_theta
            ** (torch.arange(0, head_dim, 2, dtype=torch.float32, device=device) / head_dim)
        )
        # (3, S, head_dim // 2)
        freqs = torch.einsum("ts,d->tsd", position_ids, inv_freq)
        emb = torch.cat((freqs, freqs), dim=-1)  # (3, S, head_dim)
        cos_all, sin_all = emb.cos(), emb.sin()

        # Interleave M-RoPE sections [16, 24, 24] * 2 = 128 (or scaled for tiny test head_dim).
        section = list(self.cfg.mrope_section) * 2
        if sum(section) != head_dim:
            third = head_dim // 6
            half_rem = head_dim // 2 - 2 * third
            section = [half_rem, third, third] * 2
        cos_parts = [chunk[i % 3] for i, chunk in enumerate(cos_all.split(section, dim=-1))]
        sin_parts = [chunk[i % 3] for i, chunk in enumerate(sin_all.split(section, dim=-1))]
        cos = torch.cat(cos_parts, dim=-1).unsqueeze(0).unsqueeze(0)  # (1, 1, S, D)
        sin = torch.cat(sin_parts, dim=-1).unsqueeze(0).unsqueeze(0)
        return cos, sin

    def forward(
        self,
        input_ids: torch.Tensor,
        pixel_values: torch.Tensor,
        image_grid_thw: torch.Tensor,
    ) -> torch.Tensor:
        image_embeds = self.visual(pixel_values, image_grid_thw)
        return self._encode_language(input_ids, image_embeds, image_grid_thw)

    def _prepare_language_inputs(
        self,
        input_ids: torch.Tensor,
        image_embeds: torch.Tensor,
        image_grid_thw: torch.Tensor,
        *,
        cpu_input_ids: torch.Tensor | None = None,
        cpu_grid_thw: torch.Tensor | None = None,
    ) -> tuple[torch.Tensor, tuple[torch.Tensor, torch.Tensor]]:
        device = input_ids.device
        if self._embedding_source is None:
            inputs_embeds = self.model.embed_tokens(input_ids)
        else:
            inputs_embeds = self._embedding_source.get_rows("model.embed_tokens.weight", input_ids)
            inputs_embeds = inputs_embeds.to(device=device, dtype=self._stream_dtype)
        image_mask = input_ids == self.cfg.image_token_id
        ids_src = input_ids if cpu_input_ids is None else cpu_input_ids
        n_img_tokens = int((ids_src == self.cfg.image_token_id).sum().item())
        if n_img_tokens != image_embeds.shape[0]:
            raise ValueError(
                f"Image token count ({n_img_tokens}) != vision embeds ({image_embeds.shape[0]})."
            )
        inputs_embeds = inputs_embeds.clone()
        inputs_embeds[image_mask] = image_embeds.to(inputs_embeds.dtype)
        position_embeddings = self._compute_mrope(
            ids_src,
            image_grid_thw if cpu_grid_thw is None else cpu_grid_thw,
            device,
        )
        return inputs_embeds, position_embeddings

    def _encode_language_batch(
        self,
        input_ids_list: list[torch.Tensor],
        image_embeds: torch.Tensor,
        image_grid_thw: torch.Tensor,
        *,
        cpu_input_ids_list: list[torch.Tensor] | None = None,
        cpu_grid_thw: torch.Tensor | None = None,
    ) -> list[torch.Tensor]:
        """Encode one or more prompt sequences sharing ``image_embeds``.

        When decoder layers stream from disk (``stream_text_encoder=True``), running all
        sequences (positive and negative CFG prompts) through each loaded layer once halves
        disk I/O and host-to-device weight transfers with bit-exact outputs.
        """
        prepared = [
            self._prepare_language_inputs(
                ids,
                image_embeds,
                image_grid_thw,
                cpu_input_ids=None if cpu_input_ids_list is None else cpu_input_ids_list[i],
                cpu_grid_thw=cpu_grid_thw,
            )
            for i, ids in enumerate(input_ids_list)
        ]
        hidden_list = [h for h, _ in prepared]
        pos_list = [p for _, p in prepared]
        device = input_ids_list[0].device

        if self._stream_layer_sources is not None:
            stream_dev = self._stream_device or device
            stream_dtype = self._stream_dtype or hidden_list[0].dtype
            for layer_idx in range(self.cfg.num_hidden_layers):
                with torch.device("meta"):
                    layer = _QwenDecoderLayer(self.cfg)
                sources = self._stream_layer_sources[layer_idx]
                layer.eval()
                if self._embedding_source is None:
                    _load_decoder_weights(
                        layer, sources, stream_dev, stream_dtype, self._stream_int8
                    )
                    assert_no_meta_tensors(layer, f"Qwen2.5-VL layer {layer_idx}")
                    for i in range(len(hidden_list)):
                        hidden_list[i] = layer(hidden_list[i], pos_list[i])
                else:
                    attention, mlp = [], []
                    for source in sources:
                        group = (
                            attention
                            if source[2].startswith(("self_attn.", "input_layernorm."))
                            else mlp
                        )
                        group.append(source)
                    _load_decoder_weights(
                        layer, attention, stream_dev, stream_dtype, self._stream_int8
                    )
                    for i in range(len(hidden_list)):
                        hidden_list[i] = layer.attend(hidden_list[i], pos_list[i])
                    layer.self_attn.to("meta")
                    layer.input_layernorm.to("meta")
                    _load_decoder_weights(layer, mlp, stream_dev, stream_dtype, self._stream_int8)
                    for i in range(len(hidden_list)):
                        hidden_list[i] = layer.feed_forward(hidden_list[i])
                del layer
        else:
            for layer in self.model.layers:
                for i in range(len(hidden_list)):
                    hidden_list[i] = layer(hidden_list[i], pos_list[i])
        return [self.model.norm(h) for h in hidden_list]

    def _encode_language(
        self,
        input_ids: torch.Tensor,
        image_embeds: torch.Tensor,
        image_grid_thw: torch.Tensor,
    ) -> torch.Tensor:
        return self._encode_language_batch([input_ids], image_embeds, image_grid_thw)[0]


def _load_qwen_weight(model, reader, full_key, rel_key, device, dtype, quantize, chunk_rows):
    value = reader.get_tensor(full_key, clone=False)
    if (
        quantize
        and full_key.endswith(".weight")
        and value.ndim == 2
        and value.shape[1] % Q8_BLOCK == 0
        and (".self_attn." in full_key or ".mlp." in full_key or ".attn." in full_key)
        and "embed_tokens" not in full_key
        and "patch_embed" not in full_key
    ):
        replace_linear_with_q8(
            model, rel_key, value, device=device, compute_dtype=dtype, chunk_rows=chunk_rows
        )
    else:
        assign_tensor(
            model, rel_key, value.to(device=device, dtype=dtype, copy=device.type == "cpu")
        )


def _load_decoder_weights(layer, sources, device, dtype, quantize):
    for reader, full_key, rel_key in sources:
        _load_qwen_weight(layer, reader, full_key, rel_key, device, dtype, quantize, 512)


def load_qwen2_5_vl_encoder(
    shard_paths: list[Path],
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    stream_layers: bool = False,
    stream_int8: bool = False,
    tight_memory: bool = False,
    quantize_int8: bool = True,
    config: Qwen2_5_VLConfig | None = None,
) -> tuple[Qwen2_5_VLTextEncoder, list[PreadSafetensorsReader]]:
    """Load Qwen2.5-VL-7B via pread streaming without ``from_pretrained`` or ``safe_open``.

    Returns ``(encoder, open_readers)``. When ``stream_layers=True``, the 28 decoder layers stay
    on disk and ``open_readers`` remain open until the caller closes them after Phase 1.
    """
    cfg = config or Qwen2_5_VLConfig()
    stream_layers = stream_layers or tight_memory
    with torch.device("meta"):
        model = Qwen2_5_VLTextEncoder(cfg)

    readers: list[PreadSafetensorsReader] = []
    stream_sources: dict[int, list[tuple[PreadSafetensorsReader, str, str]]] = (
        {i: [] for i in range(cfg.num_hidden_layers)} if stream_layers else {}
    )
    try:
        for path in shard_paths:
            readers.append(PreadSafetensorsReader(path))
        for reader in readers:
            for key in reader.keys():
                if key == "lm_head.weight":
                    continue
                if tight_memory and key == "model.embed_tokens.weight":
                    model._embedding_source = reader
                    model.model.embed_tokens = nn.Identity()
                    continue
                if stream_layers and key.startswith("model.layers."):
                    parts = key.split(".", 3)
                    layer_idx = int(parts[2])
                    stream_sources[layer_idx].append((reader, key, parts[3]))
                    continue
                _load_qwen_weight(
                    model,
                    reader,
                    key,
                    key,
                    device,
                    compute_dtype,
                    stream_int8 if stream_layers else quantize_int8,
                    512 if stream_layers else DEFAULT_QUANT_CHUNK_ROWS,
                )
        if stream_layers:
            # Drop meta decoder shells; layers are materialized one at a time in forward().
            model.model.layers = nn.ModuleList()
            model._stream_layer_sources = stream_sources
            model._stream_device = device
            model._stream_dtype = compute_dtype
            model._stream_int8 = stream_int8
        assert_no_meta_tensors(model, "Qwen2.5-VL text encoder")
        model.requires_grad_(False).eval()
        if not stream_layers:
            for reader in readers:
                reader.close()
            readers = []
        return model, readers
    except BaseException:
        for reader in readers:
            reader.close()
        raise


# ---------------------------------------------------------------------------
# CLIP ViT-L/14 text tower (pure PyTorch)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CLIPTextConfig:
    vocab_size: int = 49408
    hidden_size: int = 768
    intermediate_size: int = 3072
    num_hidden_layers: int = 12
    num_attention_heads: int = 12
    max_position_embeddings: int = 77
    layer_norm_eps: float = 1e-5
    bos_token_id: int = 49406
    eos_token_id: int = 49407
    pad_token_id: int = 49407


class _CLIPTextEmbeddings(nn.Module):
    def __init__(self, cfg: CLIPTextConfig) -> None:
        super().__init__()
        self.token_embedding = nn.Embedding(cfg.vocab_size, cfg.hidden_size)
        self.position_embedding = nn.Embedding(cfg.max_position_embeddings, cfg.hidden_size)
        self.register_buffer(
            "position_ids",
            torch.arange(cfg.max_position_embeddings, dtype=torch.long).unsqueeze(0),
            persistent=True,
        )

    def forward(self, input_ids: torch.Tensor) -> torch.Tensor:
        seq_len = input_ids.shape[-1]
        pos = self.position_ids[:, :seq_len]
        return self.token_embedding(input_ids) + self.position_embedding(pos)


class _CLIPAttention(nn.Module):
    def __init__(self, cfg: CLIPTextConfig) -> None:
        super().__init__()
        self.num_heads = cfg.num_attention_heads
        self.head_dim = cfg.hidden_size // cfg.num_attention_heads
        self.q_proj = nn.Linear(cfg.hidden_size, cfg.hidden_size)
        self.k_proj = nn.Linear(cfg.hidden_size, cfg.hidden_size)
        self.v_proj = nn.Linear(cfg.hidden_size, cfg.hidden_size)
        self.out_proj = nn.Linear(cfg.hidden_size, cfg.hidden_size)

    def forward(self, hidden_states: torch.Tensor) -> torch.Tensor:
        bsz, seq_len, _ = hidden_states.shape
        q = (
            self.q_proj(hidden_states)
            .view(bsz, seq_len, self.num_heads, self.head_dim)
            .transpose(1, 2)
        )
        k = (
            self.k_proj(hidden_states)
            .view(bsz, seq_len, self.num_heads, self.head_dim)
            .transpose(1, 2)
        )
        v = (
            self.v_proj(hidden_states)
            .view(bsz, seq_len, self.num_heads, self.head_dim)
            .transpose(1, 2)
        )
        out = F.scaled_dot_product_attention(q, k, v, is_causal=True)
        return self.out_proj(out.transpose(1, 2).contiguous().view(bsz, seq_len, -1))


class _CLIPMLP(nn.Module):
    def __init__(self, cfg: CLIPTextConfig) -> None:
        super().__init__()
        self.fc1 = nn.Linear(cfg.hidden_size, cfg.intermediate_size)
        self.fc2 = nn.Linear(cfg.intermediate_size, cfg.hidden_size)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        h = self.fc1(x)
        # QuickGELU (matching openai/clip-vit-large-patch14 hidden_act="quick_gelu").
        h = h * torch.sigmoid(1.702 * h)
        return self.fc2(h)


class _CLIPEncoderLayer(nn.Module):
    def __init__(self, cfg: CLIPTextConfig) -> None:
        super().__init__()
        self.self_attn = _CLIPAttention(cfg)
        self.layer_norm1 = nn.LayerNorm(cfg.hidden_size, eps=cfg.layer_norm_eps)
        self.mlp = _CLIPMLP(cfg)
        self.layer_norm2 = nn.LayerNorm(cfg.hidden_size, eps=cfg.layer_norm_eps)

    def forward(self, hidden_states: torch.Tensor) -> torch.Tensor:
        hidden_states = hidden_states + self.self_attn(self.layer_norm1(hidden_states))
        hidden_states = hidden_states + self.mlp(self.layer_norm2(hidden_states))
        return hidden_states


class _CLIPEncoder(nn.Module):
    def __init__(self, cfg: CLIPTextConfig) -> None:
        super().__init__()
        self.layers = nn.ModuleList([_CLIPEncoderLayer(cfg) for _ in range(cfg.num_hidden_layers)])


class CLIPTextEncoder(nn.Module):
    """CLIP ViT-L/14 text tower (loads ``text_model.*`` keys and skips vision weights)."""

    def __init__(self, cfg: CLIPTextConfig | None = None) -> None:
        super().__init__()
        self.cfg = cfg or CLIPTextConfig()
        self.embeddings = _CLIPTextEmbeddings(self.cfg)
        self.encoder = _CLIPEncoder(self.cfg)
        self.final_layer_norm = nn.LayerNorm(self.cfg.hidden_size, eps=self.cfg.layer_norm_eps)

    def forward(self, input_ids: torch.Tensor) -> torch.Tensor:
        hidden_states = self.embeddings(input_ids)
        for layer in self.encoder.layers:
            hidden_states = layer(hidden_states)
        hidden_states = self.final_layer_norm(hidden_states)
        # CLIP pooler_output takes the hidden state at the EOS token (first occurrence of eos_token_id,
        # or argmax matching CLIPTextTransformer when eos == max vocab id).
        eos_mask = input_ids == self.cfg.eos_token_id
        eos_pos = torch.where(
            eos_mask.any(dim=-1),
            eos_mask.int().argmax(dim=-1),
            input_ids.argmax(dim=-1),
        )
        return hidden_states[torch.arange(hidden_states.shape[0], device=input_ids.device), eos_pos]


def load_clip_text_encoder(
    path: str | Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    config: CLIPTextConfig | None = None,
) -> CLIPTextEncoder:
    """Load only ``text_model.*`` tensors from ``openai/clip-vit-large-patch14`` via pread."""
    cfg = config or CLIPTextConfig()
    with torch.device("meta"):
        model = CLIPTextEncoder(cfg)
    with PreadSafetensorsReader(path) as reader:
        for key in reader.keys():
            if not key.startswith("text_model."):
                continue
            target_key = key[len("text_model.") :]
            tensor = reader.get_tensor(key, clone=False)
            if target_key == "embeddings.position_ids":
                assign_tensor(
                    model,
                    target_key,
                    tensor.to(device=device, dtype=torch.long, copy=device.type == "cpu"),
                )
            else:
                assign_tensor(
                    model,
                    target_key,
                    tensor.to(device=device, dtype=compute_dtype, copy=device.type == "cpu"),
                )
    if model.embeddings.position_ids.device.type == "meta":
        model.embeddings.position_ids = torch.arange(
            cfg.max_position_embeddings, dtype=torch.long, device=device
        ).unsqueeze(0)
    assert_no_meta_tensors(model, "CLIP text encoder")
    return model.requires_grad_(False).eval()


# ---------------------------------------------------------------------------
# Phase 1 orchestrator: encode positive (+ negative) prompts, return CPU tensors
# ---------------------------------------------------------------------------


def _build_qwen_input_ids(
    tokenizer: Qwen2BPE,
    prompt: str,
    num_image_tokens: int,
    *,
    cfg: Qwen2_5_VLConfig,
    max_sequence_length: int = 1024,
) -> torch.Tensor:
    text = KANDINSKY_I2I_PROMPT_TEMPLATE.format(prompt_clean(prompt))
    raw_ids = tokenizer.encode(text)
    # Expand the single <|image_pad|> token to num_image_tokens, matching Qwen2VLProcessor.
    expanded: list[int] = []
    for tid in raw_ids:
        if tid == cfg.image_token_id:
            expanded.extend([cfg.image_token_id] * num_image_tokens)
        else:
            expanded.append(tid)
    max_allowed = cfg.prompt_template_encode_start_idx + max_sequence_length
    if len(expanded) > max_allowed:
        # Preserve template prefix and vision/end suffix, truncating excess user text tokens.
        prefix = expanded[: cfg.prompt_template_encode_start_idx]
        vision_start = expanded.index(cfg.vision_start_token_id)
        suffix = expanded[vision_start:]
        user_tokens = expanded[cfg.prompt_template_encode_start_idx : vision_start]
        budget = max(0, max_allowed - len(prefix) - len(suffix))
        expanded = prefix + user_tokens[:budget] + suffix
    if len(expanded) > max_allowed:
        encoded_len = len(expanded) - cfg.prompt_template_encode_start_idx
        raise ValueError(
            f"Qwen2.5-VL conditioning has {encoded_len} tokens ({num_image_tokens} image tokens), "
            f"exceeding max_sequence_length={max_sequence_length}. "
            "Resize the conditioning image before encoding."
        )
    return torch.tensor([expanded], dtype=torch.long)


@torch.no_grad()
def encode_prompts_phase1(
    *,
    image: Image.Image,
    prompt: str,
    negative_prompt: str | None,
    guidance_scale: float,
    qwen_shards: list[Path],
    qwen_vocab: Path,
    qwen_merges: Path,
    clip_path: Path,
    clip_vocab: Path,
    clip_merges: Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    stream_text_encoder: bool = False,
    stream_int8: bool = False,
    tight_memory: bool = False,
    qwen_config: Qwen2_5_VLConfig | None = None,
    clip_config: CLIPTextConfig | None = None,
    max_sequence_length: int = 1024,
) -> dict[str, Any]:
    """Run Phase 1: encode prompts with Qwen2.5-VL + CLIP-L and return CPU embeddings."""
    q_cfg = qwen_config or Qwen2_5_VLConfig()
    c_cfg = clip_config or CLIPTextConfig()

    pixel_values, image_grid_thw = preprocess_qwen_image(
        image,
        patch_size=q_cfg.vision_patch_size,
        temporal_patch_size=q_cfg.vision_temporal_patch_size,
        merge_size=q_cfg.vision_spatial_merge_size,
    )
    merge_sq = q_cfg.vision_spatial_merge_size**2
    num_image_tokens = int(image_grid_thw[0].prod().item()) // merge_sq

    q_special = {
        "<|endoftext|>": q_cfg.pad_token_id,
        "<|im_end|>": q_cfg.eos_token_id,
        "<|vision_start|>": q_cfg.vision_start_token_id,
        "<|vision_end|>": q_cfg.vision_end_token_id,
        "<|image_pad|>": q_cfg.image_token_id,
    }
    q_tok = Qwen2BPE(qwen_vocab, qwen_merges, special_tokens=q_special)
    pos_ids = _build_qwen_input_ids(
        q_tok, prompt, num_image_tokens, cfg=q_cfg, max_sequence_length=max_sequence_length
    )
    do_cfg = guidance_scale > 1.0
    neg_ids = (
        _build_qwen_input_ids(
            q_tok,
            "" if negative_prompt is None else negative_prompt,
            num_image_tokens,
            cfg=q_cfg,
            max_sequence_length=max_sequence_length,
        )
        if do_cfg
        else None
    )

    qwen_encoder, readers = load_qwen2_5_vl_encoder(
        qwen_shards,
        device=device,
        compute_dtype=compute_dtype,
        stream_layers=stream_text_encoder,
        stream_int8=stream_int8,
        tight_memory=tight_memory,
        quantize_int8=not stream_text_encoder,
        config=q_cfg,
    )
    try:
        start = q_cfg.prompt_template_encode_start_idx
        if _shared_cfg_encode_enabled():
            # CFG changes the prompt tokens but uses the same image. Keep image_grid_thw on CPU
            # for metadata reads (zero device syncs), run the vision tower once, and stream each
            # Qwen2.5-VL decoder layer once across both CFG branches.
            image_embeds = qwen_encoder.visual(
                pixel_values.to(device=device, dtype=compute_dtype), image_grid_thw
            )
            cpu_ids = [pos_ids]
            dev_ids = [pos_ids.to(device)]
            if do_cfg and neg_ids is not None:
                cpu_ids.append(neg_ids)
                dev_ids.append(neg_ids.to(device))
            encoded_qwen = qwen_encoder._encode_language_batch(
                dev_ids,
                image_embeds,
                image_grid_thw,
                cpu_input_ids_list=cpu_ids,
                cpu_grid_thw=image_grid_thw,
            )
            pos_qwen = encoded_qwen[0][:, start:].to("cpu")
            pos_cu = torch.tensor([0, pos_qwen.shape[1]], dtype=torch.int32)
            neg_qwen = None
            neg_cu = None
            if do_cfg and neg_ids is not None:
                neg_qwen = encoded_qwen[1][:, start:].to("cpu")
                neg_cu = torch.tensor([0, neg_qwen.shape[1]], dtype=torch.int32)
            del image_embeds, dev_ids, encoded_qwen
        else:
            px_dev = pixel_values.to(device=device, dtype=compute_dtype)
            grid_dev = image_grid_thw.to(device=device)
            pos_qwen = qwen_encoder(pos_ids.to(device), px_dev, grid_dev)[:, start:].to("cpu")
            pos_cu = torch.tensor([0, pos_qwen.shape[1]], dtype=torch.int32)
            neg_qwen = None
            neg_cu = None
            if do_cfg and neg_ids is not None:
                neg_qwen = qwen_encoder(neg_ids.to(device), px_dev, grid_dev)[:, start:].to("cpu")
                neg_cu = torch.tensor([0, neg_qwen.shape[1]], dtype=torch.int32)
            del px_dev, grid_dev
    finally:
        del qwen_encoder
        for reader in readers:
            reader.close()

    c_tok = CLIPBPE(
        clip_vocab,
        clip_merges,
        bos_token_id=c_cfg.bos_token_id,
        eos_token_id=c_cfg.eos_token_id,
        pad_token_id=c_cfg.pad_token_id,
    )
    clip_encoder = load_clip_text_encoder(
        clip_path, device=device, compute_dtype=compute_dtype, config=c_cfg
    )
    try:
        pos_clip_ids = c_tok.encode_padded(prompt_clean(prompt), c_cfg.max_position_embeddings)
        pos_clip = clip_encoder(pos_clip_ids.to(device)).to("cpu")
        neg_clip = None
        if do_cfg:
            neg_text = prompt_clean("" if negative_prompt is None else negative_prompt)
            neg_clip_ids = c_tok.encode_padded(neg_text, c_cfg.max_position_embeddings)
            neg_clip = clip_encoder(neg_clip_ids.to(device)).to("cpu")
    finally:
        del clip_encoder

    return {
        "prompt_embeds_qwen": pos_qwen,
        "prompt_embeds_clip": pos_clip,
        "prompt_cu_seqlens": pos_cu,
        "negative_prompt_embeds_qwen": neg_qwen,
        "negative_prompt_embeds_clip": neg_clip,
        "negative_prompt_cu_seqlens": neg_cu,
    }
