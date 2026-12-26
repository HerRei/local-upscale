"""Memory plans for Kandinsky ImageSR.

The plans reduce the memory needed by the resident pipeline (``engine.py``):

- **Block streaming**: the 50 transformer blocks stay in host memory (pinned on CUDA and
  ROCm); each one is copied into one of two device slots just before it runs, and on CUDA and
  ROCm the next block is copied on a side stream while the current one computes. The slots run
  the blocks' own code on the same values, so the output is the resident output.
- **Chunked attention**: the transformer's self-attention takes its 4096 queries in chunks, so
  the score matrix (20 x 4096 x 4096) is never whole where no fused kernel exists (Apple GPUs,
  older cards). Every query row's softmax is the same.
- **Banded VAE**: the VAE's convolutions at 256 px and more run in horizontal bands with a
  one-row halo, and each GroupNorm uses the statistics of the whole tensor (gathered band by
  band). Rounding changes the latent, and the released transformer can amplify that change.
- **Direct Q8 expansion**: Q8 weights expand straight into the compute dtype (the FP32 product
  is exact and rounded once, as before) without the FP32 copies of the whole layer.

``LowMemoryPlan`` says which are on; ``apply_plan`` puts a plan on a loaded pipeline.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import dataclass

import torch
import torch.nn as nn
import torch.nn.functional as F

# Below this many rows a VAE tensor is processed whole (the latent-size mid block, 128 px).
BAND_MIN_ROWS = 256


@dataclass(frozen=True)
class LowMemoryPlan:
    """Which memory savers run. The default is the resident pipeline."""

    stream_blocks: bool = False
    attention_chunk: int | None = None
    vae_band_rows: int | None = None
    direct_q8: bool = False
    # With streaming: the Q8 blocks stay in the memory-mapped GGUF file instead of a host copy,
    # so the system can drop and re-read them; see MappedQ8Linear.
    mapped: bool = False
    # Diffusers tiling for 4B, or the overlapping VAE patch side for Flash.
    vae_tile: int | None = None
    # Keep the VAE on CPU except during encode/decode so it does not stack with DiT memory.
    stage_vae: bool = False
    # Band only the VAE decoder (keeps whole-tile encode latent exact while shrinking decode peak).
    vae_decode_band_rows: int | None = None

    @classmethod
    def parse(cls, text: str | None) -> LowMemoryPlan:
        """``"stream,attn:1024,vae:128,direct,map,vae_tile:512,stage_vae"``; empty, None or
        ``"resident"`` is the resident plan."""
        values: dict = {}
        for part in (text or "").split(","):
            part = part.strip()
            if not part or part == "resident":
                continue
            name, _, number = part.partition(":")
            if name == "stream":
                values["stream_blocks"] = True
            elif name == "attn":
                values["attention_chunk"] = int(number)
            elif name == "vae":
                values["vae_band_rows"] = int(number)
            elif name == "direct":
                values["direct_q8"] = True
            elif name == "map":
                values["mapped"] = True
            elif name == "vae_tile":
                values["vae_tile"] = int(number)
            elif name == "stage_vae":
                values["stage_vae"] = True
            elif name == "vae_decode":
                values["vae_decode_band_rows"] = int(number)
            else:
                raise ValueError(f"Unknown low-memory option {part!r}")
        return cls(**values)

    @property
    def is_resident(self) -> bool:
        return self == LowMemoryPlan()

    def __str__(self) -> str:
        """The plan as ``parse`` reads it, for the job log."""
        parts = ["stream"] if self.stream_blocks else []
        if self.attention_chunk:
            parts.append(f"attn:{self.attention_chunk}")
        if self.vae_band_rows:
            parts.append(f"vae:{self.vae_band_rows}")
        if self.vae_decode_band_rows:
            parts.append(f"vae_decode:{self.vae_decode_band_rows}")
        if self.direct_q8:
            parts.append("direct")
        if self.mapped:
            parts.append("map")
        if self.vae_tile:
            parts.append(f"vae_tile:{self.vae_tile}")
        if self.stage_vae:
            parts.append("stage_vae")
        return ",".join(parts) or "resident"


# ----- block streaming ------------------------------------------------------------------------


def _tensors(module: nn.Module) -> dict[str, torch.Tensor]:
    named = dict(module.named_parameters())
    named.update(dict(module.named_buffers()))
    return named


class StreamedBlocks(nn.Module):
    """Stands in for ``visual_transformer_blocks``: iterating it yields two device slots in
    turn, each holding the next block's weights by the time the caller runs it."""

    def __init__(
        self,
        blocks: nn.ModuleList,
        device: torch.device,
        *,
        pin: bool | None = None,
        consume: bool = True,
    ):
        super().__init__()
        if len(blocks) == 0:
            raise ValueError("No blocks to stream.")
        self.device = torch.device(device)
        if pin is None:
            pin = self.device.type == "cuda"
        signatures = [
            {name: (tuple(t.shape), t.dtype) for name, t in _tensors(block).items()}
            for block in blocks
        ]
        if any(signature != signatures[0] for signature in signatures):
            raise ValueError("Streamed blocks must all have the same tensors.")
        host: list[dict[str, torch.Tensor]] = []
        for block in blocks:
            tensors = _tensors(block)
            state = {}
            for name, tensor in tensors.items():
                value = tensor.detach().to("cpu")
                if pin:
                    value = value.pin_memory()
                state[name] = value
            host.append(state)
            if consume and block is not blocks[0]:
                # Let go of the block's own copy now (the first one is the slots' template), so
                # loading never holds two copies of the weights in host memory.
                block.to("meta")
        # Host copies are plain attributes: moving the module does not move them.
        object.__setattr__(self, "_host", host)
        template = copy.deepcopy(blocks[0])
        if consume:
            blocks[0].to("meta")
        self._cuda = self.device.type == "cuda"
        # CUDA/ROCm overlaps copy and compute across two slots; MPS and CPU run synchronously
        # and only need one device slot (saving one full block of unified memory on Macs).
        slot_count = 2 if self._cuda else 1
        self.slots = nn.ModuleList(
            [copy.deepcopy(template).to(self.device) for _ in range(slot_count)]
        )
        del template
        self._slot_tensors = [_tensors(slot) for slot in self.slots]
        self._copy_stream = torch.cuda.Stream(self.device) if self._cuda else None
        if self._copy_stream is not None and not consume:
            # A cancelled iteration can drop the slots with a prefetch still queued.
            for state in self._slot_tensors:
                for tensor in state.values():
                    tensor.record_stream(self._copy_stream)
        self.copied_bytes = 0

    def __len__(self) -> int:
        return len(self._host)

    def _load(self, index: int, slot: int) -> None:
        targets = self._slot_tensors[slot]
        for name, value in self._host[index].items():
            targets[name].copy_(value, non_blocking=self._cuda)
            self.copied_bytes += value.numel() * value.element_size()

    def __iter__(self) -> Iterator[nn.Module]:
        count = len(self._host)
        if not self._cuda:
            for index in range(count):
                self._load(index, 0)
                yield self.slots[0]
            return
        compute = torch.cuda.current_stream(self.device)
        copier = self._copy_stream
        ready = [torch.cuda.Event(), torch.cuda.Event()]
        free = [torch.cuda.Event(), torch.cuda.Event()]
        copier.wait_stream(compute)
        with torch.cuda.stream(copier):
            for index in range(min(2, count)):
                self._load(index, index)
                ready[index].record(copier)
        for index in range(count):
            slot = index % 2
            compute.wait_event(ready[slot])
            yield self.slots[slot]
            # The caller has queued block ``index``; its slot takes block index + 2 after it.
            free[slot].record(compute)
            following = index + 2
            if following < count:
                copier.wait_event(free[slot])
                with torch.cuda.stream(copier):
                    self._load(following, slot)
                    ready[slot].record(copier)
        # Host buffers stay alive; make later work on the slots wait for the last copies.
        compute.wait_stream(copier)


