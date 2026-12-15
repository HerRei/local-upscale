"""Regression coverage for Kandinsky I2I's discrete GPU memory plans."""

import os

import pytest

from localsr.core.edit_memory import GIB, EditMemory, is_kandinsky_i2i, minimum_vram_gb, plan_edit
from localsr.core.image_edit import edit_catalog


def _entry():
    return next(model for model in edit_catalog() if is_kandinsky_i2i(model))


@pytest.mark.parametrize(
    ("total", "free", "expected"),
    [
        (16, 15, "resident"),
        (8, 7.2, "stream_banded"),
        (4, 3.5, "stream_tiled"),
        (4, 3.0, "stream_tiled"),
    ],
)
def test_discrete_admission_picks_fastest_plan(total, free, expected):
    memory = EditMemory(16 * GIB, 12 * GIB, gpu_total=total * GIB, gpu_free=int(free * GIB))
    plan = plan_edit(_entry(), memory, 1024)
    assert plan.kandinsky_memory_plan == expected
    assert plan.max_dimension == 1024
    assert plan.required_ram <= 5 * GIB


def test_insufficient_vram_reports_available_and_required():
    memory = EditMemory(16 * GIB, 12 * GIB, gpu_total=4 * GIB, gpu_free=int(2.5 * GIB))
    with pytest.raises(MemoryError, match=r"2\.50 GiB.*2\.[0-9]+ GiB"):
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


def test_qwen_input_ids_rejects_oversized_image_exceeding_rope_table(tmp_path):
    import json

    from PIL import Image

    from localsr.image_models.kandinsky_i2i.text_encoders import (
        Qwen2_5_VLConfig,
        Qwen2BPE,
        _build_qwen_input_ids,
        bytes_to_unicode,
        preprocess_qwen_image,
    )

    symbols = bytes_to_unicode().values()
    vocab = {
        token: index
        for index, token in enumerate(
            [
                "<|endoftext|>",
                "<|im_start|>",
                "<|im_end|>",
                "<|vision_start|>",
                "<|vision_end|>",
                "<|image_pad|>",
                *symbols,
            ]
        )
    }
    vocab_path = tmp_path / "vocab.json"
    merges_path = tmp_path / "merges.txt"
    vocab_path.write_text(json.dumps(vocab), encoding="utf-8")
    merges_path.write_text("#version: 0.2\n", encoding="utf-8")
    cfg = Qwen2_5_VLConfig(
        vocab_size=len(vocab),
        image_token_id=5,
        vision_start_token_id=3,
        vision_end_token_id=4,
        eos_token_id=2,
        pad_token_id=0,
    )
    tokenizer = Qwen2BPE(
        vocab_path,
        merges_path,
        special_tokens={
            "<|endoftext|>": 0,
            "<|im_end|>": 2,
            "<|vision_start|>": 3,
            "<|vision_end|>": 4,
            "<|image_pad|>": 5,
        },
    )

    _, grid_1024 = preprocess_qwen_image(Image.new("RGB", (1024, 1024)))
    tokens_1024 = int(grid_1024[0].prod().item()) // (cfg.vision_spatial_merge_size**2)
    ids_1024 = _build_qwen_input_ids(
        tokenizer, "Add warm evening light " * 300, tokens_1024, cfg=cfg, max_sequence_length=1024
    )
    assert ids_1024.shape[1] - cfg.prompt_template_encode_start_idx <= 1024

    _, grid_2048 = preprocess_qwen_image(Image.new("RGB", (2048, 2048)))
    tokens_2048 = int(grid_2048[0].prod().item()) // (cfg.vision_spatial_merge_size**2)
    assert tokens_2048 > 1024
    with pytest.raises(ValueError, match=r"max_sequence_length|1024"):
        _build_qwen_input_ids(
            tokenizer, "Add warm evening light", tokens_2048, cfg=cfg, max_sequence_length=1024
        )


