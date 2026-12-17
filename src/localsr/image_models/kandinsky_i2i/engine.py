"""Kandinsky 5.0 I2I Lite two-phase inference engine (INT8 DiT + FLUX.1-schnell VAE).

Phase 1 loads Qwen2.5-VL-7B and CLIP ViT-L/14 via the pread streaming loader, encodes the
positive and negative prompts with the source photo, moves the embeddings to CPU and frees
both encoders and device allocator caches.

Phase 2 loads the Kandinsky 5.0 DiT (in-process Q8_0-style INT8 on all 50 visual and 2 text
blocks' attention/FF Linears; FP32 modulation and time embeddings preserved) and the
Apache-2.0 FLUX.1-schnell AutoencoderKL, runs FlowMatchEulerDiscreteScheduler denoising,
flushes device caches before VAE decode, and saves the edited RGB image.
"""

from __future__ import annotations

import contextlib
import gc
import os
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F
from diffusers.models import AutoencoderKL
from diffusers.models.transformers import Kandinsky5Transformer3DModel
from diffusers.models.transformers.transformer_kandinsky import (
    Kandinsky5RoPE1D,
    Kandinsky5RoPE3D,
    dispatch_attention_fn,
    fractal_flatten,
    fractal_unflatten,
    get_freqs,
)
from diffusers.schedulers import FlowMatchEulerDiscreteScheduler
from PIL import Image

from localsr.core.disk_space import require_room
from localsr.core.kandinsky_i2i_memory import (
    GIB,
    HOST_STREAM_NEED_BYTES,
    VAE_MID_ATTENTION_CHUNK,
    I2IMemoryPlan,
    choose_plan,
    next_smaller_plan,
    plan_ladder,
    resident_stream_text,
)
from localsr.core.kandinsky_sr import empty_device_cache
from localsr.core.rocm_env import (
    ROCM_AOTRITON_ENV,
    arch_in_aotriton_set,
    configure_rocm_env_for_device,
    discover_torch_aotriton_arches,
    rocm_gfx_arch,
    rocm_sdpa_kernel_name,
    should_use_rocm_flash_attention,
)

from .block_stream import StreamedVisualBlocks
from .pread_loader import (
    Q8_BLOCK,
    PreadSafetensorsReader,
    assert_no_meta_tensors,
    assign_tensor,
    dit_keeps_fp32,
    replace_linear_with_q8,
    should_quantize_dit_linear,
)
from .text_encoders import (
    CLIPTextConfig,
    Qwen2_5_VLConfig,
    encode_prompts_phase1,
)

# transformer/config.json of kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers.
DIT_CONFIG: dict[str, Any] = {
    "in_visual_dim": 16,
    "out_visual_dim": 16,
    "time_dim": 512,
    "patch_size": [1, 2, 2],
    "model_dim": 2560,
    "ff_dim": 10240,
    "num_text_blocks": 2,
    "num_visual_blocks": 50,
    "axes_dims": [32, 48, 48],
    "visual_cond": True,
    "in_text_dim": 3584,
    "in_text_dim2": 768,
    "attention_type": "regular",
}

# Apache-2.0 FLUX.1-schnell AutoencoderKL configuration (matches flux1_schnell_vae.safetensors).
VAE_CONFIG: dict[str, Any] = {
    "act_fn": "silu",
    "block_out_channels": [128, 256, 512, 512],
    "down_block_types": ["DownEncoderBlock2D"] * 4,
    "force_upcast": True,
    "in_channels": 3,
    "latent_channels": 16,
    "latents_mean": None,
    "latents_std": None,
    "layers_per_block": 2,
    "mid_block_add_attention": True,
    "norm_num_groups": 32,
    "out_channels": 3,
    "sample_size": 1024,
    "scaling_factor": 0.3611,
    "shift_factor": 0.1159,
    "up_block_types": ["UpDecoderBlock2D"] * 4,
    "use_post_quant_conv": False,
    "use_quant_conv": False,
}

# scheduler/scheduler_config.json of Kandinsky-5.0-I2I-Lite-sft-Diffusers.
SCHEDULER_CONFIG: dict[str, Any] = {
    "num_train_timesteps": 1000,
    "shift": 5.0,
}

# Measured FLUX.1-schnell AutoencoderKL untiled decode transient at 1024x1024 on RX 9060 XT
# (Notes/080-work/queue/43-ki2i/kbench-findings.md: +5.88 GiB above resident weights), plus a
# small headroom margin so borderline allocator fragmentation tiles cleanly.
VAE_DECODE_UNTILED_1024_BYTES = int(6.2 * 1024**3)
VAE_DECODE_MIN_ESTIMATE_BYTES = int(0.5 * 1024**3)


def rocm_arch_supports_aotriton(arch_name: str) -> bool:
    """Whether a ROCm ``gcnArchName`` belongs to a family with AOTriton flash kernels.

    Delegates to lane 56's ``localsr.core.rocm_env.arch_in_aotriton_set`` (single arch rule).
    """
    return arch_in_aotriton_set(arch_name)


def _device_backend(device: torch.device, *, torch_module: Any = None) -> str:
    mod = torch if torch_module is None else torch_module
    if device.type == "cuda":
        return "rocm" if getattr(getattr(mod, "version", None), "hip", None) else "cuda"
    return device.type


def resolve_i2i_flash_attention(
    device: torch.device,
    *,
    use_flash_attention: bool | None = None,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
    supported_arches: Iterable[str] | None = None,
) -> bool:
    """Whether ROCm AOTriton flash attention should be active for Kandinsky I2I.

    Reuses lane 56's ``rocm_env.should_use_rocm_flash_attention`` so there is one arch rule
    across LocalSR: ROCm AOTriton arches default to flash; ``gfx906``, CUDA, MPS, DirectML,
    XPU and CPU default to math; an explicit user ``TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL``
    value wins in both directions on ROCm; ``use_flash_attention=False`` explicitly pins math.
    """
    if use_flash_attention is False:
        return False
    mod = torch if torch_module is None else torch_module
    backend = _device_backend(device, torch_module=mod)
    if backend != "rocm":
        return False
    target_env = os.environ if env is None else env
    user_value = target_env.get(ROCM_AOTRITON_ENV)
    arch = rocm_gfx_arch(device.index, torch_module=mod)
    supported = (
        tuple(supported_arches)
        if supported_arches is not None
        else discover_torch_aotriton_arches(torch_module=mod)
    )
    return should_use_rocm_flash_attention(
        arch,
        backend,
        user_value,
        supported_arches=supported,
    )


@contextlib.contextmanager
def sdpa_attention_context(
    device: torch.device,
    *,
    use_flash_attention: bool | None = None,
    env: MutableMapping[str, str] | None = None,
    torch_module: Any = None,
    supported_arches: Iterable[str] | None = None,
) -> Iterator[bool]:
    """Select SDPA backend on ROCm and CUDA; no-op on MPS and CPU.

    Yields whether flash attention is active for this scope.
    - On ROCm: by default (``use_flash_attention=None``), follows lane 56's ROCm AOTriton rule
      (flash on AOTriton arches, math on ``gfx906`` and unsupported arches, user env wins).
    - On CUDA: ``use_flash_attention=False`` pins ``SDPBackend.MATH``;
      ``use_flash_attention=True`` prioritizes ``SDPBackend.FLASH_ATTENTION`` with fallback to
      efficient/math (required for ``head_dim=512`` VAE mid-block and ``sm_75`` Turing);
      ``use_flash_attention=None`` keeps PyTorch's default CUDA SDPA dispatch.
    """
    mod = torch if torch_module is None else torch_module
    backend = _device_backend(device, torch_module=mod)
    if backend == "cuda":
        if use_flash_attention is None:
            yield False
            return
        from torch.nn.attention import SDPBackend, sdpa_kernel

        if use_flash_attention is False:
            with sdpa_kernel(SDPBackend.MATH):
                yield False
            return
        with sdpa_kernel(
            [SDPBackend.FLASH_ATTENTION, SDPBackend.EFFICIENT_ATTENTION, SDPBackend.MATH],
            set_priority=True,
        ):
            yield True
        return
    if backend != "rocm":
        yield False
        return
    target_env = os.environ if env is None else env
    want_flash = resolve_i2i_flash_attention(
        device,
        use_flash_attention=use_flash_attention,
        env=target_env,
        torch_module=mod,
        supported_arches=supported_arches,
    )
    if want_flash:
        previous = target_env.get(ROCM_AOTRITON_ENV)
        if previous is None:
            target_env[ROCM_AOTRITON_ENV] = "1"
        try:
            yield True
        finally:
            if previous is None:
                target_env.pop(ROCM_AOTRITON_ENV, None)
        return
    # Deterministic math SDPA on ROCm (non-AOTriton arch, user env=0, explicit math, or fallback).
    from torch.nn.attention import SDPBackend, sdpa_kernel

    with sdpa_kernel(SDPBackend.MATH):
        yield False