def stream_transformer_blocks(
    transformer: nn.Module, device: torch.device, *, pin: bool | None = None
) -> StreamedBlocks:
    """Move ``transformer`` to ``device`` except its blocks, which then stream from the host."""
    blocks = transformer.visual_transformer_blocks
    if isinstance(blocks, StreamedBlocks):
        return blocks
    streamed = StreamedBlocks(blocks, device, pin=pin)
    transformer.visual_transformer_blocks = streamed
    for name, child in transformer.named_children():
        if name != "visual_transformer_blocks":
            child.to(device)
    for name, buffer in list(transformer.named_buffers(recurse=False)):
        transformer._buffers[name] = buffer.to(device)
    return streamed


# ----- chunked transformer attention ---------------------------------------------------------


class ChunkedKandinskyAttention:
    """``Kandinsky5AttnProcessor`` for self-attention without a sparse mask, with the queries
    in chunks of ``chunk`` (Diffusers' native backend: one SDPA call over all of them)."""

    def __init__(self, chunk: int, *, cross_attention: bool = False) -> None:
        if chunk < 1:
            raise ValueError("The attention chunk must be at least one query.")
        self.chunk = chunk
        self.cross_attention = cross_attention

    def __call__(
        self, attn, hidden_states, encoder_hidden_states=None, rotary_emb=None, sparse_params=None
    ):
        if sparse_params is not None or (
            encoder_hidden_states is not None and not self.cross_attention
        ):
            raise ValueError("The chunked attention covers self-attention without a mask only.")
        source = hidden_states if encoder_hidden_states is None else encoder_hidden_states
        query = attn.to_query(hidden_states).unflatten(-1, (attn.num_heads, -1))
        key = attn.to_key(source).unflatten(-1, (attn.num_heads, -1))
        value = attn.to_value(source).unflatten(-1, (attn.num_heads, -1))
        query = attn.query_norm(query.float()).type_as(query)
        key = attn.key_norm(key.float()).type_as(key)

        def apply_rotary(x, rope):
            x_ = x.reshape(*x.shape[:-1], -1, 1, 2).to(torch.float32)
            x_out = (rope * x_).sum(dim=-1)
            return x_out.reshape(*x.shape).to(torch.bfloat16)

        if rotary_emb is not None:
            query = apply_rotary(query, rotary_emb).type_as(query)
            key = apply_rotary(key, rotary_emb).type_as(key)
        query, key, value = (x.permute(0, 2, 1, 3) for x in (query, key, value))
        parts = [
            F.scaled_dot_product_attention(part, key, value, dropout_p=0.0, is_causal=False)
            for part in query.split(self.chunk, dim=2)
        ]
        hidden_states = torch.cat(parts, dim=2).permute(0, 2, 1, 3)
        return attn.out_layer(hidden_states.flatten(-2, -1))


