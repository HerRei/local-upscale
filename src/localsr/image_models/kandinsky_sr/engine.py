"""Kandinsky ImageSR 2.0 for LocalSR: loading the pinned bundle and running its one-step tiles.

The pipeline follows kandinsky-image-sr 1.1.1 (``pipeline.py``, MIT): the FLUX VAE encodes a
bicubically enlarged 1024 px tile, the baked transformer predicts the flow at the timestep
the creativity level names, one Euler step corrects the latent and the VAE decodes it.
Overlapping tiles are blended with boundary-aware Hanning windows.

What LocalSR changes (NOTICE.md): the bundle is read from the verified local files only, with
the configurations of the pinned release built in; it runs on Apple GPUs and the CPU as well as
CUDA and ROCm, in BF16 or FP16; the Q8_0 GGUF transformer is read without the upstream runtime
or Diffusers' GGUF loader; finished rows leave the blend as soon as no later tile reaches them,
so a large output never sits in memory whole; and every tile reports and may be cancelled.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import torch
import torch.nn as nn
import torch.nn.functional as F

from localsr.core.triton_runtime import log_cuda_path

from .tiling import edge_window, pad_to_min_tile, tile_positions
from .transformer import (
    KandinskyImageSRBakedTransformer,
    TransformerConfig,
    baked_timestep_index,
    keeps_fp32,
)

# One transformer serves native-resolution enhancement (x1) and x2/x4 upscaling.
UPSCALE_FACTORS: tuple[int, ...] = (1, 2, 4)
# Output tiles of the baked latent size (128) times the VAE's 8.
TILE_SIZE = 1024
OVERLAP = 0.25
MLX_UPSCALE_OVERLAP = 0.125
CREATIVITY_LEVELS = 9
DEFAULT_CREATIVITY = 4
# kandinsky-image-sr 1.1.1 pipeline.py: the calibrated one-step timestep of each creativity
# level per factor; level 4 is the release default (model_index.json one_step_t_by_factor).
CREATIVITY_TIMESTEPS: dict[int, tuple[float, ...]] = {
    1: (0.005, 0.015, 0.025, 0.035, 0.05, 0.07, 0.086, 0.10, 0.118),
    2: (0.07, 0.086, 0.118, 0.134, 0.15, 0.18, 0.21, 0.27, 0.30),
    4: (0.17, 0.1885, 0.207, 0.2255, 0.244, 0.278, 0.312, 0.346, 0.38),
}
# vae/config.json of the pinned release: the FLUX.1-schnell AutoencoderKL.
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
GGUF_ARCHITECTURE = "kandinsky-imagesr"
logger = logging.getLogger(__name__)
# Q8_0: 32 weights share one FP16 scale; a block is the scale and 32 signed bytes.
Q8_BLOCK = 32
Q8_BLOCK_BYTES = 2 + Q8_BLOCK

COMPUTE_DTYPES: dict[str, torch.dtype] = {
    "bf16": torch.bfloat16,
    "fp16": torch.float16,
    "fp32": torch.float32,
}


def factor_for(kind: str, output_scale: int | None) -> int:
    """The model's factor for a stage: x1 at the same size, else the smallest of x2 and x4
    that reaches the requested scale (a larger output is resized down when it is saved)."""
    if kind == "restore":
        return 1
    scale = 4 if output_scale is None else int(output_scale)
    if scale < 1 or scale > max(UPSCALE_FACTORS):
        raise ValueError(
            f"Kandinsky ImageSR upscales up to {max(UPSCALE_FACTORS)}x; {scale}x was asked."
        )
    if scale == 1:
        return 1
    return 2 if scale <= 2 else 4


def timestep_for(factor: int, creativity: int) -> float:
    """The calibrated one-step timestep of ``creativity`` (0 to 8) at ``factor``."""
    if isinstance(creativity, bool) or not isinstance(creativity, int):
        raise ValueError(f"creativity must be an integer from 0 to 8, got {creativity!r}")
    if not 0 <= creativity < CREATIVITY_LEVELS:
        raise ValueError(f"creativity must be an integer from 0 to 8, got {creativity!r}")
    values = CREATIVITY_TIMESTEPS.get(factor)
    if values is None:
        raise ValueError(f"Kandinsky ImageSR runs at x1, x2 or x4, not x{factor}.")
    return values[creativity]


@dataclass(frozen=True)
class TilePlan:
    """Where the tiles of one image go, in input (low-resolution) and output pixels."""

    factor: int
    lq_tile: int
    tops: tuple[int, ...]
    lefts: tuple[int, ...]
    padded_height: int
    padded_width: int
    height: int
    width: int

    @property
    def count(self) -> int:
        return len(self.tops) * len(self.lefts)

    @property
    def output_height(self) -> int:
        return self.height * self.factor

    @property
    def output_width(self) -> int:
        return self.width * self.factor


def plan_tiles(
    height: int,
    width: int,
    factor: int,
    *,
    tile_size: int = TILE_SIZE,
    overlap: float = OVERLAP,
    reduce_overlap: bool = False,
) -> TilePlan:
    """Plan output tiles, with a wider upscale stride where it removes a tile."""
    if factor not in UPSCALE_FACTORS:
        raise ValueError(f"Kandinsky ImageSR runs at x1, x2 or x4, not x{factor}.")
    if height < 1 or width < 1:
        raise ValueError("The image is empty.")
    lq_tile = tile_size // factor
    stride = max(1, int(lq_tile * (1.0 - overlap)))
    reduced_stride = stride
    if reduce_overlap and factor > 1:
        reduced_stride = max(1, int(lq_tile * (1.0 - MLX_UPSCALE_OVERLAP)))

    def starts(length: int) -> tuple[int, ...]:
        positions = tile_positions(length, lq_tile, stride)
        if reduced_stride > stride:
            fewer = tile_positions(length, lq_tile, reduced_stride)
            if len(fewer) < len(positions):
                positions = fewer
        return tuple(positions)

    padded_height, padded_width = max(height, lq_tile), max(width, lq_tile)
    return TilePlan(
        factor=factor,
        lq_tile=lq_tile,
        tops=starts(padded_height),
        lefts=starts(padded_width),
        padded_height=padded_height,
        padded_width=padded_width,
        height=height,
        width=width,
    )


class Q8Linear(nn.Module):
    """A linear layer whose weight stays in GGUF Q8_0 blocks and is expanded per call."""

    # LowMemoryPlan.direct_q8 (lowmem.py): expand straight into the compute dtype. The FP32
    # product of an int8 value and an FP16 scale is exact either way and rounded once, so the
    # weight is the same; only the two FP32 copies of the whole layer are gone.
    direct = False
    # Tokens per matrix product when set (Flash in FP16 on ROCm, flash.py): the same rows, in
    # pieces.
    token_chunk: int | None = None

    def __init__(self, in_features: int, out_features: int, compute_dtype: torch.dtype) -> None:
        super().__init__()
        if in_features % Q8_BLOCK:
            raise ValueError(f"Q8_0 rows must be a multiple of {Q8_BLOCK} values")
        self.in_features = in_features
        self.out_features = out_features
        self.compute_dtype = compute_dtype
        self.register_buffer(
            "qweight", torch.empty(out_features, in_features, dtype=torch.int8, device="meta")
        )
        self.register_buffer(
            "scales",
            torch.empty(out_features, in_features // Q8_BLOCK, dtype=torch.float16, device="meta"),
        )
        self.register_parameter("bias", None)

    def weight(self) -> torch.Tensor:
        if self.direct:
            out = torch.empty(
                (self.out_features, self.in_features),
                dtype=self.compute_dtype,
                device=self.qweight.device,
            )
            torch.mul(
                self.qweight.view(self.out_features, -1, Q8_BLOCK),
                self.scales.to(torch.float32).unsqueeze(-1),
                out=out.view(self.out_features, -1, Q8_BLOCK),
            )
            return out
        blocks = self.qweight.view(self.out_features, -1, Q8_BLOCK).to(torch.float32)
        scales = self.scales.to(torch.float32).unsqueeze(-1)
        return (blocks * scales).view(self.out_features, self.in_features).to(self.compute_dtype)

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        weight = self.weight()
        bias = None if self.bias is None else self.bias.to(weight.dtype)
        x = x.to(weight.dtype)
        chunk = self.token_chunk
        if chunk is None or x.dim() < 2 or x.shape[-2] <= chunk:
            return F.linear(x, weight, bias)
        return torch.cat([F.linear(part, weight, bias) for part in x.split(chunk, dim=-2)], -2)


def q8_blocks_to_tensors(raw: Any, out_features: int, in_features: int):
    """Split GGUF Q8_0 rows (uint8, ``out_features`` x blocks*34) into int8 and FP16 scales."""
    import numpy as np

    data = np.asarray(raw, dtype=np.uint8)
    blocks_per_row = in_features // Q8_BLOCK
    if data.size != out_features * blocks_per_row * Q8_BLOCK_BYTES:
        raise ValueError("The Q8_0 tensor does not match the transformer layer it fills.")
    blocks = data.reshape(out_features * blocks_per_row, Q8_BLOCK_BYTES)
    scales = np.ascontiguousarray(blocks[:, :2]).view(np.float16).reshape(out_features, -1)
    values = np.ascontiguousarray(blocks[:, 2:]).view(np.int8).reshape(out_features, in_features)
    return torch.from_numpy(values.copy()), torch.from_numpy(scales.copy())


def _assign(
    model: nn.Module, name: str, tensor: torch.Tensor, *, dtype: torch.dtype | None = None
) -> None:
    if dtype is not None and tensor.dtype != dtype:
        tensor = tensor.to(dtype=dtype)
    owner_name, _, attribute = name.rpartition(".")
    owner = model.get_submodule(owner_name) if owner_name else model
    if attribute in owner._parameters:
        owner._parameters[attribute] = nn.Parameter(tensor, requires_grad=False)
    elif attribute in owner._buffers:
        owner._buffers[attribute] = tensor
    else:
        raise ValueError(f"The transformer has no tensor {name!r}.")


def _expected_shapes(model: nn.Module) -> dict[str, tuple[int, ...]]:
    return {name: tuple(tensor.shape) for name, tensor in model.state_dict().items()}


def _finish_transformer(
    model: KandinskyImageSRBakedTransformer, loaded: set[str], device: torch.device
) -> KandinskyImageSRBakedTransformer:
    missing = [
        name
        for name, tensor in model.state_dict().items()
        if name not in loaded and tensor.device.type == "meta"
    ]
    if missing:
        raise ValueError(f"The transformer file lacks {len(missing)} tensors, e.g. {missing[0]}.")
    if isinstance(model, KandinskyImageSRBakedTransformer):
        from diffusers.models.transformers.transformer_kandinsky import Kandinsky5RoPE3D

        # RoPE keeps its angles in buffers that are not saved; build them where the model runs.
        model.visual_rope_embeddings = Kandinsky5RoPE3D(model.config.axes_dims).to(device)
    return model.requires_grad_(False).eval()


def _empty_transformer(config) -> KandinskyImageSRBakedTransformer:
    from .flash import FlashConfig, KandinskyImageSRFlashTransformer

    with torch.device("meta"):
        if isinstance(config, FlashConfig):
            return KandinskyImageSRFlashTransformer(config)
        return KandinskyImageSRBakedTransformer(config)


def _stored_dtype(name: str, compute_dtype: torch.dtype) -> torch.dtype:
    return torch.float32 if keeps_fp32(name) or name == "bridge_bias" else compute_dtype


def load_safetensors_transformer(
    path: str | Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    config: TransformerConfig | None = None,
    cancel_event: threading.Event | None = None,
) -> KandinskyImageSRBakedTransformer:
    """The BF16 release transformer, streamed via pread into one reused host buffer and
    materialised on ``device`` with explicit ``dtype=`` per tensor. ``config`` may be a
    ``flash.FlashConfig`` for the Flash release."""
    from .safetensors_pread import iter_safetensors_pread, read_safetensors_header

    model = _empty_transformer(config or TransformerConfig())
    expected = _expected_shapes(model)
    entries = read_safetensors_header(path)
    unknown = sorted({entry.name for entry in entries} - set(expected))
    if unknown:
        raise ValueError(f"The transformer file has an unknown tensor {unknown[0]!r}.")
    for entry in entries:
        if entry.shape != expected[entry.name]:
            raise ValueError(f"The transformer tensor {entry.name!r} has the wrong shape.")

    loaded: set[str] = set()
    try:
        for name, tensor in iter_safetensors_pread(path, cancel_event=cancel_event):
            target_dtype = _stored_dtype(name, compute_dtype)
            if device.type == "cpu":
                materialised = tensor.to(device=device, dtype=target_dtype, copy=True)
            else:
                moved = tensor.to(device=device)
                materialised = (
                    moved if moved.dtype == target_dtype else moved.to(dtype=target_dtype)
                )
                del moved
            _assign(model, name, materialised, dtype=target_dtype)
            del tensor, materialised
            loaded.add(name)
    except InterruptedError as error:
        raise InterruptedError("Cancelled while loading Kandinsky ImageSR.") from error
    return _finish_transformer(model, loaded, device)


def load_gguf_transformer(
    path: str | Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    config: TransformerConfig | None = None,
    cancel_event: threading.Event | None = None,
    mapped: bool = False,
) -> KandinskyImageSRBakedTransformer:
    """The Q8_0 GGUF transformer: linear weights stay in Q8_0 blocks on ``device``.

    ``mapped`` (CPU only; for block streaming, lowmem.py): the Q8_0 layers keep views of the
    memory-mapped file instead of copies."""
    import gguf

    if mapped and device.type != "cpu":
        raise ValueError("Memory-mapped Q8 weights stay in host memory.")
    reader = gguf.GGUFReader(str(path))
    architecture = reader.get_field("general.architecture")
    if architecture is None or architecture.contents() != GGUF_ARCHITECTURE:
        raise ValueError(f"{Path(path).name} is not a Kandinsky ImageSR GGUF file.")
    model = _empty_transformer(config or TransformerConfig())
    expected = _expected_shapes(model)
    loaded: set[str] = set()
    q8 = gguf.GGMLQuantizationType.Q8_0
    plain = {gguf.GGMLQuantizationType.F16, gguf.GGMLQuantizationType.F32}
    for entry in reader.tensors:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled while loading Kandinsky ImageSR.")
        name = str(entry.name)
        if name not in expected:
            raise ValueError(f"The GGUF file has an unknown tensor {name!r}.")
        if entry.tensor_type == q8:
            owner_name, _, attribute = name.rpartition(".")
            original = model.get_submodule(owner_name)
            if attribute != "weight" or not isinstance(original, nn.Linear):
                raise ValueError(f"The GGUF tensor {name!r} is not a linear layer's weight.")
            if mapped:
                import warnings

                from .lowmem import MappedQ8Linear

                with warnings.catch_warnings():  # read-only pages: nothing ever writes to them
                    warnings.simplefilter("ignore", UserWarning)
                    raw = torch.from_numpy(entry.data)
                layer = MappedQ8Linear(
                    original.in_features, original.out_features, compute_dtype, raw
                )
            else:
                layer = Q8Linear(original.in_features, original.out_features, compute_dtype)
                values, scales = q8_blocks_to_tensors(
                    entry.data, original.out_features, original.in_features
                )
                layer.qweight = values.to(device)
                layer.scales = scales.to(device)
            parent_name, _, child = owner_name.rpartition(".")
            parent = model.get_submodule(parent_name) if parent_name else model
            setattr(parent, child, layer)
            # The layer keeps a bias read before its weight; a later one replaces the placeholder.
            layer.bias = original.bias
            loaded.update({name, f"{owner_name}.qweight", f"{owner_name}.scales"})
            continue
        if entry.tensor_type not in plain:
            raise ValueError(f"The GGUF tensor {name!r} uses an unsupported type.")
        tensor = torch.from_numpy(entry.data.copy())
        if tuple(tensor.shape) != expected[name]:
            raise ValueError(f"The GGUF tensor {name!r} has the wrong shape.")
        _assign(model, name, tensor.to(device=device, dtype=_stored_dtype(name, compute_dtype)))
        loaded.add(name)
    return _finish_transformer(model, loaded, device)


def load_int8_convrot_transformer(
    path: str | Path,
    device: torch.device,
    compute_dtype: torch.dtype,
    *,
    config: TransformerConfig | None = None,
    cancel_event: threading.Event | None = None,
) -> KandinskyImageSRBakedTransformer:
    """The official INT8 ConvRot transformer (int8_convrot.py): its tagged linear layers keep
    int8 codes and row scales on ``device``; every other tensor loads as the BF16 release's."""
    from .int8_convrot import (
        QUANT_SUFFIX,
        Int8ConvRotLinear,
        config_matches,
        read_layer_tag,
        read_metadata,
    )
    from .safetensors_pread import iter_safetensors_pread, read_safetensors_header

    config = config or TransformerConfig()
    expected_config = {
        "model_dim": config.model_dim,
        "ff_dim": config.ff_dim,
        "num_visual_blocks": config.num_visual_blocks,
        "axes_dims": list(config.axes_dims),
        "patch_size": list(config.patch_size),
        "baked_timesteps": list(config.baked_timesteps),
        "baked_latent_size": config.baked_latent_size,
    }
    if not config_matches(read_metadata(path), expected_config):
        raise ValueError(f"{Path(path).name} is not a Kandinsky ImageSR 2.0 INT8 ConvRot file.")
    model = _empty_transformer(config)
    expected = _expected_shapes(model)
    entries = {entry.name: entry for entry in read_safetensors_header(path)}
    tags = {name[: -len(QUANT_SUFFIX)] for name in entries if name.endswith(QUANT_SUFFIX)}
    if not tags:
        raise ValueError(f"{Path(path).name} has no INT8 ConvRot layers.")
    groups: dict[str, int] = {}
    for name, raw in iter_safetensors_pread(
        path, names={f"{layer}{QUANT_SUFFIX}" for layer in tags}, cancel_event=cancel_event
    ):
        layer = name[: -len(QUANT_SUFFIX)]
        groups[layer] = read_layer_tag(raw.clone(), layer)
    modules = dict(model.named_modules())
    for layer in sorted(tags):
        original = modules.get(layer)
        weight = entries.get(f"{layer}.weight")
        scale = entries.get(f"{layer}.weight_scale")
        if (
            not isinstance(original, nn.Linear)
            or weight is None
            or weight.dtype != torch.int8
            or weight.shape != (original.out_features, original.in_features)
            or scale is None
            or scale.dtype != torch.float32
            or scale.shape not in ((original.out_features,), (original.out_features, 1))
        ):
            raise ValueError(f"The INT8 layer {layer!r} does not match the transformer.")
        replacement = Int8ConvRotLinear(original.in_features, original.out_features, groups[layer])
        parent_name, _, child = layer.rpartition(".")
        setattr(model.get_submodule(parent_name) if parent_name else model, child, replacement)
    quantized_names = {
        f"{layer}{suffix}"
        for layer in tags
        for suffix in (QUANT_SUFFIX, ".weight", ".weight_scale")
    }
    for name, entry in entries.items():
        if name in quantized_names:
            continue
        if name not in expected:
            raise ValueError(f"The transformer file has an unknown tensor {name!r}.")
        if entry.shape != expected[name]:
            raise ValueError(f"The transformer tensor {name!r} has the wrong shape.")

    loaded: set[str] = set()
    try:
        for name, tensor in iter_safetensors_pread(
            path,
            names=set(entries) - {f"{layer}{QUANT_SUFFIX}" for layer in tags},
            cancel_event=cancel_event,
        ):
            owner, _, attribute = name.rpartition(".")
            if owner in tags and attribute == "weight":
                model.get_submodule(owner).qweight = tensor.to(device=device, copy=True)
                loaded.add(f"{owner}.qweight")
            elif owner in tags and attribute == "weight_scale":
                scale = tensor.reshape(-1).to(device=device, copy=True)
                if not bool(((scale > 0) & torch.isfinite(scale)).all()):
                    raise ValueError(f"The INT8 layer {owner!r} has invalid scales.")
                model.get_submodule(owner).weight_scale = scale
                loaded.add(name)
            else:
                target_dtype = _stored_dtype(name, compute_dtype)
                _assign(model, name, tensor.to(device=device, dtype=target_dtype, copy=True))
                loaded.add(name)
            del tensor
    except InterruptedError as error:
        raise InterruptedError("Cancelled while loading Kandinsky ImageSR.") from error
    return _finish_transformer(model, loaded, device)