def test_run_two_phase_edit_resizes_oversized_vlm_input_and_guards_rope_table(tmp_path):
    from PIL import Image

    from localsr.image_models.kandinsky_i2i.engine import (
        run_two_phase_edit,
        validate_text_rope_length,
    )
    from scripts.bench_kandinsky_i2i_caps import _random_bundle

    validate_text_rope_length(1024, 1024)
    with pytest.raises(ValueError, match=r"1025.*1024.*RoPE"):
        validate_text_rope_length(1025, 1024)

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    large_input = tmp_path / "source_2048.png"
    out_path = tmp_path / "out.png"
    Image.new("RGB", (2048, 2048), (90, 120, 150)).save(large_input)

    stats = run_two_phase_edit(
        image_path=large_input,
        output_path=out_path,
        prompt="Add warm evening light",
        files=files,
        device="cpu",
        steps=1,
        cfg_scale=1.0,
        seed=1137,
        width=64,
        height=64,
        quantize_dit_int8=False,
        **configs,
    )
    assert out_path.is_file()
    assert stats["total_seconds"] > 0


def test_bench_prepares_resized_input_matching_edit_dimensions(tmp_path):
    from PIL import Image

    from localsr.core.image_edit import edit_dimensions
    from scripts.bench_kandinsky_i2i_caps import _prepare_bench_input

    src = tmp_path / "elcap_2048.png"
    Image.new("RGB", (2048, 1536), (40, 80, 120)).save(src)
    work = tmp_path / "work"
    work.mkdir()

    prepared, width, height = _prepare_bench_input(src, 1024, work)
    assert (width, height) == edit_dimensions(2048, 1536, 1024)
    assert prepared != src
    with Image.open(prepared) as img:
        assert img.size == (width, height)

    exact = tmp_path / "exact_1024.png"
    Image.new("RGB", (1024, 768), (40, 80, 120)).save(exact)
    kept, kept_w, kept_h = _prepare_bench_input(exact, 1024, work)
    assert kept == exact
    assert (kept_w, kept_h) == (1024, 768)


@pytest.mark.parametrize("backend", ["cuda", "rocm", "mps"])
def test_backend_memory_estimator_accounts_for_stages_and_margins(backend):
    from localsr.core.kandinsky_i2i_memory import (
        BACKEND_MARGINS,
        choose_plan,
        plan_ladder,
        stage_live_bytes,
    )

    assert backend in BACKEND_MARGINS
    ladder = plan_ladder()
    for edge in (512, 768, 1024):
        needs = [plan.need_bytes(edge, backend=backend) for plan in ladder]
        assert needs == sorted(needs, reverse=True)
        assert needs[0] > needs[1] > needs[2]
        for plan, need in zip(ladder, needs, strict=True):
            if plan.block_slots:
                stages = stage_live_bytes(plan, edge)
                assert set(stages) == {"phase1", "dit", "vae"}
                assert need > max(stages.values())
    assert ladder[1].need_bytes(1024, backend="rocm") > ladder[1].need_bytes(1024, backend="cuda")
    assert ladder[2].need_bytes(1024, backend="rocm") > ladder[2].need_bytes(1024, backend="cuda")
    assert ladder[2].need_bytes(1024, backend="mps") > ladder[2].need_bytes(1024, backend="cuda")
    assert choose_plan(int(15.0 * GIB), 1024, backend=backend).name == "resident"
    assert choose_plan(int(7.2 * GIB), 1024, backend=backend).name == "stream_banded"
    assert choose_plan(int(6.0 * GIB), 1024, backend=backend).name == "stream_banded"
    assert choose_plan(int(4.0 * GIB), 1024, backend=backend).name == "stream_tiled"
    assert choose_plan(int(3.5 * GIB), 1024, backend=backend).name == "stream_tiled"
    if backend == "cuda":
        assert choose_plan(int(3.0 * GIB), 1024, backend=backend).name == "stream_tiled"
        with pytest.raises(MemoryError, match=r"2\.50 GiB"):
            choose_plan(int(2.5 * GIB), 1024, backend=backend)
    else:
        with pytest.raises(MemoryError, match=r"3\.00 GiB"):
            choose_plan(int(3.0 * GIB), 1024, backend=backend)


