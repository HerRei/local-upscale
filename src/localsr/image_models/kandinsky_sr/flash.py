# Copyright (c) 2026 kandinskylab
# Copyright (c) 2026 gen-ai-team
# SPDX-License-Identifier: MIT
#
# Adapted from kandinsky-image-sr 1.2.0, src/kandinsky_image_sr/fast.py and baked_transformer.py
# (python/kandinsky_image_sr-1.2.0-py3-none-any.whl of
# https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash at revision
# 18fa6a871d88c80bc02c92cfe36e8d8eaf98bff6). Modified for LocalSR; NOTICE.md lists the changes.
"""Kandinsky ImageSR 2.0 Flash: the 2B, 47-block finetune of the baked 4B transformer.

Every block has its own number of heads and feed-forward width (``flash_layout``), the
attention of a token is the 31 x 31 tokens around it (shifted inwards at the borders, as
NATTEN's ``na2d`` does), and a bridge layer joins the residual stream before block 35. Since
nothing attends further than its neighbourhood, the whole photo is one latent: the FLUX VAE
encodes and decodes it in Hann-blended patches, the transformer runs once, and a wavelet
correction pulls the low frequencies back towards the bicubic enlargement.
"""

from __future__ import annotations

import importlib
import logging
import math
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import torch
import torch.nn as nn
import torch.nn.functional as F

from .engine import FinishedRows, KandinskyImageSR, Q8Linear, TileDone, timestep_for
from .tiling import edge_window
from .transformer import BAKED_TIMESTEPS, baked_timestep_index

logger = logging.getLogger(__name__)

# transformer/config.json of the pinned release: [heads, feed-forward width] per block.
FLASH_LAYOUT: tuple[tuple[int, int], ...] = (
    (12, 1280), (12, 1280), (10, 1280), (12, 1280), (10, 2560), (16, 2560), (16, 3840),
    (20, 5120), (20, 5120), (18, 5120), (20, 5120), (20, 5120), (18, 6400), (20, 5120),
    (20, 6400), (20, 7680), (20, 8960), (20, 7680), (20, 7680), (20, 7680), (20, 7680),
    (20, 8960), (20, 8960), (20, 8960), (20, 8960), (18, 7680), (20, 7680), (20, 7680),
    (12, 8960), (18, 7680), (18, 7680), (20, 7680), (12, 6400), (10, 3840), (8, 2560),
    (4, 1280), (6, 1280), (4, 1280), (6, 1280), (8, 1280), (4, 1280), (2, 1280), (2, 1280),
    (4, 1280), (2, 1280), (4, 1280), (4, 1280),
)  # fmt: skip
# fast.py: the neighbourhood, the query block of the PyTorch fallback, the feed-forward chunk.
WINDOW = 31
QUERY_BLOCK = 16
FEED_FORWARD_TOKENS = 32768
# Score elements (queries x keys x heads) one batch of query blocks may hold: about 256 MiB of
# FP32 scores, so a 4096 px output never holds its neighbourhoods' scores all at once.
SCORE_BUDGET = 64 * 2**20
# pipeline.py / fast.py: the VAE patches (1024 px, a quarter overlap) and the smallest picture
# the release pads to.
VAE_SIDE = 1024
VAE_OVERLAP = 0.25
MIN_SIDE = 496


@dataclass(frozen=True)
class FlashConfig:
    """transformer/config.json of the pinned Flash release; tests use smaller dimensions."""

    in_visual_dim: int = 16
    out_visual_dim: int = 16
    time_dim: int = 512
    patch_size: tuple[int, int, int] = (1, 2, 2)
    model_dim: int = 2560
    axes_dims: tuple[int, int, int] = (32, 48, 48)
    baked_timesteps: tuple[float, ...] = BAKED_TIMESTEPS
    layout: tuple[tuple[int, int], ...] = FLASH_LAYOUT
    bridge_block: int = 35

    @property
    def head_dim(self) -> int:
        return sum(self.axes_dims)

    @property
    def num_visual_blocks(self) -> int:
        return len(self.layout)


# ----- neighbourhood attention ----------------------------------------------------------------