# The VAE's own tiles after a whole 1024 px tile ran out of memory (`KandinskyImageSR._vae_pass`).
VAE_TILE = 512
# Queries per chunk of the VAE's mid-block attention: a 1024 px tile is 16384 latent positions,
# whose whole score matrix would be 16384 x 16384.
VAE_ATTENTION_CHUNK = 4096


class ChunkedVAEAttention:
    """Diffusers' ``AttnProcessor2_0`` for the VAE's attention (no mask, no text), with the
    queries taken in chunks: each row of the softmax is the same, the score matrix is never
    whole in memory."""

    def __init__(self, chunk: int = VAE_ATTENTION_CHUNK) -> None:
        self.chunk = chunk

    def __call__(
        self,
        attn,
        hidden_states,
        encoder_hidden_states=None,
        attention_mask=None,
        temb=None,
        *args,
        **kwargs,
    ):  # noqa: E501
        if encoder_hidden_states is not None or attention_mask is not None:
            raise ValueError("The VAE attention takes no text and no mask.")
        residual = hidden_states
        if attn.spatial_norm is not None:
            hidden_states = attn.spatial_norm(hidden_states, temb)
        input_ndim = hidden_states.ndim
        if input_ndim == 4:
            batch_size, channel, height, width = hidden_states.shape
            hidden_states = hidden_states.view(batch_size, channel, height * width).transpose(1, 2)
        batch_size = hidden_states.shape[0]
        if attn.group_norm is not None:
            hidden_states = attn.group_norm(hidden_states.transpose(1, 2)).transpose(1, 2)
        query = attn.to_q(hidden_states)
        key = attn.to_k(hidden_states)
        value = attn.to_v(hidden_states)
        head_dim = key.shape[-1] // attn.heads
        query = query.view(batch_size, -1, attn.heads, head_dim).transpose(1, 2)
        key = key.view(batch_size, -1, attn.heads, head_dim).transpose(1, 2)
        value = value.view(batch_size, -1, attn.heads, head_dim).transpose(1, 2)
        if attn.norm_q is not None:
            query = attn.norm_q(query)
        if attn.norm_k is not None:
            key = attn.norm_k(key)
        hidden_states = torch.cat(
            [
                F.scaled_dot_product_attention(part, key, value, dropout_p=0.0, is_causal=False)
                for part in query.split(self.chunk, dim=2)
            ],
            dim=2,
        )
        hidden_states = hidden_states.transpose(1, 2).reshape(batch_size, -1, attn.heads * head_dim)
        hidden_states = hidden_states.to(query.dtype)
        hidden_states = attn.to_out[0](hidden_states)
        hidden_states = attn.to_out[1](hidden_states)
        if input_ndim == 4:
            hidden_states = hidden_states.transpose(-1, -2).reshape(
                batch_size, channel, height, width
            )
        if attn.residual_connection:
            hidden_states = hidden_states + residual
        return hidden_states / attn.rescale_output_factor