def chunk_transformer_attention(
    transformer: nn.Module, chunk: int, *, cross_attention: bool = False
) -> None:
    from diffusers.models.transformers.transformer_kandinsky import Kandinsky5Attention

    for module in transformer.modules():
        if isinstance(module, Kandinsky5Attention):
            module.set_processor(ChunkedKandinskyAttention(chunk, cross_attention=cross_attention))


# ----- banded VAE -----------------------------------------------------------------------------


def _bands(height: int, rows: int) -> list[tuple[int, int]]:
    return [(top, min(top + rows, height)) for top in range(0, height, rows)]


def _group_stats(x: torch.Tensor, groups: int, eps: float, rows: int):
    """Per-group mean and 1/std of ``x`` (N, C, H, W) as F.group_norm takes them, gathered in
    row bands with FP32 partial sums (Chan's pairwise combination)."""
    n, c, h, w = x.shape
    count = torch.zeros((), dtype=torch.float32, device=x.device)
    mean = torch.zeros(n, groups, dtype=torch.float32, device=x.device)
    m2 = torch.zeros(n, groups, dtype=torch.float32, device=x.device)
    for top, bottom in _bands(h, rows):
        part = x[:, :, top:bottom].float().reshape(n, groups, -1)
        part_count = float(part.shape[-1])
        part_var, part_mean = torch.var_mean(part, dim=-1, unbiased=False)
        total = count + part_count
        delta = part_mean - mean
        mean = mean + delta * (part_count / total)
        m2 = m2 + part_var * part_count + delta * delta * (count * part_count / total)
        count = total
        del part
    var = m2 / count
    return mean, torch.rsqrt(var + eps)