def window_for(height: int, width: int, window: int = WINDOW) -> int:
    """fast.neighborhood: the largest odd window up to ``window`` that fits both sides."""
    size = min(window, height, width)
    return size - (1 - size % 2)


def _axis(n: int, window: int, block: int, device: torch.device):
    """Per query block along one axis: the first key it reads and, for each of its queries,
    which of those keys are in the query's neighbourhood. A query's window starts at
    ``clamp(i - window // 2, 0, n - window)``; a block of ``block`` queries reads ``block +
    window - 1`` keys (fewer when the side is shorter), which always cover those windows."""
    span = min(block + window - 1, n)
    blocks = -(-n // block)
    queries = torch.arange(blocks * block, device=device).clamp_(max=n - 1).view(blocks, block)
    starts = (queries - window // 2).clamp_(0, n - window)
    first = (torch.arange(blocks, device=device) * block - window // 2).clamp_(0, n - span)
    relative = (starts - first[:, None]).unsqueeze(-1)
    offsets = torch.arange(span, device=device)
    mask = (offsets >= relative) & (offsets < relative + window)
    return queries, first[:, None] + offsets, mask


def _fused_fp16(q: torch.Tensor) -> bool:
    """Whether ``blocked_neighbourhood_attention`` takes its FP16 score path by default: FP16 on
    ROCm, where SDPA with a mask falls back to the math kernel on the cards that compute Flash
    in FP16 (gfx906, RDNA1/2), and that kernel upcasts FP16 to FP32."""
    return q.dtype == torch.float16 and q.is_cuda and bool(torch.version.hip)


def blocked_neighbourhood_attention(
    q: torch.Tensor, k: torch.Tensor, v: torch.Tensor, window: int, *, fused: bool | None = None
) -> torch.Tensor:
    """Exact neighbourhood attention without a whole score matrix: 16 x 16 query blocks read
    the (at most) 46 x 46 keys their windows cover, under a mask of each query's own window.
    q, k, v: (1, H, W, heads, d); returns q's shape and dtype.

    ``fused`` (default: FP16 on ROCm, ``_fused_fp16``) skips SDPA: the window mask is copied into
    the FP16 score buffer, ``baddbmm_`` adds the scaled q k^T to it, softmax runs FP16 in and
    out, then the probabilities meet v. Three passes over the scores instead of SDPA's FP32
    copies, mask, scale and NaN guard (Radeon VII, 24 Dec 2026: transformer 10.3 s -> 9.1 s for
    a 2048 px result, output within 61 dB)."""
    if fused is None:
        fused = _fused_fp16(q)
    _, height, width, heads, dim = q.shape
    block = QUERY_BLOCK
    rows_q, rows_k, rows_mask = _axis(height, window, block, q.device)
    cols_q, cols_k, cols_mask = _axis(width, window, block, q.device)
    span_h, span_w = rows_k.shape[1], cols_k.shape[1]
    column_blocks = cols_q.shape[0]
    per_block = heads * block * block * span_h * span_w
    group = max(1, min(column_blocks, SCORE_BUDGET // per_block))
    out = torch.empty_like(q)
    if fused:
        scale = 1.0 / math.sqrt(dim)
        dtype = torch.float16
        q, k, v = (t.to(dtype) for t in (q, k, v))
        zero = torch.zeros((), dtype=dtype, device=q.device)
        hidden = torch.full((), float("-inf"), dtype=dtype, device=q.device)
    for row in range(rows_q.shape[0]):
        top = row * block
        count = min(block, height - top)
        q_band = q[0, rows_q[row]]  # (block, W, heads, d)
        k_band = k[0, rows_k[row]]  # (span_h, W, heads, d)
        v_band = v[0, rows_k[row]]
        for first in range(0, column_blocks, group):
            last = min(first + group, column_blocks)
            n = last - first
            query = (
                q_band[:, cols_q[first:last].reshape(-1)]
                .view(block, n, block, heads, dim)
                .permute(1, 3, 0, 2, 4)
                .reshape(n, heads, block * block, dim)
            )
            index = cols_k[first:last].reshape(-1)

            def gather(band: torch.Tensor, index: torch.Tensor = index, n: int = n) -> torch.Tensor:
                return (
                    band[:, index]
                    .view(span_h, n, span_w, heads, dim)
                    .permute(1, 3, 0, 2, 4)
                    .reshape(n, heads, span_h * span_w, dim)
                )

            mask = (
                rows_mask[row][None, :, None, :, None] & cols_mask[first:last][:, None, :, None, :]
            ).reshape(n, 1, block * block, span_h * span_w)
            if fused:
                keys = span_h * span_w
                scores = torch.empty((n, heads, block * block, keys), dtype=dtype, device=q.device)
                scores.copy_(torch.where(mask, zero, hidden).expand_as(scores))
                scores = scores.view(n * heads, block * block, keys)
                key = gather(k_band).view(n * heads, keys, dim)
                scores.baddbmm_(query.reshape(n * heads, -1, dim), key.transpose(1, 2), alpha=scale)
                del key
                probs = torch.softmax(scores, dim=-1)
                del scores
                result = torch.bmm(probs, gather(v_band).view(n * heads, keys, dim))
                del probs
            else:
                result = F.scaled_dot_product_attention(
                    query, gather(k_band), gather(v_band), attn_mask=mask
                )
            result = result.view(n, heads, block, block, dim).permute(2, 0, 3, 1, 4)
            left = first * block
            columns = min(n * block, width - left)
            out[0, top : top + count, left : left + columns] = result.reshape(
                block, n * block, heads, dim
            )[:count, :columns]
    return out


_NATTEN: object | None = None
_NATTEN_LOCK = threading.Lock()


def _natten_na2d():
    """NATTEN's ``na2d`` when the installed environment already has it (never bundled)."""
    global _NATTEN
    with _NATTEN_LOCK:
        if _NATTEN is None:
            try:
                na2d = importlib.import_module("natten.functional").na2d
            except (AttributeError, ImportError, OSError, RuntimeError) as error:
                logger.info("Kandinsky ImageSR Flash: NATTEN not available (%s).", error)
                _NATTEN = False
            else:
                _NATTEN = na2d
        return _NATTEN or None


def neighbourhood_attention(q: torch.Tensor, k: torch.Tensor, v: torch.Tensor) -> torch.Tensor:
    """fast.neighborhood: NATTEN on CUDA when it is installed and the window is the full 31,
    LocalSR's blocked attention everywhere else. q, k, v: (1, H, W, heads, d)."""
    window = window_for(q.shape[1], q.shape[2])
    if q.is_cuda and window == WINDOW and not torch.version.hip:
        na2d = _natten_na2d()
        if na2d is not None:
            try:
                return na2d(q, k, v.contiguous(), kernel_size=(window, window), dilation=1)
            except torch.cuda.OutOfMemoryError:
                raise
            except (OSError, RuntimeError, ValueError, TypeError, NotImplementedError) as error:
                global _NATTEN
                _NATTEN = False
                logger.warning(
                    "NATTEN failed (%s); Kandinsky ImageSR Flash uses its own attention.", error
                )
    return blocked_neighbourhood_attention(q, k, v, window)


# ----- the transformer ------------------------------------------------------------------------


class _Linear(nn.Module):
    """A holder named like the release's modules: ``<name>.in_layer`` / ``.out_layer``."""


class FlashAttention(nn.Module):
    def __init__(self, model_dim: int, heads: int, head_dim: int) -> None:
        super().__init__()
        inner = heads * head_dim
        self.qkv = nn.Linear(model_dim, 3 * inner)
        self.query_norm = nn.RMSNorm(head_dim)
        self.key_norm = nn.RMSNorm(head_dim)
        self.out_layer = nn.Linear(inner, model_dim)


class FlashFeedForward(nn.Module):
    def __init__(self, model_dim: int, width: int) -> None:
        super().__init__()
        self.in_layer = nn.Linear(model_dim, width, bias=False)
        self.out_layer = nn.Linear(width, model_dim, bias=False)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return self.out_layer(F.gelu(self.in_layer(x)))


class FlashBlock(nn.Module):
    def __init__(self, config: FlashConfig, heads: int, width: int) -> None:
        super().__init__()
        steps = len(config.baked_timesteps)
        self.register_buffer(
            "visual_modulation_table",
            torch.zeros(steps, 6 * config.model_dim, dtype=torch.bfloat16),
        )
        self.self_attention = FlashAttention(config.model_dim, heads, config.head_dim)
        self.feed_forward = FlashFeedForward(config.model_dim, width)
        self.register_buffer(
            "xattn_bias_table", torch.zeros(steps, config.model_dim, dtype=torch.float32)
        )


class _Modulation(nn.Module):
    def __init__(self, time_dim: int, model_dim: int) -> None:
        super().__init__()
        self.out_layer = nn.Linear(time_dim, 2 * model_dim)


class _OutLayer(nn.Module):
    def __init__(self, config: FlashConfig) -> None:
        super().__init__()
        self.modulation = _Modulation(config.time_dim, config.model_dim)
        self.out_layer = nn.Linear(
            config.model_dim, math.prod(config.patch_size) * config.out_visual_dim
        )


def _rope(h: int, w: int, axes: tuple[int, int, int], device: torch.device) -> torch.Tensor:
    """fast._rope for any head width: the time pairs stay unrotated (one frame), then the
    height and width pairs; returned as (1, h*w, 1, pairs, 2, 2) rotation matrices."""
    t_pairs, h_pairs, w_pairs = (axis // 2 for axis in axes)
    angles = torch.zeros((h, w, t_pairs + h_pairs + w_pairs), device=device, dtype=torch.float32)
    for start, pairs, positions, view in (
        (t_pairs, h_pairs, h, (-1, 1, 1)),
        (t_pairs + h_pairs, w_pairs, w, (1, -1, 1)),
    ):
        frequency = torch.exp(
            (-math.log(10000) / pairs) * torch.arange(pairs, device=device, dtype=torch.float32)
        )
        angles[:, :, start : start + pairs] = (
            torch.arange(positions, device=device, dtype=torch.float32).view(view) * frequency
        )
    cosine, sine = angles.cos(), angles.sin()
    return torch.stack((cosine, -sine, sine, cosine), -1).view(1, h * w, 1, -1, 2, 2)


class KandinskyImageSRFlashTransformer(nn.Module):
    """The baked Flash transformer (fast.predict), for one latent of any even size."""

    def __init__(self, config: FlashConfig) -> None:
        super().__init__()
        if not config.baked_timesteps:
            raise ValueError("baked_timesteps must not be empty")
        self.config = config
        self.visual_embeddings = _Linear()
        self.visual_embeddings.in_layer = nn.Linear(
            config.in_visual_dim * math.prod(config.patch_size), config.model_dim
        )
        self.visual_transformer_blocks = nn.ModuleList(
            [FlashBlock(config, heads, width) for heads, width in config.layout]
        )
        self.bridge = nn.Linear(config.model_dim, config.model_dim, bias=False)
        self.register_buffer("bridge_bias", torch.zeros(config.model_dim, dtype=torch.float32))
        self.out_layer = _OutLayer(config)
        self.register_buffer(
            "time_embed_table",
            torch.zeros(len(config.baked_timesteps), config.time_dim, dtype=torch.float32),
        )

    def timestep_index(self, timestep: float) -> int:
        return baked_timestep_index(self.config, timestep)

    def forward(self, hidden_states: torch.Tensor, timestep_index: torch.Tensor) -> torch.Tensor:
        """The flow of ``hidden_states`` (1, 1, H, W, C), H and W even, at the table row
        ``timestep_index`` (a one-element long tensor on the same device)."""
        config = self.config
        if hidden_states.shape[0] != 1 or hidden_states.shape[1] != 1:
            raise ValueError("Kandinsky ImageSR Flash runs one latent of one frame at a time.")
        _, _, height, width, channels = hidden_states.shape
        _, patch_h, patch_w = config.patch_size
        if height % patch_h or width % patch_w:
            raise ValueError("Kandinsky ImageSR Flash needs a latent with even sides.")
        h, w = height // patch_h, width // patch_w
        dim, head = config.model_dim, config.head_dim
        device_type = hidden_states.device.type
        act = (
            torch.get_autocast_dtype(device_type)
            if torch.is_autocast_enabled(device_type)
            else torch.float32
        )
        patches = (
            hidden_states.reshape(1, h, patch_h, w, patch_w, channels)
            .permute(0, 1, 3, 2, 4, 5)
            .reshape(1, h * w, patch_h * patch_w * channels)
        )
        x = self.visual_embeddings.in_layer(patches.to(act)).float()
        rope = _rope(h, w, config.axes_dims, x.device)

        def modulate(values: torch.Tensor, shift: torch.Tensor, scale: torch.Tensor):
            normed = F.layer_norm(values, (dim,))
            return (normed * (1 + scale.float()) + shift.float()).to(act)

        def rotate(values: torch.Tensor, norm: nn.RMSNorm) -> torch.Tensor:
            normed = F.rms_norm(values.float(), (head,), norm.weight.float(), eps=norm.eps)
            pairs = normed.to(act).float().unflatten(-1, (head // 2, 2)).unsqueeze(-2)
            # Diffusers and fast.py round rotated queries and keys through BF16.
            return (rope * pairs).sum(-1).flatten(-2).to(torch.bfloat16).to(act)

        for i, block in enumerate(self.visual_transformer_blocks):
            if i == config.bridge_block:
                x.add_(self.bridge(x.to(act)).float()).add_(self.bridge_bias.float())
            m = block.visual_modulation_table.index_select(0, timestep_index).view(1, 1, -1)
            m = m.chunk(6, -1)
            bias = block.xattn_bias_table.index_select(0, timestep_index).view(1, 1, -1)
            attention = block.self_attention
            projections = attention.qkv(modulate(x, m[0], m[1])).chunk(3, -1)
            q, k, v = (p.reshape(1, h * w, -1, head) for p in projections)
            del projections
            q = rotate(q, attention.query_norm)
            k = rotate(k, attention.key_norm)
            y = neighbourhood_attention(*(t.unflatten(1, (h, w)) for t in (q, k, v.to(act))))
            del q, k, v
            y = attention.out_layer(y.reshape(1, h * w, -1))
            x.addcmul_(y.float(), m[2].float()).add_(bias.float())
            del y
            for chunk in x.split(FEED_FORWARD_TOKENS, dim=1):
                ff = block.feed_forward(modulate(chunk, m[3], m[4]))
                chunk.addcmul_(ff.float(), m[5].float())
                del ff
        index = timestep_index
        time = self.out_layer.modulation.out_layer(F.silu(self.time_embed_table[index]))
        shift, scale = time.unsqueeze(1).chunk(2, dim=-1)
        normed = F.layer_norm(x, (dim,)) * (scale.float() + 1.0) + shift.float()
        out = self.out_layer.out_layer(normed.to(act) if act != torch.float32 else normed)
        out = out.view(1, h, w, channels, patch_h, patch_w).permute(0, 1, 4, 2, 5, 3)
        return out.reshape(1, 1, height, width, channels)


# ----- the shared-latent pipeline --------------------------------------------------------------


def vae_grid(n: int, side: int, overlap: float) -> tuple[list[int], int]:
    """fast.vae_grid: patch starts along one side (multiples of 16) and the patch length."""
    if n <= side:
        return [0], n
    count = 1 + math.ceil((n - side) / (side * (1 - overlap)))
    length = min(side, math.ceil((n + (count - 1) * side * overlap) / count / 16) * 16)
    return [round(i * (n - length) / (count - 1) / 16) * 16 for i in range(count)], length


def vae_pass(
    fn: Callable[[torch.Tensor], torch.Tensor],
    tensor: torch.Tensor,
    side: int,
    overlap: float,
    *,
    encode: bool,
    scale: int = 8,
    out_device: torch.device | None = None,
    before: Callable[[int, int], None] | None = None,
    after: Callable[[int, int, int, int, torch.Tensor], None] | None = None,
    keep: Callable[[int, int], bool] | None = None,
) -> torch.Tensor:
    """fast.vae_pass: ``fn`` over overlapping patches of ``tensor`` (pixels when encoding,
    latents when decoding), blended with boundary-aware Hann weights. ``before(i, n)`` runs
    before each patch, ``after(i, n, y, x, result)`` after it (in output units). ``keep(y, x)``
    (output units) may skip patches whose result nobody reads; their area stays zero."""
    src, dst = (1, scale) if encode else (scale, 1)
    h, w = (size * src for size in tensor.shape[-2:])
    ys, th = vae_grid(h, side, overlap)
    xs, tw = vae_grid(w, side, overlap)
    cells = [(y, x) for y in ys for x in xs if keep is None or keep(y // dst, x // dst)]
    total = len(cells)
    if len(ys) * len(xs) == 1:
        if before is not None:
            before(0, 1)
        result = fn(tensor)
        if out_device is not None:
            result = result.to(out_device)
        if after is not None:
            after(0, 1, 0, 0, result)
        return result.float()
    acc = None
    weights = None
    done = 0
    for y, x in cells:
        if before is not None:
            before(done, total)
        part = fn(tensor[..., y // src : (y + th) // src, x // src : (x + tw) // src])
        if out_device is not None:
            part = part.to(out_device)
        if acc is None:
            acc = torch.zeros(
                (1, part.shape[1], h // dst, w // dst), dtype=torch.float32, device=part.device
            )
            weights = torch.zeros_like(acc[:, :1])
        wy = edge_window(th // dst, first=y == 0, last=y + th == h).to(part.device)
        wx = edge_window(tw // dst, first=x == 0, last=x + tw == w).to(part.device)
        window = wy[:, None] * wx[None, :]
        rows = slice(y // dst, (y + th) // dst)
        cols = slice(x // dst, (x + tw) // dst)
        acc[..., rows, cols].addcmul_(part.float(), window)
        weights[..., rows, cols].add_(window)
        done += 1
        if after is not None:
            after(done - 1, total, y // dst, x // dst, part)
        del part
    assert acc is not None and weights is not None
    return acc.div_(weights.clamp_min_(1e-8))


def wavelet_correct(sr: torch.Tensor, ref: torch.Tensor) -> torch.Tensor:
    """fast.wavelet: five levels of the undecimated binomial filter telescope to a low-pass of
    ``ref - sr``, which is added back: the colours and tones of the enlargement, the detail of
    the model."""
    kernel = sr.new_tensor([0.25, 0.5, 0.25])
    kernel = torch.outer(kernel, kernel)[None, None].repeat(3, 1, 1, 1)
    delta = ref - sr
    for r in (1, 2, 4, 8, 16):
        delta = F.conv2d(F.pad(delta, (r,) * 4, mode="replicate"), kernel, dilation=r, groups=3)
    return (sr + delta).clamp_(0, 1)


@dataclass(frozen=True)
class FlashPlan:
    """One photo's work for Flash: VAE patches over the padded enlargement, one transformer
    call, VAE patches back. ``count`` is the number of reported steps."""

    factor: int
    height: int
    width: int
    padded_height: int
    padded_width: int
    tops: tuple[int, ...]
    lefts: tuple[int, ...]
    patch_height: int
    patch_width: int

    @property
    def patches(self) -> int:
        return len(self.tops) * len(self.lefts)

    @property
    def decode_patches(self) -> int:
        """Decoded patches that reach the output (the others cover only the padding)."""
        return sum(1 for top in self.tops for left in self.lefts if self.visible(top, left))

    def visible(self, top: int, left: int) -> bool:
        return top < self.output_height and left < self.output_width

    @property
    def count(self) -> int:
        return self.patches + 1 + self.decode_patches

    @property
    def output_height(self) -> int:
        return self.height * self.factor

    @property
    def output_width(self) -> int:
        return self.width * self.factor

    @property
    def tokens(self) -> int:
        return (self.padded_height // 16) * (self.padded_width // 16)


def plan_flash(
    height: int, width: int, factor: int, *, side: int = VAE_SIDE, overlap: float = VAE_OVERLAP
) -> FlashPlan:
    """The padded enlargement and its VAE patches (fast.run_flash)."""
    out_h, out_w = height * factor, width * factor
    padded_h = out_h + max(MIN_SIDE - out_h, (-out_h) % 16)
    padded_w = out_w + max(MIN_SIDE - out_w, (-out_w) % 16)
    tops, th = vae_grid(padded_h, side, overlap)
    lefts, tw = vae_grid(padded_w, side, overlap)
    return FlashPlan(factor, height, width, padded_h, padded_w, tuple(tops), tuple(lefts), th, tw)


# Tokens per FP16 matrix product on ROCm: on the Radeon VII rocBLAS picks slower FP16 kernels
# for the 65536 tokens of a 4096 px result than for 16384 (transformer 44.1 s -> 36.1 s in
# 16384-token pieces, 24 Dec 2026).
FP16_LINEAR_TOKENS = 16384


class KandinskyImageSRFlash(KandinskyImageSR):
    """A loaded Flash bundle: the whole photo is one latent (fast.run_flash)."""

    flash = True

    def __init__(self, *args, vae_side: int = VAE_SIDE, overlap: float = VAE_OVERLAP, **kwargs):
        super().__init__(*args, **kwargs)
        self.vae_side = vae_side
        self.overlap = overlap
        if self.compute_dtype == torch.float16:
            self._fit_fp16()

    def _fit_fp16(self) -> None:
        """FP16 compute with an FP32 VAE (ROCm cards without native BF16,
        kandinsky_sr._resolve_dtypes): the FLUX decoder runs in FP16 too, the encoder stays
        FP32. On ROCm the Q8 layers multiply in ``FP16_LINEAR_TOKENS`` pieces."""
        if self.vae is not None and self.vae_dtype == torch.float32:
            self.vae.decoder.half()
            self.decode_dtype = torch.float16
        if self.device.type == "cuda" and torch.version.hip and self.transformer is not None:
            for layer in self.transformer.modules():
                if isinstance(layer, Q8Linear):
                    layer.token_chunk = FP16_LINEAR_TOKENS

    def plan(self, height: int, width: int, factor: int) -> FlashPlan:
        return plan_flash(height, width, factor, side=self.vae_side, overlap=self.overlap)

    @contextmanager
    def in_fp32(self) -> Iterator[None]:
        """Run in FP32 for the duration: every floating tensor of the transformer and the
        autoencoders, and the Q8 layers' expansion. The dtypes are put back afterwards (an FP16
        or BF16 value survives FP32 exactly), so the cached bundle stays what the engine holds."""
        modules = [
            m
            for m in (self.transformer, self.vae, self.fast_autoencoder)
            if isinstance(m, nn.Module)
        ]
        tensors = {
            id(tensor): (tensor, tensor.dtype)
            for module in modules
            for tensor in (*module.parameters(), *module.buffers())
            if tensor.is_floating_point() and tensor.dtype != torch.float32
        }
        layers = [
            (layer, layer.compute_dtype, layer.token_chunk)
            for module in modules
            for layer in module.modules()
            if isinstance(layer, Q8Linear)
        ]
        dtypes = self.compute_dtype, self.vae_dtype, self.decode_dtype
        for tensor, _ in tensors.values():
            tensor.data = tensor.data.float()
        for layer, _, _ in layers:
            layer.compute_dtype = torch.float32
            layer.token_chunk = None
        self.compute_dtype = self.vae_dtype = self.decode_dtype = torch.float32
        try:
            yield
        finally:
            for tensor, dtype in tensors.values():
                tensor.data = tensor.data.to(dtype)
            for layer, dtype, chunk in layers:
                layer.compute_dtype = dtype
                layer.token_chunk = chunk
            self.compute_dtype, self.vae_dtype, self.decode_dtype = dtypes
            from .engine import _release_cached

            _release_cached(self.device)

    @torch.no_grad()
    def run(
        self,
        image: torch.Tensor,
        factor: int,
        creativity: int,
        *,
        rows: Callable[[FinishedRows], None],
        tile_done: Callable[[TileDone], None] | None = None,
        tile_started: Callable[[int, int], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> FlashPlan:
        """Super-resolve ``image`` (3, H, W) float 0..1 at ``factor`` (1, 2 or 4). Rows come
        once the wavelet correction is done; ``tile_done`` reports each decoded VAE patch.

        In FP16 (cards without native BF16, kandinsky_sr._resolve_dtypes) a photo that
        overflows (a non-finite or constant result; no rows have been handed over then) is run
        again in FP32."""
        kwargs = dict(rows=rows, tile_done=tile_done, tile_started=tile_started)
        try:
            return self._run(image, factor, creativity, cancel_event=cancel_event, **kwargs)
        except RuntimeError as error:
            if torch.float16 not in (self.compute_dtype, self.vae_dtype) or (
                "numerical overflow" not in str(error)
            ):
                raise
            logger.warning(
                "Kandinsky ImageSR Flash overflowed in FP16 (%s); running the photo in FP32.", error
            )
        from .engine import _release_cached

        _release_cached(self.device)
        with self.in_fp32():
            return self._run(image, factor, creativity, cancel_event=cancel_event, **kwargs)

    def _run(
        self,
        image: torch.Tensor,
        factor: int,
        creativity: int,
        *,
        rows: Callable[[FinishedRows], None],
        tile_done: Callable[[TileDone], None] | None,
        tile_started: Callable[[int, int], None] | None,
        cancel_event: threading.Event | None,
    ) -> FlashPlan:
        timestep = timestep_for(factor, creativity)
        index_value = (
            self.transformer.timestep_index(timestep)
            if self.transformer is not None
            else baked_timestep_index(FlashConfig(), timestep)
        )
        index = torch.tensor([index_value], dtype=torch.long, device=self.device)
        picture = image.detach().to("cpu", torch.float32)
        if picture.shape[0] == 1:
            picture = picture.repeat(3, 1, 1)
        picture = picture[:3].clamp(0.0, 1.0).unsqueeze(0)
        height, width = int(picture.shape[2]), int(picture.shape[3])
        plan = self.plan(height, width, factor)
        out_h, out_w = plan.output_height, plan.output_width
        ref = picture
        if factor != 1:
            ref = F.interpolate(picture, scale_factor=factor, mode="bicubic", align_corners=False)
            ref = ref.clamp_(0.0, 1.0)
        padded = F.pad(
            ref, (0, plan.padded_width - out_w, 0, plan.padded_height - out_h), mode="replicate"
        )
        total = plan.count

        def check() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled between Kandinsky ImageSR Flash steps.")

        def started(step: int) -> None:
            check()
            if tile_started is not None:
                tile_started(step, total)

        def encode(pixels: torch.Tensor) -> torch.Tensor:
            result = self._vae_pass(lambda: self._encode(pixels.clamp(0.0, 1.0)))
            from .engine import _release_cached

            _release_cached(self.device)
            return result

        latent = vae_pass(
            encode,
            padded,
            self.vae_side,
            self.overlap,
            encode=True,
            before=lambda i, n: started(i),
        )
        del padded
        started(plan.patches)
        from .engine import _release_cached

        _release_cached(self.device)
        hidden = latent.permute(0, 2, 3, 1).unsqueeze(1)
        prediction = self._predict(hidden.to(dtype=self.compute_dtype), index)
        prediction = prediction.squeeze(1).permute(0, 3, 1, 2).float()
        corrected = latent - timestep * prediction
        del prediction, hidden, latent
        _release_cached(self.device)

        def decode(values: torch.Tensor) -> torch.Tensor:
            result = self._vae_pass(lambda: self._decode(values))
            _release_cached(self.device)
            return result

        def report(i: int, n: int, y: int, x: int, part: torch.Tensor) -> None:
            if tile_done is None:
                return
            x1, y1 = min(x + part.shape[-1], out_w), min(y + part.shape[-2], out_h)
            tile_done(
                TileDone(
                    index=plan.patches + 2 + i,
                    total=total,
                    x=x,
                    y=y,
                    width=x1 - x,
                    height=y1 - y,
                    pixels=part[0, :, : y1 - y, : x1 - x].float().cpu(),
                )
            )

        decoded = vae_pass(
            decode,
            corrected,
            self.vae_side,
            self.overlap,
            encode=False,
            out_device=torch.device("cpu"),
            before=lambda i, n: started(plan.patches + 1 + i),
            after=report,
            keep=plan.visible,
        )[..., :out_h, :out_w]
        del corrected
        result = wavelet_correct(decoded, ref)[0]
        from localsr.core.cuda_precision import validate_model_output

        validate_model_output(result, source=picture[0], label="Kandinsky ImageSR Flash")
        band = 1024
        for top in range(0, out_h, band):
            rows(FinishedRows(top=top, pixels=result[:, top : top + band]))
        return plan