def chunk_vae_attention(vae: nn.Module, chunk: int = VAE_ATTENTION_CHUNK) -> None:
    """Give every attention of ``vae`` the chunked processor."""
    from diffusers.models.attention_processor import Attention

    for module in vae.modules():
        if isinstance(module, Attention):
            module.set_processor(ChunkedVAEAttention(chunk))


def _fused_group_silu(x: torch.Tensor, norm: nn.GroupNorm, act: nn.Module) -> torch.Tensor:
    if x.device.type == "mps":
        from localsr.core.metal_kernels import metal_group_silu

        out = metal_group_silu(x, norm.weight, norm.bias, norm.num_groups, norm.eps)
        if out is not None:
            return out
    elif x.device.type == "cuda":
        from localsr.core.triton_kernels import triton_group_silu

        out = triton_group_silu(x, norm.weight, norm.bias, norm.num_groups, norm.eps)
        if out is not None:
            return out
    return act(norm(x))


def _make_fused_resnet_forward(original):
    def _forward(self, input_tensor: torch.Tensor, temb=None, *args, **kwargs):
        if temb is not None or args or kwargs or self.training or torch.is_grad_enabled():
            return original(input_tensor, temb, *args, **kwargs)
        hidden_states = _fused_group_silu(input_tensor, self.norm1, self.nonlinearity)
        hidden_states = self.conv1(hidden_states)
        hidden_states = _fused_group_silu(hidden_states, self.norm2, self.nonlinearity)
        hidden_states = self.conv2(self.dropout(hidden_states))
        if self.conv_shortcut is not None:
            input_tensor = self.conv_shortcut(input_tensor)
        out = input_tensor + hidden_states
        if self.output_scale_factor != 1.0:
            out = out / self.output_scale_factor
        return out

    return _forward


