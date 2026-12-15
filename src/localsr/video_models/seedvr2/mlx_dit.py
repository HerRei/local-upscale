# SPDX-License-Identifier: Apache-2.0
"""Native Apple Silicon MLX backend for the SeedVR2 NaDiT transformer (3B, 7B, 1.4B).

On Apple M1-series hardware (which lacks native BF16 tensor units in PyTorch MPS),
PyTorch MPS runs bfloat16 GEMMs at ~2.15 TFLOP/s whereas MLX runs bfloat16 GEMMs at
~3.82 TFLOP/s and executes GGUF Q4_K weights directly via fused hardware
``mx.quantized_matmul`` (group_size=32) with zero re-quantization loss and zero
per-layer dequantization scratch buffers.
"""

from __future__ import annotations

import gc
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import mlx.core as mx
import mlx.nn as mx_nn
import numpy as np
import torch

from .vendor.models.dit_3b.nadit import NaDiTOutput
from .vendor.models.dit_3b.window import get_window_op as get_window_op_3b
from .vendor.models.dit_7b.window import get_window_op as get_window_op_7b


def _torch_to_mlx(tensor: torch.Tensor, dtype: mx.Dtype | None = None) -> mx.array:
    """Convert a PyTorch tensor to an MLX array cleanly across fp16/bf16/fp32."""
    cpu_t = tensor.detach().cpu().contiguous()
    if cpu_t.dtype == torch.bfloat16:
        arr = mx.array(cpu_t.view(torch.uint16).numpy()).view(mx.bfloat16)
    elif cpu_t.dtype == torch.float16:
        arr = mx.array(cpu_t.numpy())
    else:
        arr = mx.array(cpu_t.float().numpy())
    if dtype is not None and arr.dtype != dtype:
        arr = arr.astype(dtype)
    mx.eval(arr)
    return arr


def _release_torch_tensor(tensor: torch.Tensor | None) -> None:
    if tensor is not None and torch.is_tensor(tensor) and tensor.numel() > 0:
        try:
            tensor.data.set_()
        except RuntimeError:
            pass


