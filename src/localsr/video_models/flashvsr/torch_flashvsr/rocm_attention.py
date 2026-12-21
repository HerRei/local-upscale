# SPDX-License-Identifier: Apache-2.0
# Copyright (c) OpenImagingLab FlashVSR authors and flowerinheart (upstream PR #114).
# Modified for LocalSR: added pure-PyTorch vectorised gather attention (no Triton/compiler),
# backend dispatch via FLASHVSR_ATTENTION, and formatted for repository lint rules.
"""Block-sparse execution of the official 128-token LCSA block mask."""

import logging
import os
import sys
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from functools import lru_cache
from pathlib import Path
from typing import Any

import torch
import torch.nn.functional as F

from localsr.core.triton_runtime import log_cuda_path

from . import triton_attention

logger = logging.getLogger(__name__)

SDPBackend: Any = None
sdpa_kernel: Any = None
try:
    from torch.nn.attention import SDPBackend, sdpa_kernel
except ImportError:  # pragma: no cover - PyTorch < 2.3 fallback
    pass

BLOCK_SIZE = 128
# Cap peak temporary gather/mask buffer per SDPA chunk so 768x1408 runs within
# a few hundred MB extra on a 16 GB GPU without Triton or FlexAttention.
GATHER_CHUNK_BYTES = 256 * 1024 * 1024


def _cpu_capability_string() -> str:
    get_cap = getattr(getattr(torch.backends, "cpu", None), "get_cpu_capability", None)
    if not callable(get_cap):
        return ""
    try:
        return str(get_cap()).upper()
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return ""


def _cpu_capability_flags() -> Mapping[str, Any] | None:
    get_caps = getattr(getattr(torch, "cpu", None), "get_capabilities", None)
    if not callable(get_caps):
        return None
    try:
        caps = get_caps()
    except (AttributeError, OSError, RuntimeError, TypeError, ValueError):
        return None
    return caps if isinstance(caps, Mapping) else None


def _has_untrusted_amx_state(caps: Mapping[str, Any]) -> bool:
    return bool(caps.get("amx_tile") or caps.get("amx_bf16") or caps.get("amx_fp16"))


def cpu_supports_low_precision_sdpa(dtype: torch.dtype) -> bool:
    """Whether CPU SDPA can safely compute in ``dtype`` without promoting to float32.

    Pre-AVX512 CPUs lack hardware bfloat16/float16 vector instructions. Even when
    ``torch.backends.cpu.get_cpu_capability()`` reports ``"AVX512"``, CPUs advertising Intel
    AMX (such as Xeon Platinum 8573C on Windows Server 2022 runners) route bfloat16 CPU
    FlashAttention through oneDNN BRGEMM/AMX kernels, which trap with ``0xc000001d``
    (``STATUS_ILLEGAL_INSTRUCTION``) when the OS or hypervisor omits AMX XCR0 tile state.
    Windows CPU execution always promotes reduced-precision SDPA to float32.
    """
    if dtype not in (torch.bfloat16, torch.float16):
        return True
    if sys.platform == "win32":
        return False
    if "AVX512" not in _cpu_capability_string():
        return False
    caps = _cpu_capability_flags()
    if caps is None or _has_untrusted_amx_state(caps):
        return False
    if dtype == torch.bfloat16:
        return bool(caps.get("avx512_bf16"))
    return bool(caps.get("avx512_fp16"))


def _cpu_supports_flash_sdpa() -> bool:
    """Whether PyTorch's ``cpu_flash_attention`` backend is safe on this CPU/OS."""
    if sys.platform == "win32":
        return False
    if "AVX512" not in _cpu_capability_string():
        return True
    caps = _cpu_capability_flags()
    if caps is None:
        return False
    return not _has_untrusted_amx_state(caps)


def cpu_sdpa_compute_dtype(
    dtype: torch.dtype,
    device: torch.device,
    *,
    precision: str = "native",
) -> torch.dtype:
    """Return the safe compute dtype for attention on ``device``."""
    if precision == "fp32":
        return torch.float32
    if device.type == "cpu" and not cpu_supports_low_precision_sdpa(dtype):
        return torch.float32
    return dtype


def _cpu_sdpa_context(device: torch.device):
    if (
        device.type == "cpu"
        and not _cpu_supports_flash_sdpa()
        and sdpa_kernel is not None
        and SDPBackend is not None
    ):
        return sdpa_kernel(SDPBackend.MATH)
    return nullcontext()