def fuse_vae_group_norm_silu(vae: nn.Module) -> int:
    """Fuse ``GroupNorm -> SiLU`` inside FLUX VAE ``ResnetBlock2D`` layers on MPS/Triton.

    Patches only ``ResnetBlock2D.forward`` (leaving ``norm1``/``norm2``/``nonlinearity``
    attributes intact so ``lowmem.py`` strip-aware banded GroupNorm is completely unaffected).
    Returns the number of blocks wrapped.
    """
    import types

    from diffusers.models.resnet import ResnetBlock2D

    wrapped = 0
    for module in vae.modules():
        if not (
            isinstance(module, ResnetBlock2D)
            and module.time_emb_proj is None
            and module.upsample is None
            and module.downsample is None
            and isinstance(module.nonlinearity, nn.SiLU)
            and isinstance(module.norm1, nn.GroupNorm)
            and isinstance(module.norm2, nn.GroupNorm)
        ):
            continue
        if getattr(module, "_localsr_group_silu_fused", False):
            continue
        module.forward = types.MethodType(_make_fused_resnet_forward(module.forward), module)
        module._localsr_group_silu_fused = True
        wrapped += 1
    return wrapped


def load_vae(path: str | Path, device: torch.device, dtype: torch.dtype) -> nn.Module:
    """The FLUX.1-schnell AutoencoderKL of the bundle."""
    import os

    from diffusers.models.autoencoders.autoencoder_kl import AutoencoderKL
    from safetensors.torch import load_file

    if os.environ.get("LOCALSR_META_INIT_LOAD", "1").strip() != "0":
        with torch.device("meta"):
            vae = AutoencoderKL(**VAE_CONFIG)
        vae.load_state_dict(load_file(str(path), device="cpu"), strict=True, assign=True)
    else:
        vae = AutoencoderKL(**VAE_CONFIG)
        vae.load_state_dict(load_file(str(path), device="cpu"), strict=True)
    # The same result as the release's attention, with a quarter of its score matrix at a time:
    # on an M1 Pro this took the peak of a 1024 px tile from 13.3 to 11.5 GB.
    chunk_vae_attention(vae)
    fuse_vae_group_norm_silu(vae)
    return vae.to(device=device, dtype=dtype).requires_grad_(False).eval()