def _cuda_compute_capability(
    device: torch.device,
    *,
    torch_module: Any = None,
) -> tuple[int, int] | None:
    """Return ``(major, minor)`` for a CUDA device, or ``None`` when unavailable."""
    mod = torch if torch_module is None else torch_module
    if _device_backend(device, torch_module=mod) != "cuda":
        return None
    cuda = getattr(mod, "cuda", None)
    if cuda is None:
        return None
    idx = device.index
    if idx is None:
        try:
            idx = cuda.current_device()
        except (RuntimeError, AssertionError, AttributeError, TypeError):
            idx = 0
    get_props = getattr(cuda, "get_device_properties", None)
    if callable(get_props):
        try:
            props = get_props(idx)
            major = getattr(props, "major", None)
            minor = getattr(props, "minor", None)
            if major is not None and minor is not None:
                return int(major), int(minor)
        except (RuntimeError, AssertionError, AttributeError, TypeError):
            pass
    get_cap = getattr(cuda, "get_device_capability", None)
    if callable(get_cap):
        try:
            cap = get_cap(idx)
            if isinstance(cap, tuple) and len(cap) >= 2:
                return int(cap[0]), int(cap[1])
        except (RuntimeError, AssertionError, AttributeError, TypeError):
            pass
    return None


def resolve_cuda_sdpa_backend(
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    use_flash_attention: bool | None = True,
    torch_module: Any = None,
) -> str:
    """Return the CUDA SDPA backend that will actually run: ``flash``, ``efficient``, ``math``, or ``auto``.

    When running on a live, unmocked NVIDIA CUDA device, queries PyTorch's
    ``can_use_flash_attention`` / ``can_use_efficient_attention`` inside
    ``sdpa_attention_context``. Otherwise infers from CUDA compute capability and dtype, or
    returns ``"auto"`` when capability cannot be determined.
    """
    if use_flash_attention is False:
        return "math"
    mod = torch if torch_module is None else torch_module
    if _device_backend(device, torch_module=mod) != "cuda":
        return "auto"

    # Live PyTorch capability probe on real unmocked NVIDIA CUDA builds only.
    cuda = getattr(mod, "cuda", None)
    if (
        torch_module is None
        and getattr(getattr(mod, "version", None), "cuda", None)
        and getattr(getattr(cuda, "is_available", None), "__module__", "") == "torch.cuda"
        and getattr(getattr(cuda, "get_device_properties", None), "__module__", "") == "torch.cuda"
    ):
        try:
            if mod.cuda.is_available():
                from torch.nn.attention import (
                    SDPAParams,
                    can_use_efficient_attention,
                    can_use_flash_attention,
                )

                with sdpa_attention_context(
                    device, use_flash_attention=use_flash_attention, torch_module=mod
                ):
                    probe = mod.empty((1, 1, 16, 128), device=device, dtype=compute_dtype)
                    if probe.device.type == "cuda":
                        params = SDPAParams(probe, probe, probe, None, 0.0, False)
                        if mod.backends.cuda.flash_sdp_enabled() and can_use_flash_attention(
                            params
                        ):
                            return "flash"
                        if mod.backends.cuda.mem_efficient_sdp_enabled() and (
                            can_use_efficient_attention(params)
                        ):
                            return "efficient"
                        return "math"
        except (RuntimeError, AssertionError, AttributeError, TypeError, ImportError):
            pass

    cap = _cuda_compute_capability(device, torch_module=mod)
    if cap is None:
        return "auto"
    major, _minor = cap
    if use_flash_attention is True:
        allow_flash = True
        allow_efficient = True
    else:
        cuda_backends = getattr(getattr(mod, "backends", None), "cuda", None)
        allow_flash = bool(getattr(cuda_backends, "flash_sdp_enabled", lambda: True)())
        allow_efficient = bool(getattr(cuda_backends, "mem_efficient_sdp_enabled", lambda: True)())

    dtype_name = str(compute_dtype).removeprefix("torch.").lower()
    if dtype_name == "bfloat16":
        # FlashAttention-2 and CUTLASS memory-efficient attention require sm_80+ for BF16;
        # Turing (sm_75) and older silently fall back to math SDPA.
        if major >= 8 and allow_flash:
            return "flash"
        if major >= 8 and allow_efficient:
            return "efficient"
        return "math"
    if dtype_name == "float16":
        if major >= 8 and allow_flash:
            return "flash"
        if major >= 5 and allow_efficient:
            return "efficient"
        return "math"
    if dtype_name == "float32":
        # FlashAttention-2 never supports FP32; CUTLASS efficient attention supports FP32 on sm_50+.
        if major >= 5 and allow_efficient:
            return "efficient"
        return "math"
    return "auto"


def estimate_vae_decode_bytes(width: int, height: int) -> int:
    """Estimated transient device memory needed for an untiled FLUX VAE decode."""
    pixels = max(1, int(width)) * max(1, int(height))
    scaled = int(VAE_DECODE_UNTILED_1024_BYTES * (pixels / float(1024 * 1024)))
    return max(VAE_DECODE_MIN_ESTIMATE_BYTES, scaled)


def _cuda_memory_stats(device: torch.device) -> dict[str, int | None]:
    """Read live CUDA/ROCm allocator counters (allocated, reserved, driver free/total)."""
    stats: dict[str, int | None] = {
        "allocated_bytes": None,
        "reserved_bytes": None,
        "free_bytes": None,
        "total_bytes": None,
    }
    if device.type != "cuda" or not torch.cuda.is_available():
        return stats
    try:
        stats["allocated_bytes"] = int(torch.cuda.memory_allocated(device))
    except (RuntimeError, AssertionError, AttributeError, TypeError):
        pass
    try:
        stats["reserved_bytes"] = int(torch.cuda.memory_reserved(device))
    except (RuntimeError, AssertionError, AttributeError, TypeError):
        pass
    try:
        free_b, total_b = torch.cuda.mem_get_info(device)
        stats["free_bytes"] = int(free_b)
        stats["total_bytes"] = int(total_b)
    except (RuntimeError, AssertionError, AttributeError, TypeError):
        pass
    return stats


def _cuda_peak_memory_stats(device: torch.device) -> tuple[int | None, int | None]:
    if device.type != "cuda" or not torch.cuda.is_available():
        return None, None
    peak_alloc: int | None = None
    peak_res: int | None = None
    try:
        peak_alloc = int(torch.cuda.max_memory_allocated(device))
    except (RuntimeError, AssertionError, AttributeError, TypeError):
        pass
    try:
        peak_res = int(torch.cuda.max_memory_reserved(device))
    except (RuntimeError, AssertionError, AttributeError, TypeError):
        pass
    return peak_alloc, peak_res


def _reset_cuda_peak_memory_stats(device: torch.device) -> None:
    if device.type != "cuda" or not torch.cuda.is_available():
        return
    try:
        torch.cuda.reset_peak_memory_stats(device)
    except (RuntimeError, AssertionError, AttributeError, TypeError):
        pass