def cpu_safe_sdpa(
    q: torch.Tensor,
    k: torch.Tensor,
    v: torch.Tensor,
    *,
    attn_mask: torch.Tensor | None = None,
    dropout_p: float = 0.0,
) -> torch.Tensor:
    """Call ``F.scaled_dot_product_attention`` with CPU capability fallbacks."""
    out_dtype = q.dtype
    compute_dtype = cpu_sdpa_compute_dtype(out_dtype, q.device)
    if compute_dtype != out_dtype:
        q = q.to(compute_dtype)
        k = k.to(compute_dtype)
        v = v.to(compute_dtype)
        if attn_mask is not None and attn_mask.is_floating_point():
            attn_mask = attn_mask.to(compute_dtype)
    with _cpu_sdpa_context(q.device):
        out = F.scaled_dot_product_attention(q, k, v, attn_mask=attn_mask, dropout_p=dropout_p)
    return out if out.dtype == out_dtype else out.to(out_dtype)


def reference_attention(q, k, v, mask):
    """Gather all allowed keys per query block before a single softmax."""
    out = torch.zeros_like(q)
    with _cpu_sdpa_context(q.device):
        for b in range(q.shape[0]):
            for h in range(q.shape[1]):
                for row in range(mask.shape[2]):
                    blocks = mask[b, h, row].nonzero().flatten()
                    if blocks.numel() == 0:
                        continue
                    indices = (
                        blocks[:, None] * BLOCK_SIZE + torch.arange(BLOCK_SIZE, device=q.device)
                    ).flatten()
                    indices = indices[indices < k.shape[2]]
                    start, end = row * BLOCK_SIZE, min((row + 1) * BLOCK_SIZE, q.shape[2])
                    out[b, h, start:end] = F.scaled_dot_product_attention(
                        q[b, h, start:end].float(),
                        k[b, h, indices].float(),
                        v[b, h, indices].float(),
                        dropout_p=0.0,
                    ).to(q.dtype)
    return out