# config.json of madebyollin/taef1 at b1b2d00e9e440cfbf3dedb34266864da86016ceb (MIT): the tiny
# autoencoder with FLUX.1's latent API, which kandinsky-image-sr 1.2.0 offers as `use_taef1`.
TAEF1_CONFIG: dict[str, Any] = {
    "act_fn": "relu",
    "decoder_block_out_channels": (64, 64, 64, 64),
    "encoder_block_out_channels": (64, 64, 64, 64),
    "force_upcast": False,
    "in_channels": 3,
    "latent_channels": 16,
    "latent_magnitude": 3,
    "latent_shift": 0.5,
    "num_decoder_blocks": (3, 3, 3, 1),
    "num_encoder_blocks": (1, 3, 3, 3),
    "out_channels": 3,
    "scaling_factor": 1.0,
    "shift_factor": 0.0,
    "upsample_fn": "nearest",
    "upsampling_scaling_factor": 2,
}
# pipeline.py `_encode`/`_decode`: TAEF1 works in FLUX's (z - shift) * scale, the pipeline in
# z * scale (it never applies the VAE's shift), so the two differ by shift * scale.
TAEF1_LATENT_OFFSET = float(VAE_CONFIG["shift_factor"]) * float(VAE_CONFIG["scaling_factor"])


def load_taef1(path: str | Path, device: torch.device, dtype: torch.dtype) -> nn.Module:
    """The optional TAEF1 autoencoder (a separate, pinned download)."""
    from diffusers import AutoencoderTiny
    from safetensors.torch import load_file

    with torch.device("meta"):
        tiny = AutoencoderTiny(**TAEF1_CONFIG)
    tiny.load_state_dict(load_file(str(path), device="cpu"), strict=True, assign=True)
    return tiny.to(device=device, dtype=dtype).requires_grad_(False).eval()


def _release_cached(device: torch.device) -> None:
    """Hand the allocator's cached blocks back between tile phases so the VAE's and the
    transformer's peaks do not stack (MPS keeps freed blocks, and ROCm AOTriton flash
    attention retains 1-2 GiB of reserved-but-unused VRAM before VAE decode)."""
    if device.type == "mps":
        torch.mps.empty_cache()
    elif device.type == "cuda" and torch.cuda.is_available():
        if device.index is None:
            torch.cuda.empty_cache()
        else:
            with torch.cuda.device(device.index):
                torch.cuda.empty_cache()


def _flash_sdpa_enabled() -> bool:
    return bool(
        torch.backends.cuda.flash_sdp_enabled() or torch.backends.cuda.mem_efficient_sdp_enabled()
    )


def _sdpa_math_only():
    from torch.nn.attention import SDPBackend, sdpa_kernel

    return sdpa_kernel(SDPBackend.MATH)


def _is_out_of_memory(error: BaseException) -> bool:
    from localsr.core.memory_errors import is_out_of_memory

    return is_out_of_memory(error)


def _autocast(device: torch.device, dtype: torch.dtype):
    if dtype in (torch.float16, torch.bfloat16):
        return torch.autocast(device_type=device.type, dtype=dtype)
    return torch.autocast(device_type=device.type, enabled=False)


@dataclass(frozen=True)
class FinishedRows:
    """Output rows no later tile changes: ``pixels`` is (3, rows, width) float in 0..1."""

    top: int
    pixels: torch.Tensor


@dataclass(frozen=True)
class TileDone:
    """One finished tile, in output pixels of the unpadded image."""

    index: int
    total: int
    x: int
    y: int
    width: int
    height: int
    pixels: torch.Tensor


class _RowBlend:
    """Weighted tiles of one tile row and the overlap below it; rows above a new tile row are
    final and leave as FinishedRows."""

    def __init__(self, width: int, tile: int) -> None:
        self.top = 0
        self.tile = tile
        self.sum = torch.zeros(3, tile, width, dtype=torch.float32)
        self.weight = torch.zeros(1, tile, width, dtype=torch.float32)

    def add(self, top: int, left: int, pixels: torch.Tensor, window: torch.Tensor) -> None:
        rows = slice(top - self.top, top - self.top + self.tile)
        columns = slice(left, left + self.tile)
        self.sum[:, rows, columns] += pixels * window
        self.weight[:, rows, columns] += window

    def finish(self, until: int) -> torch.Tensor:
        """Normalise and hand over the rows above ``until``; keep the rest for the next row."""
        count = min(until, self.top + self.tile) - self.top
        done = self.sum[:, :count] / self.weight[:, :count].clamp_min(1e-6)
        self.sum = torch.cat([self.sum[:, count:], torch.zeros_like(self.sum[:, :count])], 1)
        self.weight = torch.cat(
            [self.weight[:, count:], torch.zeros_like(self.weight[:, :count])], 1
        )
        self.top += count
        return done


