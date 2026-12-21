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


def test_load_clip_text_encoder_does_not_alias_pread_buffer_on_cpu(tmp_path):
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_i2i.text_encoders import (
        CLIPTextConfig,
        CLIPTextEncoder,
        load_clip_text_encoder,
    )

    torch.manual_seed(132)
    cfg = CLIPTextConfig(
        vocab_size=64,
        hidden_size=32,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        max_position_embeddings=16,
    )
    ref = CLIPTextEncoder(cfg).eval()
    path = tmp_path / "clip.safetensors"
    save_file({f"text_model.{k}": v.to(torch.float32) for k, v in ref.state_dict().items()}, path)
    loaded = load_clip_text_encoder(path, torch.device("cpu"), torch.float32, config=cfg)
    for name, expected_tensor in ref.state_dict().items():
        assert torch.equal(loaded.state_dict()[name], expected_tensor), (
            f"CLIP tensor {name} drifted"
        )
    ids = torch.randint(0, 64, (1, 16))
    with torch.no_grad():
        assert torch.equal(loaded(ids), ref(ids))


def test_streamed_dit_bf16_and_two_phase_edit_match_resident_and_validate_blocks(
    tmp_path, monkeypatch
):
    import numpy as np
    import torch
    from diffusers.models.transformers import Kandinsky5Transformer3DModel
    from PIL import Image
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_i2i.block_stream import StreamedVisualBlocks
    from localsr.image_models.kandinsky_i2i.engine import load_kandinsky_dit, run_two_phase_edit
    from scripts.bench_kandinsky_i2i_caps import _random_bundle

    # 1. BF16 quantized DiT with stream_blocks=True matches resident bit-for-bit across passes.
    dit_cfg = dict(
        in_visual_dim=4,
        out_visual_dim=4,
        in_text_dim=64,
        in_text_dim2=32,
        time_dim=32,
        patch_size=[1, 2, 2],
        model_dim=64,
        ff_dim=128,
        num_text_blocks=1,
        num_visual_blocks=4,
        axes_dims=[8, 12, 12],
        visual_cond=True,
        attention_type="regular",
    )
    torch.manual_seed(132)
    dit_path = tmp_path / "dit_bf16.safetensors"
    save_file(
        {
            k: v.to(torch.bfloat16)
            for k, v in Kandinsky5Transformer3DModel(**dit_cfg).state_dict().items()
        },
        dit_path,
    )
    resident = load_kandinsky_dit(dit_path, torch.device("cpu"), torch.bfloat16, config=dit_cfg)
    streamed = load_kandinsky_dit(
        dit_path,
        torch.device("cpu"),
        torch.bfloat16,
        config=dit_cfg,
        stream_blocks=True,
        scratch_dir=tmp_path,
    )
    try:
        inputs = dict(
            hidden_states=torch.randn(1, 1, 4, 6, 9, dtype=torch.bfloat16),
            encoder_hidden_states=torch.randn(1, 5, 64, dtype=torch.bfloat16),
            pooled_projections=torch.randn(1, 32, dtype=torch.bfloat16),
            timestep=torch.tensor([0.5], dtype=torch.bfloat16),
            visual_rope_pos=[torch.arange(n) for n in (1, 2, 3)],
            text_rope_pos=torch.arange(5),
            scale_factor=(1.0, 1.0, 1.0),
        )
        with torch.no_grad():
            ref_out = resident(**inputs).sample
            assert torch.equal(streamed(**inputs).sample, ref_out)
            assert torch.equal(streamed(**inputs).sample, ref_out)
    finally:
        streamed.visual_transformer_blocks.close()

    # 2. StreamedVisualBlocks rejects blocks whose tensor signatures diverge from slot 0.
    bad_blocks = StreamedVisualBlocks(torch.device("cpu"), 2, tmp_path)
    try:
        bad_blocks.append(torch.nn.Linear(8, 8))
        with pytest.raises(ValueError, match=r"signature|same tensors"):
            bad_blocks.append(torch.nn.Linear(8, 16))
    finally:
        bad_blocks.close()

    # 3. Dual-stream CUDA path in StreamedVisualBlocks yields exact block weights across passes.
    events: list[str] = []

    class _FakeStream:
        def __init__(self, name: str):
            self.name = name

        def wait_stream(self, other):
            events.append(f"{self.name}.wait_stream({other.name})")

        def wait_event(self, ev):
            events.append(f"{self.name}.wait_event({ev.tag})")

        def synchronize(self):
            events.append(f"{self.name}.synchronize")

    class _FakeEvent:
        def __init__(self):
            self.tag = "unset"

        def record(self, stream):
            self.tag = f"rec@{stream.name}"
            events.append(f"event.record({stream.name})")

        def synchronize(self):
            events.append("event.synchronize")

    class _StreamCtx:
        def __init__(self, stream):
            self.stream = stream

        def __enter__(self):
            events.append(f"enter({self.stream.name})")

        def __exit__(self, *_exc):
            events.append(f"exit({self.stream.name})")

    compute_stream = _FakeStream("compute")
    copier_stream = _FakeStream("copier")
    monkeypatch.setattr(torch.cuda, "current_stream", lambda _d=None: compute_stream)
    monkeypatch.setattr(torch.cuda, "Event", _FakeEvent)
    monkeypatch.setattr(torch.cuda, "stream", lambda s: _StreamCtx(s))

    dual = StreamedVisualBlocks(torch.device("cpu"), 2, tmp_path)
    try:
        expected_weights = []
        for idx in range(4):
            layer = torch.nn.Linear(8, 8)
            torch.nn.init.constant_(layer.weight, float(idx + 1))
            torch.nn.init.constant_(layer.bias, float(idx + 10))
            expected_weights.append((layer.weight.clone(), layer.bias.clone()))
            dual.append(layer)
        dual.copier = copier_stream
        for _pass in range(2):
            for idx, slot in enumerate(dual):
                assert torch.equal(slot.weight, expected_weights[idx][0])
                assert torch.equal(slot.bias, expected_weights[idx][1])
        assert "copier.wait_stream(compute)" in events
        assert "compute.wait_event(rec@copier)" in events
        assert "event.synchronize" in events
        assert "copier.synchronize" in events
    finally:
        dual.close()

    # 4. End-to-end run_two_phase_edit: stream_dit_blocks=True matches resident pixel-for-pixel.
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    src = tmp_path / "src.png"
    rng = np.random.default_rng(132)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(src)

    out_res = tmp_path / "resident.png"
    out_str = tmp_path / "streamed.png"
    common = dict(
        image_path=src,
        prompt="Add warm evening light",
        files=files,
        device="cpu",
        steps=2,
        cfg_scale=3.5,
        seed=42,
        width=64,
        height=64,
        quantize_dit_int8=True,
        **configs,
    )
    run_two_phase_edit(output_path=out_res, stream_dit_blocks=False, **common)
    run_two_phase_edit(output_path=out_str, stream_dit_blocks=True, **common)
    arr_res = np.asarray(Image.open(out_res))
    arr_str = np.asarray(Image.open(out_str))
    assert np.array_equal(arr_res, arr_str), (
        f"stream_dit_blocks=True drifted from resident: max abs diff={np.abs(arr_res.astype(int) - arr_str.astype(int)).max()}"
    )