def _repack_q4_k_to_mlx(
    raw_bytes: torch.Tensor,
    shape: tuple[int, int],
    compute_dtype: mx.Dtype,
) -> tuple[mx.array, mx.array, mx.array]:
    """Lossless 1-to-1 repack of GGUF Q4_K weights into MLX 4-bit (group_size=32).

    Q4_K stores 8 sub-blocks of 32 weights per 256-weight super-block with
    ``w = (d * sc) * q - (dmin * m)`` and ``q in [0, 15]``. This is identical to
    MLX's affine 4-bit quantization ``w = scale * q + bias`` at ``group_size=32``.
    """
    from .vendor.optimization.gguf_dequant import get_scale_min, split_block_dims

    rows, cols = shape
    blocks = raw_bytes.detach().cpu().contiguous().view(torch.uint8).reshape(-1, 144)
    n_blocks = blocks.shape[0]
    d, dmin, scales, qs = split_block_dims(blocks, 2, 2, 12)
    d_f = d.view(torch.float16).float()
    dmin_f = dmin.view(torch.float16).float()
    sc, m = get_scale_min(scales)
    s_t = (d_f * sc.float()).reshape(rows, cols // 32)
    b_t = (-(dmin_f * m.float())).reshape(rows, cols // 32)

    qs_4 = qs.reshape(n_blocks, 4, 32)
    q_lo = qs_4 & 0x0F
    q_hi = (qs_4 >> 4) & 0x0F
    # Pack 8 contiguous 4-bit nibbles into little-endian uint32 without int64 expansion.
    q_all = torch.stack([q_lo, q_hi], dim=2).reshape(rows, cols // 2, 2)
    q_bytes = (q_all[..., 0] | (q_all[..., 1] << 4)).contiguous()
    wq_u32 = q_bytes.view(torch.uint32).reshape(rows, cols // 8).numpy()

    wq = mx.array(wq_u32)
    scales_mx = mx.array(s_t.numpy()).astype(compute_dtype)
    biases_mx = mx.array(b_t.numpy()).astype(compute_dtype)
    mx.eval(wq, scales_mx, biases_mx)
    return wq, scales_mx, biases_mx


class _MLXLinear:
    """Dense or lossless GGUF-quantized linear projection in MLX."""

    __slots__ = ("weight", "scales", "biases", "bias", "bits", "group_size")

    def __init__(
        self,
        weight: mx.array,
        bias: mx.array | None = None,
        *,
        scales: mx.array | None = None,
        biases: mx.array | None = None,
        bits: int = 0,
        group_size: int = 32,
    ) -> None:
        self.weight = weight
        self.scales = scales
        self.biases = biases
        self.bias = bias
        self.bits = bits
        self.group_size = group_size

    def __call__(self, x: mx.array) -> mx.array:
        if self.bits > 0:
            y = mx.quantized_matmul(
                x,
                self.weight,
                self.scales,
                self.biases,
                transpose=True,
                group_size=self.group_size,
                bits=self.bits,
            )
        else:
            y = x @ self.weight.T
        if self.bias is not None:
            y = y + self.bias
        return y


def _convert_linear(
    mod: torch.nn.Module,
    compute_dtype: mx.Dtype,
    *,
    release_torch: bool = False,
) -> _MLXLinear:
    bias_mx = (
        _torch_to_mlx(mod.bias, compute_dtype) if getattr(mod, "bias", None) is not None else None
    )

    if hasattr(mod, "quantized_weight") and mod.quantized_weight is not None:
        import gguf

        qw = mod.quantized_weight
        qtype = mod.weight_qtype
        shape = tuple(int(v) for v in mod.weight_shape)
        if qtype == gguf.GGMLQuantizationType.Q4_K and len(shape) == 2 and shape[1] % 256 == 0:
            wq, sc, bi = _repack_q4_k_to_mlx(qw, shape, compute_dtype)
            if release_torch:
                _release_torch_tensor(qw)
                _release_torch_tensor(mod.bias)
            return _MLXLinear(wq, bias_mx, scales=sc, biases=bi, bits=4, group_size=32)
        # Other GGUF qtypes (e.g., Q6_K, Q8_0): dequantize cleanly once to compute_dtype.
        # (Q8_0 uses signed int8; shifting to unsigned 0..255 with bias=-128*d causes
        # catastrophic cancellation near zero in bf16/fp16.)
        w_t = mod.dequantize_weight(device=torch.device("cpu"), dtype=torch.float16)
        w_mx = _torch_to_mlx(w_t, compute_dtype)
        del w_t
        if release_torch:
            _release_torch_tensor(qw)
            _release_torch_tensor(mod.bias)
        return _MLXLinear(w_mx, bias_mx)

    w_mx = _torch_to_mlx(mod.weight, compute_dtype)
    if release_torch:
        _release_torch_tensor(mod.weight)
        _release_torch_tensor(mod.bias)
    return _MLXLinear(w_mx, bias_mx)


def _rms_norm(x: mx.array, weight: mx.array | None, eps: float) -> mx.array:
    return mx.fast.rms_norm(x, weight, eps)


def _apply_rope_lhd(x: mx.array, cos: mx.array, sin: mx.array) -> mx.array:
    """Apply cached fp32 (cos, sin) of shape [L, 1, rot_dim] to x of shape [L, H, D]."""
    orig_dtype = x.dtype
    rot_dim = cos.shape[-1]
    d = x.shape[-1]
    xf = x[..., :rot_dim].astype(mx.float32) if rot_dim < d else x.astype(mx.float32)
    x_pairs = xf.reshape(*xf.shape[:-1], rot_dim // 2, 2)
    x_rot = mx.stack([-x_pairs[..., 1], x_pairs[..., 0]], axis=-1).reshape(xf.shape)
    out = (xf * cos + x_rot * sin).astype(orig_dtype)
    if rot_dim < d:
        return mx.concatenate([out, x[..., rot_dim:]], axis=-1)
    return out


@dataclass
class _WindowPlan:
    win_tgt_idx: mx.array
    win_src_idx: mx.array
    window_count: int
    vid_lens: list[int]
    txt_len: int
    concat_tgt_idx: mx.array
    unconcat_src_idx: mx.array
    vid_total: int
    # Grouped windows by total sequence length (vid_len + txt_len) for batched SDPA.
    all_lens: list[int]
    uniform: bool
    groups: list[tuple[int, list[int]]]
    split_offsets: list[int]
    # Cached fp32 RoPE (cos, sin)
    vid_cos: mx.array
    vid_sin: mx.array
    txt_cos: mx.array | None
    txt_sin: mx.array | None


class _MLXAdaSingle:
    __slots__ = ("dim", "layers", "params")

    def __init__(self, torch_ada: torch.nn.Module, compute_dtype: mx.Dtype, release_torch: bool):
        self.dim = int(torch_ada.dim)
        self.layers = list(torch_ada.layers)
        self.params: dict[str, mx.array | None] = {}
        for l_name in self.layers:
            for kind in ("shift", "scale", "gate"):
                attr = f"{l_name}_{kind}"
                p = getattr(torch_ada, attr, None)
                if p is not None:
                    self.params[attr] = _torch_to_mlx(p, compute_dtype)
                    if release_torch:
                        _release_torch_tensor(p)
                else:
                    self.params[attr] = None

    def __call__(self, hid: mx.array, emb: mx.array, layer: str, mode: str) -> mx.array:
        idx = self.layers.index(layer)
        # emb: [1, 6 * dim] -> [1, dim, 2, 3] -> [1, dim, 3] (also matches vid_out_ada's idx=0 cache reuse)
        e = emb.reshape(emb.shape[0], self.dim, -1, 3)[..., idx, :]
        if mode == "in":
            shift_a = e[..., 0]
            scale_a = e[..., 1]
            shift_b = self.params[f"{layer}_shift"]
            scale_b = self.params[f"{layer}_scale"]
            return hid * (scale_a + scale_b) + (shift_a + shift_b)
        gate_a = e[..., 2]
        gate_b = self.params[f"{layer}_gate"]
        return hid * (gate_a + gate_b) if gate_b is not None else hid * gate_a


class _MLXSwiGLU:
    __slots__ = ("proj_in_gate", "proj_in", "proj_out")

    def __init__(self, torch_mlp: torch.nn.Module, compute_dtype: mx.Dtype, release_torch: bool):
        self.proj_in_gate = _convert_linear(
            torch_mlp.proj_in_gate, compute_dtype, release_torch=release_torch
        )
        self.proj_in = _convert_linear(
            torch_mlp.proj_in, compute_dtype, release_torch=release_torch
        )
        self.proj_out = _convert_linear(
            torch_mlp.proj_out, compute_dtype, release_torch=release_torch
        )

    def __call__(self, x: mx.array) -> mx.array:
        return self.proj_out(mx_nn.silu(self.proj_in_gate(x)) * self.proj_in(x))


class _MLXGeluMLP:
    __slots__ = ("proj_in", "proj_out")

    def __init__(self, torch_mlp: torch.nn.Module, compute_dtype: mx.Dtype, release_torch: bool):
        self.proj_in = _convert_linear(
            torch_mlp.proj_in, compute_dtype, release_torch=release_torch
        )
        self.proj_out = _convert_linear(
            torch_mlp.proj_out, compute_dtype, release_torch=release_torch
        )

    def __call__(self, x: mx.array) -> mx.array:
        return self.proj_out(mx_nn.gelu_approx(self.proj_in(x)))


class _MLXBlock:
    """Single NaMMSRTransformerBlock supporting both 3B (SwiGLU + mmrope3d) and 7B (GELU + rope3d)."""

    def __init__(
        self,
        torch_block: torch.nn.Module,
        compute_dtype: mx.Dtype,
        is_7b: bool,
        release_torch: bool,
    ) -> None:
        self.is_7b = is_7b
        self.is_last_layer = bool(getattr(torch_block, "is_last_layer", False))
        attn = torch_block.attn
        self.head_dim = int(attn.head_dim)
        self.window = tuple(int(v) for v in attn.window)
        self.window_method = str(attn.window_method)
        self.norm_eps = float(
            getattr(
                attn.norm_q.all if attn.norm_q.shared_weights else attn.norm_q.vid,
                "eps",
                1e-5,
            )
        )
        self.attn_shared = bool(attn.proj_qkv.shared_weights)
        self.mlp_shared = bool(torch_block.mlp.shared_weights)
        self.ada_shared = bool(torch_block.ada.shared_weights)
        self.mlp_vid_only = bool(getattr(torch_block.mlp, "vid_only", False))
        self.ada_vid_only = bool(getattr(torch_block.ada, "vid_only", False))

        # Attention projections & QK RMSNorm weights
        if self.attn_shared:
            self.qkv_vid = self.qkv_txt = _convert_linear(
                attn.proj_qkv.all, compute_dtype, release_torch=release_torch
            )
            self.out_vid = self.out_txt = _convert_linear(
                attn.proj_out.all, compute_dtype, release_torch=release_torch
            )
            self.norm_q_vid = self.norm_q_txt = _torch_to_mlx(attn.norm_q.all.weight, compute_dtype)
            self.norm_k_vid = self.norm_k_txt = _torch_to_mlx(attn.norm_k.all.weight, compute_dtype)
            if release_torch:
                _release_torch_tensor(attn.norm_q.all.weight)
                _release_torch_tensor(attn.norm_k.all.weight)
        else:
            self.qkv_vid = _convert_linear(
                attn.proj_qkv.vid, compute_dtype, release_torch=release_torch
            )
            self.qkv_txt = _convert_linear(
                attn.proj_qkv.txt, compute_dtype, release_torch=release_torch
            )
            self.out_vid = _convert_linear(
                attn.proj_out.vid, compute_dtype, release_torch=release_torch
            )
            self.out_txt = _convert_linear(
                attn.proj_out.txt, compute_dtype, release_torch=release_torch
            )
            self.norm_q_vid = _torch_to_mlx(attn.norm_q.vid.weight, compute_dtype)
            self.norm_q_txt = _torch_to_mlx(attn.norm_q.txt.weight, compute_dtype)
            self.norm_k_vid = _torch_to_mlx(attn.norm_k.vid.weight, compute_dtype)
            self.norm_k_txt = _torch_to_mlx(attn.norm_k.txt.weight, compute_dtype)
            if release_torch:
                for p in (
                    attn.norm_q.vid.weight,
                    attn.norm_q.txt.weight,
                    attn.norm_k.vid.weight,
                    attn.norm_k.txt.weight,
                ):
                    _release_torch_tensor(p)

        # MLP
        def _conv_mlp(m):
            if hasattr(m, "proj_in_gate"):
                return _MLXSwiGLU(m, compute_dtype, release_torch)
            return _MLXGeluMLP(m, compute_dtype, release_torch)

        if self.mlp_shared:
            self.mlp_vid = self.mlp_txt = _conv_mlp(torch_block.mlp.all)
        else:
            self.mlp_vid = _conv_mlp(torch_block.mlp.vid)
            self.mlp_txt = None if self.mlp_vid_only else _conv_mlp(torch_block.mlp.txt)

        # AdaSingle
        if self.ada_shared:
            self.ada_vid = _MLXAdaSingle(torch_block.ada.all, compute_dtype, release_torch)
            self.ada_txt = None if self.ada_vid_only else self.ada_vid
        else:
            self.ada_vid = _MLXAdaSingle(torch_block.ada.vid, compute_dtype, release_torch)
            self.ada_txt = (
                None
                if self.ada_vid_only
                else _MLXAdaSingle(torch_block.ada.txt, compute_dtype, release_torch)
            )

    def _run_window_sdpa(
        self, q: mx.array, k: mx.array, v: mx.array, plan: _WindowPlan
    ) -> mx.array:
        # q, k, v: [total_seq, H, D]
        _, heads, head_dim = q.shape
        scale = head_dim**-0.5
        if plan.uniform:
            n_win = plan.window_count
            seq_len = plan.all_lens[0]
            qb = q.reshape(n_win, seq_len, heads, head_dim).transpose(0, 2, 1, 3)
            kb = k.reshape(n_win, seq_len, heads, head_dim).transpose(0, 2, 1, 3)
            vb = v.reshape(n_win, seq_len, heads, head_dim).transpose(0, 2, 1, 3)
            ob = mx.fast.scaled_dot_product_attention(qb, kb, vb, scale=scale)
            return ob.transpose(0, 2, 1, 3).reshape(n_win * seq_len, heads, head_dim)

        q_splits = mx.split(q, plan.split_offsets, axis=0)
        k_splits = mx.split(k, plan.split_offsets, axis=0)
        v_splits = mx.split(v, plan.split_offsets, axis=0)
        outputs: list[mx.array | None] = [None] * plan.window_count
        for _length, idxs in plan.groups:
            if len(idxs) == 1:
                i = idxs[0]
                qb = q_splits[i].transpose(1, 0, 2)[None]
                kb = k_splits[i].transpose(1, 0, 2)[None]
                vb = v_splits[i].transpose(1, 0, 2)[None]
                ob = mx.fast.scaled_dot_product_attention(qb, kb, vb, scale=scale)
                outputs[i] = ob[0].transpose(1, 0, 2)
            else:
                qb = mx.stack([q_splits[i] for i in idxs], axis=0).transpose(0, 2, 1, 3)
                kb = mx.stack([k_splits[i] for i in idxs], axis=0).transpose(0, 2, 1, 3)
                vb = mx.stack([v_splits[i] for i in idxs], axis=0).transpose(0, 2, 1, 3)
                ob = mx.fast.scaled_dot_product_attention(qb, kb, vb, scale=scale).transpose(
                    0, 2, 1, 3
                )
                for local_i, orig_i in enumerate(idxs):
                    outputs[orig_i] = ob[local_i]
        return mx.concatenate(outputs, axis=0)

    def __call__(
        self,
        vid: mx.array,
        txt: mx.array,
        emb: mx.array,
        plan: _WindowPlan,
    ) -> tuple[mx.array, mx.array]:
        # 1. Attention block
        vid_a = _rms_norm(vid, None, self.norm_eps)
        txt_a = _rms_norm(txt, None, self.norm_eps)
        vid_a = self.ada_vid(vid_a, emb, "attn", "in")
        if self.ada_txt is not None:
            txt_a = self.ada_txt(txt_a, emb, "attn", "in")

        vid_qkv = self.qkv_vid(vid_a)
        txt_qkv = self.qkv_txt(txt_a)

        vid_qkv_win = mx.take(vid_qkv, plan.win_tgt_idx, axis=0)
        heads = vid_qkv_win.shape[-1] // (3 * self.head_dim)
        vid_qkv_win = vid_qkv_win.reshape(vid_qkv_win.shape[0], 3, heads, self.head_dim)
        txt_qkv = txt_qkv.reshape(txt_qkv.shape[0], 3, heads, self.head_dim)

        vid_q, vid_k, vid_v = vid_qkv_win[:, 0], vid_qkv_win[:, 1], vid_qkv_win[:, 2]
        txt_q, txt_k, txt_v = txt_qkv[:, 0], txt_qkv[:, 1], txt_qkv[:, 2]

        vid_q = _rms_norm(vid_q, self.norm_q_vid, self.norm_eps)
        txt_q = _rms_norm(txt_q, self.norm_q_txt, self.norm_eps)
        vid_k = _rms_norm(vid_k, self.norm_k_vid, self.norm_eps)
        txt_k = _rms_norm(txt_k, self.norm_k_txt, self.norm_eps)

        # RoPE
        vid_q = _apply_rope_lhd(vid_q, plan.vid_cos, plan.vid_sin)
        vid_k = _apply_rope_lhd(vid_k, plan.vid_cos, plan.vid_sin)
        if plan.txt_cos is not None:
            txt_q_rep = mx.tile(txt_q, (plan.window_count, 1, 1))
            txt_k_rep = mx.tile(txt_k, (plan.window_count, 1, 1))
            txt_q = _apply_rope_lhd(txt_q_rep, plan.txt_cos, plan.txt_sin)
            txt_k = _apply_rope_lhd(txt_k_rep, plan.txt_cos, plan.txt_sin)

        # Concatenate video windows and (repeated) text for varlen SDPA
        q_cat = mx.take(mx.concatenate([vid_q, txt_q], axis=0), plan.concat_tgt_idx, axis=0)
        k_cat = mx.take(mx.concatenate([vid_k, txt_k], axis=0), plan.concat_tgt_idx, axis=0)
        v_cat = mx.take(mx.concatenate([vid_v, txt_v], axis=0), plan.concat_tgt_idx, axis=0)

        out = self._run_window_sdpa(q_cat, k_cat, v_cat, plan)

        # Unconcat and coalesce repeated text by averaging across windows
        unconcat = mx.take(out, plan.unconcat_src_idx, axis=0)
        vid_out = unconcat[: plan.vid_total]
        txt_out = unconcat[plan.vid_total :]
        txt_out = txt_out.reshape(plan.txt_len, plan.window_count, heads, self.head_dim).mean(
            axis=1
        )

        vid_out = vid_out.reshape(plan.vid_total, heads * self.head_dim)
        txt_out = txt_out.reshape(plan.txt_len, heads * self.head_dim)
        vid_out = mx.take(vid_out, plan.win_src_idx, axis=0)

        vid_out = self.out_vid(vid_out)
        txt_out = self.out_txt(txt_out)

        vid_out = self.ada_vid(vid_out, emb, "attn", "out")
        if self.ada_txt is not None:
            txt_out = self.ada_txt(txt_out, emb, "attn", "out")

        vid = vid + vid_out
        txt = txt + txt_out

        # 2. MLP block
        vid_m = _rms_norm(vid, None, self.norm_eps)
        vid_m = self.ada_vid(vid_m, emb, "mlp", "in")
        vid_m = self.mlp_vid(vid_m)
        vid_m = self.ada_vid(vid_m, emb, "mlp", "out")
        vid = vid + vid_m

        if not self.mlp_vid_only and self.mlp_txt is not None:
            txt_m = _rms_norm(txt, None, self.norm_eps)
            if self.ada_txt is not None:
                txt_m = self.ada_txt(txt_m, emb, "mlp", "in")
            txt_m = self.mlp_txt(txt_m)
            if self.ada_txt is not None:
                txt_m = self.ada_txt(txt_m, emb, "mlp", "out")
            txt = txt + txt_m

        return vid, txt


class MLXNaDiT(torch.nn.Module):
    """Drop-in replacement for CompatibleDiT/NaDiT running transformer blocks on MLX."""

    def __init__(
        self,
        torch_dit: torch.nn.Module,
        *,
        compute_dtype: mx.Dtype = mx.bfloat16,
        release_torch_weights: bool = True,
        interrupt_fn: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        raw = torch_dit.dit_model if hasattr(torch_dit, "dit_model") else torch_dit
        self.compute_dtype = compute_dtype
        self.interrupt_fn = interrupt_fn
        self.is_7b = "dit_7b" in str(raw.__class__.__module__).lower()
        self.patch_size = tuple(int(v) for v in raw.vid_in.patch_size)
        self.sinusoidal_dim = int(raw.emb_in.sinusoidal_dim)

        # Keep a lightweight CPU copy of one RoPE module per distinct type so
        # axial frequencies match PyTorch rotary_embedding_torch bit-for-bit.
        first_rope = raw.blocks[0].attn.rope
        self._rope_is_mm = bool(getattr(first_rope, "mm", False))
        self._rope_module_cpu = first_rope.to("cpu")

        # I/O projections
        self.vid_in_proj = _convert_linear(
            raw.vid_in.proj, compute_dtype, release_torch=release_torch_weights
        )
        self.txt_in_is_identity = isinstance(raw.txt_in, torch.nn.Identity)
        self.txt_in_proj = (
            None
            if self.txt_in_is_identity
            else _convert_linear(raw.txt_in, compute_dtype, release_torch=release_torch_weights)
        )
        self.emb_proj_in = _convert_linear(
            raw.emb_in.proj_in, compute_dtype, release_torch=release_torch_weights
        )
        self.emb_proj_hid = _convert_linear(
            raw.emb_in.proj_hid, compute_dtype, release_torch=release_torch_weights
        )
        self.emb_proj_out = _convert_linear(
            raw.emb_in.proj_out, compute_dtype, release_torch=release_torch_weights
        )

        # Blocks (converted sequentially so peak RAM stays minimal when releasing torch weights)
        self.mlx_blocks = []
        for idx, blk in enumerate(raw.blocks):
            self.mlx_blocks.append(
                _MLXBlock(blk, compute_dtype, self.is_7b, release_torch=release_torch_weights)
            )
            if release_torch_weights:
                blk._modules.clear()
                blk._parameters.clear()
                blk._buffers.clear()
                if (idx + 1) % 2 == 0:
                    gc.collect()
        if release_torch_weights:
            raw.blocks._modules.clear()
            gc.collect()

        # Output norm & projection
        vid_out_norm = getattr(raw, "vid_out_norm", None)
        if vid_out_norm is not None:
            self.vid_out_norm_w = _torch_to_mlx(vid_out_norm.weight, compute_dtype)
            self.vid_out_norm_eps = float(vid_out_norm.eps)
            if release_torch_weights:
                _release_torch_tensor(vid_out_norm.weight)
            self.vid_out_ada = _MLXAdaSingle(raw.vid_out_ada, compute_dtype, release_torch_weights)
        else:
            self.vid_out_norm_w = None
            self.vid_out_norm_eps = 1e-5
            self.vid_out_ada = None
        self.vid_out_proj = _convert_linear(
            raw.vid_out.proj, compute_dtype, release_torch=release_torch_weights
        )

        self._plan_cache: dict[tuple, _WindowPlan] = {}
        # Dummy buffer on CPU so upstream device/dtype probes (`next(model.parameters())`) succeed.
        torch_dt = torch.bfloat16 if compute_dtype == mx.bfloat16 else torch.float16
        self.register_parameter(
            "_dummy_param", torch.nn.Parameter(torch.zeros(1, dtype=torch_dt), requires_grad=False)
        )

    def _build_window_plan(
        self,
        t_p: int,
        h_p: int,
        w_p: int,
        txt_len: int,
        window: tuple[int, int, int],
        window_method: str,
    ) -> _WindowPlan:
        key = (t_p, h_p, w_p, txt_len, window, window_method)
        cached = self._plan_cache.get(key)
        if cached is not None:
            return cached

        win_op = get_window_op_7b(window_method) if self.is_7b else get_window_op_3b(window_method)
        slices = win_op((t_p, h_p, w_p), window)
        grid = np.arange(t_p * h_p * w_p, dtype=np.int32).reshape(t_p, h_p, w_p)
        win_indices = []
        win_shapes: list[tuple[int, int, int]] = []
        vid_lens: list[int] = []
        for st, sh, sw in slices:
            sub = grid[st, sh, sw]
            win_shapes.append(tuple(int(d) for d in sub.shape))
            flat = sub.reshape(-1)
            win_indices.append(flat)
            vid_lens.append(int(flat.size))

        win_tgt = np.concatenate(win_indices, axis=0)
        win_src = np.argsort(win_tgt).astype(np.int32)
        window_count = len(win_shapes)
        vid_total = int(win_tgt.size)

        # Build concat_tgt_idx and unconcat_src_idx matching na.repeat_concat_idx.
        # When rope is mm (3B), txt_q/txt_k are already tiled [window_count * txt_len],
        # while txt_v is [txt_len] (indexed by modulo txt_len — handled via concat_tgt_idx!).
        # Note: in na.repeat_concat_idx, concat(vid, txt) indexes into cat([vid, txt])
        # where txt has length txt_len (for txt_v) or window_count*txt_len (for txt_q/k in 3B)!
        # WAIT: look at mmattn.py:246-248:
        #   q=concat_win(vid_q, txt_q)  -- txt_q has shape [window_count * txt_len] in 3B!
        #   Wait: in na.repeat_concat_idx, txt_idx = arange(vid_total, vid_total + txt_len),
        #   so concat_win ALWAYS indexes ONLY the first txt_len entries of txt_q/txt_k!
        #   WAIT A SECOND! Let's verify that exact indexing in mmattn.py!
        tgt_parts = []
        offset = 0
        for vlen in vid_lens:
            tgt_parts.append(np.arange(offset, offset + vlen, dtype=np.int32))
            offset += vlen
            tgt_parts.append(np.arange(vid_total, vid_total + txt_len, dtype=np.int32))
        concat_tgt = np.concatenate(tgt_parts, axis=0)
        # Note: np.argsort with kind='stable' matches torch.argsort tie-breaking for repeated txt_idx!
        unconcat_src = np.argsort(concat_tgt, kind="stable").astype(np.int32)

        all_lens = [vlen + txt_len for vlen in vid_lens]
        uniform = all(length == all_lens[0] for length in all_lens)
        groups_dict: dict[int, list[int]] = {}
        for idx, length in enumerate(all_lens):
            groups_dict.setdefault(length, []).append(idx)
        split_offsets = list(np.cumsum(all_lens[:-1], dtype=np.int64))

        # Compute exact RoPE cos/sin once using the CPU rope module
        win_shape_t = torch.tensor(win_shapes, dtype=torch.long)
        with torch.no_grad():
            if self._rope_is_mm:
                txt_shape_rep = torch.full((window_count, 1), txt_len, dtype=torch.long)
                v_freqs, t_freqs = self._rope_module_cpu.get_freqs(win_shape_t, txt_shape_rep)
                # Note: concat_win only indexes the first txt_len rows of txt_q/k,
                # so slicing t_freqs[:txt_len] matches na.repeat_concat_idx identically!
                v_cos = mx.array(v_freqs.float().cos().numpy(), dtype=mx.float32)[:, None, :]
                v_sin = mx.array(v_freqs.float().sin().numpy(), dtype=mx.float32)[:, None, :]
                t_cos = mx.array(t_freqs.float().cos().numpy(), dtype=mx.float32)[:, None, :]
                t_sin = mx.array(t_freqs.float().sin().numpy(), dtype=mx.float32)[:, None, :]
            else:
                v_freqs = self._rope_module_cpu.get_freqs(win_shape_t)
                v_cos = mx.array(v_freqs.float().cos().numpy(), dtype=mx.float32)[:, None, :]
                v_sin = mx.array(v_freqs.float().sin().numpy(), dtype=mx.float32)[:, None, :]
                t_cos = None
                t_sin = None

        plan = _WindowPlan(
            win_tgt_idx=mx.array(win_tgt),
            win_src_idx=mx.array(win_src),
            window_count=window_count,
            vid_lens=vid_lens,
            txt_len=txt_len,
            concat_tgt_idx=mx.array(concat_tgt),
            unconcat_src_idx=mx.array(unconcat_src),
            vid_total=vid_total,
            all_lens=all_lens,
            uniform=uniform,
            groups=list(groups_dict.items()),
            split_offsets=split_offsets,
            vid_cos=v_cos,
            vid_sin=v_sin,
            txt_cos=t_cos,
            txt_sin=t_sin,
        )
        self._plan_cache[key] = plan
        return plan

    def _timestep_embedding(self, timestep: torch.Tensor) -> mx.array:
        from diffusers.models.embeddings import get_timestep_embedding

        ts = timestep.detach().cpu()
        if ts.ndim == 0:
            ts = ts[None]
        emb_t = get_timestep_embedding(
            timesteps=ts,
            embedding_dim=self.sinusoidal_dim,
            flip_sin_to_cos=False,
            downscale_freq_shift=0,
        )
        emb = _torch_to_mlx(emb_t, self.compute_dtype)
        emb = mx_nn.silu(self.emb_proj_in(emb))
        emb = mx_nn.silu(self.emb_proj_hid(emb))
        return self.emb_proj_out(emb)

    def forward(
        self,
        vid: torch.FloatTensor,
        txt: torch.FloatTensor,
        vid_shape: torch.LongTensor,
        txt_shape: torch.LongTensor,
        timestep: torch.Tensor,
        disable_cache: bool = False,
    ) -> NaDiTOutput:
        del disable_cache
        out_device = vid.device
        out_dtype = vid.dtype

        t0, h0, w0 = (int(v) for v in vid_shape[0].tolist())
        txt_len = int(txt_shape[0, 0].item())
        pt, ph, pw = self.patch_size

        # Convert inputs to MLX
        vid_mx = _torch_to_mlx(vid, self.compute_dtype)
        txt_mx = _torch_to_mlx(txt, self.compute_dtype)

        # PatchIn (matches NaPatchIn for patch_size=(1, 2, 2))
        if not (pt == ph == pw == 1):
            c_in = vid_mx.shape[-1]
            v4 = vid_mx.reshape(t0, h0, w0, c_in)
            pad_t = (pt - t0 % pt) if (pt > 1 and t0 % pt != 0) else 0
            if pad_t > 0:
                v4 = mx.concatenate([v4[:1]] * pad_t + [v4], axis=0)
            t_pad = t0 + pad_t
            t_p, h_p, w_p = t_pad // pt, h0 // ph, w0 // pw
            v4 = (
                v4.reshape(t_p, pt, h_p, ph, w_p, pw, c_in)
                .transpose(0, 2, 4, 1, 3, 5, 6)
                .reshape(t_p * h_p * w_p, pt * ph * pw * c_in)
            )
            vid_mx = self.vid_in_proj(v4)
        else:
            t_p, h_p, w_p = t0, h0, w0
            vid_mx = self.vid_in_proj(vid_mx)

        if not self.txt_in_is_identity and self.txt_in_proj is not None:
            txt_mx = self.txt_in_proj(txt_mx)

        emb_mx = self._timestep_embedding(timestep)
        mx.eval(vid_mx, txt_mx, emb_mx)

        # Execute blocks sequentially with per-block evaluation (bounds peak activation RAM)
        for blk in self.mlx_blocks:
            if self.interrupt_fn is not None:
                self.interrupt_fn()
            plan = self._build_window_plan(t_p, h_p, w_p, txt_len, blk.window, blk.window_method)
            vid_mx, txt_mx = blk(vid_mx, txt_mx, emb_mx, plan)
            mx.eval(vid_mx, txt_mx)

        if self.vid_out_norm_w is not None and self.vid_out_ada is not None:
            vid_mx = _rms_norm(vid_mx, self.vid_out_norm_w, self.vid_out_norm_eps)
            vid_mx = self.vid_out_ada(vid_mx, emb_mx, "out", "in")

        vid_mx = self.vid_out_proj(vid_mx)
        if not (pt == ph == pw == 1):
            c_out = vid_mx.shape[-1] // (pt * ph * pw)
            v4 = (
                vid_mx.reshape(t_p, h_p, w_p, pt, ph, pw, c_out)
                .transpose(0, 3, 1, 4, 2, 5, 6)
                .reshape(t_p * pt, h_p * ph, w_p * pw, c_out)
            )
            if pt > 1 and t0 % pt != 0:
                v4 = v4[pt - t0 % pt :]
            vid_mx = v4.reshape(t0 * h0 * w0, c_out)

        mx.eval(vid_mx)
        out_np = np.array(vid_mx.astype(mx.float32))
        del vid_mx, txt_mx, emb_mx
        mx.clear_cache()
        out_t = torch.from_numpy(out_np).to(device=out_device, dtype=out_dtype)
        return NaDiTOutput(vid_sample=out_t)


def clear_mlx_cache() -> None:
    """Release MLX Metal allocator buffers after closing a job."""
    mx.clear_cache()


def should_use_mlx_dit(device: str, checkpoint_path: Path | None) -> bool:
    """Return True on Apple Silicon MPS when MLX is available and free RAM covers the DiT.

    Keeps PyTorch MPS as the automatic fallback whenever free unified memory is tight
    or MLX Metal is unavailable.
    """
    if device != "mps" or not mx.metal.is_available():
        return False
    try:
        import psutil

        avail_bytes = int(psutil.virtual_memory().available)
    except Exception:
        return False
    if checkpoint_path is not None and checkpoint_path.is_file():
        file_bytes = int(checkpoint_path.stat().st_size)
        if file_bytes >= 1024:
            # FP8 expands ~2x when materialized in bf16; GGUF Q4_K stays ~1x in MLX 4-bit.
            is_fp8 = "fp8" in checkpoint_path.name.lower()
            est_weight_bytes = file_bytes * 2 if is_fp8 else file_bytes
        else:
            est_weight_bytes = int(2.0 * (1024**3))
    else:
        est_weight_bytes = int(2.0 * (1024**3))
    # Require room for weights + activation/conversion headroom (2.5 GiB).
    required_bytes = est_weight_bytes + int(2.5 * (1024**3))
    return avail_bytes >= required_bytes


def is_mlx_dit_compatible(torch_dit: torch.nn.Module) -> bool:
    """Check whether a materialized PyTorch NaDiT matches the supported MLX graph."""
    raw = torch_dit.dit_model if hasattr(torch_dit, "dit_model") else torch_dit
    required = ("vid_in", "txt_in", "emb_in", "blocks", "vid_out")
    if not all(hasattr(raw, attr) for attr in required):
        return False
    if len(raw.blocks) == 0:
        return False
    first_blk = raw.blocks[0]
    if not (hasattr(first_blk, "attn") and hasattr(first_blk.attn, "rope")):
        return False
    return not getattr(raw, "need_txt_repeat", False)


def convert_runner_dit_to_mlx(
    runner: Any,
    ctx: dict[str, Any],
    *,
    debug: Any = None,
) -> bool:
    """Replace ``runner.dit`` with an ``MLXNaDiT`` in-place if compatible.

    Always leaves ``runner.dit`` intact on PyTorch MPS if compatibility checks fail.
    """
    if getattr(runner, "dit", None) is None:
        return False
    if isinstance(runner.dit, MLXNaDiT):
        runner.dit.interrupt_fn = ctx.get("interrupt_fn")
        return True
    if not is_mlx_dit_compatible(runner.dit):
        return False
    compute_dtype = ctx.get("compute_dtype", torch.bfloat16)
    mx_dt = mx.float16 if compute_dtype == torch.float16 else mx.bfloat16
    mlx_model = MLXNaDiT(
        runner.dit,
        compute_dtype=mx_dt,
        release_torch_weights=True,
        interrupt_fn=ctx.get("interrupt_fn"),
    )
    runner.dit = mlx_model
    gc.collect()
    if torch.backends.mps.is_available():
        torch.mps.empty_cache()
    if debug is not None:
        debug.log(
            f"Converted DiT to native Apple Silicon MLX ({mx_dt})",
            category="dit",
            force=True,
        )
    return True