class KandinskyImageSR(nn.Module):
    """A loaded bundle on one device: ``run`` super-resolves one picture. A module, so the
    engine's model cache can release it and move its weights like any checkpoint's."""

    def __init__(
        self,
        transformer: nn.Module,
        vae: nn.Module,
        device: torch.device,
        compute_dtype: torch.dtype,
        vae_dtype: torch.dtype,
        *,
        scaling_factor: float = float(VAE_CONFIG["scaling_factor"]),
        tile_size: int = TILE_SIZE,
    ) -> None:
        super().__init__()
        self.transformer = transformer
        self.vae = vae
        self.device = device
        self.compute_dtype = compute_dtype
        self.vae_dtype = vae_dtype
        # The dtype the FLUX decoder takes: vae_dtype unless a pipeline lowers it (Flash in FP16
        # with an FP32 encoder, flash.py).
        self.decode_dtype = vae_dtype
        self.scaling_factor = scaling_factor
        self.tile_size = tile_size
        # Set once a whole-tile VAE pass ran out of memory: the VAE then works in its own tiles.
        self.vae_tiled = False
        self.vae_tile_size = VAE_TILE
        # Move the VAE to CPU outside encode/decode so it does not stack with DiT memory.
        self.stage_vae = False
        # The memory savers in use (lowmem.LowMemoryPlan); None is the resident pipeline.
        self.low_memory = None
        self.uses_mlx = False
        self._torch_fallback: Callable[[KandinskyImageSR], None] | None = None
        # Set after a flash/mem-efficient SDPA kernel failure so the rest of the job stays on math.
        self.force_math_sdpa = False
        self._sdpa_kernel_logged = False
        self._compiled_mode: str | None = None
        # TAEF1 (load_taef1) in place of the FLUX VAE's decoder, and its encoder too when
        # `fast_encode`; None keeps the FLUX VAE for both.
        self.fast_autoencoder: nn.Module | None = None
        self.fast_encode = False

    def use_fast_autoencoder(self, tiny: nn.Module | None, *, encode: bool = True) -> None:
        """pipeline.use_taef1: decode (and with ``encode`` also encode) with TAEF1. Faster
        and lossy; ``None`` goes back to the FLUX VAE."""
        self.fast_autoencoder = tiny
        self.fast_encode = bool(encode) and tiny is not None

    @contextmanager
    def _vae_on_device(self):
        if not self.stage_vae or self.device.type == "cpu":
            yield
            return
        self.vae.to(self.device)
        try:
            yield
        finally:
            self.vae.to("cpu")
            _release_cached(self.device)

    def _encode(self, pixels: torch.Tensor) -> torch.Tensor:
        if self.fast_autoencoder is not None and self.fast_encode:
            tiny = self.fast_autoencoder
            vae_input = (pixels * 2.0 - 1.0).to(device=self.device, dtype=self.vae_dtype)
            return tiny.encode(vae_input).latents.float() + TAEF1_LATENT_OFFSET
        with self._vae_on_device():
            vae_input = (pixels * 2.0 - 1.0).to(device=self.device, dtype=self.vae_dtype)
            encoded = self.vae.encode(vae_input)
            latent_dist = encoded.latent_dist if hasattr(encoded, "latent_dist") else encoded[0]
            return latent_dist.mode().float() * self.scaling_factor

    def _decode(self, latents: torch.Tensor) -> torch.Tensor:
        if self.fast_autoencoder is not None:
            scaled = (latents - TAEF1_LATENT_OFFSET).to(dtype=self.vae_dtype)
            with _autocast(self.device, self.vae_dtype):
                decoded = self.fast_autoencoder.decode(scaled).sample
            return self._finish_decode(decoded)
        with self._vae_on_device():
            scaled = (latents / self.scaling_factor).to(dtype=self.decode_dtype)
            with _autocast(self.device, self.vae_dtype):
                decoded = self.vae.decode(scaled)
            if hasattr(decoded, "sample"):
                decoded = decoded.sample
            elif isinstance(decoded, tuple):
                decoded = decoded[0]
            return self._finish_decode(decoded)

    @staticmethod
    def _finish_decode(decoded: torch.Tensor) -> torch.Tensor:
        raw = decoded.float()
        if not bool(torch.isfinite(raw).all().item()):
            raise RuntimeError(
                "Kandinsky ImageSR produced non-finite output (NaN or Inf), "
                "likely due to numerical overflow."
            )
        return (raw.clamp(-1.0, 1.0) + 1.0) * 0.5

    def _vae_pass(self, work: Callable[[], torch.Tensor]) -> torch.Tensor:
        """A VAE encode or decode of a whole tile; one that runs out of memory is done again
        in the VAE's own 512 px tiles (Diffusers' tiling, blended over a quarter), which needs
        about half the memory and changes the result slightly, and stays so for this run."""
        try:
            return work()
        except RuntimeError as error:
            if self.vae_tiled or not _is_out_of_memory(error):
                raise
        _release_cached(self.device)
        self.vae.enable_tiling()
        self.vae.tile_sample_min_size = self.vae_tile_size
        self.vae.tile_latent_min_size = self.vae_tile_size // 8
        self.vae_tiled = True
        return work()

    def _predict(self, latent: torch.Tensor, index: torch.Tensor) -> torch.Tensor:
        with _autocast(self.device, self.compute_dtype):
            if self.transformer is not None:
                try:
                    return self.transformer(latent, index)
                except (RuntimeError, ValueError, OSError) as error:
                    if self._torch_fallback is None:
                        raise
                    logger.warning("Kandinsky ImageSR switched from MLX to PyTorch MPS: %s", error)
                # Release the failed graph and MLX weights before allocating the Torch model.
                self.transformer = None
                try:
                    from mlx import core as mx

                    mx.clear_cache()
                except ImportError:
                    pass
            assert self._torch_fallback is not None
            self._torch_fallback(self)
            self.uses_mlx = False
            self._torch_fallback = None
            return self.transformer(latent, index)

    def sdpa_kernel_name(self) -> str:
        """Human-readable label of the attention kernel currently active for this pipeline."""
        from localsr.core.rocm_env import rocm_sdpa_kernel_name

        return rocm_sdpa_kernel_name(
            self.device.type,
            getattr(self.device, "index", None),
            force_math=self.force_math_sdpa,
            uses_mlx=self.uses_mlx,
            torch_module=torch,
        )

    def _log_sdpa_kernel_once(self) -> None:
        if self._sdpa_kernel_logged:
            return
        self._sdpa_kernel_logged = True
        logger.info("Kandinsky ImageSR attention kernel: %s", self.sdpa_kernel_name())

    def _run_tile(self, pixels: torch.Tensor, timestep: float, index: torch.Tensor):
        lq = self._vae_pass(lambda: self._encode(pixels))
        _release_cached(self.device)
        latent = lq.permute(0, 2, 3, 1).unsqueeze(1)
        prediction = self._predict(latent.to(dtype=self.compute_dtype), index)
        prediction = prediction.squeeze(1).permute(0, 3, 1, 2).float()
        corrected = lq - timestep * prediction
        del prediction, latent
        _release_cached(self.device)
        decoded = self._vae_pass(lambda: self._decode(corrected))
        _release_cached(self.device)
        return decoded

    def infer_tile(self, pixels: torch.Tensor, timestep: float, index: torch.Tensor):
        """One output tile from ``pixels`` (1, 3, tile, tile) on the CPU, at ``timestep``."""
        self._log_sdpa_kernel_once()
        if self.force_math_sdpa:
            with _sdpa_math_only():
                return self._run_tile(pixels, timestep, index)
        try:
            return self._run_tile(pixels, timestep, index)
        except (RuntimeError, NotImplementedError) as error:
            if self.uses_mlx or _is_out_of_memory(error) or not _flash_sdpa_enabled():
                raise
            _release_cached(self.device)
            with _sdpa_math_only():
                result = self._run_tile(pixels, timestep, index)
            self.force_math_sdpa = True
            logger.warning(
                "Kandinsky ImageSR attention kernel failed (%s); falling back to math SDPA for the rest of the job.",
                error,
            )
            return result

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
    ) -> TilePlan:
        """Super-resolve ``image`` (3, H, W) float 0..1 at ``factor`` (1, 2 or 4).

        Finished output rows go to ``rows`` from top to bottom (H*factor rows in all, each
        W*factor wide). A set ``cancel_event`` stops before the next tile with InterruptedError.
        """
        timestep = timestep_for(factor, creativity)
        index_value = (
            self.transformer.timestep_index(timestep)
            if self.transformer is not None
            else baked_timestep_index(TransformerConfig(), timestep)
        )
        index = torch.tensor([index_value], dtype=torch.long, device=self.device)
        picture = image.detach().to("cpu", torch.float32)
        if picture.shape[0] == 1:
            picture = picture.repeat(3, 1, 1)
        picture = picture[:3].clamp(0.0, 1.0)
        height, width = int(picture.shape[1]), int(picture.shape[2])
        plan = plan_tiles(
            height, width, factor, tile_size=self.tile_size, reduce_overlap=self.uses_mlx
        )
        if self._compiled_mode is None and (
            self.low_memory is None or not self.low_memory.stream_blocks
        ):
            maybe_compile_kandinsky_imagesr(self, tile_count=plan.count)
        elif self.device.type == "cuda" and not torch.version.hip:
            log_cuda_path(
                logger,
                "Kandinsky ImageSR CUDA compile: %s (%s)",
                self._compiled_mode or "eager",
                "already compiled" if self._compiled_mode else "streamed transformer blocks",
            )
        padded, _, _ = pad_to_min_tile(picture.unsqueeze(0), plan.lq_tile)
        tile = self.tile_size
        blend = _RowBlend(plan.padded_width * factor, tile)
        windows = {
            (first, last): edge_window(tile, first=first, last=last)
            for first in (False, True)
            for last in (False, True)
        }
        emitted = 0
        output_height, output_width = plan.output_height, plan.output_width

        def hand_over(until: int) -> None:
            nonlocal emitted
            done = blend.finish(until)
            top = blend.top - done.shape[1]
            visible = min(done.shape[1], output_height - top)
            if visible > 0:
                rows(FinishedRows(top=top, pixels=done[:, :visible, :output_width]))
                emitted = top + visible

        done_tiles = 0
        last_row = len(plan.tops) - 1
        last_column = len(plan.lefts) - 1
        for row, top in enumerate(plan.tops):
            top_hr = top * factor
            if top_hr > blend.top:
                hand_over(top_hr)
            window_y = windows[(row == 0, row == last_row)]
            for column, left in enumerate(plan.lefts):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("Cancelled between Kandinsky ImageSR tiles.")
                if tile_started is not None:
                    tile_started(done_tiles, plan.count)
                crop = padded[:, :, top : top + plan.lq_tile, left : left + plan.lq_tile]
                if factor != 1:
                    crop = F.interpolate(
                        crop, size=(tile, tile), mode="bicubic", align_corners=False
                    )
                prediction = self.infer_tile(crop.clamp(0.0, 1.0), timestep, index)[0].cpu()
                from localsr.core.cuda_precision import validate_model_output

                validate_model_output(prediction, source=crop, label="Kandinsky ImageSR")
                left_hr = left * factor
                window = window_y[:, None] * windows[(column == 0, column == last_column)][None]
                blend.add(top_hr, left_hr, prediction, window)
                done_tiles += 1
                if tile_done is not None:
                    x0, y0 = min(left_hr, output_width), min(top_hr, output_height)
                    x1 = min(left_hr + tile, output_width)
                    y1 = min(top_hr + tile, output_height)
                    tile_done(
                        TileDone(
                            index=done_tiles,
                            total=plan.count,
                            x=x0,
                            y=y0,
                            width=x1 - x0,
                            height=y1 - y0,
                            pixels=prediction[:, : y1 - y0, : x1 - x0],
                        )
                    )
        hand_over(blend.top + tile)
        if emitted != output_height:
            raise RuntimeError("Kandinsky ImageSR did not cover the whole picture.")
        return plan


