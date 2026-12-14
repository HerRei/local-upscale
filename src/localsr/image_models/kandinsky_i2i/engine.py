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
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import torch
from diffusers.models import AutoencoderKL
from diffusers.models.transformers import Kandinsky5Transformer3DModel
from diffusers.models.transformers.transformer_kandinsky import (
    Kandinsky5RoPE1D,
    Kandinsky5RoPE3D,
    get_freqs,
)
from diffusers.schedulers import FlowMatchEulerDiscreteScheduler
from PIL import Image

from localsr.core.kandinsky_sr import empty_device_cache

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

# ROCm AOTriton image families shipped in torch/lib/aotriton.images/ (kbench-findings.md).
# gfx906 (Radeon VII) is NOT in this list and stays on deterministic math SDPA.
SUPPORTED_AOTRITON_ARCH_PREFIXES: tuple[str, ...] = (
    "gfx110",
    "gfx115",
    "gfx120",
    "gfx90a",
    "gfx942",
    "gfx950",
)


def rocm_arch_supports_aotriton(arch_name: str) -> bool:
    """Whether a ROCm ``gcnArchName`` belongs to a family with AOTriton flash kernels."""
    base = arch_name.strip().lower().split(":", 1)[0]
    if not base:
        return False
    return any(base.startswith(prefix) for prefix in SUPPORTED_AOTRITON_ARCH_PREFIXES)


def _is_rocm_device(device: torch.device) -> bool:
    return device.type == "cuda" and bool(getattr(torch.version, "hip", None))


def _rocm_flash_available(device: torch.device) -> bool:
    if not _is_rocm_device(device):
        return False
    images_dir = Path(torch.__file__).resolve().parent / "lib" / "aotriton.images"
    if not images_dir.is_dir():
        return False
    try:
        index = device.index if device.index is not None else torch.cuda.current_device()
        props = torch.cuda.get_device_properties(index)
        arch = str(getattr(props, "gcnArchName", "") or "")
    except RuntimeError:
        return False
    return rocm_arch_supports_aotriton(arch)


@contextlib.contextmanager
def sdpa_attention_context(device: torch.device, *, use_flash_attention: bool) -> Iterator[bool]:
    """Select SDPA backend on ROCm; no-op on CUDA, MPS and CPU.

    Yields whether ROCm AOTriton flash attention is active for this scope.
    By default (``use_flash_attention=False``), ROCm uses deterministic math SDPA.
    """
    if not _is_rocm_device(device):
        yield False
        return
    if use_flash_attention and _rocm_flash_available(device):
        previous = os.environ.get("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL")
        os.environ["TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL"] = "1"
        try:
            yield True
        finally:
            if previous is None:
                os.environ.pop("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL", None)
            else:
                os.environ["TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL"] = previous
        return
    # Deterministic math SDPA on ROCm (default per coordinator decision, or unsupported arch).
    from torch.nn.attention import SDPBackend, sdpa_kernel

    with sdpa_kernel(SDPBackend.MATH):
        yield False


def _choose_compute_dtype(device: torch.device) -> torch.dtype:
    if device.type == "cpu":
        return torch.float32
    if device.type == "cuda":
        with torch.cuda.device(device):
            if torch.cuda.is_bf16_supported():
                return torch.bfloat16
        return torch.float16
    if device.type == "mps":
        return torch.bfloat16
    return torch.float32


