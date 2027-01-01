"""Kandinsky VSR 2.0 for LocalSR: the pinned bundle's models and one window of video.

The run follows Diffusers' ``Kandinsky6SRPipeline.__call__`` (diffusers 0.42.1, Apache-2.0):
the KVAE encodes the window, each spatial tile of the latents is enlarged by the latent
upscaler, mixed with noise and refined by the transformer in two PiFlow steps, decoded by
the KVAE and blended with Hann windows. LocalSR changes how, not what (NOTICE.md):

- the Q8_0 GGUF transformer is read with LocalSR's Q8 layers (no ``kandinsky-6-sr``
  loader), the KVAE and only the latent upscaler the job's scale uses (x2 or x4) are read
  from the verified safetensors files, with the configurations of the release built in;
- the transformer's NABLA attention runs on PyTorch's SDPA with the same block mask, so it
  needs no compiled flex attention (Apple GPUs, ROCm);
- the stages run one after another over all tiles of all windows (encode, upscale and
  refine, decode), so each model visits the device for its stage only, or is read from its
  file for it (staged plans); the KVAE's causal segments have a set length and the decoder
  may take a tile in overlapping spatial pieces;
- frames are padded, not resized, to the tile grid and cropped back, and the decoded tiles
  are blended on the host row by row instead of a whole-clip canvas on the device;
- the number of steps is fixed at the distilled checkpoint's two.
"""

from __future__ import annotations

import logging
import math
import os
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from localsr.core.memory_errors import is_out_of_memory
from localsr.core.rocm_env import is_rocm_gfx906
from localsr.image_models.kandinsky_sr.engine import Q8_BLOCK, Q8_BLOCK_BYTES, Q8Linear, _assign
from localsr.video_models.flashvsr.engine import _axis_feather_weights, compute_axis_starts

from .lowmem import band_convolutions, host_causal_padding, stream_dit, stream_layer_weights
from .plans import next_smaller_native_decode_tile

logger = logging.getLogger(__name__)

GGUF_ARCHITECTURE = "kandinsky-vsr"
# The checkpoint is distilled for exactly two PiFlow steps; Diffusers' pipeline defaults to 4.
NUM_INFERENCE_STEPS = 2
# Kandinsky6SRPipeline defaults, which the release's model card runs with.
LQ_NOISE_SCALE = 0.7
MIN_TILE_OVERLAP = 0.2
# resolution_scale -> (latent upscaler's scale, bilinear pre-upscale of the pixels).
RESOLUTION_SCALES: dict[float, tuple[int, float]] = {2: (2, 1.0), 2.25: (2, 1.125), 4: (4, 1.0)}
# scheduler/scheduler_config.json of the pinned release.
SCHEDULER_CONFIG: dict[str, Any] = {
    "num_train_timesteps": 1000,
    "shift": 5.0,
    "n_grid": 10,
    "eps": 1e-06,
    "final_step_size_scale": 0.5,
    "num_policy_substeps": 128,
}
# The bank stores the x2 upscaler first and the x4 one second (``_models.0`` holds the x2
# tail). The x2 entry also stores the x4-style backbone it was initialised from, which its
# forward never runs, and the x4 entry an auxiliary head trained with zero weight.
UPSCALER_INDEX = {2: 0, 4: 1}
UPSCALER_UNUSED: dict[int, tuple[str, ...]] = {
    2: (
        "input_proj",
        "pre_blocks",
        "upsample_1",
        "mid_blocks",
        "mid_output_head",
        "upsample_2",
        "post_blocks",
        "output_proj",
    ),
    4: ("mid_output_head",),
}
# Diffusers keeps these in float32 under ``torch_dtype`` (the timestep path and every AdaLN
# modulation); LocalSR keeps the RMSNorm gains there too, which the processor feeds float32.
FP32_PARTS = ("time_embeddings", "pooled_bias", "modulation", "norm")
# Output pixels the decoder makes per latent pixel, and the KVAE's own segment length.
SPATIAL_FACTOR = 16
DEFAULT_VAE_SEGMENT = 16
VAE_PARTS = ("encoder", "decoder")


class KVSRCancelled(InterruptedError):
    pass


def keeps_fp32(name: str) -> bool:
    return any(part in name for part in FP32_PARTS)


# ----- loading -------------------------------------------------------------------------------


def _check_cancel(cancel_event: threading.Event | None, what: str) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise KVSRCancelled(f"Cancelled while loading {what}.")


def _q8_blocks_to_tensors(
    raw: Any, out_features: int, in_features: int
) -> tuple[torch.Tensor, torch.Tensor]:
    """Split GGUF Q8_0 rows into int8 weights and FP16 scales with one contiguous copy."""
    blocks_per_row = in_features // Q8_BLOCK
    expected = out_features * blocks_per_row * Q8_BLOCK_BYTES
    data = np.array(raw, dtype=np.uint8, copy=True)
    if data.size != expected:
        raise ValueError("The Q8_0 tensor does not match the transformer layer it fills.")
    blocks = torch.from_numpy(data).reshape(out_features * blocks_per_row, Q8_BLOCK_BYTES)
    scales = blocks[:, :2].contiguous().view(torch.float16).reshape(out_features, -1)
    values = blocks[:, 2:].contiguous().view(torch.int8).reshape(out_features, in_features)
    return values, scales


def _empty_transformer():
    from diffusers.models.transformers.transformer_kandinsky6_sr import (
        Kandinsky6SRTransformer3DModel,
    )

    with torch.device("meta"):
        return Kandinsky6SRTransformer3DModel()


def load_gguf_transformer(
    path: str | Path,
    device: torch.device,
    dtype: torch.dtype,
    *,
    cancel_event: threading.Event | None = None,
    mapped: bool = False,
) -> nn.Module:
    """The Q8_0 transformer: linear weights stay in Q8_0 blocks on ``device`` and expand per
    call; the timestep and modulation layers compute in float32, the rest in ``dtype``.

    ``mapped`` (CPU only; for block streaming): Q8_0 layers keep zero-copy views of the
    memory-mapped GGUF file instead of copying them into anonymous host RAM."""
    import gguf

    if mapped and device.type != "cpu":
        raise ValueError("Memory-mapped Q8 weights stay in host memory.")
    reader = gguf.GGUFReader(str(path))
    architecture = reader.get_field("general.architecture")
    if architecture is None or architecture.contents() != GGUF_ARCHITECTURE:
        raise ValueError(f"{Path(path).name} is not a Kandinsky VSR GGUF file.")
    model = _empty_transformer()
    expected = {name: tuple(t.shape) for name, t in model.state_dict().items()}
    loaded: set[str] = set()
    q8 = gguf.GGMLQuantizationType.Q8_0
    plain = {gguf.GGMLQuantizationType.F16, gguf.GGMLQuantizationType.F32}
    for entry in reader.tensors:
        _check_cancel(cancel_event, "Kandinsky VSR")
        name = str(entry.name)
        if name not in expected:
            raise ValueError(f"The GGUF file has an unknown tensor {name!r}.")
        if entry.tensor_type == q8:
            owner_name, _, attribute = name.rpartition(".")
            original = model.get_submodule(owner_name)
            if attribute != "weight" or not isinstance(original, nn.Linear):
                raise ValueError(f"The GGUF tensor {name!r} is not a linear layer's weight.")
            compute = torch.float32 if keeps_fp32(name) else dtype
            if mapped:
                import warnings

                from localsr.image_models.kandinsky_sr.lowmem import MappedQ8Linear

                with warnings.catch_warnings():  # read-only mmap pages: nothing writes to them
                    warnings.simplefilter("ignore", UserWarning)
                    raw = torch.from_numpy(entry.data)
                layer: nn.Module = MappedQ8Linear(
                    original.in_features, original.out_features, compute, raw
                )
                loaded.update({name, f"{owner_name}.raw"})
            else:
                layer = Q8Linear(original.in_features, original.out_features, compute)
                layer.direct = True
                values, scales = _q8_blocks_to_tensors(
                    entry.data, original.out_features, original.in_features
                )
                layer.qweight = values.to(device)
                layer.scales = scales.to(device)
                loaded.update({name, f"{owner_name}.qweight", f"{owner_name}.scales"})
            parent_name, _, child = owner_name.rpartition(".")
            parent = model.get_submodule(parent_name) if parent_name else model
            setattr(parent, child, layer)
            layer.bias = original.bias
            continue
        if entry.tensor_type not in plain:
            raise ValueError(f"The GGUF tensor {name!r} uses an unsupported type.")
        tensor = torch.from_numpy(entry.data.copy())
        if tuple(tensor.shape) != expected[name]:
            raise ValueError(f"The GGUF tensor {name!r} has the wrong shape.")
        stored = torch.float32 if keeps_fp32(name) else dtype
        _assign(model, name, tensor.to(device=device, dtype=stored))
        loaded.add(name)
    missing = [
        name
        for name, tensor in model.state_dict().items()
        if name not in loaded and tensor.device.type == "meta"
    ]
    if missing:
        raise ValueError(f"The transformer file lacks {len(missing)} tensors, e.g. {missing[0]}.")
    from diffusers.models.transformers.transformer_kandinsky6_sr import Kandinsky6SRRoPE3D

    # RoPE keeps its angles in buffers that are not saved; build them where the model runs.
    model.visual_rope_embeddings = Kandinsky6SRRoPE3D(model.config.axes_dims).to(device)
    model._mapped = mapped
    return model.requires_grad_(False).eval()