def load_bundle(
    transformer_path: str | Path,
    vae_path: str | Path,
    *,
    quantized: bool,
    device: torch.device,
    compute_dtype: torch.dtype,
    vae_dtype: torch.dtype,
    cancel_event: threading.Event | None = None,
    plan=None,
    flash: bool = False,
) -> KandinskyImageSR:
    """Load a verified bundle: the transformer (BF16 safetensors, Q8_0 GGUF or the INT8 ConvRot
    safetensors of a quantized bundle) and the VAE.

    ``plan`` (lowmem.LowMemoryPlan) turns memory savers on; with block streaming the
    transformer is read into host memory and only its small parts go to ``device``.
    ``flash`` loads the 2B Flash release (flash.py), whose whole photo is one latent."""
    from .int8_convrot import is_int8_convrot_file

    streamed = plan is not None and plan.stream_blocks and device.type != "cpu"
    if streamed and flash:
        raise ValueError("Kandinsky ImageSR Flash keeps its transformer blocks resident.")
    host = torch.device("cpu") if streamed else device
    config = None
    if flash:
        from .flash import FlashConfig

        config = FlashConfig()
    if quantized and is_int8_convrot_file(transformer_path):
        if flash:
            raise ValueError("Kandinsky ImageSR Flash has no INT8 ConvRot transformer.")
        if streamed:
            raise ValueError("The INT8 ConvRot transformer stays resident on the device.")
        transformer = load_int8_convrot_transformer(
            transformer_path, device, compute_dtype, cancel_event=cancel_event
        )
    elif quantized:
        mapped = streamed and plan.mapped
        transformer = load_gguf_transformer(
            transformer_path,
            host,
            compute_dtype,
            config=config,
            cancel_event=cancel_event,
            mapped=mapped,
        )
    else:
        transformer = load_safetensors_transformer(
            transformer_path, host, compute_dtype, config=config, cancel_event=cancel_event
        )
    vae = load_vae(vae_path, device, vae_dtype)
    if flash:
        from .flash import KandinskyImageSRFlash

        pipeline = KandinskyImageSRFlash(transformer, vae, device, compute_dtype, vae_dtype)
    else:
        pipeline = KandinskyImageSR(transformer, vae, device, compute_dtype, vae_dtype)
    if plan is not None and not plan.is_resident:
        from .lowmem import apply_plan

        apply_plan(pipeline, plan)
    elif not flash:
        maybe_compile_kandinsky_imagesr(pipeline)
    return pipeline


KANDINSKY_IMAGESR_COMPILE_ENV = "LOCALSR_KANDINSKY_IMAGESR_COMPILE"
# Flip switch for thresholded CUDA "auto" compile default: enabled after L4 round 5
# (torch 2.15.0+cu132, kit 56dd9b29b) confirmed regional compile +26.6% [25.4, 27.8]
# steady state, +0.04 dB vs ground truth, and 0 peak-memory delta. Still gated by
# torch_compile_supported_for_device (sm_80+, Triton present, not gfx906) and
# off-switches (LOCALSR_KANDINSKY_IMAGESR_COMPILE=0|eager, LOCALSR_DISABLE_COMPILE=1).
KANDINSKY_IMAGESR_CUDA_COMPILE_DEFAULT: bool = True
# Regional block compile cuts L4 cold compile from 86.5 s (137-tile break-even) to
# 10.1 s (16-tile break-even) while keeping the full +26.6% steady-state speedup.
KANDINSKY_IMAGESR_CUDA_COMPILE_MODE: str = "regional"
# Minimum output tiles per job before paying cold compile vs warm Inductor cache reload.
# Measured in L4 round 5 (imagesr-compile-cache, 1024x576 -> 6 tiles): 10.1 s cold /
# 0.647 s saved per tile -> 16 tiles; 2.8 s warm / 0.635 s saved per tile -> 5 tiles.
# Kept as named constants so a Blackwell (RTX PRO 6000) round can tune them easily.
KANDINSKY_IMAGESR_COMPILE_MIN_TILES_COLD: int = 16
KANDINSKY_IMAGESR_COMPILE_MIN_TILES_WARM: int = 5