def test_cuda_recalibration_admits_3gib_and_covers_measured_t4_peaks():
    from localsr.core.kandinsky_i2i_memory import choose_plan, plan_ladder

    # Measured Kaggle Tesla T4 (sm_75, BF16, 1024 px, 20 steps, t4-src1024-caps.jsonl) reserved peaks:
    t4_reserved_gib = {
        "resident": 11.2265625,
        "stream_banded": 3.25390625,
        "stream_tiled": 2.216796875,
    }
    plans = {plan.name: plan for plan in plan_ladder()}

    res_need = plans["resident"].need_bytes(1024, backend="cuda")
    banded_need = plans["stream_banded"].need_bytes(1024, backend="cuda")
    tiled_need = plans["stream_tiled"].need_bytes(1024, backend="cuda")

    # Safety margin above measured T4 reserved peaks (+15% + 0.25 GiB CUDA context headroom).
    assert res_need >= int((t4_reserved_gib["resident"] * 1.15 + 0.25) * GIB)
    assert banded_need >= int((t4_reserved_gib["stream_banded"] * 1.15 + 0.25) * GIB)
    assert tiled_need >= int((t4_reserved_gib["stream_tiled"] * 1.15 + 0.25) * GIB)

    # Not overly conservative: 16 GB CUDA cards take resident, 6-8 GB take banded, 3-4 GB take tiled.
    assert res_need <= int(13.5 * GIB)
    assert banded_need <= int(4.5 * GIB)
    assert tiled_need <= int(3.0 * GIB)

    # ROCm retains RX 9060 XT resident peak (14.90 GiB) and conservative HIP/MIOpen workspace.
    assert plans["resident"].need_bytes(1024, backend="rocm") > res_need
    assert plans["stream_tiled"].need_bytes(1024, backend="rocm") > int(3.0 * GIB)

    # Exact boundary checks around each CUDA transition.
    assert choose_plan(res_need, 1024, backend="cuda").name == "resident"
    assert choose_plan(res_need - 1, 1024, backend="cuda").name == "stream_banded"
    assert choose_plan(banded_need, 1024, backend="cuda").name == "stream_banded"
    assert choose_plan(banded_need - 1, 1024, backend="cuda").name == "stream_tiled"
    assert choose_plan(int(3.0 * GIB), 1024, backend="cuda").name == "stream_tiled"
    assert choose_plan(tiled_need, 1024, backend="cuda").name == "stream_tiled"
    with pytest.raises(MemoryError, match=r"needs 2\.[0-9]+ GiB"):
        choose_plan(tiled_need - 1, 1024, backend="cuda")


def test_default_discrete_backend_tracks_rocm_vs_cuda(monkeypatch):
    import sys
    import types

    from localsr.core.kandinsky_i2i_memory import default_discrete_backend

    fake_cuda = types.SimpleNamespace(version=types.SimpleNamespace(hip=None))
    monkeypatch.setitem(sys.modules, "torch", fake_cuda)
    assert default_discrete_backend() == "cuda"

    fake_rocm = types.SimpleNamespace(version=types.SimpleNamespace(hip="7.2.0"))
    monkeypatch.setitem(sys.modules, "torch", fake_rocm)
    assert default_discrete_backend() == "rocm"