def _load_safetensors(
    model: nn.Module,
    path: str | Path,
    names: dict[str, str],
    device: torch.device,
    dtype: torch.dtype,
    cancel_event: threading.Event | None,
    what: str,
    *,
    mapped: bool = False,
) -> None:
    """Fill ``model`` (on the meta device) with the file's tensors ``names`` (file name ->
    model name), one at a time, and refuse a file that lacks one or has another shape.

    ``mapped`` (CPU only): keep zero-copy views in the file's on-disk dtype so host-streamed
    stages do not duplicate weights into anonymous host RAM."""
    from safetensors import safe_open

    if mapped and device.type != "cpu":
        raise ValueError("Memory-mapped safetensors weights stay in host memory.")
    expected = {name: tuple(t.shape) for name, t in model.state_dict().items()}
    with safe_open(str(path), framework="pt", device="cpu") as handle:
        available = set(handle.keys())
        absent = sorted(set(names) - available)
        if absent:
            raise ValueError(f"The {what} file lacks the tensor {absent[0]!r}.")
        for file_name, model_name in names.items():
            _check_cancel(cancel_event, what)
            tensor = handle.get_tensor(file_name)
            if tuple(tensor.shape) != expected[model_name]:
                raise ValueError(f"The {what} tensor {file_name!r} has the wrong shape.")
            if mapped:
                _assign(model, model_name, tensor)
            else:
                _assign(model, model_name, tensor.to(device=device, dtype=dtype))
    wanted = set(names.values())
    unfilled = [
        name for name, t in model.state_dict().items() if name in wanted and t.device.type == "meta"
    ]
    if unfilled:
        raise ValueError(f"The {what} file left {len(unfilled)} tensors empty, e.g. {unfilled[0]}.")
    model._mapped = mapped


def _empty_vae() -> nn.Module:
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRVAE

    with torch.device("meta"):
        return Kandinsky6SRVAE()


def load_vae(
    path: str | Path,
    device: torch.device,
    dtype: torch.dtype,
    *,
    parts: tuple[str, ...] = VAE_PARTS,
    cancel_event: threading.Event | None = None,
    mapped: bool = False,
) -> nn.Module:
    """The KVAE (the release's vae/config.json are Diffusers' defaults) with the halves
    ``parts`` read from the file; a half left out stays empty on the meta device (staged
    plans read the encoder and the decoder each for its own stage)."""
    if not parts or set(parts) - set(VAE_PARTS):
        raise ValueError(f"The KVAE has the halves {VAE_PARTS}, not {parts}.")
    vae = _empty_vae()
    prefixes = tuple(f"{part}." for part in parts)
    names = {name: name for name in vae.state_dict() if name.startswith(prefixes)}
    _load_safetensors(vae, path, names, device, dtype, cancel_event, "KVAE", mapped=mapped)
    for part in parts:
        getattr(vae, part)._compute_dtype = dtype
    return vae.requires_grad_(False).eval()


def upscaler_tensor_names(scale: int, model: nn.Module) -> dict[str, str]:
    """File name -> model name of the tensors the ``scale`` upscaler reads from the bank."""
    if scale not in UPSCALER_INDEX:
        raise ValueError(f"The latent upscalers enlarge 2x or 4x, not {scale}x.")
    prefix = f"_models.{UPSCALER_INDEX[scale]}."
    return {f"{prefix}{name}": name for name in model.state_dict()}


def _empty_upscaler(scale: int) -> nn.Module:
    from diffusers.models.latent_upscaler.latent_upscaler_kandinsky6_sr import (
        Kandinsky6SRLatentUpscaler,
    )

    if scale not in UPSCALER_INDEX:
        raise ValueError(f"The latent upscalers enlarge 2x or 4x, not {scale}x.")
    with torch.device("meta"):
        # latent_upscaler/config.json of the pinned release (Diffusers' bank defaults).
        model = Kandinsky6SRLatentUpscaler(
            scale=scale,
            in_channels=64,
            stage_channels=(2048, 1024, 512),
            num_pre_blocks=5,
            num_mid_blocks=3,
            num_post_blocks=3,
            num_x2_adapter_blocks=2,
        )
    for name in UPSCALER_UNUSED[scale]:
        delattr(model, name)
    return model


def load_latent_upscaler(
    path: str | Path,
    scale: int,
    device: torch.device,
    dtype: torch.dtype,
    *,
    cancel_event: threading.Event | None = None,
    mapped: bool = False,
) -> nn.Module:
    """One upscaler of the bank, with only the tensors its forward uses: for x2 its own
    tail (1.4 GiB of the 6.8 GiB file), for x4 its backbone without the unused head."""
    model = _empty_upscaler(scale)
    _load_safetensors(
        model,
        path,
        upscaler_tensor_names(scale, model),
        device,
        dtype,
        cancel_event,
        "latent upscaler",
        mapped=mapped,
    )
    return model.requires_grad_(False).eval()


# ----- attention -----------------------------------------------------------------------------

NABLA_BLOCK = 64


def nabla_dense_mask(
    query: torch.Tensor, key: torch.Tensor, sta: torch.Tensor, threshold: float
) -> torch.Tensor:
    """The block mask of Diffusers' ``nabla_block_mask`` as a dense boolean
    (batch, heads, query blocks, key blocks) tensor: the same statistics in the same dtype."""
    batch, heads, tokens, dim = query.shape
    blocks = tokens // NABLA_BLOCK
    qa = query.reshape(batch, heads, blocks, NABLA_BLOCK, dim).mean(-2)
    ka = key.reshape(batch, heads, blocks, NABLA_BLOCK, dim).mean(-2).transpose(-2, -1)
    attn_map = torch.softmax((qa @ ka) / math.sqrt(dim), dim=-1)
    vals, inds = attn_map.sort(-1)
    mask = (vals.cumsum_(-1) >= 1 - threshold).int().gather(-1, inds.argsort(-1))
    return torch.logical_or(mask, sta)


