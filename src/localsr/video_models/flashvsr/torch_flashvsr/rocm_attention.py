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

logger = logging.getLogger(__name__)

FLASHVSR_CUDA_FLEX_ENV = "LOCALSR_FLASHVSR_CUDA_FLEX"
_FALSY_ENV = frozenset({"0", "false", "no", "off"})
_VALID_ATTENTION_BACKENDS = frozenset(
    {"gather", "gather_bucket", "flex", "flex_dynamic", "reference"}
)
_AUTO_BACKEND_CACHE: dict[tuple[str, str, str, str, str, str], str] = {}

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


def gather_attention_bucketed(
    q,
    k,
    v,
    mask,
    *,
    precision: str = "native",
    chunk_bytes: int = GATHER_CHUNK_BYTES,
):
    """Count-bucketed pure-PyTorch block-sparse attention with mask-free SDPA on full blocks.

    Groups query-block rows by their exact active key-block count ``c`` using a single tiny
    CPU transfer of the 1-D ``counts`` vector. When ``Sk`` is a multiple of ``BLOCK_SIZE``
    (always true in FlashVSR), every row in bucket ``c`` attends to exactly ``c * BLOCK_SIZE``
    valid keys, so ``attn_mask=None`` and SDPA dispatches directly to FlashAttention / AOTriton
    with zero wasted padded keys and zero additive bias allocation.
    """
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
    4. All other backends (Turing/Pascal CUDA, ROCm, CPU, Windows without Triton) default
       to ``"gather"``.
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
                "FLASHVSR_ATTENTION must be auto, gather, gather_bucket, flex, flex_dynamic, or reference"
            )
        return explicit, "env_override"

    raw_switch = target_env.get(FLASHVSR_CUDA_FLEX_ENV, "1").strip().lower()
    if raw_switch in _FALSY_ENV:
        return "gather", "disabled_by_switch"

    cap = (
        capability
        if capability is not None
        else probe_triton_for_device(device, env=target_env, torch_module=torch)
    )
    if not cap.usable or cap.backend != "cuda":
        reason = cap.reason if not cap.usable else f"non_cuda_backend:{cap.backend}"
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
        model_key="flashvsr_flex_attention",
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


def _auto_backend_cache_key(device: torch.device) -> tuple[str, str, str, str, str, str]:
    from localsr.core.triton_runtime import (
        DISABLE_COMPILE_ENV,
        DISABLE_TRITON_ENV,
        ENABLE_COMPILE_ENV,
        PREPOPULATED_CACHE_ENV,
    )

    return (
        str(device),
        os.environ.get(FLASHVSR_CUDA_FLEX_ENV, ""),
        os.environ.get(DISABLE_TRITON_ENV, ""),
        os.environ.get(DISABLE_COMPILE_ENV, ""),
        os.environ.get(ENABLE_COMPILE_ENV, ""),
        os.environ.get(PREPOPULATED_CACHE_ENV, ""),
    )


def active_flashvsr_attention_backend(
    device: torch.device, dtype: torch.dtype = torch.bfloat16
) -> tuple[str, bool]:
    """Return ``(backend, auto_selected)`` for ``sparse_attention``."""
    explicit = os.environ.get("FLASHVSR_ATTENTION", "").strip()
    if explicit and explicit != "auto":
        if explicit not in _VALID_ATTENTION_BACKENDS:
            raise ValueError(
                "FLASHVSR_ATTENTION must be auto, gather, gather_bucket, flex, flex_dynamic, or reference"
            )
        return explicit, False
    key = _auto_backend_cache_key(device)
    cached = _AUTO_BACKEND_CACHE.get(key)
    if cached is not None:
        return cached, True
    backend, _reason = resolve_flashvsr_attention_backend(device, dtype=dtype)
    _AUTO_BACKEND_CACHE[key] = backend
    return backend, True


def sparse_attention(q, k, v, mask):
    expected = (
        q.shape[0],
        q.shape[1],
        (q.shape[2] + BLOCK_SIZE - 1) // BLOCK_SIZE,
        (k.shape[2] + BLOCK_SIZE - 1) // BLOCK_SIZE,
    )
    if mask.shape != expected or mask.dtype != torch.bool or mask.device != q.device:
        raise ValueError(f"Expected boolean block mask {expected} on {q.device}")

    backend, auto_selected = active_flashvsr_attention_backend(q.device, q.dtype)
    precision = os.environ.get("FLASHVSR_ROCM_PRECISION", "native")
    if precision not in ("native", "fp32"):
        raise ValueError("FLASHVSR_ROCM_PRECISION must be native or fp32")

    if backend == "reference":
        return reference_attention(q, k, v, mask)
    if backend == "gather":
        return gather_attention(q, k, v, mask, precision=precision)
    if backend == "gather_bucket":
        return gather_attention_bucketed(q, k, v, mask, precision=precision)

    try:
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
        flex_fn = (
            _compiled_attention_dynamic() if backend == "flex_dynamic" else _compiled_attention()
        )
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
    except Exception as error:  # noqa: BLE001
        if not auto_selected:
            raise
        logger.warning(
            "FlashVSR auto-selected flex attention failed on %s (%s); falling back to gather.",
            q.device,
            error,
        )
        _AUTO_BACKEND_CACHE[_auto_backend_cache_key(q.device)] = "gather"
        return gather_attention(q, k, v, mask, precision=precision)