def load_kandinsky_dit(
    path: str | Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    quantize_int8: bool = True,
    stream_blocks: bool = False,
    config: dict[str, Any] | None = None,
    cancel_event: threading.Event | None = None,
) -> Kandinsky5Transformer3DModel:
    """Load Kandinsky 5.0 DiT via pread streaming with in-process INT8 block quantisation."""
    cfg = dict(DIT_CONFIG if config is None else config)
    with torch.device("meta"):
        model = Kandinsky5Transformer3DModel(**cfg)

    load_device = torch.device("cpu") if stream_blocks else device
    with PreadSafetensorsReader(path) as reader:
        for name in reader.keys():
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Editing cancelled while loading Kandinsky DiT.")
            tensor = reader.get_tensor(name, clone=False)
            if (
                quantize_int8
                and should_quantize_dit_linear(name)
                and tensor.ndim == 2
                and tensor.shape[1] % Q8_BLOCK == 0
            ):
                replace_linear_with_q8(
                    model,
                    name,
                    tensor,
                    device=load_device,
                    compute_dtype=compute_dtype,
                )
            else:
                target_dtype = torch.float32 if dit_keeps_fp32(name) else compute_dtype
                assign_tensor(model, name, tensor.to(device=load_device, dtype=target_dtype))

    # Rebuild non-persistent frequency tables and RoPE buffers on the execution device.
    head_dim = sum(cfg["axes_dims"])
    model.time_embeddings.freqs = get_freqs(cfg["model_dim"] // 2).to(device)
    model.text_rope_embeddings = Kandinsky5RoPE1D(head_dim).to(device)
    model.visual_rope_embeddings = Kandinsky5RoPE3D(tuple(cfg["axes_dims"])).to(device)
    assert_no_meta_tensors(model, "Kandinsky 5.0 DiT")
    model.requires_grad_(False).eval()

    if stream_blocks and device.type != "cpu":
        from localsr.image_models.kandinsky_sr.lowmem import stream_transformer_blocks

        stream_transformer_blocks(model, device)
    return model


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
            assign_tensor(vae, name, tensor.to(device=device, dtype=dtype))
    assert_no_meta_tensors(vae, "FLUX.1-schnell VAE")
    vae.requires_grad_(False).eval()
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


def _postprocess_vae_image(tensor: torch.Tensor) -> Image.Image:
    pixels = (tensor[0].detach().float().cpu().clamp(-1.0, 1.0) + 1.0) * 0.5
    arr = np.rint(pixels.permute(1, 2, 0).numpy() * 255.0).clip(0, 255).astype(np.uint8)
    return Image.fromarray(arr, mode="RGB")


def _flush_cache(
    device_str: str,
    phase: str,
    on_empty_cache: Callable[[str], None] | None,
) -> None:
    empty_device_cache(device_str)
    if on_empty_cache is not None:
        on_empty_cache(phase)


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
) -> torch.Tensor:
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
    use_flash_attention: bool = False,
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

    with Image.open(image_path) as src:
        source_image = src.convert("RGB")

    # ------------------------------------------------------------------
    # Phase 1: Qwen2.5-VL + CLIP-L text encoders -> CPU embeddings -> free
    # ------------------------------------------------------------------
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Editing cancelled.")
    t_p1 = time.monotonic()
    qwen_shards = [Path(p) for p in files["text_encoder_shards"]]
    embeds = encode_prompts_phase1(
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
        qwen_config=qwen_config,
        clip_config=clip_config,
    )
    phase1_seconds = time.monotonic() - t_p1
    gc.collect()
    _flush_cache(device, "after_text_encoders", on_empty_cache)
    log("loading tensors completed")
    log("get_learned_condition completed")

    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Editing cancelled.")

    # ------------------------------------------------------------------
    # Phase 2: INT8 DiT + FLUX.1-schnell VAE -> denoise -> empty_cache -> decode
    # ------------------------------------------------------------------
    t_load2 = time.monotonic()
    vae = load_flux_vae(
        Path(files["vae"]),
        device=torch_device,
        dtype=compute_dtype,
        tiling=vae_tiling,
        config=vae_config,
    )
    # Encode source image to conditioning latents (Kandinsky5I2IPipeline.prepare_latents).
    generator = torch.Generator(device="cpu").manual_seed(int(seed))
    image_tensor = _preprocess_vae_image(source_image, width, height).to(
        device=torch_device, dtype=compute_dtype
    )
    latent_dist = vae.encode(image_tensor).latent_dist
    noise_sample = torch.randn(
        latent_dist.mean.shape, generator=generator, device="cpu", dtype=latent_dist.mean.dtype
    ).to(torch_device)
    image_latents = latent_dist.mean + latent_dist.std * noise_sample
    del image_tensor, latent_dist, noise_sample
    image_latents = image_latents.unsqueeze(2) * float(vae.config.scaling_factor)
    image_latents = image_latents.permute(0, 2, 3, 4, 1).to(compute_dtype)
    log("encode_first_stage completed")

    transformer = load_kandinsky_dit(
        Path(files["diffusion"]),
        device=torch_device,
        compute_dtype=compute_dtype,
        quantize_int8=quantize_dit_int8,
        stream_blocks=stream_dit_blocks,
        config=dit_config,
        cancel_event=cancel_event,
    )
    phase2_load_seconds = time.monotonic() - t_load2

    num_channels = int(transformer.config.in_visual_dim)
    vae_scale = 8
    latent_h = height // vae_scale
    latent_w = width // vae_scale
    patch_h, patch_w = int(transformer.config.patch_size[1]), int(transformer.config.patch_size[2])

    noise_latents = torch.randn(
        (1, 1, latent_h, latent_w, num_channels),
        generator=generator,
        device="cpu",
        dtype=compute_dtype,
    ).to(torch_device)
    latents = torch.cat(
        [noise_latents, image_latents, torch.ones_like(noise_latents[..., :1])], dim=-1
    )
    del noise_latents, image_latents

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
    del embeds

    scheduler = FlowMatchEulerDiscreteScheduler(**SCHEDULER_CONFIG)
    scheduler.set_timesteps(int(steps), device=torch_device)
    timesteps = scheduler.timesteps

    visual_rope_pos = [
        torch.arange(1, device=torch_device),
        torch.arange(latent_h // patch_h, device=torch_device),
        torch.arange(latent_w // patch_w, device=torch_device),
    ]
    text_rope_pos = torch.arange(int(prompt_cu.diff().max().item()), device=torch_device)
    neg_text_rope_pos = (
        torch.arange(int(neg_cu.diff().max().item()), device=torch_device)
        if neg_cu is not None
        else None
    )

    flash_enabled = bool(use_flash_attention)
    step_times: list[float] = []
    log("sampling started:")
    t_sample = time.monotonic()

    for idx, t in enumerate(timesteps):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Editing cancelled.")
        t_step = time.monotonic()
        timestep = t.unsqueeze(0)

        with sdpa_attention_context(torch_device, use_flash_attention=flash_enabled) as using_flash:
            try:
                pred_velocity = _predict_velocity(
                    transformer,
                    latents,
                    prompt_qwen,
                    prompt_clip,
                    timestep,
                    visual_rope_pos,
                    text_rope_pos,
                    compute_dtype,
                    do_cfg=do_cfg,
                    cfg_scale=cfg_scale,
                    neg_qwen=neg_qwen,
                    neg_clip=neg_clip,
                    neg_text_rope_pos=neg_text_rope_pos,
                )
            except RuntimeError as error:
                if using_flash and not _is_oom(error):
                    # Fall back to deterministic math SDPA on any AOTriton kernel failure.
                    flash_enabled = False
                    os.environ.pop("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL", None)
                    log("ROCm flash attention kernel failed; falling back to math SDPA.")
                    with sdpa_attention_context(torch_device, use_flash_attention=False):
                        pred_velocity = _predict_velocity(
                            transformer,
                            latents,
                            prompt_qwen,
                            prompt_clip,
                            timestep,
                            visual_rope_pos,
                            text_rope_pos,
                            compute_dtype,
                            do_cfg=do_cfg,
                            cfg_scale=cfg_scale,
                            neg_qwen=neg_qwen,
                            neg_clip=neg_clip,
                            neg_text_rope_pos=neg_text_rope_pos,
                        )
                else:
                    raise

        latents[:, :, :, :, :num_channels] = scheduler.step(
            pred_velocity, t, latents[:, :, :, :, :num_channels], return_dict=False
        )[0]
        dt = max(1e-4, time.monotonic() - t_step)
        step_times.append(dt)
        log(f"| {idx + 1}/{len(timesteps)} - {dt:.2f}s/it")

    sampling_seconds = time.monotonic() - t_sample
    log("sampling completed")

    # Free transformer and conditioning tensors + flush device cache BEFORE VAE decode
    # (prevents OOM on fragmented allocators; coordinator decision).
    final_latents = latents[:, :, :, :, :num_channels].permute(0, 4, 1, 2, 3).reshape(
        1, num_channels, latent_h, latent_w
    ).to(vae.dtype) / float(vae.config.scaling_factor)
    del transformer, latents, prompt_qwen, prompt_clip, neg_qwen, neg_clip
    gc.collect()
    _flush_cache(device, "before_vae_decode", on_empty_cache)

    try:
        decoded = vae.decode(final_latents).sample
    except RuntimeError as error:
        if _is_oom(error) and not vae_tiling:
            log("VAE decode ran out of memory; enabling VAE tiling and retrying.")
            _flush_cache(device, "vae_decode_oom_retry", on_empty_cache)
            vae.enable_tiling()
            decoded = vae.decode(final_latents).sample
        else:
            raise

    out_image = _postprocess_vae_image(decoded)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    out_image.save(output_path, format="PNG")
    out_image.close()
    del decoded, final_latents, vae
    log("decode_first_stage completed")

    return {
        "total_seconds": time.monotonic() - started,
        "phase1_seconds": phase1_seconds,
        "phase2_load_seconds": phase2_load_seconds,
        "sampling_seconds": sampling_seconds,
        "median_step_seconds": float(np.median(step_times)) if step_times else 0.0,
        "used_flash_attention": flash_enabled and _rocm_flash_available(torch_device),
    }