class NablaSDPAttention:
    """``Kandinsky6SRAttnProcessor`` on PyTorch's SDPA: the NABLA block mask is built the
    same way and expanded to tokens, ``query_chunk`` queries at a time, so the score matrix
    is never whole. A mask that keeps every block runs SDPA without one (its fused kernels)."""

    _parallel_config = None

    def __init__(self, query_chunk: int) -> None:
        if query_chunk < NABLA_BLOCK or query_chunk % NABLA_BLOCK:
            raise ValueError(f"Attention chunks hold whole {NABLA_BLOCK}-token blocks.")
        self.query_chunk = query_chunk
        self._sta_dense_cache: tuple[int, tuple[int, ...], bool] | None = None

    def _sta_is_all_true(self, sta: torch.Tensor) -> bool:
        key = (id(sta), tuple(sta.shape))
        cached = self._sta_dense_cache
        if cached is not None and cached[:2] == key:
            return cached[2]
        result = bool(sta.all().item())
        self._sta_dense_cache = (key[0], key[1], result)
        return result

    def __call__(self, attn, hidden_states, rotary_emb, sparse_params):
        from diffusers.models.transformers.transformer_kandinsky6_sr import apply_rotary

        query = attn.to_query(hidden_states).unflatten(-1, (attn.num_heads, -1))
        key = attn.to_key(hidden_states).unflatten(-1, (attn.num_heads, -1))
        value = attn.to_value(hidden_states).unflatten(-1, (attn.num_heads, -1))
        query = attn.query_norm(query.float()).type_as(query)
        key = attn.key_norm(key.float()).type_as(key)
        query = apply_rotary(query, rotary_emb)
        key = apply_rotary(key, rotary_emb)
        query, key, value = (x.transpose(1, 2) for x in (query, key, value))
        sta = sparse_params["sta_mask"]
        threshold = sparse_params["threshold"]
        skip_sync = os.environ.get("LOCALSR_KVSR_SKIP_DENSE_SYNC", "1") != "0"
        if skip_sync:
            if threshold >= 1.0 or self._sta_is_all_true(sta):
                dense = True
                mask = None
            else:
                mask = nabla_dense_mask(query, key, sta, threshold)
                dense = False
        else:
            mask = nabla_dense_mask(query, key, sta, threshold)
            dense = bool(mask.all())
        parts = []
        for start in range(0, query.shape[2], self.query_chunk):
            stop = min(start + self.query_chunk, query.shape[2])
            if dense:
                token_mask = None
            else:
                assert mask is not None
                rows = mask[:, :, start // NABLA_BLOCK : stop // NABLA_BLOCK]
                token_mask = rows.repeat_interleave(NABLA_BLOCK, dim=2).repeat_interleave(
                    NABLA_BLOCK, dim=3
                )
            parts.append(
                F.scaled_dot_product_attention(query[:, :, start:stop], key, value, token_mask)
            )
            del token_mask
        hidden_states = torch.cat(parts, dim=2).transpose(1, 2)
        return attn.out_layer(hidden_states.flatten(2, 3))


def use_sdpa_attention(transformer: nn.Module, query_chunk: int) -> None:
    from diffusers.models.transformers.transformer_kandinsky6_sr import Kandinsky6SRAttention

    for module in transformer.modules():
        if isinstance(module, Kandinsky6SRAttention):
            module.set_processor(NablaSDPAttention(query_chunk))


# ----- the KVAE in segments ------------------------------------------------------------------


def _dtype_of(module: nn.Module) -> torch.dtype:
    """The compute dtype of a KVAE half; the other half may still be empty (staged plans)."""
    compute = getattr(module, "_compute_dtype", None)
    return compute if compute is not None else next(module.parameters()).dtype


def encode_latents(vae: nn.Module, video: torch.Tensor, segment: int) -> torch.Tensor:
    """``Kandinsky6SRPipeline.encode_video`` with causal segments of ``segment`` frames: the
    convolutions carry their padding from one segment to the next, so the latents match a
    single pass (Diffusers' ``Kandinsky6SRVAE.encode`` is this loop with 16)."""
    from diffusers.models.autoencoders.vae import DiagonalGaussianDistribution

    if segment < 4 or segment % 4:
        raise ValueError(f"KVAE segments hold multiples of 4 frames, not {segment}.")
    video = (video.to(_dtype_of(vae.encoder)) + 1) * (127.5 / 128) - 1
    cache = vae.encoder.make_cache()
    lengths = [min(segment + 1, video.size(2))]
    remaining = video.size(2) - lengths[0]
    while remaining > 0:
        lengths.append(min(segment, remaining))
        remaining -= segment
    moments = torch.cat(
        [vae.encoder(part, cache) for part in torch.split(video, lengths, dim=2)], dim=2
    )
    return DiagonalGaussianDistribution(moments).mode() * vae.config.scaling_factor


@contextmanager
def native_conv3d_decode_context(device: torch.device) -> Iterator[None]:
    """Disable MIOpen around KVAE Conv3d decode on ROCm gfx906 only.

    On gfx906, MIOpen routes KVAE Conv3d shapes to a naive fallback kernel (~99.5% of
    decode time). PyTorch's native vol2col + rocBLAS path is ~11.8x faster at matching
    quality, while all other GPUs keep their existing backend untouched.
    """
    if (
        not is_rocm_gfx906(device.type, device.index, torch_module=torch)
        or not torch.backends.cudnn.enabled
    ):
        yield
        return
    with torch.backends.cudnn.flags(enabled=False):
        yield


def gfx906_banded_decode_enabled(device: torch.device) -> bool:
    """Opt in to the halo-preserving, bounded-workspace native decoder on gfx906."""
    return os.environ.get("LOCALSR_KVSR_GFX906_BANDED_DECODE") == "1" and is_rocm_gfx906(
        device.type, device.index, torch_module=torch
    )


def decode_latents(vae: nn.Module, latents: torch.Tensor, segment: int) -> torch.Tensor:
    """Decode causal segments, moving pixels to the host as each segment finishes."""
    if segment < 4 or segment % 4:
        raise ValueError(f"KVAE segments hold multiples of 4 frames, not {segment}.")
    z = latents.to(_dtype_of(vae.decoder)) / vae.config.scaling_factor
    cache = vae.decoder.make_cache()
    latent_segment = segment // vae.temporal_compression_ratio
    count = z.size(2)
    if count == 1:
        lengths = [1]
    else:
        lengths = [latent_segment] * ((count - 1) // latent_segment)
        if (count - 1) % latent_segment:
            lengths.append((count - 1) % latent_segment)
        lengths[0] += 1
    with native_conv3d_decode_context(z.device):
        parts = [vae.decoder(part, cache).cpu() for part in torch.split(z, lengths, dim=2)]
    # Release causal convolution caches (which may sit in host RAM) before FP32 conversion.
    del cache
    video = torch.cat(parts, dim=2)
    del parts
    video = video.float()
    video.add_(1).mul_(128 / 127.5).sub_(1).clamp_(-1, 1)
    return video


# ----- tiles ---------------------------------------------------------------------------------


@dataclass(frozen=True)
class TileGrid:
    """Where the transformer's tiles go, in input pixels (after any 2.25 pre-upscale)."""

    scale: int
    base_height: int
    base_width: int
    tile_height: int
    tile_width: int
    padded_height: int
    padded_width: int
    tops: tuple[int, ...]
    lefts: tuple[int, ...]

    @property
    def tiles(self) -> list[tuple[int, int]]:
        return [(top, left) for top in self.tops for left in self.lefts]


def plan_tile_grid(
    height: int, width: int, scale: int, tile_sizes: tuple[tuple[int, int], ...]
) -> TileGrid:
    """The pipeline's grid: the trained tile size nearest the frame's aspect, tiles at the
    input resolution evenly spread with at least 20 % overlap. A frame smaller than a tile,
    or not a multiple of 16, is padded up to it (the pipeline would refuse or resize it)."""
    from diffusers.pipelines.kandinsky6.pipeline_kandinsky6_sr import _tile_positions

    base_height, base_width = min(tile_sizes, key=lambda hw: abs(hw[1] / hw[0] - width / height))
    if base_height % (SPATIAL_FACTOR * scale) or base_width % (SPATIAL_FACTOR * scale):
        raise ValueError(f"The tile size {(base_height, base_width)} does not suit {scale}x.")
    tile_height, tile_width = base_height // scale, base_width // scale
    padded_height = max(math.ceil(height / SPATIAL_FACTOR) * SPATIAL_FACTOR, tile_height)
    padded_width = max(math.ceil(width / SPATIAL_FACTOR) * SPATIAL_FACTOR, tile_width)
    return TileGrid(
        scale=scale,
        base_height=base_height,
        base_width=base_width,
        tile_height=tile_height,
        tile_width=tile_width,
        padded_height=padded_height,
        padded_width=padded_width,
        tops=tuple(_tile_positions(padded_height, tile_height, MIN_TILE_OVERLAP, SPATIAL_FACTOR)),
        lefts=tuple(_tile_positions(padded_width, tile_width, MIN_TILE_OVERLAP, SPATIAL_FACTOR)),
    )


def pad_frames(video: torch.Tensor, bottom: int, right: int) -> torch.Tensor:
    """Pad (T, C, H, W) frames at the bottom and right: mirrored where the picture is larger
    than the padding, the edge repeated where it is not."""
    if right > 0:
        mode = "reflect" if right < video.shape[3] else "replicate"
        video = F.pad(video, (0, right, 0, 0), mode=mode)
    if bottom > 0:
        mode = "reflect" if bottom < video.shape[2] else "replicate"
        video = F.pad(video, (0, 0, 0, bottom), mode=mode)
    return video


class _RowBand:
    """Weighted decoded tiles of one row of tiles; rows above a new tile row are final."""

    def __init__(self, frames: int, height: int, width: int) -> None:
        self.top = 0
        self.height = height
        self.sum = torch.zeros(frames, 3, height, width, dtype=torch.float32)

    def add(self, top: int, left: int, pixels: torch.Tensor) -> None:
        rows = slice(top - self.top, top - self.top + pixels.shape[2])
        self.sum[:, :, rows, left : left + pixels.shape[3]] += pixels

    def finish(self, until: int) -> tuple[int, torch.Tensor]:
        count = min(until, self.top + self.height) - self.top
        done = self.sum[:, :, :count]
        if count < self.height:
            self.sum = torch.cat([self.sum[:, :, count:], torch.zeros_like(done)], dim=2)
        top = self.top
        self.top += count
        return top, done


# ----- one window ----------------------------------------------------------------------------

NoiseSource = Callable[[int, tuple[int, ...], torch.device, torch.dtype], torch.Tensor]
StageReport = Callable[[str, int, int], None]
# (stage, phase, done, total, x, y, width, height) in model output pixels.
TileReport = Callable[[str, str, int, int, int, int, int, int], None]


def seeded_noise(seed: int, window_start: int) -> NoiseSource:
    """Noise for tile ``index`` of the window starting at frame ``window_start`` from its own
    CPU generator: the same on every device, whatever order or plan ran the tiles."""

    def noise(index: int, shape, device, dtype) -> torch.Tensor:
        generator = torch.Generator("cpu").manual_seed(
            (seed * 1_000_003 + window_start * 7_919 + index) % 2**63
        )
        return torch.randn(shape, generator=generator, dtype=torch.float32).to(device, dtype)

    return noise


HOST_CACHE_HEADROOM_BYTES = 4 * 2**30


def _cgroup_available_bytes() -> int | None:
    """Remaining bytes under a Linux cgroup memory cap, or None when uncapped/non-Linux."""
    for max_path, cur_path in (
        (Path("/sys/fs/cgroup/memory.max"), Path("/sys/fs/cgroup/memory.current")),
        (
            Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
            Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"),
        ),
    ):
        try:
            raw_max = max_path.read_text(encoding="utf-8").strip()
            if not raw_max or raw_max == "max":
                continue
            limit = int(raw_max)
            if limit <= 0 or limit >= 1 << 60:
                continue
            current = int(cur_path.read_text(encoding="utf-8").strip())
            return max(0, limit - current)
        except (OSError, ValueError):
            continue
    return None


def _available_host_ram_bytes() -> int:
    import psutil

    available = int(psutil.virtual_memory().available)
    cgroup = _cgroup_available_bytes()
    return min(available, cgroup) if cgroup is not None else available


def _module_nbytes(module: nn.Module) -> int:
    seen: dict[int, int] = {}
    for tensor in (*module.parameters(), *module.buffers()):
        if tensor.device.type != "meta":
            seen[id(tensor)] = tensor.numel() * tensor.element_size()
    return sum(seen.values())


def _move_materialised(
    module: nn.Module, device: torch.device | str, *, non_blocking: bool = False
) -> None:
    """Move only materialised parameters and buffers of ``module``, leaving meta tensors untouched."""
    target = torch.device(device)
    module._apply(
        lambda t: t if t.device.type == "meta" else t.to(target, non_blocking=non_blocking)
    )


def _pin_module_cpu(module: nn.Module, *, pin: bool) -> None:
    """Move a staged module to host RAM, pinning its tensors on CUDA/ROCm when allowed."""
    _move_materialised(module, "cpu")
    if not pin:
        return
    try:
        for param in module.parameters():
            if param.device.type == "cpu" and not param.is_pinned():
                param.data = param.data.pin_memory()
        for owner in module.modules():
            for name, buf in list(owner._buffers.items()):
                if buf is not None and buf.device.type == "cpu" and not buf.is_pinned():
                    owner._buffers[name] = buf.pin_memory()
    except RuntimeError:
        pass


@dataclass
class KVSRModels:
    """The bundle on one device, and where each stage's weights wait between stages.

    - resident (the default): every model stays on the device for the whole job;
    - ``offload``: the models wait in host memory and visit the device for their stage
      (CUDA and ROCm, whose graphics memory is separate);
    - ``staged``: each stage reads its own weights from the files when it starts and lets
      them go when it ends: the KVAE encoder, then the transformer with the job's latent
      upscaler, then the KVAE decoder. On discrete GPUs with sufficient host RAM
      (``host_cache``), staged weights are kept in pinned host memory between chunks to
      avoid re-reading from disk; on Apple GPUs host memory is GPU memory, so weights are
      always released to meta after each stage.

    The latent upscaler of the job's scale is read when first used.
    """

    transformer: nn.Module | None
    vae: nn.Module | None
    device: torch.device
    dtype: torch.dtype
    upscaler_path: Path | None = None
    offload: bool = False
    vae_segment: int = DEFAULT_VAE_SEGMENT
    cancel_event: threading.Event | None = None
    upscalers: dict[int, nn.Module] = field(default_factory=dict)
    transformer_path: Path | None = None
    vae_path: Path | None = None
    staged: bool = False
    attention_chunk: int = 1024
    # Latent-pixel limits for square or (short, long) pieces (0: the whole tile).
    decode_tile: int | tuple[int, int] = 0
    # Cache staged weights in host RAM (pinned on CUDA/ROCm) when RAM budget allows.
    host_cache: bool = False
    stream_blocks: bool = False
    stream_upscaler: bool = False
    host_decode_cache: bool = False
    tiled_encode: bool = False
    stage_disk_bytes_read: int = 0
    stage_host_cache_hits: int = 0
    _cached_stages: dict[str, nn.Module] = field(default_factory=dict, repr=False)

    def __post_init__(self) -> None:
        from diffusers.schedulers.scheduling_piflow import PiflowScheduler

        self.scheduler = PiflowScheduler(**SCHEDULER_CONFIG)
        config = (self.transformer or _empty_transformer()).config
        self.tile_sizes = tuple(tuple(size) for size in config.tile_sizes)
        if self.staged and (self.transformer_path is None or self.vae_path is None):
            raise ValueError("A staged plan reads its weights from the bundle's files.")

    def upscaler(self, scale: int) -> nn.Module:
        """The ``scale`` upscaler, read on first use; the other one is let go first."""
        if scale not in self.upscalers:
            for other in list(self.upscalers):
                del self.upscalers[other]
            if self.upscaler_path is None:
                raise FileNotFoundError("The latent upscaler file is not part of this bundle.")
            where = torch.device("cpu") if self.offload else self.device
            self.upscalers[scale] = load_latent_upscaler(
                self.upscaler_path, scale, where, self.dtype, cancel_event=self.cancel_event
            )
        return self.upscalers[scale]

    @contextmanager
    def on_device(self, *modules: nn.Module) -> Iterator[None]:
        if not self.offload:
            yield
            return
        for module in modules:
            module.to(self.device)
        try:
            yield
        finally:
            for module in modules:
                module.to("cpu")
            release_cached(self.device)

    def _take_staged(
        self, key: str, loader: Callable[[torch.device], nn.Module], *, host: bool = False
    ) -> nn.Module:
        """Read a stage's weights or reuse its cached host weights."""
        where = torch.device("cpu") if host else self.device
        cached = self._cached_stages.get(key) if self.host_cache else None
        if cached is not None:
            if not host:
                part = cached.get_submodule(key) if key in VAE_PARTS else cached
                try:
                    _move_materialised(part, where, non_blocking=(self.device.type == "cuda"))
                except BaseException:
                    del self._cached_stages[key]
                    part.to("meta")
                    raise
            self.stage_host_cache_hits += 1
            return cached
        module = loader(where)
        self.stage_disk_bytes_read += _module_nbytes(module)
        return module

    @contextmanager
    def _staged(self, *pairs: tuple[str, nn.Module]) -> Iterator[None]:
        """Park staged weights in host RAM (discrete GPUs with RAM headroom) or drop to meta."""
        failed = False
        try:
            yield
        except BaseException:
            failed = True
            raise
        finally:
            pin = self.device.type == "cuda" and torch.cuda.is_available()
            for key, module in pairs:
                keep = False
                if self.host_cache and not failed:
                    if key in self._cached_stages:
                        keep = True
                    elif _available_host_ram_bytes() >= (
                        _module_nbytes(module) + HOST_CACHE_HEADROOM_BYTES
                    ):
                        keep = True
                if keep:
                    part = module.get_submodule(key) if key in VAE_PARTS else module
                    _pin_module_cpu(part, pin=pin and not getattr(module, "_mapped", False))
                    self._cached_stages[key] = module
                else:
                    self._cached_stages.pop(key, None)
                    module.to(torch.device("meta"))
            release_cached(self.device)

    @contextmanager
    def encoder_stage(self) -> Iterator[nn.Module]:
        """The KVAE with its encoder on the device."""
        if self.staged:
            vae = self._take_staged(
                "encoder",
                lambda where: load_vae(
                    self.vae_path, where, self.dtype,
                    parts=("encoder",), cancel_event=self.cancel_event,
                ),
            )  # fmt: skip
            with self._staged(("encoder", vae)):
                yield vae
            return
        with self.on_device(self.vae.encoder):
            yield self.vae

    @contextmanager
    def refine_stage(self, scale: int) -> Iterator[tuple[nn.Module, nn.Module | None]]:
        """The DiT and, unless the latents were enlarged separately, the latent upscaler."""
        if self.stream_blocks:
            with self.streamed_dit_stage() as transformer:
                yield transformer, None
            return
        if self.staged:
            upscaler_key = f"upscaler:{scale}"
            for key in [
                k for k in self._cached_stages if k.startswith("upscaler:") and k != upscaler_key
            ]:
                self._cached_stages.pop(key, None)
            upscaler = self._take_staged(
                upscaler_key,
                lambda where: load_latent_upscaler(
                    self.upscaler_path, scale, where, self.dtype,
                    cancel_event=self.cancel_event,
                ),
            )  # fmt: skip
            mlx_transformer = self._try_load_mlx_transformer()
            if mlx_transformer is not None:
                try:
                    with self._staged((upscaler_key, upscaler)):
                        yield mlx_transformer, upscaler
                finally:
                    del mlx_transformer
                    _clear_mlx_cache()
                return
            transformer = self._take_staged(
                "transformer",
                lambda where: load_gguf_transformer(
                    self.transformer_path, where, self.dtype,
                    cancel_event=self.cancel_event,
                ),
            )  # fmt: skip
            use_sdpa_attention(transformer, self.attention_chunk)
            with self._staged(("transformer", transformer), (upscaler_key, upscaler)):
                yield transformer, upscaler
            return
        upscaler = self.upscaler(scale)
        with self.on_device(self.transformer, upscaler):
            yield self.transformer, upscaler

    def _try_load_mlx_transformer(self) -> nn.Module | None:
        if (
            self.device.type != "mps"
            or not self.staged
            or self.stream_blocks
            or self.transformer_path is None
            or os.environ.get("LOCALSR_KVSR_MLX", "1") == "0"
        ):
            return None
        try:
            import mlx.core as mx

            from .mlx_dit import (
                MLXKVSRDiT,
                TorchMLXKVSRDiT,
                load_mlx_gguf_transformer,
                mlx_kvsr_enabled,
            )

            if not mlx_kvsr_enabled() or not mx.is_available(mx.gpu):
                return None
            mx_dtype = mx.float16 if self.dtype == torch.float16 else mx.bfloat16
            cfg, weights = load_mlx_gguf_transformer(
                self.transformer_path, mx_dtype, cancel_event=self.cancel_event
            )
            return TorchMLXKVSRDiT(MLXKVSRDiT(cfg, weights))
        except KVSRCancelled:
            raise
        except Exception:
            return None

    @contextmanager
    def streamed_upscaler_stage(self, scale: int) -> Iterator[nn.Module]:
        key = f"upscaler:{scale}"
        for other in tuple(self._cached_stages):
            if other.startswith("upscaler:") and other != key:
                del self._cached_stages[other]
        stream_weights = self.stream_upscaler and scale == 4
        upscaler = self._take_staged(
            key,
            lambda where: load_latent_upscaler(
                self.upscaler_path,
                scale,
                where,
                self.dtype,
                cancel_event=self.cancel_event,
                mapped=stream_weights,
            ),
            host=stream_weights,
        )
        weights = (
            stream_layer_weights(upscaler, self.device, dtype=self.dtype)
            if stream_weights
            else nullcontext()
        )
        with (
            self._staged((key, upscaler)),
            conv3d_by_taps(upscaler, self.device, restore=self.host_cache),
            weights,
        ):
            yield upscaler

    @contextmanager
    def streamed_dit_stage(self) -> Iterator[nn.Module]:
        transformer = self._take_staged(
            "transformer",
            lambda where: load_gguf_transformer(
                self.transformer_path,
                where,
                self.dtype,
                cancel_event=self.cancel_event,
                mapped=True,
            ),
            host=True,
        )
        use_sdpa_attention(transformer, self.attention_chunk)
        with self._staged(("transformer", transformer)), stream_dit(transformer, self.device):
            yield transformer

    @contextmanager
    def decoder_stage(self) -> Iterator[nn.Module]:
        """The KVAE with its decoder on the device."""
        if self.staged:
            vae = self._take_staged(
                "decoder",
                lambda where: load_vae(
                    self.vae_path,
                    where,
                    self.dtype,
                    parts=("decoder",),
                    cancel_event=self.cancel_event,
                    mapped=self.stream_blocks,
                ),
                host=self.stream_blocks,
            )
            weights = (
                stream_layer_weights(vae.decoder, self.device, dtype=self.dtype)
                if self.stream_blocks
                else nullcontext()
            )
            with self._staged(("decoder", vae)), weights:
                yield vae
            return
        with self.on_device(self.vae.decoder):
            yield self.vae

    def release(self) -> None:
        self._cached_stages.clear()
        self.upscalers.clear()
        self.transformer = None
        self.vae = None
        release_cached(self.device)


# Blocks after which an Apple GPU run waits for the queued kernels (``paced``).
PACED_BLOCKS = (
    "Kandinsky6SRResnetBlock3D",
    "Kandinsky6SRUpsample",
    "Kandinsky6SRDownsample",
    "Kandinsky6SRSpatialNorm3D",
    "Kandinsky6SRTransformerBlock",
    "Kandinsky6SRLatentUpscalerResidualBlock",
    "Kandinsky6SRLatentUpscalerUpsample",
)


@contextmanager
def paced(module: nn.Module, device: torch.device, *, release: bool = False) -> Iterator[None]:
    """On an Apple GPU, wait for each block's kernels before the next block is queued.

    PyTorch's MPS allocator can hand a freed buffer out again only once the kernels that
    used it have run, so a model queued far ahead keeps every intermediate of the queue
    alive: the KVAE decoder of a 512 x 768 tile then took more than 20 GB on a 16 GB Mac,
    while the tensors alive at any one time are a few hundred megabytes (REPORT.md). CUDA's
    allocator orders reuse on the stream and needs no waits. ``release`` also hands the
    allocator's free blocks back after each block, where the decoder's many tensor sizes
    would otherwise pile up in its cache."""
    if device.type != "mps":
        yield
        return

    def wait(_module, _inputs, _output) -> None:
        torch.mps.synchronize()
        if release:
            torch.mps.empty_cache()

    handles = [
        block.register_forward_hook(wait)
        for block in module.modules()
        if type(block).__name__ in PACED_BLOCKS
    ]
    try:
        yield
    finally:
        for handle in handles:
            handle.remove()


def _spatial_norm_by_frame(self, hidden_states: torch.Tensor, zq: torch.Tensor, cache: dict):
    """``Kandinsky6SRSpatialNorm3D.forward`` one frame at a time.

    The RMS norm runs over the channels of each pixel and both convolutions of ``zq`` are
    1 x 1 x 1, so every output pixel depends on its own frame only. Applying ``conv_y`` and
    ``conv_b`` at the coarse latent resolution *before* nearest-neighbor upsampling is
    mathematically identical and eliminates 16x-1024x redundant 1x1x1 FLOPs plus the
    upsampled ``zq`` buffer.
    """
    frames = hidden_states.size(2)
    out_hw = hidden_states.shape[-2:]
    if os.environ.get("LOCALSR_KVSR_FILM_COMMUTE", "1") != "0":
        y_lat = self.conv_y(zq)
        b_lat = self.conv_b(zq)
        z_t = y_lat.size(2)
        first_seg = cache["is_first_segment"]
        output = torch.empty_like(hidden_states)
        for frame in range(frames):
            pick = slice(frame, frame + 1)
            if first_seg:
                z_idx = (
                    0 if (frame == 0 or z_t == 1) else 1 + ((frame - 1) * (z_t - 1)) // (frames - 1)
                )
            else:
                z_idx = (frame * z_t) // frames
            y_f = F.interpolate(y_lat[:, :, z_idx : z_idx + 1], size=(1, *out_hw), mode="nearest")
            b_f = F.interpolate(b_lat[:, :, z_idx : z_idx + 1], size=(1, *out_hw), mode="nearest")
            output[:, :, pick] = self.norm_layer(hidden_states[:, :, pick]) * y_f + b_f
        cache["is_first_segment"] = False
        return output

    if cache["is_first_segment"]:
        size = (1, *out_hw)
        parts = [F.interpolate(zq[:, :, :1], size=size, mode="nearest")]
        if zq.size(2) > 1:
            size = (frames - 1, *out_hw)
            parts.append(F.interpolate(zq[:, :, 1:], size=size, mode="nearest"))
        zq = torch.cat(parts, dim=2)
    else:
        zq = F.interpolate(zq, size=hidden_states.shape[-3:], mode="nearest")
    output = torch.empty_like(hidden_states)
    for frame in range(frames):
        pick = slice(frame, frame + 1)
        z = zq[:, :, pick]
        output[:, :, pick] = self.norm_layer(hidden_states[:, :, pick]) * self.conv_y(
            z
        ) + self.conv_b(z)
    cache["is_first_segment"] = False
    return output


def _upscaler_norm_commuted(self, hidden_states: torch.Tensor, zq: torch.Tensor) -> torch.Tensor:
    """``Kandinsky6SRLatentUpscalerModulatedNorm.forward`` with 1x1x1 FiLM convs run at latent
    resolution before nearest-neighbor upsampling (exact commutation)."""
    if os.environ.get("LOCALSR_KVSR_FILM_COMMUTE", "1") == "0":
        if zq.shape[2:] != hidden_states.shape[2:]:
            zq = F.interpolate(zq, size=hidden_states.shape[2:], mode="nearest")
        return self.norm(hidden_states) * self.conv_y(zq) + self.conv_b(zq)
    y = self.conv_y(zq)
    b = self.conv_b(zq)
    if y.shape[2:] != hidden_states.shape[2:]:
        y = F.interpolate(y, size=hidden_states.shape[2:], mode="nearest")
        b = F.interpolate(b, size=hidden_states.shape[2:], mode="nearest")
    return self.norm(hidden_states) * y + b


@contextmanager
def lean_upscaler(upscaler: nn.Module) -> Iterator[None]:
    """Run latent upscaler FiLM projections at latent resolution before nearest upsampling."""
    import types

    norms = [
        m
        for m in upscaler.modules()
        if type(m).__name__ == "Kandinsky6SRLatentUpscalerModulatedNorm"
    ]
    for norm in norms:
        norm.forward = types.MethodType(_upscaler_norm_commuted, norm)
    try:
        yield
    finally:
        for norm in norms:
            del norm.forward


@contextmanager
def lean_decoder(decoder: nn.Module) -> Iterator[None]:
    """Run the decoder's spatial norms frame by frame (``_spatial_norm_by_frame``)."""
    import types

    norms = [m for m in decoder.modules() if type(m).__name__ == "Kandinsky6SRSpatialNorm3D"]
    for norm in norms:
        norm.forward = types.MethodType(_spatial_norm_by_frame, norm)
    try:
        yield
    finally:
        for norm in norms:
            del norm.forward


# Output elements one Conv2d call of ``_conv3d_by_taps`` makes at most (frames are batched
# up to this, so the float32 sum stays small).
TAPS_CHUNK_ELEMENTS = 64 * 2**20


def _conv3d_by_taps(self, hidden_states: torch.Tensor) -> torch.Tensor:
    """``nn.Conv3d.forward`` (batch 1, zero padding) as a sum of Conv2d over the kernel's
    temporal taps, accumulated in float32 and rounded once.

    Metal uses contiguous Conv2d weights for each tap to bound the convolution workspace.
    The latent upscaler replicates the first and last latent before applying its taps."""
    edge = getattr(self, "temporal_pad", 0)
    if edge:
        # Kandinsky6SRLatentUpscalerConv3d contributes replicate padding in its forward.
        first = hidden_states[:, :, :1].expand(-1, -1, edge, -1, -1)
        last = hidden_states[:, :, -1:].expand(-1, -1, edge, -1, -1)
        hidden_states = torch.cat((first, hidden_states, last), dim=2)
    batch, _, frames, height, width = hidden_states.shape
    if batch != 1:
        raise ValueError("The Conv2d form of the KVAE's convolutions takes one clip.")
    kt, kh, kw = self.kernel_size
    st, sh, sw = self.stride
    pt, ph, pw = self.padding
    if pt:
        hidden_states = F.pad(hidden_states, (0, 0, 0, 0, pt, pt))
        frames += 2 * pt
    out_frames = (frames - kt) // st + 1
    out_h = (height + 2 * ph - kh) // sh + 1
    out_w = (width + 2 * pw - kw) // sw + 1
    per_frame = self.out_channels * out_h * out_w
    step = max(1, TAPS_CHUNK_ELEMENTS // per_frame)
    clip = hidden_states[0]
    copy_opt = os.getenv("LOCALSR_DISABLE_TAPS_COPY_OPT") != "1"
    if copy_opt:
        # Transpose once across the whole clip instead of re-copying overlapping frames
        # for each temporal tap; when frames == 1, transpose(0, 1) is already contiguous.
        clip_tchw = clip.transpose(0, 1).contiguous()
        if step >= out_frames:
            total = None
            for tap in range(kt):
                first = tap
                picked = clip_tchw[first : first + (out_frames - 1) * st + 1 : st]
                if st > 1:
                    picked = picked.contiguous()
                part = F.conv2d(
                    picked,
                    self.tap_weights[tap],
                    self.bias if tap == 0 else None,
                    stride=(sh, sw),
                    padding=(ph, pw),
                )
                if kt == 1:
                    total = part
                elif total is None:
                    total = part.float()
                else:
                    total.add_(part)
                del part
            if total.dtype != hidden_states.dtype:
                total = total.to(hidden_states.dtype)
            out_5d = total.transpose(0, 1).unsqueeze(0)
            return out_5d if out_frames == 1 else out_5d.contiguous()
    else:
        clip_tchw = None
    output = torch.empty(
        (1, self.out_channels, out_frames, out_h, out_w),
        dtype=hidden_states.dtype,
        device=hidden_states.device,
    )
    for start in range(0, out_frames, step):
        stop = min(out_frames, start + step)
        total = None
        for tap in range(kt):
            first = start * st + tap
            if clip_tchw is not None:
                picked = clip_tchw[first : first + (stop - start - 1) * st + 1 : st]
                if st > 1:
                    picked = picked.contiguous()
            else:
                picked = (
                    clip[:, first : first + (stop - start - 1) * st + 1 : st]
                    .transpose(0, 1)
                    .contiguous()
                )
            part = F.conv2d(
                picked,
                self.tap_weights[tap],
                self.bias if tap == 0 else None,
                stride=(sh, sw),
                padding=(ph, pw),
            )
            if kt == 1:
                total = part
            elif total is None:
                total = part.float()
            else:
                total.add_(part)
            del part
        output[0, :, start:stop] = total.transpose(0, 1)
        del total
    return output


@contextmanager
def conv3d_by_taps(
    module: nn.Module, device: torch.device, *, restore: bool = True, force: bool = False
) -> Iterator[None]:
    """On an Apple GPU (or when ``force=True`` for ROCm/CUDA benchmarking), run the Conv3d
    layers of ``module`` as Conv2d taps (``_conv3d_by_taps``). Each layer's weight is stored
    per tap instead of once, in place, and put back afterwards unless ``restore`` is off."""
    import types

    if device.type != "mps" and not force:
        yield
        return
    convs = [
        m
        for m in module.modules()
        if isinstance(m, nn.Conv3d)
        and m.groups == 1
        and m.dilation == (1, 1, 1)
        and m.padding_mode == "zeros"
        and isinstance(m.padding, tuple)
    ]
    for conv in convs:
        weight = conv._parameters.pop("weight")
        conv.register_buffer("tap_weights", weight.data.permute(2, 0, 1, 3, 4).contiguous())
        del weight
        conv.forward = types.MethodType(_conv3d_by_taps, conv)
    try:
        yield
    finally:
        for conv in convs if restore else ():
            restored = conv.tap_weights.permute(1, 2, 0, 3, 4).contiguous()
            del conv.tap_weights, conv.forward
            conv._parameters["weight"] = nn.Parameter(restored, requires_grad=False)


def _kvae_rms_dispatch(
    norm_layer: nn.Module, hidden_states: torch.Tensor, *, apply_silu: bool
) -> torch.Tensor | None:
    if hidden_states.device.type == "mps":
        from localsr.core.metal_kernels import metal_rms_silu

        return metal_rms_silu(
            hidden_states, norm_layer.gamma, norm_layer.scale, apply_silu=apply_silu
        )
    if hidden_states.device.type == "cuda":
        from localsr.core.triton_kernels import triton_rms_silu

        return triton_rms_silu(
            hidden_states, norm_layer.gamma, norm_layer.scale, apply_silu=apply_silu
        )
    return None


def _make_fused_kvae_rms_forward(original):
    def _forward(self, hidden_states: torch.Tensor) -> torch.Tensor:
        out = _kvae_rms_dispatch(self, hidden_states, apply_silu=False)
        if out is not None:
            return out
        return original(hidden_states)

    return _forward


def _make_fused_kvae_resnet_forward(original):
    def _forward(
        self, hidden_states: torch.Tensor, cache: dict, zq: torch.Tensor | None = None
    ) -> torch.Tensor:
        if zq is not None or self.training or torch.is_grad_enabled():
            return original(hidden_states, cache, zq)
        residual = hidden_states
        h = _kvae_rms_dispatch(self.norm1, hidden_states, apply_silu=True)
        if h is None:
            h = F.silu(self.norm1(hidden_states))
        h = self.conv1(h, cache["conv1"])
        h2 = _kvae_rms_dispatch(self.norm2, h, apply_silu=True)
        if h2 is None:
            h2 = F.silu(self.norm2(h))
        h = self.conv2(h2, cache["conv2"])
        if self.in_channels != self.out_channels:
            residual = self.nin_shortcut(residual)
        return residual + h

    return _forward


ENABLE_FUSED_KVAE_NORMS_ENV = "LOCALSR_ENABLE_FUSED_KVAE_NORMS"


@contextmanager
def fused_kvae_norms(module: nn.Module, device: torch.device) -> Iterator[None]:
    """Fuse ``Kandinsky6VAERMSNorm`` (and encoder ``RMSNorm + SiLU``) on MPS/Triton.

    Opt-in via ``LOCALSR_ENABLE_FUSED_KVAE_NORMS=1`` (OFF by default on both MPS and
    CUDA until verified with real KVAE weights).
    """
    import types

    if device.type not in ("mps", "cuda") or os.getenv(ENABLE_FUSED_KVAE_NORMS_ENV) != "1":
        yield
        return
    rms_norms = [m for m in module.modules() if type(m).__name__ == "Kandinsky6VAERMSNorm"]
    resnets = [
        m
        for m in module.modules()
        if type(m).__name__ == "Kandinsky6SRResnetBlock3D"
        and type(m.norm1).__name__ == "Kandinsky6VAERMSNorm"
        and type(m.norm2).__name__ == "Kandinsky6VAERMSNorm"
    ]
    for norm in rms_norms:
        norm.forward = types.MethodType(_make_fused_kvae_rms_forward(norm.forward), norm)
    for block in resnets:
        block.forward = types.MethodType(_make_fused_kvae_resnet_forward(block.forward), block)
    try:
        yield
    finally:
        for block in resnets:
            del block.forward
        for norm in rms_norms:
            del norm.forward


def _clear_mlx_cache() -> None:
    import sys

    mx = sys.modules.get("mlx.core")
    if mx is None:
        return
    try:
        mx.clear_cache()
    except Exception:
        pass


def _try_mlx_encode_windows(
    models: KVSRModels,
    prepared: list[PreparedWindow],
    tick: Callable[[str, int, int], None],
) -> list[torch.Tensor | list[torch.Tensor] | None] | None:
    if (
        models.device.type != "mps"
        or not models.staged
        or models.stream_blocks
        or models.vae_path is None
        or os.environ.get("LOCALSR_KVSR_MLX_VAE", "1") == "0"
        or os.environ.get("LOCALSR_KVSR_MLX_VAE_ENCODE", "0") == "0"
    ):
        return None
    try:
        import mlx.core as mx

        from .mlx_kvae import load_mlx_kvae_encoder, mlx_kvae_enabled

        if not mlx_kvae_enabled() or not mx.is_available(mx.gpu):
            return None
        mx_dtype = mx.float16 if models.dtype == torch.float16 else mx.bfloat16
        prev_limit = mx.set_cache_limit(256 * 2**20)
        if prev_limit < 256 * 2**20:
            mx.set_cache_limit(prev_limit)
        encoder = load_mlx_kvae_encoder(models.vae_path, mx_dtype, cancel_event=models.cancel_event)
    except KVSRCancelled:
        raise
    except Exception:
        return None
    try:
        latents: list[torch.Tensor | list[torch.Tensor] | None] = []
        with mx.stream(mx.gpu):
            for index, window in enumerate(prepared):
                grid = window.grid
                tiles = grid.tiles
                if not models.tiled_encode or len(tiles) == 1:
                    vid_mx = mx.array(window.video.numpy())
                    lat_mx = encoder.encode_video(vid_mx, models.vae_segment).astype(mx.float32)
                    mx.eval(lat_mx)
                    latents.append(torch.from_numpy(np.array(lat_mx)))
                else:
                    tile_lats = []
                    for top, left in tiles:
                        crop = window.video[
                            ..., top : top + grid.tile_height, left : left + grid.tile_width
                        ].contiguous()
                        lat_mx = encoder.encode_video(
                            mx.array(crop.numpy()), models.vae_segment
                        ).astype(mx.float32)
                        mx.eval(lat_mx)
                        tile_lats.append(torch.from_numpy(np.array(lat_mx)))
                        mx.clear_cache()
                    latents.append(tile_lats)
                window.video = None
                mx.clear_cache()
                tick("encoding", index + 1, len(prepared))
        return latents
    finally:
        del encoder
        mx.clear_cache()
        mx.set_cache_limit(prev_limit)


def _mlx_decode_tiled(
    decoder: Any, latents: torch.Tensor, segment: int, piece: int | tuple[int, int]
) -> torch.Tensor:
    import mlx.core as mx

    height, width = latents.shape[-2:]
    short, long = (piece, piece) if isinstance(piece, int) else piece
    limit_h, limit_w = (short, long) if height <= width else (long, short)
    if not short or (height <= limit_h and width <= limit_w):
        arr = decoder.decode_latents(mx.array(latents.float().numpy()), segment)
        mx.clear_cache()
        return torch.from_numpy(arr)
    if short <= DECODE_OVERLAP:
        raise ValueError(f"Decoder pieces need more than {DECODE_OVERLAP} latent pixels a side.")
    tile_h, tile_w = min(height, limit_h), min(width, limit_w)
    tops = compute_axis_starts(height, tile_h, DECODE_OVERLAP)
    lefts = compute_axis_starts(width, tile_w, DECODE_OVERLAP)
    f = SPATIAL_FACTOR
    rows = _normalised_feathers([top * f for top in tops], height * f, tile_h * f)
    cols = _normalised_feathers([left * f for left in lefts], width * f, tile_w * f)
    output: torch.Tensor | None = None
    for top, row in zip(tops, rows, strict=True):
        for left, col in zip(lefts, cols, strict=True):
            sub = latents[..., top : top + tile_h, left : left + tile_w].float().contiguous()
            part = torch.from_numpy(decoder.decode_latents(mx.array(sub.numpy()), segment))
            mx.clear_cache()
            if output is None:
                output = torch.zeros(*part.shape[:3], height * f, width * f)
            weight = torch.from_numpy(np.outer(row, col))
            output[..., top * f : (top + tile_h) * f, left * f : (left + tile_w) * f] += (
                part * weight
            )
            del part
    assert output is not None
    return output


def _mlx_decode_window(
    decoder: Any,
    window_tiles: list[torch.Tensor | None],
    window: PreparedWindow,
    segment: int,
    decode_tile: int | tuple[int, int],
    tick: Callable[[str, int, int], None],
) -> np.ndarray:
    from diffusers.pipelines.kandinsky6.pipeline_kandinsky6_sr import _hann_window_2d

    grid, scale = window.grid, window.scale
    tiles = grid.tiles
    count, out_height, out_width = window.count, window.out_height, window.out_width
    base_h, base_w = grid.base_height, grid.base_width
    hann = _hann_window_2d(base_h, base_w, torch.device("cpu"))
    weight = torch.zeros(grid.padded_height * scale, grid.padded_width * scale)
    for top, left in tiles:
        weight[top * scale : top * scale + base_h, left * scale : left * scale + base_w] += hann
    output = np.empty((count, out_height, out_width, 3), dtype=np.uint8)
    band = _RowBand(window.padded, base_h, grid.padded_width * scale)

    def hand_over(until: int) -> None:
        top_row, done = band.finish(until)
        rows = min(done.shape[2], out_height - top_row)
        if rows <= 0:
            return
        pixels = (
            done[:count, :, :rows, :out_width] / weight[top_row : top_row + rows, :out_width]
        ).clamp(-1, 1)
        output[:, top_row : top_row + rows] = (
            ((pixels + 1) * 127.5).round().clamp(0, 255).to(torch.uint8).permute(0, 2, 3, 1).numpy()
        )

    for index, (top, left) in enumerate(tiles):
        tick("decoding", index, len(tiles))
        if top * scale > band.top:
            hand_over(top * scale)
        tile_tensor = window_tiles[index]
        assert tile_tensor is not None
        decoded = _mlx_decode_tiled(decoder, tile_tensor, segment, decode_tile)[0]
        window_tiles[index] = None
        band.add(top * scale, left * scale, decoded.permute(1, 0, 2, 3) * hann)
        del decoded
    hand_over(band.top + base_h)
    tick("decoding", len(tiles), len(tiles))
    return output


def _try_mlx_decode_windows(
    models: KVSRModels,
    refined: list[list[torch.Tensor] | None],
    prepared: list[PreparedWindow],
    tick: Callable[[str, int, int], None],
    consume: Callable[[int, np.ndarray], None] | None,
) -> list[np.ndarray | None] | None:
    if (
        models.device.type != "mps"
        or not models.staged
        or models.stream_blocks
        or models.vae_path is None
        or os.environ.get("LOCALSR_KVSR_MLX_VAE", "1") == "0"
        or os.environ.get("LOCALSR_KVSR_MLX_VAE_DECODE", "1") == "0"
    ):
        return None
    try:
        import mlx.core as mx

        from .mlx_kvae import load_mlx_kvae_decoder, mlx_kvae_enabled

        if not mlx_kvae_enabled() or not mx.is_available(mx.gpu):
            return None
        mx_dtype = mx.float16 if models.dtype == torch.float16 else mx.bfloat16
        prev_limit = mx.set_cache_limit(128 * 2**20)
        if prev_limit < 128 * 2**20:
            mx.set_cache_limit(prev_limit)
        decoder = load_mlx_kvae_decoder(models.vae_path, mx_dtype, cancel_event=models.cancel_event)
    except KVSRCancelled:
        raise
    except Exception:
        return None
    try:
        results: list[np.ndarray | None] = []
        with mx.stream(mx.gpu):
            for w_idx, window in enumerate(prepared):
                window_tiles = refined[w_idx]
                assert window_tiles is not None
                output = _mlx_decode_window(
                    decoder,
                    window_tiles,
                    window,
                    models.vae_segment,
                    models.decode_tile,
                    tick,
                )
                refined[w_idx] = None
                frames_out: np.ndarray | None = output
                if consume is not None:
                    consume(w_idx, output)
                    frames_out = None
                results.append(frames_out)
        return results
    finally:
        del decoder
        mx.clear_cache()
        mx.set_cache_limit(prev_limit)


def release_cached(device: torch.device) -> None:
    """Hand the allocator's cached blocks back between stages, so their peaks do not stack."""
    import gc

    gc.collect()
    if device.type == "mps":
        if torch.backends.mps.is_available():
            torch.mps.synchronize()
            torch.mps.empty_cache()
        _clear_mlx_cache()
    elif device.type == "cuda":
        torch.cuda.empty_cache()


def output_geometry(height: int, width: int, resolution_scale: float) -> tuple[int, int, int, int]:
    """(model input height, width, model output height, width) for a frame and scale."""
    if resolution_scale not in RESOLUTION_SCALES:
        raise ValueError(f"resolution_scale must be 2, 2.25 or 4, not {resolution_scale}.")
    scale, pre = RESOLUTION_SCALES[resolution_scale]
    in_height, in_width = (
        (round(height * pre), round(width * pre)) if pre != 1.0 else (height, width)
    )
    return in_height, in_width, in_height * scale, in_width * scale


@dataclass
class PreparedWindow:
    """One window's frames as the model takes them, on the host: (1, 3, T, H, W) in
    [-1, 1], padded to the tile grid and to ``padded_frames``; the rest says how to crop."""

    video: torch.Tensor | None
    grid: TileGrid
    count: int
    padded: int
    out_height: int
    out_width: int

    @property
    def scale(self) -> int:
        return self.grid.scale

    def tile_area(self, index: int) -> tuple[int, int, int, int]:
        """(x, y, width, height) of tile ``index`` in model output pixels."""
        top, left = self.grid.tiles[index]
        scale = self.grid.scale
        x, y = min(left * scale, self.out_width), min(top * scale, self.out_height)
        right = min(left * scale + self.grid.base_width, self.out_width)
        bottom = min(top * scale + self.grid.base_height, self.out_height)
        return x, y, right - x, bottom - y


def prepare_window(
    frames: np.ndarray,
    resolution_scale: float,
    padded_frames: int,
    tile_sizes: tuple[tuple[int, int], ...],
) -> PreparedWindow:
    """``frames`` (T, H, W, 3) uint8 as ``padded_frames`` model frames (1 + 4k, the last
    frame repeated), as the pipeline's VideoProcessor gives them."""
    count, height, width = frames.shape[:3]
    if padded_frames < count or (padded_frames - 1) % 4:
        raise ValueError(f"A window of {count} frames cannot run as {padded_frames} frames.")
    scale, pre = RESOLUTION_SCALES[resolution_scale]
    in_height, in_width, out_height, out_width = output_geometry(height, width, resolution_scale)
    video = torch.from_numpy(np.ascontiguousarray(frames)).permute(0, 3, 1, 2).float()
    video = 2.0 * (video / 255.0) - 1.0
    if pre != 1.0:
        video = F.interpolate(
            video, size=(in_height, in_width), mode="bilinear", align_corners=False
        )
    grid = plan_tile_grid(in_height, in_width, scale, tile_sizes)
    video = pad_frames(video, grid.padded_height - in_height, grid.padded_width - in_width)
    if padded_frames > count:
        video = torch.cat([video, video[-1:].expand(padded_frames - count, -1, -1, -1)], dim=0)
    return PreparedWindow(
        video=video.permute(1, 0, 2, 3).unsqueeze(0).contiguous(),
        grid=grid,
        count=count,
        padded=padded_frames,
        out_height=out_height,
        out_width=out_width,
    )


def encode_window(
    vae: nn.Module,
    window: PreparedWindow,
    device: torch.device,
    segment: int,
    *,
    tiled: bool = False,
) -> torch.Tensor | list[torch.Tensor]:
    """Return CPU latents, encoding only a tile at a time for staged plans."""
    grid = window.grid
    tiles = grid.tiles
    if not tiled or len(tiles) == 1:
        return encode_latents(vae, window.video.to(device), segment).cpu()
    return [
        encode_latents(
            vae,
            window.video[..., top : top + grid.tile_height, left : left + grid.tile_width].to(
                device, memory_format=torch.contiguous_format
            ),
            segment,
        ).cpu()
        for top, left in tiles
    ]


def _latent_tile(
    latents: torch.Tensor | list[torch.Tensor], grid: TileGrid, index: int, top: int, left: int
) -> torch.Tensor:
    if isinstance(latents, list):
        return latents[index]
    return latents[
        ...,
        top // SPATIAL_FACTOR : (top + grid.tile_height) // SPATIAL_FACTOR,
        left // SPATIAL_FACTOR : (left + grid.tile_width) // SPATIAL_FACTOR,
    ]


def refine_window(
    transformer: nn.Module,
    upscaler: nn.Module | None,
    scheduler: Any,
    latents: torch.Tensor | list[torch.Tensor],
    window: PreparedWindow,
    noise: NoiseSource,
    device: torch.device,
    dtype: torch.dtype,
    *,
    tick: Callable[[str, int, int], None],
    tile_report: TileReport | None = None,
) -> list[torch.Tensor]:
    """Enlarge each tile's latents and refine them in the distilled two steps; the refined
    tiles (1, 64, t, h', w') go back to the host."""
    grid = window.grid
    tiles = grid.tiles
    steps = NUM_INFERENCE_STEPS
    refined = []
    for index, (top, left) in enumerate(tiles):
        area = window.tile_area(index)
        if tile_report is not None:
            tile_report("enhancing", "started", index, len(tiles), *area)
        crop = _latent_tile(latents, grid, index, top, left).to(device)
        lq = upscaler(crop) if upscaler is not None else crop
        lq = lq.to(dtype).permute(0, 2, 3, 4, 1)
        del crop
        sample = math.sqrt(1 - LQ_NOISE_SCALE**2) * lq + LQ_NOISE_SCALE * noise(
            index, tuple(lq.shape), device, dtype
        )
        del lq
        scheduler.set_timesteps(steps, device=device)
        for step, t in enumerate(scheduler.timesteps):
            tick("enhancing", index * steps + step, len(tiles) * steps)
            # [latent | anchor latent | anchor mask]; the release is anchor-free.
            anchor = torch.zeros_like(sample)
            anchor_mask = torch.zeros((*sample.shape[:-1], 1), dtype=dtype, device=device)
            prediction = transformer(
                hidden_states=torch.cat([sample, anchor, anchor_mask], dim=-1),
                timestep=t.expand(sample.shape[0]),
                return_dict=False,
            )[0]
            sample = scheduler.step(prediction, t, sample, return_dict=False)[0]
            del prediction, anchor, anchor_mask
        refined.append(sample.permute(0, 4, 1, 2, 3).cpu())
        del sample
        if tile_report is not None:
            tile_report("enhancing", "completed", index + 1, len(tiles), *area)
    tick("enhancing", len(tiles) * steps, len(tiles) * steps)
    return refined


DECODE_OVERLAP = 4


def _normalised_feathers(starts: list[int], length: int, tile: int) -> list[np.ndarray]:
    weights = _axis_feather_weights(starts, tile)
    total = np.zeros(length, dtype=np.float32)
    for start, weight in zip(starts, weights, strict=True):
        total[start : start + tile] += weight
    return [
        weight / total[start : start + tile] for start, weight in zip(starts, weights, strict=True)
    ]


def decode_tiled(
    vae: nn.Module, latents: torch.Tensor, segment: int, piece: int | tuple[int, int]
) -> torch.Tensor:
    """``decode_latents`` of (1, C, t, h, w) latents in spatial pieces of at most
    ``piece`` latent pixels, overlapping by ``DECODE_OVERLAP`` and blended linearly
    on the host. Rectangular pieces follow the orientation of the trained tile.
    Returns (1, 3, T, 16h, 16w) float32 on the host."""
    height, width = latents.shape[-2:]
    short, long = (piece, piece) if isinstance(piece, int) else piece
    limit_h, limit_w = (short, long) if height <= width else (long, short)
    if not short or (height <= limit_h and width <= limit_w):
        return decode_latents(vae, latents, segment)
    if short <= DECODE_OVERLAP:
        raise ValueError(f"Decoder pieces need more than {DECODE_OVERLAP} latent pixels a side.")
    tile_h, tile_w = min(height, limit_h), min(width, limit_w)
    tops = compute_axis_starts(height, tile_h, DECODE_OVERLAP)
    lefts = compute_axis_starts(width, tile_w, DECODE_OVERLAP)
    f = SPATIAL_FACTOR
    rows = _normalised_feathers([top * f for top in tops], height * f, tile_h * f)
    cols = _normalised_feathers([left * f for left in lefts], width * f, tile_w * f)
    output: torch.Tensor | None = None
    for top, row in zip(tops, rows, strict=True):
        for left, col in zip(lefts, cols, strict=True):
            piece = decode_latents(
                vae, latents[..., top : top + tile_h, left : left + tile_w], segment
            )
            if output is None:
                output = torch.zeros(*piece.shape[:3], height * f, width * f)
            weight = torch.from_numpy(np.outer(row, col))
            piece.mul_(weight)
            output[..., top * f : (top + tile_h) * f, left * f : (left + tile_w) * f] += piece
            del piece
    return output


GFX906_DECODE_INVALID_ERROR = (
    "Kandinsky VSR decode produced an invalid frame on this AMD card; "
    "try again or choose another model"
)
_GFX906_DECODE_CONSTANT_EPS = 1e-3


def _gfx906_bad_decoded_tile_reason(decoded: torch.Tensor, tile_latents: Any) -> str | None:
    """Return a reason if a gfx906 native-decoded tile has non-finite values or collapsed to a
    constant while its refined latents are not constant; otherwise None."""
    if not bool(torch.isfinite(decoded).all()):
        return "non-finite values"
    lo, hi = torch.aminmax(decoded)
    span = float((hi - lo).item())
    if span < _GFX906_DECODE_CONSTANT_EPS:
        latents_t = (
            tile_latents
            if isinstance(tile_latents, torch.Tensor)
            else tile_latents.to(torch.device("cpu"))
        )
        latent_std = (
            float(latents_t.float().std(correction=0).item()) if latents_t.numel() > 1 else 0.0
        )
        if latent_std > _GFX906_DECODE_CONSTANT_EPS:
            return f"constant output (span {span:.2e} from latents std {latent_std:.2e})"
    return None


def decode_window(
    vae: nn.Module,
    refined: list[torch.Tensor],
    window: PreparedWindow,
    device: torch.device,
    segment: int,
    decode_tile: int | tuple[int, int],
    *,
    tick: Callable[[str, int, int], None],
) -> np.ndarray:
    """Decode the refined tiles one at a time and blend them with the pipeline's Hann
    windows on the host, row of tiles by row. Returns (T, H', W', 3) uint8."""
    from diffusers.pipelines.kandinsky6.pipeline_kandinsky6_sr import _hann_window_2d

    grid, scale = window.grid, window.scale
    tiles = grid.tiles
    count, out_height, out_width = window.count, window.out_height, window.out_width
    base_h, base_w = grid.base_height, grid.base_width
    hann = _hann_window_2d(base_h, base_w, torch.device("cpu"))
    weight = torch.zeros(grid.padded_height * scale, grid.padded_width * scale)
    for top, left in tiles:
        weight[top * scale : top * scale + base_h, left * scale : left * scale + base_w] += hann
    output = np.empty((count, out_height, out_width, 3), dtype=np.uint8)
    band = _RowBand(window.padded, base_h, grid.padded_width * scale)

    def hand_over(until: int) -> None:
        top, done = band.finish(until)
        rows = min(done.shape[2], out_height - top)
        if rows <= 0:
            return
        pixels = (done[:count, :, :rows, :out_width] / weight[top : top + rows, :out_width]).clamp(
            -1, 1
        )
        output[:, top : top + rows] = (
            ((pixels + 1) * 127.5).round().clamp(0, 255).to(torch.uint8).permute(0, 2, 3, 1).numpy()
        )

    gfx906_native = is_rocm_gfx906(device.type, device.index, torch_module=torch)
    active_decode_tile = decode_tile
    oom_retried = False

    def _decode_one_tile(tile_latents_in: Any) -> torch.Tensor:
        nonlocal active_decode_tile, oom_retried
        try:
            return decode_tiled(vae, tile_latents_in.to(device), segment, active_decode_tile)[
                0
            ].permute(1, 0, 2, 3)
        except (RuntimeError, MemoryError) as error:
            if not gfx906_native or oom_retried or not is_out_of_memory(error):
                raise
            smaller = next_smaller_native_decode_tile(
                active_decode_tile, tile_hw=tile_latents_in.shape[-2:]
            )
            if smaller is None:
                raise
            error = error.with_traceback(None)
            release_cached(device)
            logger.warning(
                "Kandinsky VSR 2.0 native Conv3d decode on gfx906 ran out of graphics "
                "memory at decode_tile=%s; retrying once with decode_tile=%d "
                "(MIOpen remains disabled).",
                active_decode_tile,
                smaller,
            )
            active_decode_tile = smaller
            oom_retried = True
            return decode_tiled(vae, tile_latents_in.to(device), segment, active_decode_tile)[
                0
            ].permute(1, 0, 2, 3)

    with native_conv3d_decode_context(device):
        for index, (top, left) in enumerate(tiles):
            tick("decoding", index, len(tiles))
            if top * scale > band.top:
                hand_over(top * scale)
            tile_latents = refined[index]
            decoded = _decode_one_tile(tile_latents)
            if gfx906_native:
                bad_reason = _gfx906_bad_decoded_tile_reason(decoded, tile_latents)
                if bad_reason is not None:
                    logger.warning(
                        "Kandinsky VSR 2.0 native Conv3d decode on gfx906 produced an "
                        "invalid tile %d/%d (%s); retrying that tile once.",
                        index + 1,
                        len(tiles),
                        bad_reason,
                    )
                    del decoded
                    release_cached(device)
                    decoded = _decode_one_tile(tile_latents)
                    retry_reason = _gfx906_bad_decoded_tile_reason(decoded, tile_latents)
                    if retry_reason is not None:
                        del decoded
                        raise RuntimeError(GFX906_DECODE_INVALID_ERROR)
            refined[index] = None
            decoded.mul_(hann)
            band.add(top * scale, left * scale, decoded)
            del decoded
    hand_over(band.top + base_h)
    tick("decoding", len(tiles), len(tiles))
    return output


@torch.no_grad()
def run_window(
    models: KVSRModels,
    frames: np.ndarray,
    resolution_scale: float,
    *,
    padded_frames: int,
    noise: NoiseSource,
    report: StageReport | None = None,
    tile_report: TileReport | None = None,
    check: Callable[[], None] | None = None,
) -> np.ndarray:
    """Super-resolve one window: ``frames`` (T, H, W, 3) uint8, run as ``padded_frames``
    model frames (1 + 4k, the last frame repeated). Returns (T, H', W', 3) uint8 at
    ``resolution_scale`` times the input (2.25: 2x a 1.125x bilinear enlargement)."""
    return run_windows(
        models,
        [frames],
        resolution_scale,
        padded_frames=[padded_frames],
        noises=[noise],
        report=report,
        tile_report=tile_report,
        check=check,
    )[0]


@torch.no_grad()
def run_windows(
    models: KVSRModels,
    clips: list[np.ndarray],
    resolution_scale: float,
    *,
    padded_frames: list[int],
    noises: list[NoiseSource],
    report: StageReport | None = None,
    tile_report: TileReport | None = None,
    check: Callable[[], None] | None = None,
    consume: Callable[[int, np.ndarray], None] | None = None,
) -> list[np.ndarray | None]:
    """Super-resolve several windows stage by stage: every window is encoded, then every
    window refined, then every window decoded, so each stage's weights are loaded once for
    all of them. Between stages only latents wait on the host. ``consume`` takes each
    decoded window as it is done (the result then holds None for it)."""

    def tick(stage: str, done: int, total: int) -> None:
        if check is not None:
            check()
        if report is not None:
            report(stage, done, total)

    device, dtype = models.device, models.dtype
    scale = RESOLUTION_SCALES[resolution_scale][0]
    prepared = [
        prepare_window(clip, resolution_scale, padded, models.tile_sizes)
        for clip, padded in zip(clips, padded_frames, strict=True)
    ]
    tick("encoding", 0, len(prepared))
    restore_taps = not models.staged or models.host_cache
    mlx_latents = _try_mlx_encode_windows(models, prepared, tick)
    if mlx_latents is not None:
        latents = mlx_latents
    else:
        latents: list[torch.Tensor | list[torch.Tensor] | None] = []
        with (
            models.encoder_stage() as vae,
            fused_kvae_norms(vae.encoder, device),
            (
                band_convolutions(vae.encoder)
                if models.stream_blocks and device.type == "cuda"
                else conv3d_by_taps(vae.encoder, device, restore=restore_taps)
            ),
            paced(vae.encoder, device),
        ):
            for index, window in enumerate(prepared):
                latents.append(
                    encode_window(
                        vae, window, device, models.vae_segment, tiled=models.tiled_encode
                    )
                )
                window.video = None  # the frames are not needed any more
                tick("encoding", index + 1, len(prepared))
            del vae
    refined: list[list[torch.Tensor] | None] = []
    tick("enhancing", 0, 0)
    if models.stream_blocks:
        # Both stages process every tile before releasing weights. Only the enlarged latents
        # cross between them, so the 4x bank and the DiT never share graphics memory.
        with (
            models.streamed_upscaler_stage(scale) as upscaler,
            lean_upscaler(upscaler),
            paced(upscaler, device),
        ):
            for index, window in enumerate(prepared):
                enlarged = []
                for tile, (top, left) in enumerate(window.grid.tiles):
                    tick("enhancing", 0, len(window.grid.tiles) * NUM_INFERENCE_STEPS)
                    crop = _latent_tile(latents[index], window.grid, tile, top, left)
                    enlarged.append(upscaler(crop.to(device)).to(dtype).cpu())
                latents[index] = enlarged
            del upscaler
    with (
        models.refine_stage(scale) as (transformer, upscaler),
        lean_upscaler(upscaler) if upscaler is not None else nullcontext(),
        (
            conv3d_by_taps(upscaler, device, restore=restore_taps)
            if upscaler is not None
            else nullcontext()
        ),
        paced(transformer, device),
        paced(upscaler, device) if upscaler is not None else nullcontext(),
    ):
        for index, window in enumerate(prepared):
            refined.append(
                refine_window(
                    transformer, upscaler, models.scheduler, latents[index], window,
                    noises[index], device, dtype, tick=tick, tile_report=tile_report,
                )
            )  # fmt: skip
            latents[index] = None
        del transformer, upscaler
    if not models.staged and not models.offload and device.type == "cuda":
        # Hand unused allocator blocks from refine back before KVAE decode peaks.
        release_cached(device)
    tick("decoding", 0, 0)
    mlx_results = _try_mlx_decode_windows(models, refined, prepared, tick, consume)
    if mlx_results is not None:
        return mlx_results
    results: list[np.ndarray | None] = []
    with (
        models.decoder_stage() as vae,
        lean_decoder(vae.decoder),
        fused_kvae_norms(vae.decoder, device),
        (
            band_convolutions(vae.decoder)
            if models.stream_blocks or gfx906_banded_decode_enabled(device)
            else conv3d_by_taps(vae.decoder, device, restore=restore_taps)
        ),
        host_causal_padding(vae.decoder, device) if models.host_decode_cache else nullcontext(),
        paced(vae.decoder, device, release=True),
    ):
        for index, window in enumerate(prepared):
            frames = decode_window(
                vae, refined[index], window, device, models.vae_segment, models.decode_tile,
                tick=tick,
            )  # fmt: skip
            refined[index] = None
            if consume is not None:
                consume(index, frames)
                frames = None
            results.append(frames)
        del vae
    return results
