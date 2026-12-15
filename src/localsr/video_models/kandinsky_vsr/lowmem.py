"""Limit the weights and convolution workspace on the device during a KVSR stage."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import partial

import torch
from torch import nn
from torch.nn import functional as F

from localsr.image_models.kandinsky_sr.lowmem import StreamedBlocks

CONV_BAND_ROWS = 32
CONV_BAND_COLUMNS_BYTES = 320 * 2**20


@contextmanager
def stream_dit(transformer: nn.Module, device: torch.device) -> Iterator[None]:
    """Keep the original CPU blocks for reuse and run them through two device slots."""
    blocks = transformer.visual_transformer_blocks
    # The shell includes the root pooled_bias parameter as well as the RoPE buffers.
    transformer.visual_transformer_blocks = nn.ModuleList()
    try:
        transformer.to(device)
        transformer.visual_transformer_blocks = StreamedBlocks(
            blocks, device, pin=False, consume=False
        )
        yield
    finally:
        transformer.visual_transformer_blocks = nn.ModuleList()
        try:
            transformer.to("cpu")
        finally:
            transformer.visual_transformer_blocks = blocks


@contextmanager
def stream_layer_weights(
    module: nn.Module, device: torch.device, *, dtype: torch.dtype | None = None
) -> Iterator[None]:
    """Transfer the tensors used by one layer (casting to ``dtype`` when given) and restore its
    host references after the call."""
    handles = []

    def move(tensor: torch.Tensor) -> torch.Tensor:
        if device.type == "cuda":
            moved = tensor.to(device, non_blocking=True)
            if dtype is not None and moved.is_floating_point() and moved.dtype != dtype:
                moved = moved.to(dtype)
            return moved
        if dtype is not None and tensor.is_floating_point() and tensor.dtype != dtype:
            return tensor.to(device=device, dtype=dtype)
        return tensor.to(device)

    def upload(layer, _inputs, *, params, buffers):
        layer._parameters.update(
            {
                name: nn.Parameter(move(tensor), requires_grad=False)
                for name, tensor in params.items()
            }
        )
        layer._buffers.update({name: move(tensor) for name, tensor in buffers.items()})

    def restore(layer, _inputs, _output, *, params, buffers):
        layer._parameters.update(params)
        layer._buffers.update(buffers)

    try:
        for layer in module.modules():
            params = dict(layer.named_parameters(recurse=False))
            buffers = dict(layer.named_buffers(recurse=False))
            if params or buffers:
                handles.append(
                    layer.register_forward_pre_hook(partial(upload, params=params, buffers=buffers))
                )
                handles.append(
                    layer.register_forward_hook(
                        partial(restore, params=params, buffers=buffers), always_call=True
                    )
                )
        yield
    finally:
        for handle in handles:
            handle.remove()


@contextmanager
def host_causal_padding(decoder: nn.Module, device: torch.device) -> Iterator[None]:
    """Store each causal convolution's completed padding on the host between segments."""
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRCausalConv3d

    def fetch(_layer, args):
        cache = args[1]
        if cache["padding"] is not None:
            cache["padding"] = cache["padding"].to(device)

    def park(_layer, args, _output):
        args[1]["padding"] = args[1]["padding"].cpu()

    handles = []
    try:
        for layer in decoder.modules():
            if isinstance(layer, Kandinsky6SRCausalConv3d) and layer.time_pad:
                handles.append(layer.register_forward_pre_hook(fetch))
                handles.append(layer.register_forward_hook(park))
        yield
    finally:
        for handle in handles:
            handle.remove()


def _conv3d_bands(conv: nn.Conv3d, x: torch.Tensor, *, rows: int) -> torch.Tensor:
    """Convolve output rows with their input halo and the original three-dimensional kernel."""
    kt, kh, kw = conv.kernel_size
    st, sh, sw = conv.stride
    pt, ph, pw = conv.padding
    batch, channels, frames, height, width = x.shape
    out_frames = (frames + 2 * pt - kt) // st + 1
    out_height = (height + 2 * ph - kh) // sh + 1
    out_width = (width + 2 * pw - kw) // sw + 1
    # Account for an explicit im2col implementation when choosing a band height.
    column_bytes = batch * channels * kt * kh * kw * out_frames * out_width * x.element_size()
    rows = min(rows, max(1, CONV_BAND_COLUMNS_BYTES // column_bytes))
    if out_height <= rows:
        return conv._conv_forward(x, conv.weight, conv.bias)
    output = None
    for top in range(0, out_height, rows):
        bottom = min(top + rows, out_height)
        first = top * sh - ph
        last = (bottom - 1) * sh - ph + kh
        band = x[..., max(0, first) : min(height, last), :]
        pad_top, pad_bottom = max(0, -first), max(0, last - height)
        if pad_top or pad_bottom:
            band = F.pad(band, (0, 0, pad_top, pad_bottom))
        result = F.conv3d(band, conv.weight, conv.bias, stride=conv.stride, padding=(pt, 0, pw))
        if output is None:
            output = result.new_empty((*result.shape[:-2], out_height, result.size(-1)))
        output[..., top:bottom, :] = result
    return output


@contextmanager
def band_convolutions(module: nn.Module, rows: int = CONV_BAND_ROWS) -> Iterator[None]:
    """Limit convolution scratch without cutting the tile into independent images."""
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRSafeConv3d

    convolutions = [
        layer for layer in module.modules() if isinstance(layer, Kandinsky6SRSafeConv3d)
    ]
    for layer in convolutions:
        layer.forward = partial(_conv3d_bands, layer, rows=rows)
    try:
        yield
    finally:
        for layer in convolutions:
            del layer.forward