def test_stream_tiled_uses_whole_image_banded_vae_without_tile_drift():
    import torch
    from diffusers.models import AutoencoderKL

    from localsr.core.kandinsky_i2i_memory import plan_ladder
    from localsr.image_models.kandinsky_i2i.engine import VAE_CONFIG, _chunk_vae_mid_attention
    from localsr.image_models.kandinsky_sr.lowmem import use_banded_vae

    tiled_plan = next(plan for plan in plan_ladder() if plan.name == "stream_tiled")
    assert tiled_plan.vae_tile_for(1024) == 0
    assert tiled_plan.vae_band_rows == 32

    torch.manual_seed(132)
    cfg = {
        **VAE_CONFIG,
        "block_out_channels": [16, 32, 32, 32],
        "latent_channels": 4,
        "norm_num_groups": 8,
        "layers_per_block": 1,
    }
    whole = AutoencoderKL(**cfg).eval()
    banded = AutoencoderKL(**cfg).eval()
    banded.load_state_dict(whole.state_dict())
    use_banded_vae(banded, tiled_plan.vae_band_rows)
    _chunk_vae_mid_attention(banded, 256)

    y = torch.linspace(-1.0, 1.0, 256).view(1, 1, 256, 1)
    x = torch.linspace(-1.0, 1.0, 256).view(1, 1, 1, 256)
    img = torch.cat([0.8 * x - 0.5 * y, -0.4 * x + 0.6 * y, 0.5 * (x * y)], dim=1).clamp(-1, 1)
    with torch.no_grad():
        ref_z = whole.encode(img).latent_dist.mean
        ref_out = whole.decode(ref_z).sample
        got_z = banded.encode(img).latent_dist.mean
        got_out = banded.decode(got_z).sample
    torch.testing.assert_close(got_z, ref_z, rtol=1e-4, atol=1e-4)
    torch.testing.assert_close(got_out, ref_out, rtol=1e-4, atol=1e-4)


def test_bench_rejects_constant_and_non_finite_outputs(tmp_path):
    import numpy as np
    import torch
    from PIL import Image

    from localsr.image_models.kandinsky_i2i.engine import _postprocess_vae_image
    from scripts.bench_kandinsky_i2i_caps import _pixel_metrics

    black = tmp_path / "black.png"
    solid = tmp_path / "solid.png"
    gradient = tmp_path / "gradient.png"
    Image.new("RGB", (64, 64), (0, 0, 0)).save(black)
    Image.new("RGB", (64, 64), (42, 42, 42)).save(solid)
    grid = np.indices((64, 64), dtype=np.uint8)
    Image.fromarray(np.stack((grid[0] * 4, grid[1] * 4, (grid[0] + grid[1]) * 2), axis=-1)).save(
        gradient
    )

    with pytest.raises(ValueError, match=r"constant"):
        _pixel_metrics(black, black)
    with pytest.raises(ValueError, match=r"constant"):
        _pixel_metrics(solid, None)
    with pytest.raises(ValueError, match=r"constant"):
        _pixel_metrics(gradient, black)

    digest, psnr = _pixel_metrics(gradient, gradient)
    assert len(digest) == 64
    assert psnr == "inf"

    nan_tensor = torch.full((1, 3, 8, 8), float("nan"))
    inf_tensor = torch.full((1, 3, 8, 8), float("inf"))
    with pytest.raises(ValueError, match=r"non-finite"):
        _postprocess_vae_image(nan_tensor)
    with pytest.raises(ValueError, match=r"non-finite"):
        _postprocess_vae_image(inf_tensor)


def test_chunked_vae_mid_attention_matches_unchunked():
    import torch
    from diffusers.models import AutoencoderKL
    from torch.nn.attention import SDPBackend, sdpa_kernel

    from localsr.image_models.kandinsky_i2i.engine import VAE_CONFIG, _chunk_vae_mid_attention

    torch.manual_seed(132)
    cfg = {
        **VAE_CONFIG,
        "block_out_channels": [16] * 4,
        "latent_channels": 4,
        "norm_num_groups": 8,
        "layers_per_block": 1,
    }
    vae = AutoencoderKL(**cfg).eval()
    sample = torch.randn(1, 16, 16, 16)
    with torch.no_grad(), sdpa_kernel(SDPBackend.MATH):
        expected = vae.decoder.mid_block.attentions[0](sample)
        _chunk_vae_mid_attention(vae, query_chunk=64)
        actual = vae.decoder.mid_block.attentions[0](sample)
    torch.testing.assert_close(actual, expected, rtol=1e-5, atol=1e-6)