def should_tile_vae_after_release(
    device: torch.device,
    width: int,
    height: int,
    *,
    forced_tiling: bool = False,
    free_bytes: int | None = None,
) -> bool:
    """Decide VAE tiling from post-release free VRAM (never from allocated+reserved)."""
    if forced_tiling:
        return True
    if free_bytes is None:
        if device.type != "cuda" or not torch.cuda.is_available():
            return False
        try:
            free_bytes = int(torch.cuda.mem_get_info(device)[0])
        except (RuntimeError, AssertionError, AttributeError, TypeError):
            return False
    return free_bytes < estimate_vae_decode_bytes(width, height)


KANDINSKY_I2I_CUDA_DTYPE_ENV = "LOCALSR_KANDINSKY_I2I_CUDA_DTYPE"


def _choose_compute_dtype(
    device: torch.device,
    *,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
) -> torch.dtype:
    if device.type == "cpu":
        return torch.float32
    if device.type == "cuda":
        # Kandinsky I2I overflows to a constant black image in FP16 (measured on T4 sm_75,
        # 15 Dec 2026), so never fall back to FP16 on GPUs without native BF16. On CUDA GPUs
        # without native BF16 (Turing sm_75, Volta, Pascal), emulated BF16 also loses fused
        # SDPA and OOMs on a 16 GB T4 at 1024 px while FP32 runs efficient SDPA faster (711 s
        # vs 1113 s) and fits resident (10.24 GiB reserved). ROCm keeps its existing policy.
        from localsr.core.cuda_precision import choose_cuda_bf16_dtype

        is_rocm = _device_backend(device, torch_module=torch_module) == "rocm"
        return choose_cuda_bf16_dtype(
            device,
            fp16_safe=False,
            allow_emulated_bf16=is_rocm,
            env_var=KANDINSKY_I2I_CUDA_DTYPE_ENV,
            env=env,
            torch_module=torch_module,
        )
    if device.type == "mps":
        return torch.bfloat16
    return torch.float32


def validate_text_rope_length(seq_len: int, max_pos: int, label: str = "prompt") -> None:
    """Fail with a clear error before indexing past Kandinsky5RoPE1D's position table."""
    if seq_len > max_pos:
        raise ValueError(
            f"Kandinsky I2I {label} conditioning length {seq_len} exceeds the transformer's "
            f"{max_pos}-position text RoPE table."
        )


class ChunkedVaeMidAttention:
    """Query-chunked Attention processor for FLUX VAE mid-block self-attention (math SDPA safe)."""

    def __init__(self, query_chunk: int = VAE_MID_ATTENTION_CHUNK) -> None:
        if query_chunk < 1:
            raise ValueError("VAE mid-block attention query_chunk must be at least 1.")
        self.query_chunk = query_chunk

    def __call__(
        self,
        attn: Any,
        hidden_states: torch.Tensor,
        encoder_hidden_states: torch.Tensor | None = None,
        attention_mask: torch.Tensor | None = None,
        temb: torch.Tensor | None = None,
    ) -> torch.Tensor:
        residual = hidden_states
        if attn.spatial_norm is not None:
            hidden_states = attn.spatial_norm(hidden_states, temb)
        input_ndim = hidden_states.ndim
        if input_ndim == 4:
            batch_size, channel, height, width = hidden_states.shape
            hidden_states = hidden_states.view(batch_size, channel, height * width).transpose(1, 2)
        batch_size, sequence_length, _ = (
            hidden_states.shape if encoder_hidden_states is None else encoder_hidden_states.shape
        )
        if attention_mask is not None:
            attention_mask = attn.prepare_attention_mask(
                attention_mask, sequence_length, batch_size
            )
            attention_mask = attention_mask.view(
                batch_size, attn.heads, -1, attention_mask.shape[-1]
            )
        if attn.group_norm is not None:
            hidden_states = attn.group_norm(hidden_states.transpose(1, 2)).transpose(1, 2)
        query = attn.to_q(hidden_states)
        if encoder_hidden_states is None:
            encoder_hidden_states = hidden_states
        elif attn.norm_cross:
            encoder_hidden_states = attn.norm_encoder_hidden_states(encoder_hidden_states)
        key = attn.to_k(encoder_hidden_states)
        value = attn.to_v(encoder_hidden_states)
        head_dim = key.shape[-1] // attn.heads
        query = query.view(batch_size, -1, attn.heads, head_dim).transpose(1, 2)
        key = key.view(batch_size, -1, attn.heads, head_dim).transpose(1, 2)
        value = value.view(batch_size, -1, attn.heads, head_dim).transpose(1, 2)
        if attn.norm_q is not None:
            query = attn.norm_q(query)
        if attn.norm_k is not None:
            key = attn.norm_k(key)
        if attention_mask is None and query.shape[2] > self.query_chunk:
            parts = [
                F.scaled_dot_product_attention(q_chunk, key, value, dropout_p=0.0, is_causal=False)
                for q_chunk in query.split(self.query_chunk, dim=2)
            ]
            hidden_states = torch.cat(parts, dim=2)
        else:
            hidden_states = F.scaled_dot_product_attention(
                query, key, value, attn_mask=attention_mask, dropout_p=0.0, is_causal=False
            )
        hidden_states = hidden_states.transpose(1, 2).reshape(batch_size, -1, attn.heads * head_dim)
        hidden_states = hidden_states.to(query.dtype)
        hidden_states = attn.to_out[1](attn.to_out[0](hidden_states))
        if input_ndim == 4:
            hidden_states = hidden_states.transpose(-1, -2).reshape(
                batch_size, channel, height, width
            )
        if attn.residual_connection:
            hidden_states = hidden_states + residual
        return hidden_states / attn.rescale_output_factor


def _chunk_vae_mid_attention(
    vae: AutoencoderKL, query_chunk: int = VAE_MID_ATTENTION_CHUNK
) -> None:
    processor = ChunkedVaeMidAttention(query_chunk)
    for half in (vae.encoder, vae.decoder):
        mid = getattr(half, "mid_block", None)
        for attn in getattr(mid, "attentions", None) or ():
            if attn is not None:
                attn.set_processor(processor)