def test_cuda_sdpa_attention_context_and_engine_wire_math_and_flash(monkeypatch, tmp_path):
    import contextlib
    from types import SimpleNamespace

    import numpy as np
    import torch
    from PIL import Image
    from torch.nn.attention import SDPBackend, _cur_sdpa_kernel_backends

    from localsr.image_models.kandinsky_i2i import engine as ki2i_engine
    from scripts.bench_kandinsky_i2i_caps import _random_bundle

    fake_cuda = SimpleNamespace(
        version=SimpleNamespace(hip=None),
        cuda=SimpleNamespace(is_available=lambda: True),
    )
    default_backends = list(_cur_sdpa_kernel_backends())

    # Direct context-manager contract on CUDA (hip=None):
    with ki2i_engine.sdpa_attention_context(
        torch.device("cuda:0"), use_flash_attention=False, torch_module=fake_cuda
    ) as using_flash:
        assert using_flash is False
        assert list(_cur_sdpa_kernel_backends()) == [SDPBackend.MATH]

    with ki2i_engine.sdpa_attention_context(
        torch.device("cuda:0"), use_flash_attention=True, torch_module=fake_cuda
    ) as using_flash:
        assert using_flash is True
        assert list(_cur_sdpa_kernel_backends()) == [
            SDPBackend.FLASH_ATTENTION,
            SDPBackend.EFFICIENT_ATTENTION,
            SDPBackend.MATH,
        ]

    with ki2i_engine.sdpa_attention_context(
        torch.device("cuda:0"), use_flash_attention=None, torch_module=fake_cuda
    ) as using_flash:
        assert using_flash is False
        assert list(_cur_sdpa_kernel_backends()) == default_backends

    # End-to-end run_two_phase_edit on fake CUDA verifies Phase 1 + VAE + DiT see the selected SDPA.
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    src = tmp_path / "src.png"
    rng = np.random.default_rng(7)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(src)

    monkeypatch.setattr(torch.version, "hip", None, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d=None: (22 * GIB, 24 * GIB))
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_reserved", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _d=None: None)
    monkeypatch.setattr(torch.cuda, "device", lambda _d=None: contextlib.nullcontext())
    monkeypatch.setattr(ki2i_engine, "_choose_compute_dtype", lambda _d: torch.float32)

    orig_to = torch.Tensor.to
    orig_arange = torch.arange

    def cpu_to(self, *args, **kwargs):
        args = tuple(
            torch.device("cpu")
            if isinstance(a, torch.device) and a.type == "cuda"
            else ("cpu" if isinstance(a, str) and a.startswith("cuda") else a)
            for a in args
        )
        if "device" in kwargs:
            dev = kwargs["device"]
            if (isinstance(dev, torch.device) and dev.type == "cuda") or (
                isinstance(dev, str) and dev.startswith("cuda")
            ):
                kwargs["device"] = torch.device("cpu")
        return orig_to(self, *args, **kwargs)

    def cpu_arange(*args, **kwargs):
        dev = kwargs.get("device")
        if (isinstance(dev, torch.device) and dev.type == "cuda") or (
            isinstance(dev, str) and dev.startswith("cuda")
        ):
            kwargs["device"] = torch.device("cpu")
        return orig_arange(*args, **kwargs)

    monkeypatch.setattr(torch.Tensor, "to", cpu_to)
    monkeypatch.setattr(torch, "arange", cpu_arange)

    observed: dict[str, list[list[SDPBackend]]] = {"phase1": [], "vae": [], "dit": []}
    orig_phase1 = ki2i_engine.encode_prompts_phase1

    def spy_phase1(**kwargs):
        observed["phase1"].append(list(_cur_sdpa_kernel_backends()))
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_phase1(**kwargs)

    class _SpyVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False

        def encode(self, x):
            observed["vae"].append(list(_cur_sdpa_kernel_backends()))
            h, w = x.shape[-2] // 8, x.shape[-1] // 8
            return SimpleNamespace(
                latent_dist=SimpleNamespace(
                    mean=torch.zeros(1, 4, h, w), std=torch.ones(1, 4, h, w) * 0.01
                )
            )

        def decode(self, z):
            observed["vae"].append(list(_cur_sdpa_kernel_backends()))
            h, w = z.shape[-2] * 8, z.shape[-1] * 8
            gradient = torch.linspace(-0.5, 0.5, w).view(1, 1, 1, w)
            return SimpleNamespace(sample=gradient.expand(1, 3, h, w))

    class _SpyDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            observed["dit"].append(list(_cur_sdpa_kernel_backends()))
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", spy_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _SpyVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", lambda *a, **kw: _SpyDiT())

    # Capability is not mocked here and compute_dtype is float32, so FlashAttention is not
    # reported falsely: explicit math -> cuda-sdpa-math, unknown CUDA -> cuda-sdpa-auto.
    for setting, expected_backends, expected_kernel, expected_used in (
        (False, [SDPBackend.MATH], "cuda-sdpa-math", False),
        (
            True,
            [SDPBackend.FLASH_ATTENTION, SDPBackend.EFFICIENT_ATTENTION, SDPBackend.MATH],
            "cuda-sdpa-auto",
            False,
        ),
        (None, default_backends, "cuda-sdpa-auto", False),
    ):
        for key in observed:
            observed[key].clear()
        res = ki2i_engine.run_two_phase_edit(
            image_path=src,
            output_path=tmp_path / f"out_{setting}.png",
            prompt="add snow",
            files=files,
            device="cuda:0",
            steps=1,
            cfg_scale=1.0,
            seed=42,
            width=64,
            height=64,
            use_flash_attention=setting,
            **configs,
        )
        assert res["attention_kernel"] == expected_kernel
        assert res["used_flash_attention"] is expected_used
        assert observed["phase1"] == [expected_backends]
        assert observed["vae"] == [expected_backends, expected_backends]
        assert observed["dit"] == [expected_backends]