def _normalize(x: torch.Tensor, norm: nn.GroupNorm, stats, act: nn.Module | None):
    """GroupNorm of a band with whole-tensor statistics (computed in FP32), then the
    activation, rounded to the dtype the whole tensor's GroupNorm would give."""
    mean, rstd = stats
    n, c, h, w = x.shape
    groups = norm.num_groups
    compute = torch.float32
    shaped = x.to(compute).reshape(n, groups, c // groups, h, w)
    normed = (shaped - mean.view(n, groups, 1, 1, 1)) * rstd.view(n, groups, 1, 1, 1)
    normed = normed.reshape(n, c, h, w)
    if norm.affine:
        normed = normed * norm.weight.to(compute).view(1, c, 1, 1) + norm.bias.to(compute).view(
            1, c, 1, 1
        )
    # The dtype F.group_norm gives here: autocast keeps it in FP32 on CUDA, not on the CPU.
    out_dtype = F.group_norm(x[:1, :, :1, :1], groups, norm.weight, norm.bias, norm.eps).dtype
    normed = normed.to(out_dtype)
    return act(normed) if act is not None else normed


def _autocast_dtype(device_type: str) -> torch.dtype | None:
    """The low dtype autocast casts convolutions to on ``device_type``, or None when it is off."""
    try:
        if torch.is_autocast_enabled(device_type):
            return torch.get_autocast_dtype(device_type)
    except RuntimeError:  # a device autocast does not know (meta)
        pass
    return None


def _conv_band(
    conv: nn.Conv2d, source: torch.Tensor, top: int, bottom: int, prepare
) -> torch.Tensor:
    """Rows ``top:bottom`` of ``conv(prepare(source))`` for a 3x3 (padding 1) or 1x1 conv."""
    height = source.shape[2]
    halo = conv.kernel_size[0] // 2
    start, stop = max(0, top - halo), min(height, bottom + halo)
    band = prepare(source[:, :, start:stop])
    pad_top = halo - (top - start)
    pad_bottom = halo - (stop - bottom)
    if pad_top or pad_bottom:
        band = F.pad(band, (0, 0, pad_top, pad_bottom))
    padding = conv.padding if isinstance(conv.padding, tuple) else (conv.padding, conv.padding)
    weight, bias = conv.weight, conv.bias
    low = _autocast_dtype(band.device.type)
    if low is not None:
        band, weight = band.to(low), weight.to(low)
        bias = None if bias is None else bias.to(low)
    elif band.dtype != weight.dtype:
        band = band.to(weight.dtype)
    return F.conv2d(band, weight, bias, conv.stride, (0, padding[1]), conv.dilation, conv.groups)


def _resnet(resnet: nn.Module, box: list, rows: int) -> torch.Tensor:
    """Diffusers' ResnetBlock2D (no time embedding, no up/down sampling) in row bands."""
    if (
        resnet.upsample is not None
        or resnet.downsample is not None
        or resnet.time_emb_proj is not None
    ):
        raise ValueError("Banded resnets cover the VAE's plain blocks only.")
    x = box.pop()
    n, _, h, w = x.shape
    act = resnet.nonlinearity
    stats1 = _group_stats(x, resnet.norm1.num_groups, resnet.norm1.eps, rows)
    out_channels = resnet.conv1.out_channels
    h1 = None
    out = None
    for top, bottom in _bands(h, rows):
        part = _conv_band(
            resnet.conv1, x, top, bottom, lambda b: _normalize(b, resnet.norm1, stats1, act)
        )
        if h1 is None:
            h1 = torch.empty(n, out_channels, h, w, dtype=part.dtype, device=x.device)
        h1[:, :, top:bottom] = part
        del part
        if resnet.conv_shortcut is not None:
            short = _conv_band(resnet.conv_shortcut, x, top, bottom, lambda b: b)
            if out is None:
                out = torch.empty(n, out_channels, h, w, dtype=short.dtype, device=x.device)
            out[:, :, top:bottom] = short
            del short
    if out is None:
        out = x  # no shortcut: the input is the residual; nothing else holds it
    del x
    stats2 = _group_stats(h1, resnet.norm2.num_groups, resnet.norm2.eps, rows)
    for top, bottom in _bands(h, rows):
        part = _conv_band(
            resnet.conv2,
            h1,
            top,
            bottom,
            lambda b: resnet.dropout(_normalize(b, resnet.norm2, stats2, act)),
        )
        out[:, :, top:bottom] = (out[:, :, top:bottom] + part) / resnet.output_scale_factor
        del part
    return out


def _upsample(upsampler: nn.Module, box: list, rows: int) -> torch.Tensor:
    """Nearest 2x and the 3x3 conv of Diffusers' Upsample2D, in output row bands."""
    x = box.pop()
    n, c, h, w = x.shape
    conv = upsampler.conv
    out = None
    for top, bottom in _bands(2 * h, rows):
        start, stop = max(0, top - 1), min(2 * h, bottom + 1)
        source = x[:, :, start // 2 : (stop + 1) // 2]
        enlarged = F.interpolate(source, scale_factor=2.0, mode="nearest")
        offset = start - 2 * (start // 2)
        enlarged = enlarged[:, :, offset : offset + (stop - start)]
        pad_top, pad_bottom = 1 - (top - start), 1 - (stop - bottom)
        if pad_top or pad_bottom:
            enlarged = F.pad(enlarged, (0, 0, pad_top, pad_bottom))
        weight, bias = conv.weight, conv.bias
        low = _autocast_dtype(enlarged.device.type)
        if low is not None:
            enlarged, weight = enlarged.to(low), weight.to(low)
            bias = None if bias is None else bias.to(low)
        elif enlarged.dtype != weight.dtype:
            enlarged = enlarged.to(weight.dtype)
        part = F.conv2d(enlarged, weight, bias, 1, (0, 1))
        del enlarged
        if out is None:
            out = torch.empty(n, part.shape[1], 2 * h, 2 * w, dtype=part.dtype, device=x.device)
        out[:, :, top:bottom] = part
        del part
    del x
    return out


def _downsample(downsampler: nn.Module, box: list, rows: int) -> torch.Tensor:
    """Diffusers' Downsample2D (pad right and bottom by one, 3x3 conv of stride 2) in bands."""
    x = box.pop()
    n, c, h, w = x.shape
    conv = downsampler.conv
    out_h = h // 2
    out = None
    for top, bottom in _bands(out_h, max(1, rows // 2)):
        start, stop = 2 * top, min(h, 2 * bottom + 1)
        band = x[:, :, start:stop]
        pad_bottom = (2 * bottom + 1) - stop
        band = F.pad(band, (0, 1, 0, pad_bottom))
        part = conv(band)
        if out is None:
            out = torch.empty(
                n, part.shape[1], out_h, part.shape[3], dtype=part.dtype, device=x.device
            )
        out[:, :, top:bottom] = part
        del part, band
    del x
    return out


def _norm_act_conv(norm, act, conv, box: list, rows: int) -> torch.Tensor:
    x = box.pop()
    stats = _group_stats(x, norm.num_groups, norm.eps, rows)
    parts = [
        _conv_band(conv, x, top, bottom, lambda b: _normalize(b, norm, stats, act))
        for top, bottom in _bands(x.shape[2], rows)
    ]
    del x
    return torch.cat(parts, dim=2)


def _large(x: torch.Tensor) -> bool:
    return x.shape[2] >= BAND_MIN_ROWS


def _step(banded, whole, module, sample: torch.Tensor, rows: int, large: bool) -> torch.Tensor:
    """``banded(module, box, rows)`` when ``large``, else the module itself. The input goes in
    a box the banded function empties, so it is freed as soon as that function lets go."""
    if not large:
        return whole(sample)
    box = [sample]
    del sample
    return banded(module, box, rows)


def _release_mps(tensor: torch.Tensor) -> None:
    """Flush PyTorch's Metal allocator cache between banded VAE stages so dead band buffers
    do not stack with the next resolution's activations."""
    if tensor.device.type == "mps":
        torch.mps.empty_cache()


def banded_decode(decoder: nn.Module, z: torch.Tensor, rows: int) -> torch.Tensor:
    """Diffusers' Decoder.forward with every layer at 256 px or more in row bands."""
    sample = decoder.conv_in(z)
    sample = decoder.mid_block(sample, None)
    for up_block in decoder.up_blocks:
        for resnet in up_block.resnets:
            large = _large(sample)
            sample = _step(_resnet, lambda s, r=resnet: r(s, None), resnet, sample, rows, large)
            if large:
                _release_mps(sample)
        for upsampler in up_block.upsamplers or ():
            large = 2 * sample.shape[2] >= BAND_MIN_ROWS
            sample = _step(_upsample, upsampler, upsampler, sample, rows, large)
            if large:
                _release_mps(sample)
    tail = (decoder.conv_norm_out, decoder.conv_act, decoder.conv_out)
    return _step(
        lambda parts, box, r: _norm_act_conv(*parts, box, r),
        lambda s: decoder.conv_out(decoder.conv_act(decoder.conv_norm_out(s))),
        tail,
        sample,
        rows,
        _large(sample),
    )


def banded_encode(encoder: nn.Module, x: torch.Tensor, rows: int) -> torch.Tensor:
    """Diffusers' Encoder.forward with every layer at 256 px or more in row bands."""
    if _large(x):
        sample = torch.cat(
            [
                _conv_band(encoder.conv_in, x, top, bottom, lambda b: b)
                for top, bottom in _bands(x.shape[2], rows)
            ],
            dim=2,
        )
        _release_mps(sample)
    else:
        sample = encoder.conv_in(x)
    for down_block in encoder.down_blocks:
        for resnet in down_block.resnets:
            large = _large(sample)
            sample = _step(_resnet, lambda s, r=resnet: r(s, None), resnet, sample, rows, large)
            if large:
                _release_mps(sample)
        for downsampler in down_block.downsamplers or ():
            large = _large(sample)
            sample = _step(_downsample, downsampler, downsampler, sample, rows, large)
            if large:
                _release_mps(sample)
    sample = encoder.mid_block(sample)
    return encoder.conv_out(encoder.conv_act(encoder.conv_norm_out(sample)))


def use_banded_vae(vae: nn.Module, rows: int, *, encode: bool = True) -> None:
    """Make ``vae.decoder`` (and ``vae.encoder`` when ``encode``) run in bands of ``rows`` rows."""
    if rows < 2:
        raise ValueError("VAE bands need at least 2 rows.")
    encoder, decoder = vae.encoder, vae.decoder

    def decode(sample, latent_embeds=None):
        if latent_embeds is not None:  # spatial-norm decoders only; FLUX's VAE has none
            raise ValueError("The banded VAE decoder takes no latent embeddings.")
        return banded_decode(decoder, sample, rows)

    if encode:
        encoder.forward = lambda sample: banded_encode(encoder, sample, rows)
    decoder.forward = decode


# ----- direct Q8 expansion, memory-mapped Q8 and the plan -------------------------------------


class MappedQ8Linear(nn.Module):
    """A Q8_0 linear layer that keeps GGUF's own blocks (an FP16 scale, then 32 int8 values: 34
    bytes) as they are, for example as a view of the memory-mapped file: nothing is copied into
    host memory, and the system can drop the pages under pressure and read them back.

    The weight is expanded like ``Q8Linear`` with ``direct``: the same values, rounded once."""

    def __init__(
        self, in_features: int, out_features: int, compute_dtype: torch.dtype, raw: torch.Tensor
    ):
        super().__init__()
        from .engine import Q8_BLOCK, Q8_BLOCK_BYTES

        if (
            in_features % Q8_BLOCK
            or raw.dtype != torch.uint8
            or raw.numel() != out_features * (in_features // Q8_BLOCK) * Q8_BLOCK_BYTES
        ):
            raise ValueError("The Q8_0 blocks do not match the layer.")  # fmt: skip
        self.in_features = in_features
        self.out_features = out_features
        self.compute_dtype = compute_dtype
        self.register_buffer(
            "raw", raw.reshape(out_features, in_features // Q8_BLOCK, Q8_BLOCK_BYTES)
        )
        self.register_parameter("bias", None)

    def weight(self) -> torch.Tensor:
        values = self.raw[..., 2:].view(torch.int8)
        scales = self.raw[..., :2].view(torch.float16).to(torch.float32)
        out = torch.empty(
            (self.out_features, self.in_features), dtype=self.compute_dtype, device=self.raw.device
        )
        torch.mul(values, scales, out=out.view(self.out_features, -1, values.shape[-1]))
        return out

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        weight = self.weight()
        bias = None if self.bias is None else self.bias.to(weight.dtype)
        return F.linear(x.to(weight.dtype), weight, bias)


def apply_plan(pipeline: nn.Module, plan: LowMemoryPlan) -> None:
    """Put ``plan`` on a loaded ``KandinskyImageSR`` (whose transformer is on its device or,
    for streaming, may still be on the CPU)."""
    from .engine import Q8Linear, _release_cached

    transformer = pipeline.transformer
    if plan.direct_q8:
        for module in transformer.modules():
            if isinstance(module, Q8Linear):
                module.direct = True
    if plan.attention_chunk:
        chunk_transformer_attention(transformer, plan.attention_chunk)
    if plan.stream_blocks and pipeline.device.type != "cpu":
        stream_transformer_blocks(transformer, pipeline.device)
    if plan.vae_tile and getattr(pipeline, "flash", False):
        pipeline.vae_side = plan.vae_tile
    elif plan.vae_tile:
        pipeline.vae.enable_tiling()
        pipeline.vae.tile_sample_min_size = plan.vae_tile
        pipeline.vae.tile_latent_min_size = plan.vae_tile // 8
        pipeline.vae_tile_size = plan.vae_tile
        pipeline.vae_tiled = True
    if plan.vae_band_rows:
        use_banded_vae(pipeline.vae, plan.vae_band_rows)
    elif plan.vae_decode_band_rows:
        use_banded_vae(pipeline.vae, plan.vae_decode_band_rows, encode=False)
    if plan.stage_vae and pipeline.device.type != "cpu":
        pipeline.stage_vae = True
        pipeline.vae.to("cpu")
        _release_cached(pipeline.device)
    pipeline.low_memory = plan


# ----- choosing a plan ------------------------------------------------------------------------

_MIB = 2**20
# Live tensors of one 1024 px tile at their peak, in MiB, for BF16 or FP16 compute and VAE (decode
# under autocast): counted on the meta device (KLM scripts/memacct.py, raw/memacct.jsonl). The
# resident pipeline's peak is the attention scores on the math path (2 x 1280 MiB); with the
# attention in chunks and the whole-tile VAE it is the decoder's GroupNorm and SiLU at 1024 px
# (memacct q8_attn1024); with the banded VAE the decoder's full-size tensors at 1024 px.
_ACTIVATION_MIB = {"resident": 2826, "whole_vae": 2562, "savers": 1547, "small": 1291}
_TRANSFORMER_MIB = {True: 4047, False: 7563}  # all weights on the device: Q8, BF16
_BLOCK_MIB = {True: 80.7, False: 151.0}  # one of the 50 blocks
_OUTSIDE_BLOCKS_MIB = 10.4
_VAE_MIB = 160
# Meta-verified FP32 weights on CUDA (Q8 keeps int8 weights + fp16 scales and expands only
# unquantised layers by +39 MiB; the unquantised BF16 bundle doubles to 15,102 MiB; FLUX VAE
# doubles from 160 to 320 MiB).
_TRANSFORMER_FP32_MIB = {True: 4086, False: 15102}
_BLOCK_FP32_MIB = {True: 81.5, False: 301.8}
_OUTSIDE_BLOCKS_FP32_MIB = {True: 10.5, False: 11.4}
_VAE_FP32_MIB = 320
# CUDA FP32 live decode activations and caching-allocator headroom for one 1024 px tile,
# measured on Kaggle T4 (sm_75, Q8, FP32, efficient SDPA, l/080-rc2 382a272ac forced plans).
# Every plan peaks in vae.decode (streamed transformer peaks at 0.93 GiB allocated); the live
# part matches meta accounting (3075 / 2438 / 2246 MiB) and the allocator headroom is measured
# reserved - allocated at the decode peak (2588 / 2470 / 1262 / 1112 MiB; resident keeps 2735
# MiB so the resident estimate stays at 11.67 GiB, covering 9.932 GiB * 1.17 = 11.62 GiB).
_FP32_CUDA_LIVE_ACTIVATION_MIB = {
    "resident": 3075,
    "whole_vae": 3075,
    "savers": 2441,
    "small": 2249,
}
_FP32_CUDA_DECODE_HEADROOM_MIB = {
    "resident": 2735,
    "whole_vae": 2470,
    "savers": 1262,
    "small": 1112,
}
# CUDA emulated BF16 (math SDPA, e.g. forced LOCALSR_KANDINSKY_SR_CUDA_DTYPE=bf16 on sm_75):
# - resident: Kaggle T4 (RC2 018664145) measured 11.092 GiB (11,358 MiB) alloc / 12.934 GiB
#   (13,245 MiB) reserved -> 7,151 MiB live + 1,887 MiB allocator headroom = 15.13 GiB.
# - whole_vae: Kaggle T4 (382a272ac re-check) measured 7.22 GiB (7,393 MiB) alloc / 8.959 GiB
#   (9,174 MiB) reserved (9,335 MiB nvidia-smi) -> 7,061 MiB live + 1,781 MiB headroom = 10.48 GiB.
# - savers / small: unmeasured on emulated BF16; scaled from whole_vae by _ACTIVATION_MIB ratios.
_EMULATED_BF16_CUDA_LIVE_ACTIVATION_MIB = {
    "resident": 7151,
    "whole_vae": 7061,
    "savers": 4263,
    "small": 3558,
}
_EMULATED_BF16_CUDA_DECODE_HEADROOM_MIB = {
    "resident": 1887,
    "whole_vae": 1781,
    "savers": 1075,
    "small": 897,
}
# ROCm native BF16 with MIOpen FIND_MODE=FAST and MIOPEN_DEBUG_CONV_GEMM!=0 (RX 9060 XT gfx1200,
# lane 526): whole-tile 1024 px FLUX VAE decode allocates a 4.50 GiB MIOpen im2col workspace
# (256 * 3 * 3 * 1024^2 * 2 B). Measured Q8 peaks: resident 11.16 GiB alloc / 11.82 GiB reserved /
# 12.32 GiB KFD (13.15 GiB multi-tile); whole_vae 7.29 GiB alloc / 7.85 GiB reserved / 8.44 GiB
# card. Banded savers (vae:128) peaked at 2.17 / 2.72 GiB, small (vae:64) at 1.91 / 2.19
# GiB (allocated / reserved). Keep room above those reserved peaks too.
_ROCM_BF16_IM2COL_Q8_NEED_MIB = {
    "resident": 13824,
    "whole_vae": 8806,
    "savers": 3072,
    "small": 2560,
}


def _parse_cuda_device(
    device: str | torch.device, device_index: int | None = None
) -> tuple[str, int | None]:
    if isinstance(device, torch.device):
        return device.type, device.index if device_index is None else device_index
    kind, sep, rest = str(device).strip().partition(":")
    if device_index is None and sep and rest:
        try:
            device_index = int(rest)
        except ValueError:
            device_index = None
    return kind, device_index


def _rocm_im2col_active(device_kind: str, device_index: int | None = None) -> bool:
    import os

    from localsr.core.rocm_env import is_rocm_gfx906

    kind, index = _parse_cuda_device(device_kind, device_index)
    if kind != "cuda" or not bool(getattr(torch.version, "hip", None)):
        return False
    gemm = os.environ.get("MIOPEN_DEBUG_CONV_GEMM", "").strip()
    if gemm == "0":
        return False
    if not gemm:
        if index is None:
            try:
                index = torch.cuda.current_device()
            except (AssertionError, AttributeError, RuntimeError):
                index = 0
        if is_rocm_gfx906("cuda", index, torch_module=torch):
            return False
    return True


def _rocm_bf16_im2col_active(device_kind: str, dtype: str, device_index: int | None = None) -> bool:
    return dtype == "bf16" and _rocm_im2col_active(device_kind, device_index)


# Allocator and kernel workspace on top of the live tensors: the resident Q8 plan counts 7033 MiB
# and ran at an 8 GiB cap on ROCm with Diffusers' VAE tiling. This multiplier estimates
# workspace on discrete GPUs; the Metal table below uses separate real-weight measurements.
_OVERHEAD = 1.17
# Metal budgets for one tile of the real Q8 bundle on an M1 Pro (11.84 GiB working set,
# capped to 5.3 GiB for 8 GB-Mac simulation). Resident peaked at 9737 MiB (clean at 9.51 GiB).
# Mapped whole_vae was clean at 6.0 GiB (6.31–6.33 GiB phys peak). Below 6.0 GiB, banded
# decode only (vae_decode:128, keeping whole-tile encode exact) peaked at 4.07 GiB at both
# 1 MP and 4 MP; small (vae:64 with inter-stage MPS cache flush) peaked at 3.13 GiB (1 MP)
# and 3.54 GiB (4 MP); proactive 512 px VAE tiling + staged VAE peaked at 2.96–3.00 GiB.
# BF16 adds the weight difference for the device's single streamed slot.
_MPS_Q8_NEED_MIB = {
    "resident": 9737,
    "whole_vae": 6144,
    "vaedec128": 4608,
    "small": 4096,
    "tiled": 3584,
}
# CPU uses an FP32 VAE. Peaks are from KLM raw/memacct.jsonl (q8_fp32_cpu and
# q8_fp32_cpu_lowmem); the resident catalog value supersedes this estimate.
_CPU_ACTIVATION_MIB = {"resident": 3075, "savers": 2249}

# The ladder on graphics cards, largest need first. Streaming and the attention chunks keep the
# resident arithmetic (bit-identical on Apple GPUs); the banded VAE changes the latent the
# transformer sees, which the real model turns into a 38.57 dB difference from the
# resident tile (one 4× crop), so it comes only where the whole-tile VAE does not fit.
PLAN_LADDER: tuple[tuple[LowMemoryPlan, str], ...] = (
    (LowMemoryPlan(), "resident"),
    (LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True), "whole_vae"),
    (LowMemoryPlan(True, 1024, 128, True), "savers"),
    (LowMemoryPlan(True, 512, 64, True), "small"),
)
# The CPU has no device memory to stream into.
CPU_LADDER: tuple[tuple[LowMemoryPlan, str], ...] = (
    (LowMemoryPlan(), "resident"),
    (LowMemoryPlan(attention_chunk=1024, vae_band_rows=128, direct_q8=True), "savers"),
)


def plan_need_bytes(
    plan: LowMemoryPlan,
    activations: str,
    *,
    quantized: bool,
    device_kind: str = "cuda",
    compute_dtype: object = "bf16",
    sdpa_kind: str | None = None,
    device_index: int | None = None,
) -> int:
    """Memory one tile needs under ``plan`` on ``device_kind`` (weights on the device, live
    tensors, margin)."""
    from localsr.core.cuda_precision import normalize_compute_dtype, normalize_sdpa_kind

    device_kind, device_index = _parse_cuda_device(device_kind, device_index)
    dtype = normalize_compute_dtype(compute_dtype)
    sdpa = normalize_sdpa_kind(sdpa_kind)
    is_cuda_fp32 = device_kind == "cuda" and dtype == "fp32"

    def transformer_weights(q8: bool, *, fp32: bool = is_cuda_fp32) -> float:
        if plan.stream_blocks:
            slots = 2 if device_kind == "cuda" else 1
            if fp32:
                return _OUTSIDE_BLOCKS_FP32_MIB[q8] + slots * _BLOCK_FP32_MIB[q8]
            return _OUTSIDE_BLOCKS_MIB + slots * _BLOCK_MIB[q8]
        return _TRANSFORMER_FP32_MIB[q8] if fp32 else _TRANSFORMER_MIB[q8]

    weights = transformer_weights(quantized)
    if device_kind == "mps":
        extra_weights = weights - transformer_weights(True)
        return int((_MPS_Q8_NEED_MIB[activations] + extra_weights) * _MIB)
    if device_kind == "cpu":
        weights += 39 if quantized else 0  # FP32 Q8 bundle's unquantized transformer tensors
        return int((weights + 320 + _CPU_ACTIVATION_MIB[activations]) * _OVERHEAD * _MIB)
    if is_cuda_fp32:
        need = int(
            (
                weights
                + _VAE_FP32_MIB
                + _FP32_CUDA_LIVE_ACTIVATION_MIB[activations]
                + _FP32_CUDA_DECODE_HEADROOM_MIB[activations]
            )
            * _OVERHEAD
            * _MIB
        )
        if _rocm_im2col_active(device_kind, device_index) and activations in (
            "resident",
            "whole_vae",
        ):
            # FP32 doubles the 4.50 GiB workspace and ~2.45 GiB of live VAE activations.
            # Keep the T38 margin and substitute the actual FP32 weight sizes.
            base = _ROCM_BF16_IM2COL_Q8_NEED_MIB[activations]
            extra = weights - transformer_weights(True, fp32=False)
            need = max(need, int((base + extra + _VAE_MIB + (4.50 + 2.45) * 1024) * _MIB))
        return need
    im2col_need = 0
    if _rocm_bf16_im2col_active(device_kind, dtype, device_index):
        extra_weights = weights - transformer_weights(True)
        im2col_need = int((_ROCM_BF16_IM2COL_Q8_NEED_MIB[activations] + extra_weights) * _MIB)
    if device_kind == "cuda" and dtype == "bf16" and sdpa == "math":
        math_need = int(
            (
                weights
                + _VAE_MIB
                + _EMULATED_BF16_CUDA_LIVE_ACTIVATION_MIB[activations]
                + _EMULATED_BF16_CUDA_DECODE_HEADROOM_MIB[activations]
            )
            * _OVERHEAD
            * _MIB
        )
        return max(math_need, im2col_need)
    if im2col_need:
        return im2col_need
    return int((weights + _VAE_MIB + _ACTIVATION_MIB[activations]) * _OVERHEAD * _MIB)


def next_smaller_plan(
    plan: LowMemoryPlan,
    *,
    device_kind: str = "cuda",
    quantized: bool = True,
) -> LowMemoryPlan | None:
    """The next lighter plan in ``plan_ladder(device_kind, quantized=quantized)`` after
    ``plan``, or None when already smallest."""
    ladder = plan_ladder(device_kind, quantized=quantized)
    for index, (entry, _activations) in enumerate(ladder):
        if entry == plan:
            return ladder[index + 1][0] if index + 1 < len(ladder) else None
    return None


def plan_ladder(device_kind: str, *, quantized: bool) -> list[tuple[LowMemoryPlan, str]]:
    """The ladder for ``device_kind``. Apple GPUs stream a Q8 bundle's blocks from the
    memory-mapped file (unified memory: a host copy would take the memory the GPU uses) and
    step down through decode-only banding (vaedec128, 4.07 GiB peak), 64-row banding (small,
    3.54 GiB peak at 4 MP), and proactive 512 px VAE tiling + staged VAE (tiled, 2.96 GiB peak)
    for 8 GB and busy Macs."""
    if device_kind == "cpu":
        return list(CPU_LADDER)
    if device_kind != "mps":
        return list(PLAN_LADDER)
    return [
        (LowMemoryPlan(), "resident"),
        (
            LowMemoryPlan(
                stream_blocks=True,
                attention_chunk=1024,
                direct_q8=True,
                mapped=quantized,
            ),
            "whole_vae",
        ),
        (
            LowMemoryPlan(
                stream_blocks=True,
                attention_chunk=512,
                direct_q8=True,
                mapped=quantized,
                vae_decode_band_rows=128,
            ),
            "vaedec128",
        ),
        (
            LowMemoryPlan(
                stream_blocks=True,
                attention_chunk=512,
                vae_band_rows=64,
                direct_q8=True,
                mapped=quantized,
            ),
            "small",
        ),
        (
            LowMemoryPlan(
                stream_blocks=True,
                attention_chunk=512,
                direct_q8=True,
                mapped=quantized,
                vae_tile=512,
                stage_vae=True,
            ),
            "tiled",
        ),
    ]


def _resident_need_bytes(
    plan: LowMemoryPlan,
    activations: str,
    *,
    quantized: bool,
    resident_peak_bytes: int | None,
    device_kind: str,
    compute_dtype: object,
    sdpa_kind: str | None,
    device_index: int | None = None,
) -> int:
    from localsr.core.cuda_precision import normalize_compute_dtype, normalize_sdpa_kind

    device_kind, device_index = _parse_cuda_device(device_kind, device_index)
    dtype = normalize_compute_dtype(compute_dtype)
    sdpa = normalize_sdpa_kind(sdpa_kind)
    formula = plan_need_bytes(
        plan,
        activations,
        quantized=quantized,
        device_kind=device_kind,
        compute_dtype=dtype,
        sdpa_kind=sdpa,
        device_index=device_index,
    )
    if device_kind == "cuda" and (
        dtype == "fp32"
        or (dtype == "bf16" and sdpa == "math")
        or _rocm_bf16_im2col_active(device_kind, dtype, device_index)
    ):
        return max(int(resident_peak_bytes or 0), formula)
    if resident_peak_bytes:
        return int(resident_peak_bytes)
    return formula


def choose_plan(
    free_bytes: int,
    *,
    quantized: bool,
    resident_peak_bytes: int | None = None,
    device_kind: str = "cuda",
    compute_dtype: object = "bf16",
    sdpa_kind: str | None = None,
    device_index: int | None = None,
) -> tuple[LowMemoryPlan | None, int]:
    """The first plan of the ladder for ``device_kind`` that fits ``free_bytes``, and what it
    needs; ``(None, need of the smallest plan)`` when none fits. The resident plan needs the
    catalog's measured peak when one is given (unless CUDA FP32, math SDPA or MIOpen needs more)."""
    device_kind, device_index = _parse_cuda_device(device_kind, device_index)
    need = 0
    for plan, activations in plan_ladder(device_kind, quantized=quantized):
        if plan.is_resident:
            need = _resident_need_bytes(
                plan,
                activations,
                quantized=quantized,
                resident_peak_bytes=resident_peak_bytes,
                device_kind=device_kind,
                compute_dtype=compute_dtype,
                sdpa_kind=sdpa_kind,
                device_index=device_index,
            )
        else:
            need = plan_need_bytes(
                plan,
                activations,
                quantized=quantized,
                device_kind=device_kind,
                compute_dtype=compute_dtype,
                sdpa_kind=sdpa_kind,
                device_index=device_index,
            )
        if free_bytes >= need:
            return plan, need
    return None, need
