"""Local, inference-only BiRefNet checkpoint support."""

import math
import os
from collections.abc import Mapping
from types import SimpleNamespace

import torch

from .model import BiRefNet


def is_birefnet_state_dict(state):
    return isinstance(state, Mapping) and {
        "bb.patch_embed.proj.weight",
        "bb.layers.0.blocks.0.attn.relative_position_bias_table",
        "decoder.ipt_blk5.conv1.weight",
        "decoder.conv_out1.0.weight",
        "squeeze_module.0.dec_att.aspp1.atrous_conv.offset_conv.weight",
    } <= set(state)


class BiRefNetDescriptor:
    architecture = SimpleNamespace(name="BiRefNet")
    scale = 1
    input_channels = 3
    output_channels = 1
    # FP16 gives the same matte in half the memory on the Apple GPU (measured: see
    # worker/image_job.py HALF_ON_APPLE_GPU_STEPS); Auto chooses it there, the CPU stays FP32.
    supports_half = True
    size_requirements = SimpleNamespace(minimum=0, multiple_of=1, square=False)

    def __init__(self, model):
        self.model = model

    def to(self, *args, **kwargs):
        self.model.to(*args, **kwargs)
        return self

    def eval(self):
        self.model.eval()
        return self

    def __call__(self, image):
        return self.model(image)


def load_birefnet_descriptor(state):
    if not is_birefnet_state_dict(state):
        raise ValueError("State dict does not match BiRefNet")
    embed_dim = state["bb.patch_embed.proj.weight"].shape[0]
    heads = tuple(
        state[f"bb.layers.{i}.blocks.0.attn.relative_position_bias_table"].shape[1]
        for i in range(4)
    )
    depths = tuple(
        1 + max(int(k.split(".")[4]) for k in state if k.startswith(f"bb.layers.{i}.blocks."))
        for i in range(4)
    )
    table_size = state["bb.layers.0.blocks.0.attn.relative_position_bias_table"].shape[0]
    window = (math.isqrt(table_size) + 1) // 2
    ignored = ("decoder.conv_ms_spvn_", "decoder.gdt_convs_pred_")
    inference_state = {k: v for k, v in state.items() if not k.startswith(ignored)}
    if os.environ.get("LOCALSR_META_INIT_LOAD", "1").strip() != "0":
        with torch.device("meta"):
            model = BiRefNet(embed_dim=embed_dim, depths=depths, heads=heads, window_size=window)
        # Preserve integer buffer dtypes (e.g. relative_position_index) when assign=True
        # loads checkpoints whose buffers were stored in a different dtype.
        meta_state = model.state_dict()
        for key, target in meta_state.items():
            if (
                not target.is_floating_point()
                and key in inference_state
                and inference_state[key].dtype != target.dtype
            ):
                inference_state[key] = inference_state[key].to(dtype=target.dtype)
        model.load_state_dict(inference_state, strict=True, assign=True)
    else:
        model = BiRefNet(embed_dim=embed_dim, depths=depths, heads=heads, window_size=window)
        model.load_state_dict(inference_state, strict=True)
    return BiRefNetDescriptor(model)