def gather_attention(
    q,
    k,
    v,
    mask,
    *,
    precision: str = "native",
    chunk_bytes: int = GATHER_CHUNK_BYTES,
):
    """Vectorised block-sparse attention in pure PyTorch without Triton."""
    if chunk_bytes <= 0:
        raise ValueError(f"chunk_bytes must be positive, got {chunk_bytes}")
    B, H, Sq, D = q.shape
    Sk = k.shape[2]
    if Sq == 0 or Sk == 0 or B == 0 or H == 0:
        return torch.zeros_like(q)

    n_q = (Sq + BLOCK_SIZE - 1) // BLOCK_SIZE
    n_k = (Sk + BLOCK_SIZE - 1) // BLOCK_SIZE
    pad_q = n_q * BLOCK_SIZE - Sq
    pad_k = n_k * BLOCK_SIZE - Sk
    q_pad = F.pad(q, (0, 0, 0, pad_q)) if pad_q else q
    k_pad = F.pad(k, (0, 0, 0, pad_k)) if pad_k else k
    v_pad = F.pad(v, (0, 0, 0, pad_k)) if pad_k else v

    q_blocks = q_pad.reshape(B, H, n_q, BLOCK_SIZE, D)
    k_blocks = k_pad.reshape(B, H, n_k, BLOCK_SIZE, D)
    v_blocks = v_pad.reshape(B, H, n_k, BLOCK_SIZE, D)

    out_dtype = q.dtype
    compute_dtype = cpu_sdpa_compute_dtype(out_dtype, q.device, precision=precision)
    elem_bytes = 4 if compute_dtype == torch.float32 else q.element_size()

    R_total = B * H * n_q
    out_blocks = torch.zeros((R_total, BLOCK_SIZE, D), dtype=out_dtype, device=q.device)
    flat_mask = mask.reshape(R_total, n_k)
    counts = flat_mask.sum(dim=-1)

    r_idx = torch.arange(R_total, device=q.device)
    b_all = r_idx // (H * n_q)
    h_all = (r_idx // n_q) % H
    q_all = r_idx % n_q

    tail_len = Sk % BLOCK_SIZE
    tok_arange = torch.arange(BLOCK_SIZE, device=q.device) if tail_len else None

    start = 0
    while start < R_total:
        rem_max_k = int(counts[start:].max().item())
        if rem_max_k == 0:
            break
        per_row_bytes = (
            2 * BLOCK_SIZE * D * elem_bytes + rem_max_k * BLOCK_SIZE * (2 * D + 1) * elem_bytes
        )
        rows = max(1, min(R_total - start, chunk_bytes // max(1, per_row_bytes)))
        end = start + rows

        c_slice = counts[start:end]
        max_k = int(c_slice.max().item())
        if max_k == 0:
            start = end
            continue

        m_slice = flat_mask[start:end]
        row_nz, blk_nz = m_slice.nonzero(as_tuple=True)
        offsets = c_slice.cumsum(0) - c_slice
        slot_nz = torch.arange(row_nz.numel(), device=q.device) - offsets[row_nz]
        block_idx = torch.zeros((rows, max_k), dtype=torch.long, device=q.device)
        block_idx[row_nz, slot_nz] = blk_nz

        bh_b = b_all[start:end, None]
        bh_h = h_all[start:end, None]
        k_g = k_blocks[bh_b, bh_h, block_idx].reshape(rows, 1, max_k * BLOCK_SIZE, D)
        v_g = v_blocks[bh_b, bh_h, block_idx].reshape(rows, 1, max_k * BLOCK_SIZE, D)
        q_c = q_blocks[b_all[start:end], h_all[start:end], q_all[start:end]].unsqueeze(1)
        if compute_dtype != out_dtype:
            q_c = q_c.to(compute_dtype)
            k_g = k_g.to(compute_dtype)
            v_g = v_g.to(compute_dtype)

        all_full = tail_len == 0 and bool((c_slice == n_k).all())
        has_keys = c_slice > 0
        all_have_keys = True if all_full else bool(has_keys.all())

        if all_full:
            attn_bias = None
        else:
            slot_valid = torch.arange(max_k, device=q.device)[None, :] < c_slice[:, None]
            if tail_len:
                assert tok_arange is not None
                tok_valid = slot_valid[:, :, None] & (
                    (block_idx[:, :, None] != (n_k - 1)) | (tok_arange[None, None, :] < tail_len)
                )
            else:
                tok_valid = slot_valid[:, :, None].expand(rows, max_k, BLOCK_SIZE)
            tok_valid_flat = tok_valid.reshape(rows, max_k * BLOCK_SIZE)
            if not all_have_keys:
                # Keep one dummy key unmasked for empty rows so SDPA softmax never sees all -inf.
                tok_valid_flat = tok_valid_flat.clone()
                tok_valid_flat[~has_keys, 0] = True
            attn_bias = torch.zeros(
                (rows, 1, 1, max_k * BLOCK_SIZE), dtype=compute_dtype, device=q.device
            )
            attn_bias.masked_fill_(~tok_valid_flat[:, None, None, :], float("-inf"))

        with _cpu_sdpa_context(q.device):
            res = F.scaled_dot_product_attention(q_c, k_g, v_g, attn_mask=attn_bias, dropout_p=0.0)
        res = res.squeeze(1)
        if not all_have_keys:
            res = torch.where(has_keys[:, None, None], res, 0.0)
        out_blocks[start:end] = res.to(out_dtype)
        start = end

    return out_blocks.reshape(B, H, n_q * BLOCK_SIZE, D)[:, :, :Sq, :].contiguous()


def _import_sageattn():
    """Import optional ``sageattention.sageattn`` (e.g. IxMxAMAR/SageAttention-RDNA4)."""
    try:
        from sageattention import sageattn  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "FLASHVSR_ATTENTION=sage_rdna4 requires the optional 'sageattention' package "
            "(e.g. IxMxAMAR/SageAttention-RDNA4 for gfx120x)."
        ) from exc
    return sageattn


def gather_attention_bucketed(
    q,
    k,
    v,
    mask,
    *,
    precision: str = "native",
    chunk_bytes: int = GATHER_CHUNK_BYTES,
    use_sage: bool = False,
):
    """Count-bucketed pure-PyTorch block-sparse attention with mask-free SDPA on full blocks.

    Groups query-block rows by their exact active key-block count ``c`` using a single tiny
    CPU transfer of the 1-D ``counts`` vector. When ``Sk`` is a multiple of ``BLOCK_SIZE``
    (always true in FlashVSR), every row in bucket ``c`` attends to exactly ``c * BLOCK_SIZE``
    valid keys, so ``attn_mask=None`` and SDPA dispatches directly to FlashAttention / AOTriton
    (or optional ``sageattn`` when ``use_sage=True``) with zero wasted padded keys and zero
    additive bias allocation.
    """
    if chunk_bytes <= 0:
        raise ValueError(f"chunk_bytes must be positive, got {chunk_bytes}")
    sage_fn = _import_sageattn() if use_sage else None
    B, H, Sq, D = q.shape
    Sk = k.shape[2]
    if Sq == 0 or Sk == 0 or B == 0 or H == 0:
        return torch.zeros_like(q)

    n_q = (Sq + BLOCK_SIZE - 1) // BLOCK_SIZE
    n_k = (Sk + BLOCK_SIZE - 1) // BLOCK_SIZE
    pad_q = n_q * BLOCK_SIZE - Sq
    pad_k = n_k * BLOCK_SIZE - Sk
    q_pad = F.pad(q, (0, 0, 0, pad_q)) if pad_q else q
    k_pad = F.pad(k, (0, 0, 0, pad_k)) if pad_k else k
    v_pad = F.pad(v, (0, 0, 0, pad_k)) if pad_k else v

    q_blocks = q_pad.reshape(B, H, n_q, BLOCK_SIZE, D)
    k_blocks = k_pad.reshape(B, H, n_k, BLOCK_SIZE, D)
    v_blocks = v_pad.reshape(B, H, n_k, BLOCK_SIZE, D)

    out_dtype = q.dtype
    compute_dtype = cpu_sdpa_compute_dtype(out_dtype, q.device, precision=precision)
    elem_bytes = 4 if compute_dtype == torch.float32 else q.element_size()

    R_total = B * H * n_q
    out_blocks = torch.zeros((R_total, BLOCK_SIZE, D), dtype=out_dtype, device=q.device)
    flat_mask = mask.reshape(R_total, n_k)
    counts = flat_mask.sum(dim=-1)

    # Single tiny host transfer to discover active bucket sizes without per-chunk GPU syncs.
    counts_cpu = counts.to(device="cpu", dtype=torch.int64).tolist()
    buckets: dict[int, list[int]] = {}
    for row_id, cnt in enumerate(counts_cpu):
        if cnt > 0:
            buckets.setdefault(cnt, []).append(row_id)

    if not buckets:
        return out_blocks.reshape(B, H, n_q * BLOCK_SIZE, D)[:, :, :Sq, :].contiguous()

    tail_len = Sk % BLOCK_SIZE
    tok_arange = torch.arange(BLOCK_SIZE, device=q.device) if tail_len else None

    for c_val, row_ids in buckets.items():
        row_tensor = torch.tensor(row_ids, dtype=torch.long, device=q.device)
        n_rows_bucket = len(row_ids)
        per_row_bytes = (
            2 * BLOCK_SIZE * D * elem_bytes + c_val * BLOCK_SIZE * (2 * D + 1) * elem_bytes
        )
        max_chunk_rows = max(1, chunk_bytes // max(1, per_row_bytes))

        for start in range(0, n_rows_bucket, max_chunk_rows):
            r_slice = row_tensor[start : start + max_chunk_rows]
            rows = int(r_slice.numel())
            b_slice = r_slice // (H * n_q)
            h_slice = (r_slice // n_q) % H
            q_slice = r_slice % n_q

            m_slice = flat_mask.index_select(0, r_slice)
            # Every row in this bucket has exactly c_val True entries.
            blk_nz = m_slice.nonzero(as_tuple=True)[1].reshape(rows, c_val)

            k_g = k_blocks[b_slice[:, None], h_slice[:, None], blk_nz].reshape(
                rows, 1, c_val * BLOCK_SIZE, D
            )
            v_g = v_blocks[b_slice[:, None], h_slice[:, None], blk_nz].reshape(
                rows, 1, c_val * BLOCK_SIZE, D
            )
            q_c = q_blocks[b_slice, h_slice, q_slice].unsqueeze(1)
            if compute_dtype != out_dtype:
                q_c = q_c.to(compute_dtype)
                k_g = k_g.to(compute_dtype)
                v_g = v_g.to(compute_dtype)

            if tail_len == 0:
                attn_bias = None
            else:
                assert tok_arange is not None
                tok_valid = (blk_nz[:, :, None] != (n_k - 1)) | (
                    tok_arange[None, None, :] < tail_len
                )
                tok_valid_flat = tok_valid.reshape(rows, c_val * BLOCK_SIZE)
                attn_bias = torch.zeros(
                    (rows, 1, 1, c_val * BLOCK_SIZE), dtype=compute_dtype, device=q.device
                )
                attn_bias.masked_fill_(~tok_valid_flat[:, None, None, :], float("-inf"))

            if sage_fn is not None and attn_bias is None and q_c.is_cuda:
                res = sage_fn(q_c, k_g, v_g, tensor_layout="HND", is_causal=False)
            else:
                with _cpu_sdpa_context(q.device):
                    res = F.scaled_dot_product_attention(
                        q_c, k_g, v_g, attn_mask=attn_bias, dropout_p=0.0
                    )
            out_blocks.index_copy_(0, r_slice, res.squeeze(1).to(out_dtype))

    return out_blocks.reshape(B, H, n_q * BLOCK_SIZE, D)[:, :, :Sq, :].contiguous()


@lru_cache(maxsize=1)
def _compiled_attention():
    from torch.nn.attention.flex_attention import flex_attention

    return torch.compile(flex_attention, dynamic=False, fullgraph=True)


@lru_cache(maxsize=1)
def _compiled_attention_dynamic():
    from torch.nn.attention.flex_attention import flex_attention

    return torch.compile(flex_attention, dynamic=True, fullgraph=True)


def _run_flex_trial(device: torch.device, dtype: torch.dtype) -> torch.Tensor:
    from torch.nn.attention.flex_attention import BlockMask

    q = torch.zeros((1, 1, BLOCK_SIZE, 128), device=device, dtype=dtype)
    k = torch.zeros_like(q)
    v = torch.zeros_like(q)
    counts = torch.ones((1, 1, 1), device=device, dtype=torch.int32)
    indices = torch.zeros((1, 1, 1, 1), device=device, dtype=torch.int32)
    block_mask = BlockMask.from_kv_blocks(
        torch.zeros_like(counts),
        indices,
        counts,
        indices,
        BLOCK_SIZE=BLOCK_SIZE,
        seq_lengths=(BLOCK_SIZE, BLOCK_SIZE),
    )
    out = _compiled_attention()(q, k, v, block_mask=block_mask)
    if device.type == "cuda":
        torch.cuda.synchronize(device)
    return out


def resolve_flashvsr_attention_backend(
    device: Any,
    *,
    dtype: torch.dtype = torch.bfloat16,
    env: Mapping[str, str] | None = None,
    capability: Any = None,
    cache_root: Path | None = None,
    trial_fn: Callable[[], Any] | None = None,
) -> tuple[str, str]:
    """Choose FlashVSR's block-sparse attention backend with safe CUDA flex auto-selection.

    Precedence:
    1. Explicit ``FLASHVSR_ATTENTION`` (anything other than empty/``"auto"``) always wins.
    2. ``LOCALSR_FLASHVSR_CUDA_FLEX=0`` switches the CUDA default back to ``"gather"``.
    3. On NVIDIA CUDA ``sm_80+`` where the unified Triton probe passes, run a prepare-time
       trial compile of ``flex_attention`` through ``safe_compile_module`` (persisting the
       verdict on disk). Use ``"flex"`` on success and fall back cleanly to ``"gather"`` on
       any compile/runtime failure.
    4. NVIDIA CUDA with an unavailable Triton runtime uses ``"gather_bucket"``.
       Other ineligible devices and compile-trial failures still use ``"gather"``.
    """
    from localsr.core.triton_runtime import (
        default_verdict_cache_root,
        probe_triton_for_device,
        safe_compile_module,
    )

    target_env = os.environ if env is None else env
    explicit = target_env.get("FLASHVSR_ATTENTION", "").strip()
    if explicit and explicit != "auto":
        if explicit not in _VALID_ATTENTION_BACKENDS:
            raise ValueError(
                "FLASHVSR_ATTENTION must be one of " + ", ".join(_VALID_ATTENTION_BACKENDS)
            )
        return explicit, "env_override"

    raw_switch = target_env.get("LOCALSR_FLASHVSR_CUDA_FLEX", "1").strip().lower()
    if raw_switch in {"0", "false", "no", "off"}:
        return "gather", "disabled_by_switch"

    cap = (
        capability
        if capability is not None
        else probe_triton_for_device(device, env=target_env, torch_module=torch)
    )
    if not cap.usable or cap.backend != "cuda":
        reason = cap.reason if not cap.usable else f"non_cuda_backend:{cap.backend}"
        if cap.backend == "cuda" and reason in _UNAVAILABLE_TRITON_REASONS:
            return "gather_bucket", reason
        return "gather", reason

    eff_device = torch.device(device) if not isinstance(device, torch.device) else device
    eff_root = (
        Path(cache_root) if cache_root is not None else default_verdict_cache_root(env=target_env)
    )

    def _trial(_sentinel: Any) -> Any:
        if trial_fn is not None:
            return trial_fn()
        return _run_flex_trial(eff_device, dtype)

    outcome = safe_compile_module(
        object(),
        _trial,
        model_key=f"flashvsr_flex_attention_{dtype}",
        device_key=f"cuda-{cap.arch or 'unknown'}",
        cache_root=eff_root,
        capability=cap,
        mode="default",
        compile_fn=lambda mod, **_kw: mod,
        env=target_env,
    )
    if outcome.compiled:
        return "flex", "triton_flex_verified"
    if outcome.cached:
        return "gather", f"cached_fallback:{outcome.reason}"
    return "gather", f"fallback:{outcome.reason}"


def _flex_sparse_attention(
    q: torch.Tensor,
    k: torch.Tensor,
    v: torch.Tensor,
    mask: torch.Tensor,
    *,
    dynamic: bool,
    precision: str,
) -> torch.Tensor:
    from torch.nn.attention.flex_attention import BlockMask

    counts = mask.sum(-1, dtype=torch.int32)
    indices = torch.argsort(mask.to(torch.int32), dim=-1, descending=True, stable=True).to(
        torch.int32
    )
    # Logical blocks are completely allowed; tail tokens remain length-bounded.
    block_mask = BlockMask.from_kv_blocks(
        torch.zeros_like(counts),
        indices,
        counts,
        indices,
        BLOCK_SIZE=BLOCK_SIZE,
        seq_lengths=(q.shape[2], k.shape[2]),
    )
    flex_fn = _compiled_attention_dynamic() if dynamic else _compiled_attention()
    compute_dtype = cpu_sdpa_compute_dtype(q.dtype, q.device, precision=precision)
    if compute_dtype != q.dtype:
        out = flex_fn(
            q.to(compute_dtype),
            k.to(compute_dtype),
            v.to(compute_dtype),
            block_mask=block_mask,
        ).to(q.dtype)
    else:
        out = flex_fn(q, k, v, block_mask=block_mask)
    # Empty rows have no allowed keys and return zero, rather than NaN.
    valid = (counts > 0).repeat_interleave(BLOCK_SIZE, dim=-1)[..., : q.shape[2]]
    return torch.where(valid[..., None], out, 0)


_FAILED_DEFAULT_FLEX: set[tuple[str, torch.dtype]] = set()
_AUTO_BACKEND_CACHE: dict[tuple[str, str, str], str] = {}
_CUDA_BACKEND_CACHE: dict[tuple[str, torch.dtype, tuple[str, ...]], tuple[str, str]] = {}
_UNAVAILABLE_TRITON_REASONS = {
    "triton_not_installed",
    "triton_gpu_backend_unavailable",
    "no_c_compiler",
    "no_compiler_or_cache",
}


def reset_auto_backend_cache() -> None:
    """Clear cached per-device auto attention backend probe verdicts (used in tests)."""
    _AUTO_BACKEND_CACHE.clear()
    _CUDA_BACKEND_CACHE.clear()
    _FAILED_DEFAULT_FLEX.clear()


def _device_arch_key(device: torch.device) -> tuple[str, int, int, str]:
    """Return ``(key, major, minor, gcn_arch)`` for ``device``."""
    if device.type != "cuda":
        return (str(device), 0, 0, "")
    try:
        props = torch.cuda.get_device_properties(device)
    except Exception:  # noqa: BLE001
        return (str(device), 0, 0, "")
    major = int(getattr(props, "major", 0) or 0)
    minor = int(getattr(props, "minor", 0) or 0)
    gcn = str(getattr(props, "gcnArchName", "") or "")
    arch_tag = gcn.split(":", 1)[0] if gcn else f"sm_{major}{minor}"
    backend_tag = "rocm" if getattr(torch.version, "hip", None) else "cuda"
    return (f"{backend_tag}:{device.index or 0}:{arch_tag}", major, minor, arch_tag)


def _auto_candidates_for_device(device: torch.device, dtype: torch.dtype) -> list[str]:
    if device.type != "cuda" or dtype not in (torch.float16, torch.bfloat16):
        return []
    _key, major, minor, gcn_arch = _device_arch_key(device)
    is_rocm = bool(getattr(torch.version, "hip", None))
    candidates: list[str] = []
    if is_rocm:
        # Legacy GCN/Vega (e.g. gfx906 Radeon VII) and RDNA2/3 without verified Triton support
        # skip compiled Triton/Flex probes and run pure-PyTorch gather_bucket directly.
        if gcn_arch.startswith(("gfx12", "gfx11", "gfx94", "gfx95")):
            if triton_attention.triton_available():
                candidates.append("triton")
            candidates.append("flex_dynamic")
    else:
        # NVIDIA CUDA: direct Triton block-sparse works on sm_75+ (Turing T4 & Ada/Ampere+);
        # FlexAttention requires sm_80+ (fails Dynamo trace on Turing sm_75).
        from localsr.core.triton_runtime import probe_triton_for_device

        cap = probe_triton_for_device(device, allow_cuda_turing=True)
        if not cap.usable:
            return []
        if (major, minor) >= (7, 5) and triton_attention.triton_available():
            candidates.append("triton")
        if (major, minor) >= (8, 0):
            candidates.append("flex_dynamic")
    return candidates


def _probe_attention_backend(candidate: str, device: torch.device, dtype: torch.dtype) -> bool:
    """Run a tiny 1-block trial call to verify ``candidate`` compiles and produces finite output."""
    with torch.no_grad():
        q = torch.randn(1, 2, BLOCK_SIZE, 128, device=device, dtype=dtype) * 0.1
        k = torch.randn(1, 2, BLOCK_SIZE * 2, 128, device=device, dtype=dtype) * 0.1
        v = torch.randn(1, 2, BLOCK_SIZE * 2, 128, device=device, dtype=dtype) * 0.1
        mask = torch.tensor([[[[True, False]], [[False, False]]]], device=device, dtype=torch.bool)
        if candidate == "triton":
            out = triton_attention.triton_block_sparse_attention(q, k, v, mask)
        elif candidate == "aot":
            out = triton_attention.triton_block_sparse_attention(q, k, v, mask, aot=True)
            reference = gather_attention_bucketed(q, k, v, mask)
            if not torch.allclose(out, reference, atol=0.002, rtol=0.02):
                return False
            # The tail specialization must work too: a probe of aligned tokens
            # alone could accept an incomplete set of installed kernels.
            tail_mask = mask.clone()
            tail_mask[..., 1] = True
            tail_k, tail_v = k[:, :, :-3], v[:, :, :-3]
            tail = triton_attention.triton_block_sparse_attention(
                q[:, :, :-5], tail_k, tail_v, tail_mask, aot=True
            )
            tail_reference = gather_attention_bucketed(q[:, :, :-5], tail_k, tail_v, tail_mask)
            if not torch.allclose(tail, tail_reference, atol=0.002, rtol=0.02):
                return False
        elif candidate == "flex_dynamic":
            out = _flex_sparse_attention(q, k, v, mask, dynamic=True, precision="native")
        else:
            return False
        if out.shape != q.shape or not bool(torch.isfinite(out).all().item()):
            return False
        if float(out[:, 1].abs().max().item()) != 0.0:
            return False
    return True


def resolve_auto_attention_backend(device: torch.device, dtype: torch.dtype) -> str:
    """Resolve ``FLASHVSR_ATTENTION=auto`` once per ``(device, arch, dtype, torch_version)``."""
    if device.type != "cuda":
        return "gather_bucket"
    dev_key, _major, _minor, _arch = _device_arch_key(device)
    cache_key = (dev_key, str(dtype), str(torch.__version__))
    cached = _AUTO_BACKEND_CACHE.get(cache_key)
    if cached is not None:
        return cached

    chosen = "gather_bucket"
    for candidate in _auto_candidates_for_device(device, dtype):
        try:
            if _probe_attention_backend(candidate, device, dtype):
                chosen = candidate
                break
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "FlashVSR attention backend %r failed probe on %s (%s); trying fallback: %s",
                candidate,
                dev_key,
                dtype,
                exc,
            )
    _AUTO_BACKEND_CACHE[cache_key] = chosen
    return chosen


_VALID_ATTENTION_BACKENDS = (
    "auto",
    "triton",
    "aot",
    "gather",
    "gather_bucket",
    "flex",
    "flex_dynamic",
    "sage_rdna4",
    "reference",
)


def active_flashvsr_attention_backend(
    device: torch.device, dtype: torch.dtype = torch.bfloat16, *, log_selection: bool = False
) -> tuple[str, bool]:
    """Return the active backend and whether it was chosen automatically."""
    explicit = os.environ.get("FLASHVSR_ATTENTION", "").strip()
    if explicit and explicit not in _VALID_ATTENTION_BACKENDS:
        raise ValueError(
            "FLASHVSR_ATTENTION must be one of " + ", ".join(_VALID_ATTENTION_BACKENDS)
        )
    is_nvidia = device.type == "cuda" and not getattr(torch.version, "hip", None)
    forced = bool(explicit and explicit != "auto")
    if explicit == "aot" and not is_nvidia:
        return "gather_bucket", True
    if forced and (not is_nvidia or explicit not in {"triton", "aot", "flex", "flex_dynamic"}):
        if log_selection and is_nvidia:
            log_cuda_path(logger, "FlashVSR CUDA sparse attention: %s (env override)", explicit)
        return explicit, False

    precision = os.environ.get("FLASHVSR_ROCM_PRECISION", "native")
    if precision == "fp32" and not forced:
        if log_selection and is_nvidia:
            log_cuda_path(logger, "FlashVSR CUDA sparse attention: gather_bucket (FP32 precision)")
        return "gather_bucket", True
    if getattr(torch.version, "hip", None) or (explicit == "auto" and not is_nvidia):
        return resolve_auto_attention_backend(device, dtype), True

    from localsr.core.cuda_tuning import (
        DISABLE_CUDA_TUNING_ENV,
        FLASHVSR_FLEX_SWITCH,
        cuda_tuning_disabled,
        select_cuda_flashvsr_sparse_attention,
    )

    # An explicit "auto" must use the same policy as an unset variable. The direct
    # kernel beat gather on the measured Linux L4 run, with lower cold cost than flex.
    prefer_direct = False
    if is_nvidia and not forced:
        explicit = ""
        try:
            prefer_direct = (
                sys.platform == "linux" and torch.cuda.get_device_name(device) == "NVIDIA L4"
            )
        except (RuntimeError, AssertionError, AttributeError):
            pass
    default_backend = select_cuda_flashvsr_sparse_attention(device)
    if default_backend != "flex" and not is_nvidia:
        return "gather_bucket", True

    device_key = _device_arch_key(device)[0]
    if not explicit and (device_key, dtype) in _FAILED_DEFAULT_FLEX:
        if log_selection and is_nvidia:
            log_cuda_path(logger, "FlashVSR CUDA sparse attention: gather (previous flex failure)")
        return "gather", True

    from localsr.core.triton_runtime import (
        DISABLE_COMPILE_ENV,
        DISABLE_TRITON_ENV,
        ENABLE_COMPILE_ENV,
        PREPOPULATED_CACHE_ENV,
        is_triton_disabled,
        probe_triton_for_device,
    )

    switches = tuple(
        os.environ.get(name, "")
        for name in (
            DISABLE_COMPILE_ENV,
            DISABLE_TRITON_ENV,
            ENABLE_COMPILE_ENV,
            PREPOPULATED_CACHE_ENV,
            DISABLE_CUDA_TUNING_ENV,
            FLASHVSR_FLEX_SWITCH,
        )
    )
    key = (device_key, dtype, (*switches, explicit, default_backend, str(prefer_direct)))
    if key not in _CUDA_BACKEND_CACHE:
        if not explicit and (
            cuda_tuning_disabled()
            or os.environ.get(FLASHVSR_FLEX_SWITCH, "1").strip().lower()
            in {"0", "false", "no", "off"}
        ):
            backend, reason = "gather", "disabled_by_switch"
        elif explicit == "aot":
            backend, reason = "gather_bucket", "AOT unavailable or failed quality probe"
            if not is_triton_disabled() and dtype in (torch.float16, torch.bfloat16):
                try:
                    if _probe_attention_backend("aot", device, dtype):
                        backend, reason = "aot", "AOT probe verified"
                except Exception as exc:  # noqa: BLE001
                    logger.warning("FlashVSR AOT attention probe failed: %s", exc)
        else:
            cap = probe_triton_for_device(
                device, allow_cuda_turing=explicit in {"", "auto", "triton"}
            )
            if not forced and prefer_direct and cap.usable:
                backend, reason = resolve_auto_attention_backend(device, dtype), "auto probe"
            elif not forced and default_backend == "flex":
                backend, reason = resolve_flashvsr_attention_backend(device, dtype=dtype)
            elif forced:
                if cap.usable:
                    backend, reason = explicit, "env override"
                else:
                    backend, reason = "gather_bucket", cap.reason
            elif cap.reason in _UNAVAILABLE_TRITON_REASONS:
                backend, reason = "gather_bucket", cap.reason
            else:
                backend, reason = "gather", "CUDA tuning policy"
        _CUDA_BACKEND_CACHE[key] = backend, reason
    backend, reason = _CUDA_BACKEND_CACHE[key]
    if log_selection:
        log_cuda_path(logger, "FlashVSR CUDA sparse attention: %s (%s)", backend, reason)
    return backend, not forced


def sparse_attention(q, k, v, mask):
    expected = (
        q.shape[0],
        q.shape[1],
        (q.shape[2] + BLOCK_SIZE - 1) // BLOCK_SIZE,
        (k.shape[2] + BLOCK_SIZE - 1) // BLOCK_SIZE,
    )
    if mask.shape != expected or mask.dtype != torch.bool or mask.device != q.device:
        raise ValueError(f"Expected boolean block mask {expected} on {q.device}")

    precision = os.environ.get("FLASHVSR_ROCM_PRECISION", "native")
    if precision not in ("native", "fp32"):
        raise ValueError("FLASHVSR_ROCM_PRECISION must be native or fp32")
    backend, auto_selected = active_flashvsr_attention_backend(q.device, q.dtype)

    if backend == "reference":
        return reference_attention(q, k, v, mask)
    if backend == "gather":
        return gather_attention(q, k, v, mask, precision=precision)
    if backend == "gather_bucket":
        return gather_attention_bucketed(q, k, v, mask, precision=precision)
    if backend == "sage_rdna4":
        return gather_attention_bucketed(q, k, v, mask, precision=precision, use_sage=True)
    if backend in {"triton", "aot"}:
        try:
            if backend == "aot":
                return triton_attention.triton_block_sparse_attention(q, k, v, mask, aot=True)
            return triton_attention.triton_block_sparse_attention(q, k, v, mask)
        except Exception as error:  # noqa: BLE001
            if backend == "triton" and (not auto_selected or torch.version.hip):
                raise
            logger.warning("FlashVSR %s failed; using gather_bucket: %s", backend, error)
            device_key = _device_arch_key(q.device)[0]
            for key, value in list(_CUDA_BACKEND_CACHE.items()):
                if key[:2] == (device_key, q.dtype) and value[0] == backend:
                    _CUDA_BACKEND_CACHE[key] = ("gather_bucket", "previous runtime failure")
            return gather_attention_bucketed(q, k, v, mask, precision=precision)

    try:
        return _flex_sparse_attention(
            q, k, v, mask, dynamic=(backend == "flex_dynamic"), precision=precision
        )
    except Exception as error:  # noqa: BLE001
        if not auto_selected or (backend != "flex" and torch.version.hip):
            raise
        logger.warning("FlashVSR FlexAttention failed on %s (%s); using gather.", q.device, error)
        _FAILED_DEFAULT_FLEX.add((_device_arch_key(q.device)[0], q.dtype))
        return gather_attention(q, k, v, mask, precision=precision)