def test_allocator_budget_bytes_reaches_engine_without_explicit_memory_plan(monkeypatch, tmp_path):
    import contextlib
    from types import SimpleNamespace

    import numpy as np
    import torch
    from PIL import Image

    from localsr.core import edit_memory
    from localsr.image_models.kandinsky_i2i import engine as ki2i_engine
    from scripts.bench_kandinsky_i2i_caps import _random_bundle

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    src = tmp_path / "src.png"
    rng = np.random.default_rng(11)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(src)

    fractions: list[tuple[float, str]] = []
    phase1_calls: list[dict] = []
    dit_calls: list[dict] = []

    monkeypatch.setattr(torch.version, "hip", None, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d=None: (22 * GIB, 24 * GIB))
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _d=None: None)
    monkeypatch.setattr(torch.cuda, "device", lambda _d=None: contextlib.nullcontext())
    monkeypatch.setattr(
        torch.cuda,
        "set_per_process_memory_fraction",
        lambda frac, dev=None: fractions.append((frac, str(dev))),
    )
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_reserved", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _d=None: None)
    monkeypatch.setattr(torch.cuda, "device", lambda _d=None: contextlib.nullcontext())
    monkeypatch.setattr(ki2i_engine, "_choose_compute_dtype", lambda _d: torch.float32)
    monkeypatch.setattr(
        edit_memory, "read_host_memory", lambda _u: edit_memory.EditMemory(32 * GIB, 24 * GIB)
    )

    orig_to = torch.Tensor.to
    orig_arange = torch.arange

    def cpu_to(self, *args, **kwargs):
        args = tuple(
            torch.device("cpu")
            if isinstance(a, torch.device) and a.type == "cuda"
            else ("cpu" if isinstance(a, str) and a.startswith("cuda") else a)
            for a in args
        )
        if "device" in kwargs:
            dev = kwargs["device"]
            if (isinstance(dev, torch.device) and dev.type == "cuda") or (
                isinstance(dev, str) and dev.startswith("cuda")
            ):
                kwargs["device"] = torch.device("cpu")
        return orig_to(self, *args, **kwargs)

    def cpu_arange(*args, **kwargs):
        dev = kwargs.get("device")
        if (isinstance(dev, torch.device) and dev.type == "cuda") or (
            isinstance(dev, str) and dev.startswith("cuda")
        ):
            kwargs["device"] = torch.device("cpu")
        return orig_arange(*args, **kwargs)

    monkeypatch.setattr(torch.Tensor, "to", cpu_to)
    monkeypatch.setattr(torch, "arange", cpu_arange)

    orig_phase1 = ki2i_engine.encode_prompts_phase1

    def spy_phase1(**kwargs):
        phase1_calls.append(
            {
                "stream_text_encoder": kwargs["stream_text_encoder"],
                "stream_int8": kwargs["stream_int8"],
            }
        )
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_phase1(**kwargs)

    class _FakeVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False
            self.encoder = SimpleNamespace(mid_block=None)
            self.decoder = SimpleNamespace(mid_block=None)

        def enable_tiling(self):
            self.use_tiling = True

        def encode(self, x):
            h, w = x.shape[-2] // 8, x.shape[-1] // 8
            return SimpleNamespace(
                latent_dist=SimpleNamespace(
                    mean=torch.zeros(1, 4, h, w), std=torch.ones(1, 4, h, w) * 0.01
                )
            )

        def decode(self, z):
            h, w = z.shape[-2] * 8, z.shape[-1] * 8
            gradient = torch.linspace(-0.5, 0.5, w).view(1, 1, 1, w)
            return SimpleNamespace(sample=gradient.expand(1, 3, h, w))

    class _FakeDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

    def spy_dit(*_args, **kwargs):
        dit_calls.append(
            {
                "stream_blocks": kwargs["stream_blocks"],
                "block_slots": kwargs["block_slots"],
            }
        )
        return _FakeDiT()

    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", spy_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FakeVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", spy_dit)
    monkeypatch.setattr(
        "localsr.image_models.kandinsky_sr.lowmem.use_banded_vae", lambda *_a, **_kw: None
    )

    # 12288 MiB (12 GiB < 13 GiB) at 384 px with memory_plan=None:
    # must cap allocator to 12/24, stream Qwen in phase 1, choose resident for phase 2,
    # and restore allocator fraction to 1.0 on exit.
    res_384 = ki2i_engine.run_two_phase_edit(
        image_path=src,
        output_path=tmp_path / "out_384.png",
        prompt="add snow",
        files=files,
        device="cuda:0",
        steps=1,
        cfg_scale=1.0,
        seed=42,
        width=384,
        height=384,
        memory_plan=None,
        allocator_budget_bytes=12288 * 1024**2,
        **configs,
    )
    assert res_384["memory_plan"] == "resident"
    assert phase1_calls[-1]["stream_text_encoder"] is True
    assert dit_calls[-1]["stream_blocks"] is False
    assert fractions == [(pytest.approx(0.5), "cuda:0"), (pytest.approx(1.0), "cuda:0")]

    # 12288 MiB at 1024 px with memory_plan=None:
    # resident needs 13.20 GiB > 12.00 GiB, so it must automatically select stream_banded.
    fractions.clear()
    res_1024 = ki2i_engine.run_two_phase_edit(
        image_path=src,
        output_path=tmp_path / "out_1024.png",
        prompt="add snow",
        files=files,
        device="cuda:0",
        steps=1,
        cfg_scale=1.0,
        seed=42,
        width=1024,
        height=1024,
        memory_plan=None,
        allocator_budget_bytes=12288 * 1024**2,
        **configs,
    )
    assert res_1024["memory_plan"] == "stream_banded"
    assert phase1_calls[-1]["stream_text_encoder"] is True
    assert phase1_calls[-1]["stream_int8"] is True
    assert dit_calls[-1]["stream_blocks"] is True
    assert fractions == [(pytest.approx(0.5), "cuda:0"), (pytest.approx(1.0), "cuda:0")]
