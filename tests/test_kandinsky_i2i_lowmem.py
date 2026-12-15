"""Regression coverage for Kandinsky I2I's discrete GPU memory plans."""

import os

import pytest

from localsr.core.edit_memory import GIB, EditMemory, is_kandinsky_i2i, minimum_vram_gb, plan_edit
from localsr.core.image_edit import edit_catalog


def _entry():
    return next(model for model in edit_catalog() if is_kandinsky_i2i(model))


@pytest.mark.parametrize(
    ("total", "free", "expected"),
    [(16, 15, "resident"), (8, 7.2, "stream_banded"), (4, 3.5, "stream_tiled")],
)
def test_discrete_admission_picks_fastest_plan(total, free, expected):
    memory = EditMemory(16 * GIB, 12 * GIB, gpu_total=total * GIB, gpu_free=int(free * GIB))
    plan = plan_edit(_entry(), memory, 1024)
    assert plan.kandinsky_memory_plan == expected
    assert plan.max_dimension == 1024
    assert plan.required_ram <= 5 * GIB


def test_insufficient_vram_reports_available_and_required():
    memory = EditMemory(16 * GIB, 12 * GIB, gpu_total=4 * GIB, gpu_free=3 * GIB)
    with pytest.raises(MemoryError, match=r"3\.0[0-9]* GiB.*3\.[0-9]+ GiB"):
        plan_edit(_entry(), memory, 1024)


def test_catalog_stays_at_published_minimum():
    entry = _entry()
    assert entry["min_vram_gb"] == minimum_vram_gb(entry) == 16
    assert entry["min_unified_memory_gb"] == 24


def test_streamed_dit_preserves_random_weight_output(tmp_path):
    import torch
    from diffusers.models.transformers import Kandinsky5Transformer3DModel
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_i2i.engine import load_kandinsky_dit

    config = dict(
        in_visual_dim=4,
        out_visual_dim=4,
        in_text_dim=64,
        in_text_dim2=32,
        time_dim=32,
        patch_size=[1, 2, 2],
        model_dim=64,
        ff_dim=128,
        num_text_blocks=1,
        num_visual_blocks=3,
        axes_dims=[8, 12, 12],
        visual_cond=True,
        attention_type="regular",
    )
    torch.manual_seed(132)
    path = tmp_path / "dit.safetensors"
    save_file(Kandinsky5Transformer3DModel(**config).state_dict(), path)
    device = torch.device(os.environ.get("LOCALSR_I2I_TEST_DEVICE", "cpu"))
    resident = load_kandinsky_dit(path, device, torch.float32, config=config)
    streamed = load_kandinsky_dit(path, device, torch.float32, config=config, stream_blocks=True)
    assert len(streamed.visual_transformer_blocks.slots) == 2
    inputs = dict(
        hidden_states=torch.randn(1, 1, 4, 6, 9, device=device),
        encoder_hidden_states=torch.randn(1, 5, 64, device=device),
        pooled_projections=torch.randn(1, 32, device=device),
        timestep=torch.tensor([0.5], device=device),
        visual_rope_pos=[torch.arange(n, device=device) for n in (1, 2, 3)],
        text_rope_pos=torch.arange(5, device=device),
        scale_factor=(1.0, 1.0, 1.0),
    )
    with torch.no_grad():
        expected = resident(**inputs).sample
        assert torch.equal(streamed(**inputs).sample, expected)
        assert torch.equal(streamed(**inputs).sample, expected)


def test_chunked_cross_attention_keeps_every_key_for_each_query():
    import torch
    from diffusers.models.transformers.transformer_kandinsky import (
        Kandinsky5Attention,
        Kandinsky5AttnProcessor,
    )
    from torch.nn.attention import SDPBackend, sdpa_kernel

    from localsr.image_models.kandinsky_sr.lowmem import ChunkedKandinskyAttention

    torch.manual_seed(132)
    attn = Kandinsky5Attention(64, 32, processor=Kandinsky5AttnProcessor())
    queries = torch.randn(1, 11, 64)
    text = torch.randn(1, 5, 64)
    with torch.no_grad(), sdpa_kernel(SDPBackend.MATH):
        expected = attn(queries, encoder_hidden_states=text)
        attn.set_processor(ChunkedKandinskyAttention(4, cross_attention=True))
        actual = attn(queries, encoder_hidden_states=text)
    torch.testing.assert_close(actual, expected, rtol=1e-5, atol=1e-6)


@pytest.mark.parametrize("quantized", [False, True])
def test_tight_qwen_matches_same_precision_resident_encoder(tmp_path, quantized):
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_i2i.text_encoders import (
        Qwen2_5_VLConfig,
        Qwen2_5_VLTextEncoder,
        load_qwen2_5_vl_encoder,
    )

    torch.manual_seed(133)
    config = Qwen2_5_VLConfig(
        vocab_size=64,
        hidden_size=64,
        intermediate_size=128,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        vision_depth=2,
        vision_hidden_size=32,
        vision_intermediate_size=64,
        vision_num_heads=4,
        vision_out_hidden_size=64,
        vision_window_size=28,
        vision_fullatt_block_indexes=(1,),
        image_token_id=5,
    )
    path = tmp_path / "qwen.safetensors"
    save_file(Qwen2_5_VLTextEncoder(config).to(torch.bfloat16).state_dict(), path)
    input_ids = torch.tensor([[1, 2, 5, 4, 1]])
    pixels = torch.randn(4, 3 * 2 * 14**2, dtype=torch.bfloat16)
    grid = torch.tensor([[1, 2, 2]])
    outputs = []
    for tight in (False, True):
        options = {"tight_memory": True} if tight else {}
        model, readers = load_qwen2_5_vl_encoder(
            [path],
            torch.device("cpu"),
            torch.bfloat16,
            stream_layers=tight,
            stream_int8=quantized and tight,
            quantize_int8=quantized,
            config=config,
            **options,
        )
        try:
            with torch.no_grad():
                outputs.append(model(input_ids, pixels, grid))
        finally:
            for reader in readers:
                reader.close()
    assert torch.equal(*outputs)