def load_kandinsky_dit(
    path: str | Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    quantize_int8: bool = True,
    stream_blocks: bool = False,
    block_slots: int = 2,
    attention_queries: int = 0,
    scratch_dir: Path | None = None,
    config: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None,
) -> Kandinsky5Transformer3DModel:
    """Load Kandinsky 5.0 DiT via pread streaming with in-process INT8 block quantisation."""
    cfg = dict(DIT_CONFIG if config is None else config)
    with torch.device("meta"):
        model = Kandinsky5Transformer3DModel(**cfg)

    with PreadSafetensorsReader(path) as reader:
        names = reader.keys()
        for name in names:
            if stream_blocks and name.startswith("visual_transformer_blocks."):
                continue
            _load_dit_tensor(
                model, reader, name, name, device, compute_dtype, quantize_int8, cancel_event
            )

        if stream_blocks:
            _spill_visual_blocks(
                model,
                reader,
                names,
                device,
                compute_dtype,
                quantize_int8,
                block_slots,
                scratch_dir or Path(path).parent,
                cancel_event,
            )

    # Rebuild non-persistent frequency tables and RoPE buffers on the execution device.
    head_dim = sum(cfg["axes_dims"])
    model.time_embeddings.freqs = get_freqs(cfg["model_dim"] // 2).to(device)
    model.text_rope_embeddings = Kandinsky5RoPE1D(head_dim).to(device)
    model.visual_rope_embeddings = Kandinsky5RoPE3D(tuple(cfg["axes_dims"])).to(device)
    assert_no_meta_tensors(model, "Kandinsky 5.0 DiT")
    model.requires_grad_(False).eval()

    if attention_queries:
        from localsr.image_models.kandinsky_sr.lowmem import chunk_transformer_attention

        chunk_transformer_attention(model, attention_queries, cross_attention=True)
    return model


def _load_dit_tensor(model, reader, key, name, device, compute_dtype, quantize_int8, cancel_event):
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Editing cancelled while loading Kandinsky DiT.")
    tensor = reader.get_tensor(key, clone=False)
    if (
        quantize_int8
        and should_quantize_dit_linear(key)
        and tensor.ndim == 2
        and tensor.shape[1] % Q8_BLOCK == 0
    ):
        replace_linear_with_q8(model, name, tensor, device=device, compute_dtype=compute_dtype)
    else:
        dtype = torch.float32 if dit_keeps_fp32(key) else compute_dtype
        assign_tensor(model, name, tensor.to(device=device, dtype=dtype, copy=device.type == "cpu"))


def _spill_visual_blocks(
    model, reader, names, device, compute_dtype, quantize_int8, slots, scratch_dir, cancel_event
):
    groups: list[list[tuple[str, str]]] = [[] for _ in model.visual_transformer_blocks]
    nbytes = 0
    for name in names:
        if name.startswith("visual_transformer_blocks."):
            _, index, key = name.split(".", 2)
            groups[int(index)].append((name, key))
            shape = reader.tensor_shape(name)
            elements = int(np.prod(shape))
            if (
                quantize_int8
                and len(shape) == 2
                and shape[1] % Q8_BLOCK == 0
                and should_quantize_dit_linear(name)
            ):
                nbytes += elements + 2 * (elements // Q8_BLOCK)
            else:
                dtype = torch.float32 if dit_keeps_fp32(name) else compute_dtype
                nbytes += elements * torch.empty((), dtype=dtype, device="meta").element_size()
    require_room([(scratch_dir, nbytes)])
    blocks = StreamedVisualBlocks(device, slots, scratch_dir)
    try:
        for index, keys in enumerate(groups):
            block = model.visual_transformer_blocks[index]
            for name, key in keys:
                _load_dit_tensor(
                    block, reader, name, key, device, compute_dtype, quantize_int8, cancel_event
                )
            assert_no_meta_tensors(block, "Kandinsky visual block")
            blocks.append(block)
            block.to("meta")
    except BaseException:
        blocks.close()
        raise
    model.visual_transformer_blocks = blocks


def _close_dit_spill(transformer: Kandinsky5Transformer3DModel | None) -> None:
    blocks = getattr(transformer, "visual_transformer_blocks", None)
    if isinstance(blocks, StreamedVisualBlocks):
        blocks.close()


def load_flux_vae(
    path: str | Path,
    device: torch.device,
    dtype: torch.dtype,
    *,
    tiling: bool = False,
    config: dict[str, Any] | None = None,
) -> AutoencoderKL:
    """Load the Apache-2.0 FLUX.1-schnell AutoencoderKL via pread streaming."""
    cfg = dict(VAE_CONFIG if config is None else config)
    with torch.device("meta"):
        vae = AutoencoderKL(**cfg)
    with PreadSafetensorsReader(path) as reader:
        for name in reader.keys():
            tensor = reader.get_tensor(name, clone=False)
            assign_tensor(
                vae, name, tensor.to(device=device, dtype=dtype, copy=device.type == "cpu")
            )
    assert_no_meta_tensors(vae, "FLUX.1-schnell VAE")
    vae.requires_grad_(False).eval()
    from localsr.image_models.kandinsky_sr.engine import fuse_vae_group_norm_silu

    fuse_vae_group_norm_silu(vae)
    if tiling:
        vae.enable_tiling()
    return vae


def _is_oom(error: BaseException) -> bool:
    text = str(error).lower()
    return isinstance(error, torch.OutOfMemoryError) or (
        "out of memory" in text
        or "hip out of memory" in text
        or "mps backend out of memory" in text
    )


def _preprocess_vae_image(image: Image.Image, width: int, height: int) -> torch.Tensor:
    rgb = image.convert("RGB")
    if rgb.size != (width, height):
        rgb = rgb.resize((width, height), Image.Resampling.LANCZOS)
    arr = np.asarray(rgb, dtype=np.float32) / 127.5 - 1.0
    return torch.from_numpy(np.ascontiguousarray(arr.transpose(2, 0, 1))).unsqueeze(0)


def _postprocess_vae_image(
    tensor: torch.Tensor,
    *,
    source: Image.Image | None = None,
) -> Image.Image:
    from localsr.core.cuda_precision import validate_model_output

    if not torch.isfinite(tensor).all():
        raise ValueError("Kandinsky I2I decoded non-finite output pixels.")
    raw = tensor[0].detach().float().cpu()
    pixels = (raw.clamp(-1.0, 1.0) + 1.0) * 0.5
    arr = np.rint(pixels.permute(1, 2, 0).numpy() * 255.0).clip(0, 255).astype(np.uint8)
    validate_model_output(arr, source=source, label="Kandinsky I2I")
    return Image.fromarray(arr, mode="RGB")


def _flush_cache(
    device_str: str,
    phase: str,
    on_empty_cache: Callable[[str], None] | None,
) -> None:
    empty_device_cache(device_str)
    if on_empty_cache is not None:
        on_empty_cache(phase)


BATCHED_CFG_ENV = "LOCALSR_KANDINSKY_BATCHED_CFG"


@dataclass(frozen=True)
class _DitStepCache:
    """Step-invariant embeddings and RoPE tables precomputed once per edit."""

    pos_text_embed: torch.Tensor
    pos_pooled_embed: torch.Tensor
    pos_text_rope: torch.Tensor
    neg_text_embed: torch.Tensor | None
    neg_pooled_embed: torch.Tensor | None
    neg_text_rope: torch.Tensor | None
    visual_shape: tuple[int, int, int, int]
    visual_rope: torch.Tensor
    visual_rope_flat: torch.Tensor


def _batched_cfg_enabled() -> bool:
    return os.environ.get(BATCHED_CFG_ENV, "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }


def _prepare_dit_step_cache(
    transformer: Kandinsky5Transformer3DModel,
    prompt_qwen: torch.Tensor,
    prompt_clip: torch.Tensor,
    neg_qwen: torch.Tensor | None,
    neg_clip: torch.Tensor | None,
    visual_rope_pos: list[torch.Tensor],
    text_rope_pos: torch.Tensor,
    neg_text_rope_pos: torch.Tensor | None,
    visual_shape: tuple[int, int, int, int],
) -> _DitStepCache:
    pos_text_embed = transformer.text_embeddings(prompt_qwen)
    pos_pooled_embed = transformer.pooled_text_embeddings(prompt_clip)
    pos_text_rope = transformer.text_rope_embeddings(text_rope_pos).unsqueeze(0)
    neg_text_embed = transformer.text_embeddings(neg_qwen) if neg_qwen is not None else None
    neg_pooled_embed = (
        transformer.pooled_text_embeddings(neg_clip) if neg_clip is not None else None
    )
    neg_text_rope = (
        transformer.text_rope_embeddings(neg_text_rope_pos).unsqueeze(0)
        if neg_text_rope_pos is not None
        else None
    )
    visual_rope = transformer.visual_rope_embeddings(visual_shape, visual_rope_pos, (1.0, 1.0, 1.0))
    _, visual_rope_flat = fractal_flatten(
        torch.empty((*visual_shape, 1), device=prompt_qwen.device, dtype=prompt_qwen.dtype),
        visual_rope,
        visual_shape,
        block_mask=False,
    )
    return _DitStepCache(
        pos_text_embed=pos_text_embed,
        pos_pooled_embed=pos_pooled_embed,
        pos_text_rope=pos_text_rope,
        neg_text_embed=neg_text_embed,
        neg_pooled_embed=neg_pooled_embed,
        neg_text_rope=neg_text_rope,
        visual_shape=visual_shape,
        visual_rope=visual_rope,
        visual_rope_flat=visual_rope_flat,
    )


def _predict_velocity_batched_cfg(
    transformer: Kandinsky5Transformer3DModel,
    latents: torch.Tensor,
    timestep: torch.Tensor,
    compute_dtype: torch.dtype,
    cfg_scale: float,
    cache: _DitStepCache,
) -> torch.Tensor:
    """Run conditional and unconditional CFG branches together across all visual blocks.

    Visual self-attention, cross-attention Q/O, and feed-forward run at batch=2, while
    variable-length positive and negative text streams are concatenated along sequence length
    for cross-attention K/V projections and split for exact SDPA — halving Q8 weight
    dequantization and DRAM reads with zero padding or approximation.
    """
    assert cache.neg_text_embed is not None
    assert cache.neg_pooled_embed is not None
    assert cache.neg_text_rope is not None

    time_base = transformer.time_embeddings(timestep.to(compute_dtype))
    pos_time = time_base + cache.pos_pooled_embed
    neg_time = time_base + cache.neg_pooled_embed

    pos_text = cache.pos_text_embed
    neg_text = cache.neg_text_embed
    for text_block in transformer.text_transformer_blocks:
        pos_text = text_block(pos_text, pos_time, cache.pos_text_rope)
        neg_text = text_block(neg_text, neg_time, cache.neg_text_rope)

    visual_1 = transformer.visual_embeddings(latents.to(compute_dtype))
    visual_flat_1, _ = fractal_flatten(
        visual_1, cache.visual_rope, cache.visual_shape, block_mask=False
    )
    visual_2 = visual_flat_1.expand(2, -1, -1).contiguous()
    time_2 = torch.cat([pos_time, neg_time], dim=0)
    pos_len = int(pos_text.shape[1])
    text_cat = torch.cat([pos_text, neg_text], dim=1)

    for visual_block in transformer.visual_transformer_blocks:
        self_attn_params, cross_attn_params, ff_params = torch.chunk(
            visual_block.visual_modulation(time_2).unsqueeze(dim=1), 3, dim=-1
        )
        shift, scale, gate = torch.chunk(self_attn_params, 3, dim=-1)
        visual_out = (
            visual_block.self_attention_norm(visual_2.float()) * (scale.float() + 1.0)
            + shift.float()
        ).type_as(visual_2)
        visual_out = visual_block.self_attention(
            visual_out, rotary_emb=cache.visual_rope_flat, sparse_params=None
        )
        visual_2 = (visual_2.float() + gate.float() * visual_out.float()).type_as(visual_2)

        shift, scale, gate = torch.chunk(cross_attn_params, 3, dim=-1)
        visual_out = (
            visual_block.cross_attention_norm(visual_2.float()) * (scale.float() + 1.0)
            + shift.float()
        ).type_as(visual_2)
        ca = visual_block.cross_attention
        q = ca.to_query(visual_out).reshape(2, visual_out.shape[1], ca.num_heads, -1)
        k_cat = ca.to_key(text_cat).reshape(1, text_cat.shape[1], ca.num_heads, -1)
        v_cat = ca.to_value(text_cat).reshape(1, text_cat.shape[1], ca.num_heads, -1)
        q = ca.query_norm(q.float()).type_as(q)
        k_cat = ca.key_norm(k_cat.float()).type_as(k_cat)
        attn_pos = dispatch_attention_fn(q[0:1], k_cat[:, :pos_len], v_cat[:, :pos_len])
        attn_neg = dispatch_attention_fn(q[1:2], k_cat[:, pos_len:], v_cat[:, pos_len:])
        attn_both = torch.cat([attn_pos, attn_neg], dim=0).flatten(-2, -1)
        visual_out = ca.out_layer(attn_both)
        visual_2 = (visual_2.float() + gate.float() * visual_out.float()).type_as(visual_2)

        shift, scale, gate = torch.chunk(ff_params, 3, dim=-1)
        visual_out = (
            visual_block.feed_forward_norm(visual_2.float()) * (scale.float() + 1.0) + shift.float()
        ).type_as(visual_2)
        visual_out = visual_block.feed_forward(visual_out)
        visual_2 = (visual_2.float() + gate.float() * visual_out.float()).type_as(visual_2)

    out_shape = (2, cache.visual_shape[1], cache.visual_shape[2], cache.visual_shape[3])
    visual_unflat = fractal_unflatten(visual_2, out_shape, block_mask=False)
    out_2 = transformer.out_layer(visual_unflat, None, time_2)
    return out_2[1:2] + cfg_scale * (out_2[0:1] - out_2[1:2])


def _predict_velocity(
    transformer: Kandinsky5Transformer3DModel,
    latents: torch.Tensor,
    prompt_qwen: torch.Tensor,
    prompt_clip: torch.Tensor,
    timestep: torch.Tensor,
    visual_rope_pos: list[torch.Tensor],
    text_rope_pos: torch.Tensor,
    compute_dtype: torch.dtype,
    *,
    do_cfg: bool,
    cfg_scale: float,
    neg_qwen: torch.Tensor | None,
    neg_clip: torch.Tensor | None,
    neg_text_rope_pos: torch.Tensor | None,
    step_cache: _DitStepCache | None = None,
) -> torch.Tensor:
    if (
        do_cfg
        and step_cache is not None
        and step_cache.neg_text_embed is not None
        and _batched_cfg_enabled()
    ):
        return _predict_velocity_batched_cfg(
            transformer, latents, timestep, compute_dtype, cfg_scale, step_cache
        )
    pred = transformer(
        hidden_states=latents.to(compute_dtype),
        encoder_hidden_states=prompt_qwen,
        pooled_projections=prompt_clip,
        timestep=timestep.to(compute_dtype),
        visual_rope_pos=visual_rope_pos,
        text_rope_pos=text_rope_pos,
        scale_factor=(1.0, 1.0, 1.0),
        sparse_params=None,
        return_dict=True,
    ).sample
    if do_cfg and neg_qwen is not None and neg_clip is not None:
        uncond = transformer(
            hidden_states=latents.to(compute_dtype),
            encoder_hidden_states=neg_qwen,
            pooled_projections=neg_clip,
            timestep=timestep.to(compute_dtype),
            visual_rope_pos=visual_rope_pos,
            text_rope_pos=neg_text_rope_pos,
            scale_factor=(1.0, 1.0, 1.0),
            sparse_params=None,
            return_dict=True,
        ).sample
        pred = uncond + cfg_scale * (pred - uncond)
    return pred


def _available_stream_host_ram() -> int:
    from localsr.core.edit_memory import read_host_memory, reserve_for

    host = read_host_memory(False)
    return max(0, host.free_ram - reserve_for(host.total_ram))


def _run_two_phase_edit_attempt(
    *,
    image_path: str | Path,
    output_path: str | Path,
    prompt: str,
    files: dict[str, Any],
    device: str,
    torch_device: torch.device,
    compute_dtype: torch.dtype,
    backend: str,
    sdpa_kind: str | None,
    selected_plan: I2IMemoryPlan | None,
    cuda_cap_fraction: float | None,
    started: float,
    steps: int,
    cfg_scale: float,
    seed: int,
    width: int,
    height: int,
    negative_prompt: str,
    quantize_dit_int8: bool,
    stream_text_encoder: bool,
    stream_dit_blocks: bool,
    vae_tiling: bool,
    scratch_dir: str | Path | None,
    use_flash_attention: bool | None,
    cancel_event: threading.Event | None,
    log: Callable[[str], None],
    on_empty_cache: Callable[[str], None] | None,
    qwen_config: Qwen2_5_VLConfig | None,
    clip_config: CLIPTextConfig | None,
    dit_config: dict[str, Any] | None,
    vae_config: dict[str, Any] | None,
) -> dict[str, Any]:
    applied_cuda_cap = False
    edge = max(width, height)
    if selected_plan is not None:
        stream_dit_blocks = stream_dit_blocks or bool(selected_plan.block_slots)
        vae_tiling = False
        if stream_dit_blocks:
            stream_text_encoder = True
        log(f"Kandinsky I2I memory plan: {selected_plan.name}")
    dtype_name = str(compute_dtype).removeprefix("torch.")
    log(f"Kandinsky I2I compute dtype: {dtype_name}")
    tight_text = bool(selected_plan and selected_plan.tight_text)
    vae_tile_edge = selected_plan.vae_tile_for(edge) if selected_plan else 0
    vae_band_rows = (
        selected_plan.vae_band_rows if selected_plan and not vae_tile_edge and edge >= 512 else 0
    )

    # Resolve attention backend: ROCm uses lane 56's AOTriton rule; CUDA reports the backend
    # PyTorch actually selects for this GPU and dtype (or "cuda-sdpa-auto" when unknown).
    flash_fallback_reason: str | None = None
    added_rocm_env: dict[str, str] = {}
    sdpa_use_flash: bool | None
    if backend == "rocm":
        flash_enabled = sdpa_kind == "flash"
        sdpa_use_flash = True if flash_enabled else False
        added_rocm_env = configure_rocm_env_for_device(
            torch_device.type, torch_device.index, model="kandinsky_i2i"
        )
        arch = rocm_gfx_arch(torch_device.index, torch_module=torch)
        if flash_enabled:
            attention_kernel = f"rocm-aotriton-flash ({arch})" if arch else "rocm-aotriton-flash"
        else:
            attention_kernel = rocm_sdpa_kernel_name(
                torch_device.type,
                torch_device.index,
                env={ROCM_AOTRITON_ENV: "0"},
                torch_module=torch,
            )
    elif backend == "cuda":
        sdpa_use_flash = use_flash_attention
        resolved_cuda_sdpa = sdpa_kind or "auto"
        flash_enabled = resolved_cuda_sdpa == "flash"
        attention_kernel = f"cuda-sdpa-{resolved_cuda_sdpa}"
    else:
        flash_enabled = False
        sdpa_use_flash = None
        attention_kernel = rocm_sdpa_kernel_name(
            torch_device.type, torch_device.index, torch_module=torch
        )

    _reset_cuda_peak_memory_stats(torch_device)

    source_image: Image.Image | None = None
    embeds: dict[str, Any] | None = None
    vae: Any = None
    transformer: Any = None
    image_tensor: Any = None
    latent_dist: Any = None
    noise_sample: Any = None
    image_latents: Any = None
    noise_latents: Any = None
    latents: Any = None
    prompt_qwen: Any = None
    prompt_clip: Any = None
    prompt_cu: Any = None
    neg_qwen: Any = None
    neg_clip: Any = None
    neg_cu: Any = None
    visual_rope_pos: Any = None
    text_rope_pos: Any = None
    neg_text_rope_pos: Any = None
    step_cache: Any = None
    scheduler: Any = None
    timesteps: Any = None
    t: Any = None
    timestep: Any = None
    pred_velocity: Any = None
    final_latents: Any = None
    decoded: Any = None
    cleaned_up = False

    def _run_sdpa_op(fn: Callable[[], Any]) -> Any:
        nonlocal flash_enabled, sdpa_use_flash, flash_fallback_reason, attention_kernel
        fallback_reason: str | None = None
        with sdpa_attention_context(
            torch_device, use_flash_attention=sdpa_use_flash
        ) as using_flash:
            try:
                return fn()
            except (RuntimeError, NotImplementedError) as error:
                if not using_flash or _is_oom(error):
                    raise
                fallback_reason = f"{type(error).__name__}: {error}"
        # Outside the except block so error/__traceback__ frames do not pin GPU tensors.
        flash_enabled = False
        sdpa_use_flash = False
        flash_fallback_reason = fallback_reason
        if backend == "rocm":
            attention_kernel = rocm_sdpa_kernel_name(
                torch_device.type, torch_device.index, force_math=True, torch_module=torch
            )
        else:
            attention_kernel = "cuda-sdpa-math (fallback)"
        label = "ROCm" if backend == "rocm" else "CUDA"
        log(
            f"{label} flash attention kernel failed ({fallback_reason}); "
            "falling back to math SDPA for this job."
        )
        gc.collect()
        _flush_cache(device, "flash_fallback", on_empty_cache)
        with sdpa_attention_context(torch_device, use_flash_attention=False):
            return fn()

    try:
        if cuda_cap_fraction is not None:
            torch.cuda.set_per_process_memory_fraction(cuda_cap_fraction, torch_device)
            applied_cuda_cap = True
        with Image.open(image_path) as src:
            source_image = src.convert("RGB")
        if source_image.size != (width, height):
            resized = source_image.resize((width, height), Image.Resampling.LANCZOS)
            source_image.close()
            source_image = resized

        # ------------------------------------------------------------------
        # Phase 1: Qwen2.5-VL + CLIP-L text encoders -> CPU embeddings -> free
        # ------------------------------------------------------------------
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Editing cancelled.")
        t_p1 = time.monotonic()
        qwen_shards = [Path(p) for p in files["text_encoder_shards"]]
        embeds = _run_sdpa_op(
            lambda: encode_prompts_phase1(
                image=source_image,
                prompt=prompt,
                negative_prompt=negative_prompt,
                guidance_scale=cfg_scale,
                qwen_shards=qwen_shards,
                qwen_vocab=Path(files["qwen_vocab"]),
                qwen_merges=Path(files["qwen_merges"]),
                clip_path=Path(files["clip_text_encoder"]),
                clip_vocab=Path(files["clip_vocab"]),
                clip_merges=Path(files["clip_merges"]),
                device=torch_device,
                compute_dtype=compute_dtype,
                stream_text_encoder=stream_text_encoder,
                stream_int8=bool(selected_plan and selected_plan.block_slots),
                tight_memory=tight_text,
                qwen_config=qwen_config,
                clip_config=clip_config,
            )
        )
        phase1_seconds = time.monotonic() - t_p1
        gc.collect()
        _flush_cache(device, "after_text_encoders", on_empty_cache)
        log("loading tensors completed")
        log("get_learned_condition completed")

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Editing cancelled.")

        # ------------------------------------------------------------------
        # Phase 2: INT8 DiT + FLUX.1-schnell VAE -> denoise -> release -> decode
        # ------------------------------------------------------------------
        log(f"Kandinsky I2I attention kernel: {attention_kernel}")
        t_load2 = time.monotonic()
        vae = load_flux_vae(
            Path(files["vae"]),
            device=torch_device,
            dtype=compute_dtype,
            tiling=bool(vae_tiling),
            config=vae_config,
        )
        if vae_band_rows:
            from localsr.image_models.kandinsky_sr.lowmem import use_banded_vae

            use_banded_vae(vae, vae_band_rows)
            _chunk_vae_mid_attention(vae, VAE_MID_ATTENTION_CHUNK)
        if vae_tile_edge:
            log(f"Enabling VAE tiling with overlapping {vae_tile_edge} px tiles.")
            vae.tile_sample_min_size = vae_tile_edge
            vae.tile_latent_min_size = vae_tile_edge // 8
            vae.enable_tiling()
        # Encode source image to conditioning latents (Kandinsky5I2IPipeline.prepare_latents).
        generator = torch.Generator(device="cpu").manual_seed(int(seed))
        image_tensor = _preprocess_vae_image(source_image, width, height).to(
            device=torch_device, dtype=compute_dtype
        )
        latent_dist = _run_sdpa_op(lambda: vae.encode(image_tensor).latent_dist)
        noise_sample = torch.randn(
            latent_dist.mean.shape, generator=generator, device="cpu", dtype=latent_dist.mean.dtype
        ).to(torch_device)
        image_latents = latent_dist.mean + latent_dist.std * noise_sample
        image_tensor = latent_dist = noise_sample = None
        image_latents = image_latents.unsqueeze(2) * float(vae.config.scaling_factor)
        image_latents = image_latents.permute(0, 2, 3, 4, 1).to(compute_dtype)
        gc.collect()
        _flush_cache(device, "after_vae_encode", on_empty_cache)
        log("encode_first_stage completed")

        transformer = load_kandinsky_dit(
            Path(files["diffusion"]),
            device=torch_device,
            compute_dtype=compute_dtype,
            quantize_int8=quantize_dit_int8,
            stream_blocks=stream_dit_blocks,
            block_slots=selected_plan.block_slots if selected_plan else 2,
            attention_queries=selected_plan.attention_queries if selected_plan else 0,
            scratch_dir=Path(scratch_dir) if scratch_dir else Path(output_path).parent,
            config=dit_config,
            cancel_event=cancel_event,
        )
        phase2_load_seconds = time.monotonic() - t_load2

        num_channels = int(transformer.config.in_visual_dim)
        vae_scale = 8
        latent_h = height // vae_scale
        latent_w = width // vae_scale
        patch_h, patch_w = (
            int(transformer.config.patch_size[1]),
            int(transformer.config.patch_size[2]),
        )

        noise_latents = torch.randn(
            (1, 1, latent_h, latent_w, num_channels),
            generator=generator,
            device="cpu",
            dtype=compute_dtype,
        ).to(torch_device)
        latents = torch.cat(
            [noise_latents, image_latents, torch.ones_like(noise_latents[..., :1])], dim=-1
        )
        noise_latents = image_latents = None

        prompt_qwen = embeds["prompt_embeds_qwen"].to(device=torch_device, dtype=compute_dtype)
        prompt_clip = embeds["prompt_embeds_clip"].to(device=torch_device, dtype=compute_dtype)
        prompt_cu = embeds["prompt_cu_seqlens"]
        do_cfg = cfg_scale > 1.0 and embeds["negative_prompt_embeds_qwen"] is not None
        neg_qwen = (
            embeds["negative_prompt_embeds_qwen"].to(device=torch_device, dtype=compute_dtype)
            if do_cfg
            else None
        )
        neg_clip = (
            embeds["negative_prompt_embeds_clip"].to(device=torch_device, dtype=compute_dtype)
            if do_cfg
            else None
        )
        neg_cu = embeds["negative_prompt_cu_seqlens"] if do_cfg else None
        embeds = None

        scheduler = FlowMatchEulerDiscreteScheduler(**SCHEDULER_CONFIG)
        scheduler.set_timesteps(int(steps), device=torch_device)
        timesteps = scheduler.timesteps

        visual_rope_pos = [
            torch.arange(1, device=torch_device),
            torch.arange(latent_h // patch_h, device=torch_device),
            torch.arange(latent_w // patch_w, device=torch_device),
        ]
        text_rope = getattr(transformer, "text_rope_embeddings", None)
        text_rope_args = getattr(text_rope, "args", None)
        max_text_rope = int(text_rope_args.shape[0]) if text_rope_args is not None else 1024
        pos_len = int(prompt_cu.diff().max().item())
        validate_text_rope_length(pos_len, max_text_rope, "prompt")
        text_rope_pos = torch.arange(pos_len, device=torch_device)
        if neg_cu is not None:
            neg_len = int(neg_cu.diff().max().item())
            validate_text_rope_length(neg_len, max_text_rope, "negative prompt")
            neg_text_rope_pos = torch.arange(neg_len, device=torch_device)
        else:
            neg_text_rope_pos = None
        # Precompute step-invariant text embeddings and RoPE once before the denoising loop
        # (only when visual blocks are resident so low-VRAM block-streaming hooks still fire).
        step_cache = (
            _prepare_dit_step_cache(
                transformer,
                prompt_qwen,
                prompt_clip,
                neg_qwen,
                neg_clip,
                visual_rope_pos,
                text_rope_pos,
                neg_text_rope_pos,
                (1, 1, latent_h // patch_h, latent_w // patch_w),
            )
            if (
                do_cfg
                and not stream_dit_blocks
                and _batched_cfg_enabled()
                and isinstance(transformer, Kandinsky5Transformer3DModel)
            )
            else None
        )

        step_times: list[float] = []
        log("sampling started:")
        t_sample = time.monotonic()

        for idx, t in enumerate(timesteps):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Editing cancelled.")
            t_step = time.monotonic()
            timestep = t.unsqueeze(0)

            pred_velocity = _run_sdpa_op(
                lambda ts=timestep: _predict_velocity(
                    transformer,
                    latents,
                    prompt_qwen,
                    prompt_clip,
                    ts,
                    visual_rope_pos,
                    text_rope_pos,
                    compute_dtype,
                    do_cfg=do_cfg,
                    cfg_scale=cfg_scale,
                    neg_qwen=neg_qwen,
                    neg_clip=neg_clip,
                    neg_text_rope_pos=neg_text_rope_pos,
                    step_cache=step_cache,
                )
            )

            latents[:, :, :, :, :num_channels] = scheduler.step(
                pred_velocity, t, latents[:, :, :, :, :num_channels], return_dict=False
            )[0]
            pred_velocity = None
            dt = max(1e-4, time.monotonic() - t_step)
            step_times.append(dt)
            log(f"| {idx + 1}/{len(timesteps)} - {dt:.2f}s/it")

        sampling_seconds = time.monotonic() - t_sample
        log("sampling completed")

        # Release transformer, all per-edit tensors (latents, embeddings, RoPE/scheduler buffers),
        # collect cycles, and flush PyTorch's caching allocator BEFORE deciding VAE tiling or
        # running VAE decode (ROCm AOTriton flash keeps ~1-2.2 GiB reserved-but-unused VRAM).
        final_latents = (
            latents[:, :, :, :, :num_channels]
            .permute(0, 4, 1, 2, 3)
            .reshape(1, num_channels, latent_h, latent_w)
            .to(vae.dtype)
            / float(vae.config.scaling_factor)
        ).contiguous()
        _close_dit_spill(transformer)
        transformer = None
        latents = None
        prompt_qwen = prompt_clip = prompt_cu = None
        neg_qwen = neg_clip = neg_cu = None
        visual_rope_pos = text_rope_pos = neg_text_rope_pos = step_cache = None
        scheduler = timesteps = t = timestep = pred_velocity = None
        gc.collect()
        _flush_cache(device, "before_vae_decode", on_empty_cache)

        before_vae_stats = _cuda_memory_stats(torch_device)
        vae_tiled = (
            bool(vae_tile_edge and max(width, height) > vae_tile_edge)
            or bool(vae_tiling)
            or (
                not (vae_band_rows or vae_tile_edge)
                and should_tile_vae_after_release(
                    torch_device,
                    width,
                    height,
                    forced_tiling=bool(vae_tiling),
                    free_bytes=before_vae_stats["free_bytes"],
                )
            )
        )
        if vae_tiled and not getattr(vae, "use_tiling", False):
            vae.enable_tiling()
            if not vae_tiling:
                log("Enabling VAE tiling based on free VRAM after memory release.")

        try:
            decoded = _run_sdpa_op(lambda: vae.decode(final_latents).sample)
        except RuntimeError as error:
            if _is_oom(error) and not vae_tiled:
                log("VAE decode ran out of memory; enabling VAE tiling and retrying.")
                gc.collect()
                _flush_cache(device, "vae_decode_oom_retry", on_empty_cache)
                vae.enable_tiling()
                vae_tiled = True
                decoded = _run_sdpa_op(lambda: vae.decode(final_latents).sample)
            else:
                raise

        out_image = _postprocess_vae_image(decoded, source=source_image)
        Path(output_path).parent.mkdir(parents=True, exist_ok=True)
        out_image.save(output_path, format="PNG")
        out_image.close()

        peak_vram_bytes, peak_reserved_vram_bytes = _cuda_peak_memory_stats(torch_device)
        decoded = final_latents = vae = None
        gc.collect()
        _flush_cache(device, "after_edit", on_empty_cache)
        after_stats = _cuda_memory_stats(torch_device)
        cleaned_up = True
        log("decode_first_stage completed")

        return {
            "total_seconds": time.monotonic() - started,
            "phase1_seconds": phase1_seconds,
            "phase2_load_seconds": phase2_load_seconds,
            "sampling_seconds": sampling_seconds,
            "median_step_seconds": float(np.median(step_times)) if step_times else 0.0,
            "used_flash_attention": bool(flash_enabled),
            "attention_kernel": attention_kernel,
            "compute_dtype": dtype_name,
            "flash_fallback_reason": flash_fallback_reason,
            "memory_plan": selected_plan.name if selected_plan else None,
            "vae_tiled": bool(vae_tiled),
            "vae_band_rows": vae_band_rows,
            "vae_tile_edge": vae_tile_edge,
            "peak_vram_bytes": peak_vram_bytes,
            "peak_reserved_vram_bytes": peak_reserved_vram_bytes,
            "memory_allocated_before_vae_bytes": before_vae_stats["allocated_bytes"],
            "memory_reserved_before_vae_bytes": before_vae_stats["reserved_bytes"],
            "memory_free_before_vae_bytes": before_vae_stats["free_bytes"],
            "memory_allocated_after_bytes": after_stats["allocated_bytes"],
            "memory_reserved_after_bytes": after_stats["reserved_bytes"],
        }
    finally:
        if source_image is not None:
            source_image.close()
        if not cleaned_up:
            embeds = None
            _close_dit_spill(transformer)
            vae = transformer = None
            image_tensor = latent_dist = noise_sample = image_latents = noise_latents = None
            latents = final_latents = decoded = None
            prompt_qwen = prompt_clip = prompt_cu = None
            neg_qwen = neg_clip = neg_cu = None
            visual_rope_pos = text_rope_pos = neg_text_rope_pos = step_cache = None
            scheduler = timesteps = t = timestep = pred_velocity = None
            gc.collect()
            _flush_cache(device, "after_edit", on_empty_cache)
        if applied_cuda_cap:
            with contextlib.suppress(RuntimeError, AssertionError, AttributeError, TypeError):
                torch.cuda.set_per_process_memory_fraction(1.0, torch_device)
        if ROCM_AOTRITON_ENV in added_rocm_env:
            os.environ.pop(ROCM_AOTRITON_ENV, None)


@torch.no_grad()
def run_two_phase_edit(
    *,
    image_path: str | Path,
    output_path: str | Path,
    prompt: str,
    files: dict[str, Any],
    device: str,
    steps: int = 28,
    cfg_scale: float = 3.5,
    seed: int = 42,
    width: int = 1024,
    height: int = 1024,
    negative_prompt: str = "",
    quantize_dit_int8: bool = True,
    stream_text_encoder: bool = False,
    stream_dit_blocks: bool = False,
    vae_tiling: bool = False,
    memory_plan: str | None = None,
    allocator_budget_bytes: int = 0,
    scratch_dir: str | Path | None = None,
    use_flash_attention: bool | None = None,
    cancel_event: threading.Event | None = None,
    on_log: Callable[[str], None] | None = None,
    on_empty_cache: Callable[[str], None] | None = None,
    qwen_config: Qwen2_5_VLConfig | None = None,
    clip_config: CLIPTextConfig | None = None,
    dit_config: dict[str, Any] | None = None,
    vae_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run a full two-phase Kandinsky 5.0 I2I Lite edit and save the RGB PNG result."""
    log = on_log or (lambda _line: None)
    torch_device = torch.device(device)
    compute_dtype = _choose_compute_dtype(torch_device)
    started = time.monotonic()
    selected_plan: I2IMemoryPlan | None = None
    cuda_cap_fraction: float | None = None
    edge = max(width, height)
    backend = _device_backend(torch_device)

    # Resolve SDPA kind before memory planning so resident/streamed estimates match the
    # compute dtype and attention kernel that will actually execute on this GPU.
    sdpa_kind: str | None
    if backend == "rocm":
        sdpa_kind = (
            "flash"
            if resolve_i2i_flash_attention(torch_device, use_flash_attention=use_flash_attention)
            else "math"
        )
    elif backend == "cuda":
        sdpa_kind = resolve_cuda_sdpa_backend(
            torch_device,
            compute_dtype,
            use_flash_attention=use_flash_attention,
        )
    else:
        sdpa_kind = None

    effective_plan = "auto" if memory_plan is None and allocator_budget_bytes > 0 else memory_plan
    if effective_plan == "auto":
        if torch_device.type == "cuda":
            available, total = torch.cuda.mem_get_info(torch_device)
            stream_text_encoder = stream_text_encoder or resident_stream_text(
                available, total, allocator_budget_bytes
            )
            if allocator_budget_bytes:
                cuda_cap_fraction = min(1.0, allocator_budget_bytes / total)
                available = min(available, allocator_budget_bytes)
        elif allocator_budget_bytes:
            available = allocator_budget_bytes
        else:
            raise ValueError(
                "Automatic Kandinsky I2I memory planning requires a measured GPU budget."
            )
        selected_plan = choose_plan(
            available,
            edge,
            backend=backend,
            compute_dtype=compute_dtype,
            sdpa_kind=sdpa_kind,
        )
        if torch_device.type == "cuda" and selected_plan.block_slots:
            available_host = _available_stream_host_ram()
            if available_host < HOST_STREAM_NEED_BYTES:
                raise MemoryError(
                    f"Only {available_host / GIB:.2f} GiB host RAM is available for editing after "
                    f"the system reserve. Kandinsky I2I needs {HOST_STREAM_NEED_BYTES / GIB:.2f} GiB."
                )
    elif effective_plan is not None:
        selected_plan = next((plan for plan in plan_ladder() if plan.name == effective_plan), None)
        if selected_plan is None:
            raise ValueError(f"Unknown Kandinsky I2I memory plan {effective_plan!r}.")
        if torch_device.type == "cuda" and allocator_budget_bytes:
            available, total = torch.cuda.mem_get_info(torch_device)
            stream_text_encoder = stream_text_encoder or resident_stream_text(
                available, total, allocator_budget_bytes
            )
            cuda_cap_fraction = min(1.0, allocator_budget_bytes / total)

    step_downs: list[dict[str, object]] = []
    attempt_plan = selected_plan
    while True:
        next_plan: I2IMemoryPlan | None = None
        try:
            result = _run_two_phase_edit_attempt(
                image_path=image_path,
                output_path=output_path,
                prompt=prompt,
                files=files,
                device=device,
                torch_device=torch_device,
                compute_dtype=compute_dtype,
                backend=backend,
                sdpa_kind=sdpa_kind,
                selected_plan=attempt_plan,
                cuda_cap_fraction=cuda_cap_fraction,
                started=started,
                steps=steps,
                cfg_scale=cfg_scale,
                seed=seed,
                width=width,
                height=height,
                negative_prompt=negative_prompt,
                quantize_dit_int8=quantize_dit_int8,
                stream_text_encoder=stream_text_encoder,
                stream_dit_blocks=stream_dit_blocks,
                vae_tiling=vae_tiling,
                scratch_dir=scratch_dir,
                use_flash_attention=use_flash_attention,
                cancel_event=cancel_event,
                log=log,
                on_empty_cache=on_empty_cache,
                qwen_config=qwen_config,
                clip_config=clip_config,
                dit_config=dit_config,
                vae_config=vae_config,
            )
            result["step_downs"] = list(step_downs)
            return result
        except BaseException as error:
            if (
                torch_device.type != "cuda"
                or not _is_oom(error)
                or attempt_plan is None
                or step_downs
                or (cancel_event is not None and cancel_event.is_set())
            ):
                raise
            candidate = next_smaller_plan(attempt_plan)
            if candidate is None:
                raise
            if candidate.block_slots and _available_stream_host_ram() < HOST_STREAM_NEED_BYTES:
                raise
            next_plan = candidate
        # Outside the except block so error/__traceback__ frames cannot pin GPU tensors.
        assert attempt_plan is not None and next_plan is not None
        gc.collect()
        _flush_cache(device, "oom_step_down", on_empty_cache)
        step_downs.append(
            {
                "from_plan": attempt_plan.name,
                "to_plan": next_plan.name,
                "reason": "out_of_memory",
            }
        )
        log(
            f"Kandinsky I2I ran out of graphics memory on plan {attempt_plan.name}; "
            f"stepping down to {next_plan.name} and retrying."
        )
        attempt_plan = next_plan