def should_compile_kandinsky_imagesr(
    tile_count: int | None,
    *,
    cache_warm: bool = False,
    env: Mapping[str, str] | None = None,
    default_enabled: bool = KANDINSKY_IMAGESR_CUDA_COMPILE_DEFAULT,
) -> tuple[str | None, str]:
    """Decide whether Kandinsky ImageSR should compile for a job of ``tile_count`` tiles."""
    target_env = os.environ if env is None else env
    raw = target_env.get(KANDINSKY_IMAGESR_COMPILE_ENV, "").strip().lower()
    if raw in ("0", "false", "no", "off", "eager"):
        return None, "disabled_by_env"
    if raw in ("regional", "default"):
        return raw, "forced_by_env"
    if raw == "":
        if not default_enabled:
            return None, "default_off"
    elif raw != "auto":
        raise ValueError(
            f"{KANDINSKY_IMAGESR_COMPILE_ENV} must be eager, auto, regional, or default, "
            f"got {raw!r}"
        )
    if tile_count is None:
        return None, "deferred_until_tile_plan"
    threshold = (
        KANDINSKY_IMAGESR_COMPILE_MIN_TILES_WARM
        if cache_warm
        else KANDINSKY_IMAGESR_COMPILE_MIN_TILES_COLD
    )
    if tile_count >= threshold:
        return (
            KANDINSKY_IMAGESR_CUDA_COMPILE_MODE,
            f"threshold_met_{'warm' if cache_warm else 'cold'}",
        )
    return None, f"below_threshold_{'warm' if cache_warm else 'cold'}"


def maybe_compile_kandinsky_imagesr(
    pipeline: KandinskyImageSR,
    *,
    tile_count: int | None = None,
    env: Mapping[str, str] | None = None,
    cache_root: Path | None = None,
    default_enabled: bool = KANDINSKY_IMAGESR_CUDA_COMPILE_DEFAULT,
):
    """Optionally compile Kandinsky ImageSR's resident transformer on CUDA sm_80+.

    Controlled by ``LOCALSR_KANDINSKY_IMAGESR_COMPILE`` (defaults to ``"auto"``, which
    applies the cold/warm per-job tile-count thresholds in regional mode; ``"regional"``
    or ``"default"`` force compile; ``"eager"``/``"0"`` disable). Uses
    ``torch_compile_supported_for_device`` (off on ROCm gfx906 and pre-Ampere CUDA) and
    ``safe_compile_module`` with Inductor caches inside LocalSR's app cache directory.
    """
    target_env = os.environ if env is None else env

    def log_path(mode: str | None, reason: str) -> None:
        if tile_count is not None and pipeline.device.type == "cuda" and not torch.version.hip:
            log_cuda_path(
                logger, "Kandinsky ImageSR CUDA compile: %s (%s)", mode or "eager", reason
            )

    # Validate env value eagerly even on CPU so misconfiguration surfaces immediately.
    pre_mode, pre_reason = should_compile_kandinsky_imagesr(
        tile_count, cache_warm=True, env=target_env, default_enabled=default_enabled
    )
    if pre_mode is None:
        log_path(None, pre_reason)
        return None
    if getattr(pipeline, "_compiled_mode", None) is not None:
        return None
    if pipeline.low_memory is not None and pipeline.low_memory.stream_blocks:
        return None

    from localsr.core.triton_runtime import (
        inductor_cache_is_warm,
        safe_compile_module,
        torch_compile_supported_for_device,
    )

    supported, reason, cap = torch_compile_supported_for_device(
        pipeline.device,
        env=target_env,
        torch_module=torch,
        require_nvidia_cuda=True,
    )
    if not supported:
        log_path(None, reason)
        return None
    device_key = f"cuda-{cap.arch or 'unknown'}"
    cache_warm = inductor_cache_is_warm(
        model_key="kandinsky_imagesr_transformer",
        device_key=device_key,
        mode=KANDINSKY_IMAGESR_CUDA_COMPILE_MODE,
        regional=KANDINSKY_IMAGESR_CUDA_COMPILE_MODE == "regional",
        cache_root=cache_root,
        torch_version=str(torch.__version__),
        triton_version=cap.triton_version,
        env=target_env,
    )
    mode, decision = should_compile_kandinsky_imagesr(
        tile_count,
        cache_warm=cache_warm,
        env=target_env,
        default_enabled=default_enabled,
    )
    if mode is None:
        log_path(None, decision)
        return None
    blocks = (
        getattr(pipeline.transformer, "visual_transformer_blocks", None)
        if mode == "regional"
        else None
    )

    def _sample(mod):
        if isinstance(pipeline.transformer, KandinskyImageSRBakedTransformer):
            latent = torch.zeros(
                (1, 1, 128, 128, 16), device=pipeline.device, dtype=pipeline.compute_dtype
            )
            index = torch.zeros((1,), device=pipeline.device, dtype=torch.long)
            with _autocast(pipeline.device, pipeline.compute_dtype):
                out = mod(latent, index)
            torch.cuda.synchronize(pipeline.device)
            return out
        return mod

    outcome = safe_compile_module(
        pipeline.transformer,
        _sample,
        model_key="kandinsky_imagesr_transformer",
        device_key=device_key,
        cache_root=cache_root,
        capability=cap,
        mode=mode,
        regional_blocks=blocks,
        env=target_env,
    )
    if outcome.compiled:
        if blocks is None:
            pipeline.transformer = outcome.module
        pipeline._compiled_mode = mode
    log_path(mode if outcome.compiled else None, decision if outcome.compiled else outcome.reason)
    return outcome


def load_mlx_bundle(
    transformer_path: Path,
    vae_path: Path,
    *,
    device: torch.device,
    compute_dtype: torch.dtype,
    vae_dtype: torch.dtype,
    fallback_plan,
    cancel_event: threading.Event | None = None,
    status: Callable[[str], None] | None = None,
    flash: bool = False,
) -> KandinskyImageSR:
    """Prepare the rotated GGUF cache, then load it beside the existing Torch VAE."""
    from .lowmem import apply_plan
    from .mlx_cache import prepare
    from .mlx_dit import TorchMLXDiT

    if flash:
        from .flash import FlashConfig, KandinskyImageSRFlash

        config = FlashConfig()
        pipeline_class = KandinskyImageSRFlash
    else:
        config = TransformerConfig()
        pipeline_class = KandinskyImageSR
    cache = prepare(transformer_path, config=config, status=status, cancel_event=cancel_event)
    transformer = TorchMLXDiT(config, cache)
    vae = load_vae(vae_path, device, vae_dtype)
    pipeline = pipeline_class(transformer, vae, device, compute_dtype, vae_dtype)
    pipeline.uses_mlx = True

    def restore_torch(current: KandinskyImageSR) -> None:
        streamed = fallback_plan.stream_blocks
        current.transformer = load_gguf_transformer(
            transformer_path,
            torch.device("cpu") if streamed else device,
            compute_dtype,
            config=config,
            mapped=streamed and fallback_plan.mapped,
        )
        if not fallback_plan.is_resident:
            apply_plan(current, fallback_plan)

    pipeline._torch_fallback = restore_torch
    return pipeline
