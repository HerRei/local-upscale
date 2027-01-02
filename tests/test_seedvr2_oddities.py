from pathlib import Path
from types import SimpleNamespace
from weakref import ref

import pytest
import torch
import torch.nn.functional as F

import localsr
from localsr.core.memory_errors import is_device_out_of_memory
from localsr.core.video_memory import seed_memory_plan
from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.attn_video_vae import (
    VideoAutoencoderKL,
)
from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.causal_inflation_lib import (
    mps_conv3d_as_conv2d,
)
from localsr.video_models.seedvr2.vendor.optimization.compatibility import CompatibleDiT
from localsr.video_models.seedvr2.vendor.utils.debug import Debug

assert Path(localsr.__file__).resolve().is_relative_to(Path(__file__).resolve().parents[1] / "src")
print("localsr.__file__", localsr.__file__)


def test_conv2d_taps_bound_temporary_output(monkeypatch):
    torch.manual_seed(3)
    x = torch.randn(1, 4, 11, 16, 16)
    conv = torch.nn.Conv3d(4, 8, 3, padding=(0, 1, 1))
    with torch.inference_mode():
        expected = conv(x)
        conv2d = F.conv2d
        tap_sizes = []
        live_taps = []
        live_sizes = []

        def track(*args, **kwargs):
            result = conv2d(*args, **kwargs)
            tap_sizes.append(result.numel())
            live_taps.append((ref(result), result.numel()))
            live_sizes.append(sum(size for tensor, size in live_taps if tensor() is not None))
            return result

        monkeypatch.setattr(F, "conv2d", track)
        actual = mps_conv3d_as_conv2d(x, conv.weight, conv.bias, conv.stride, conv.padding)

    torch.testing.assert_close(actual, expected)
    assert max(tap_sizes) <= expected[:, :, :2].numel()
    assert max(live_sizes) <= expected[:, :, :2].numel()


@pytest.mark.parametrize("overlap", [7, 15, 23])
def test_tiled_decode_uses_actual_pixel_overlap(overlap):
    # This decoder has no spatial context dependence. Any seam comes from stitching.
    vae = SimpleNamespace(
        debug=None,
        spatial_downsample_factor=8,
        slicing_decode=lambda z: z.repeat_interleave(8, -2).repeat_interleave(8, -1),
    )
    latent = torch.ones(1, 1, 2, 9, 9)
    decoded = VideoAutoencoderKL.tiled_decode(vae, latent, (32, 32), (overlap, overlap))
    torch.testing.assert_close(decoded, vae.slicing_decode(latent))


@pytest.mark.parametrize(
    "message",
    ["[metal::malloc] Unable to allocate 123 bytes", "[METAL] Command buffer execution failed"],
)
def test_mlx_allocator_errors_are_device_oom(message):
    assert is_device_out_of_memory(RuntimeError(message))


def test_metal_interactivity_command_buffer_error_is_not_device_oom():
    error = RuntimeError(
        "[METAL] Command buffer execution failed: "
        "kIOGPUCommandBufferCallbackErrorImpactingInteractivity (Impacting Interactivity)"
    )
    assert not is_device_out_of_memory(error)


def test_dit_compute_guard_rejects_fp16():
    with pytest.raises(ValueError, match="SeedVR2 DiT.*float16"):
        CompatibleDiT(torch.nn.Linear(4, 4).half(), Debug(enabled=False), torch.float16)


def test_dit_fp32_fallback_runs_with_fp16_storage():
    model = CompatibleDiT(torch.nn.Linear(4, 4).half(), Debug(enabled=False), torch.float32)
    x = torch.ones(1, 4)
    assert model(x).dtype == torch.float32


def test_cuda_plan_uses_free_memory_for_residency_without_block_swap():
    plan = seed_memory_plan(
        "cuda:0", True, free_bytes=15 * 2**30, dit_bytes=4 * 2**30, output_size=(704, 576)
    )
    assert plan.keep_dit_resident
    assert plan.blocks_to_swap == 0 and not plan.offload_tensors


def test_cuda_plan_bounds_tile_size_at_720p_on_t4():
    plan = seed_memory_plan(
        "cuda:0", False, free_bytes=14 * 2**30, dit_bytes=6 * 2**30, output_size=(1280, 720)
    )
    assert plan.vae_tile_size < 512


@pytest.mark.parametrize("low_memory", [False, True])
def test_cuda_plan_always_uses_128px_vae_tile_with_large_free_memory(monkeypatch, low_memory):
    monkeypatch.delenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", raising=False)
    plan = seed_memory_plan(
        "cuda:0",
        low_memory,
        free_bytes=24 * 2**30,
        dit_bytes=4 * 2**30,
        output_size=(704, 576),
        total_frames=33,
    )
    assert plan.vae_tile_size == 128


@pytest.mark.parametrize("low_memory,expected_tile", [(False, 512), (True, 128)])
def test_cuda_plan_legacy_env_branch_unchanged(monkeypatch, low_memory, expected_tile):
    monkeypatch.setenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", "0")
    plan = seed_memory_plan(
        "cuda:0",
        low_memory,
        free_bytes=24 * 2**30,
        dit_bytes=4 * 2**30,
        output_size=(704, 576),
        total_frames=33,
    )
    assert plan.vae_tile_size == expected_tile


@pytest.mark.parametrize("fp16_vae", [False, True])
def test_seedvr2_engine_uses_128px_vae_tile_for_fp32_and_fp16_vae(monkeypatch, tmp_path, fp16_vae):
    from localsr.core import cuda_precision
    from localsr.video_models.seedvr2 import engine

    (tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf").write_bytes(b"test")
    device = torch.device("cuda:0")
    monkeypatch.delenv(cuda_precision.NON_NATIVE_BF16_ENV, raising=False)
    monkeypatch.delenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", raising=False)
    monkeypatch.setenv("LSR_SEEDVR2_CUDA_FP16_VAE", "1" if fp16_vae else "0")
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _selected: (7, 5))
    monkeypatch.setattr(cuda_precision, "cuda_supports_native_bf16", lambda _selected, **_kw: False)
    monkeypatch.setattr(engine, "read_memory", lambda _device: {"device_free_memory": 24 * 2**30})
    monkeypatch.setattr(engine, "load_text_embeddings", lambda *args: {})
    observed = {}

    def capture_prepare(**kwargs):
        observed["encode_tile_size"] = kwargs["encode_tile_size"]
        observed["decode_tile_size"] = kwargs["decode_tile_size"]
        return object(), {}

    monkeypatch.setattr(engine, "prepare_runner", capture_prepare)
    loaded = engine.SeedVR2Engine(
        str(tmp_path),
        str(device),
        "fp16",
        low_memory=False,
        total_frames=33,
        output_size=(704, 576),
    )
    assert loaded.ctx["vae_fp16_autocast"] is fp16_vae
    assert loaded.memory_plan.vae_tile_size == 128
    assert observed == {"encode_tile_size": (128, 128), "decode_tile_size": (128, 128)}


@pytest.mark.parametrize("stage", ["encode", "decode"])
def test_vae_uses_full_tiles_at_the_far_edge(stage):
    tiles = []

    def transform(value):
        tiles.append(value.shape[-2:])
        if stage == "encode":
            return value[..., ::8, ::8].clone()
        return value.repeat_interleave(8, -2).repeat_interleave(8, -1)

    vae = SimpleNamespace(
        debug=None, spatial_downsample_factor=8, **{f"slicing_{stage}": transform}
    )
    run = getattr(VideoAutoencoderKL, f"tiled_{stage}")
    size = 72 if stage == "encode" else 9
    result = run(vae, torch.ones(1, 1, 2, size, size), (32, 32), (8, 8))
    torch.testing.assert_close(result, torch.ones_like(result))
    assert set(tiles) == ({(32, 32)} if stage == "encode" else {(4, 4)})


@pytest.mark.parametrize(
    "native_bf16,expected",
    [(False, torch.float32), (True, torch.bfloat16)],
)
def test_dit_compute_dtype_uses_the_selected_cuda_or_rocm_device(
    monkeypatch, native_bf16, expected
):
    from localsr.core import cuda_precision
    from localsr.video_models.seedvr2.vendor.optimization.compatibility import seedvr2_compute_dtype

    device = torch.device("cuda:2")
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.delenv(cuda_precision.NON_NATIVE_BF16_ENV, raising=False)

    def supports_bf16(selected, **_kwargs):
        assert selected == device
        return native_bf16

    monkeypatch.setattr(cuda_precision, "cuda_supports_native_bf16", supports_bf16)
    assert seedvr2_compute_dtype(device) == expected
    assert seedvr2_compute_dtype(torch.device("mps")) == torch.bfloat16


def test_mps_tile_completion_waits_for_work_with_previews_off(monkeypatch):
    from localsr.video_models.seedvr2.engine import SeedVR2Engine

    engine = SeedVR2Engine.__new__(SeedVR2Engine)
    engine.device = "mps"
    engine.debug = Debug(enabled=False)
    engine.ctx = {}
    calls = []
    monkeypatch.setattr(torch.mps, "synchronize", lambda: calls.append("sync"))
    with engine._observe_tiles(None, lambda *args: calls.append(args)):
        engine.debug.tile_callback("decoding", "completed", 1, 1, 0, 0, 32, 32, 32, 32)
    assert calls == ["sync", ("decoding", 1, 1)]


def test_bench_compiles_the_q4_dispatch_table():
    import gguf

    from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant
    from scripts import bench_seedvr2_perf

    q4 = gguf.GGMLQuantizationType.Q4_K
    original = gguf_dequant.dequantize_functions
    with bench_seedvr2_perf._variant_context("compile_gguf_dequant", "cpu"):
        assert gguf_dequant.dequantize_functions[q4]._torchdynamo_orig_callable is original[q4]
    assert gguf_dequant.dequantize_functions is original


def test_bench_keep_resident_disables_block_swap(monkeypatch, tmp_path):
    from localsr.video_models.seedvr2 import engine
    from localsr.video_models.seedvr2.vendor.optimization.blockswap import validate_blockswap_config
    from scripts import bench_seedvr2_perf

    checkpoint = tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf"
    checkpoint.touch()
    monkeypatch.setattr(engine, "read_memory", lambda _device: {})
    monkeypatch.setattr(
        engine,
        "setup_generation_context",
        lambda **kwargs: {**kwargs, "compute_dtype": torch.bfloat16},
    )
    monkeypatch.setattr(engine, "load_text_embeddings", lambda *args: [])
    observed = []

    def prepare(**kwargs):
        ctx = kwargs["ctx"]
        config = validate_blockswap_config(
            kwargs["block_swap_config"],
            torch.device(ctx["dit_device"]),
            ctx["dit_offload_device"],
            kwargs["debug"],
        )
        observed.append((config, ctx["dit_offload_device"], ctx["vae_offload_device"]))
        return object(), {}

    monkeypatch.setattr(engine, "prepare_runner", prepare)
    with bench_seedvr2_perf._variant_context("keep_resident", "cuda:0"):
        engine.SeedVR2Engine(str(tmp_path), "cuda:0", "auto", low_memory=True)
    assert observed == [(None, None, None)]


def test_fp32_dit_preserves_large_modulation_until_later_ops():
    from localsr.video_models.seedvr2.vendor.models.dit_3b.modulation import AdaSingle

    torch.manual_seed(29)
    ada = AdaSingle(4, 24, ["attn"])
    with torch.no_grad():
        # The real block-3 gate tensors are small (<0.57 in the 3B Q4 file).
        # Large intermediate output can nevertheless overflow at the product.
        ada.attn_gate.uniform_(-0.55, 0.55)
        hidden = 29_000 * torch.ones(1, 4)
        embedding = torch.zeros(1, 24)
        embedding[:, 2::6] = 3
        old_half = ada.half()(hidden.half(), embedding.half(), "attn", "out")
        runner = CompatibleDiT(ada, Debug(enabled=False), torch.float32)
        safe = runner(hidden.clone(), embedding, "attn", "out")

    assert torch.isinf(old_half).all()
    assert safe.dtype == torch.float32
    assert safe.min() > torch.finfo(torch.float16).max
    assert torch.isfinite(F.rms_norm(safe, (4,))).all()


@pytest.mark.parametrize("component", ["dit", "vae"])
def test_seed_resident_model_stays_on_gpu_between_stages(monkeypatch, component):
    from localsr.video_models.seedvr2.vendor.optimization import memory_manager

    class DeviceOnlyModel(torch.nn.Module):
        def parameters(self, recurse=True):
            yield SimpleNamespace(device=torch.device("cuda:0"))

    retained = DeviceOnlyModel()
    runner = SimpleNamespace(**{component: retained, f"_{component}_offload_device": None})
    moves = []
    monkeypatch.setattr(
        memory_manager, "manage_model_device", lambda **kwargs: moves.append(kwargs)
    )
    getattr(memory_manager, f"cleanup_{component}")(runner, cache_model=True)
    assert getattr(runner, component) is retained
    assert moves == []


def test_gguf_fp32_fallback_dequantizes_without_fp16_overflow():
    import gguf

    from localsr.video_models.seedvr2.vendor.core.model_loader import GGUFTensor
    from localsr.video_models.seedvr2.vendor.optimization.gguf_ops import GGUFQuantizedLinear

    raw = torch.full((1, 18), 255, dtype=torch.uint8)
    scale = torch.tensor([20_000], dtype=torch.float16)
    raw[0, :2] = scale.view(torch.uint8)
    quantized = GGUFTensor(
        raw,
        tensor_type=gguf.GGMLQuantizationType.Q4_0,
        tensor_shape=torch.Size((1, 32)),
        debug=Debug(enabled=False),
    )
    layer = GGUFQuantizedLinear(32, 1, bias=False)
    layer.load_quantized_weight(quantized)
    weight = layer.get_dequantized_weight_for_compute(torch.ones(1, 32, dtype=torch.float32))
    torch.testing.assert_close(weight, torch.full((1, 32), 140_000.0))


@pytest.mark.parametrize(
    ("free_gib", "clip_length", "expected"), [(14, 33, 33), (14, 32, 29), (3, 33, 5)]
)
def test_t4_window_uses_free_vram_and_valid_clip_length(free_gib, clip_length, expected):
    plan = seed_memory_plan(
        "cuda:0",
        True,
        free_bytes=free_gib * 2**30,
        dit_bytes=2 * 2**30,
        output_size=(704, 576),
        total_frames=clip_length,
    )
    assert plan.clip_frames == expected
    assert plan.vae_tile_size == 128
    assert plan.keep_dit_resident == (free_gib == 14)
    assert bool(plan.blocks_to_swap) == (free_gib == 3)


def test_seedvr2_vae_retries_both_stages_and_warns_once(monkeypatch, capsys):
    from omegaconf import OmegaConf

    from localsr.video_models.seedvr2.vendor.core.infer import VideoDiffusionInfer

    conv = torch.nn.Conv3d(1, 1, 1, bias=False)
    conv.weight.data.fill_(400.0)
    vae = torch.nn.Module()
    vae.add_module("conv", conv)
    observed = []

    def forward(value, **_kwargs):
        result = conv(value)
        observed.append(result.dtype)
        # At FP16, 400 * 400 overflows exactly as a real convolution could.
        return SimpleNamespace(latent=result, sample=result)

    vae.encode = forward
    vae.decode = forward
    config = OmegaConf.create({"vae": {"dtype": "float32", "scaling_factor": 1, "grouping": False}})
    runner = VideoDiffusionInfer(config, Debug(enabled=False))
    runner.vae = vae
    runner._vae_fp16_autocast = True
    runner._vae_device = torch.device("cuda:2")
    autocast = torch.autocast
    monkeypatch.setattr(torch, "autocast", lambda _device, *a, **kw: autocast("cpu", *a, **kw))
    monkeypatch.setattr(torch.cuda, "get_rng_state", lambda _device: torch.random.get_rng_state())
    monkeypatch.setattr(
        torch.cuda, "set_rng_state", lambda state, _device: torch.random.set_rng_state(state)
    )

    small = torch.ones(1, 1, 1, 1)
    large = small * 400
    assert torch.isfinite(runner.vae_encode([small])[0]).all()
    encoded = runner.vae_encode([large])[0]
    decoded = runner.vae_decode([encoded.new_full(encoded.shape, 400)])[0]
    assert (encoded == 160_000).all() and (decoded == 160_000).all()
    assert observed == [torch.float16, torch.float16, torch.float32, torch.float16, torch.float32]
    assert capsys.readouterr().err.count("Retrying SeedVR2 VAE in FP32") == 1


def test_bench_combined_variant_records_each_run(monkeypatch, tmp_path):
    import json
    import sys

    from scripts import bench_seedvr2_perf as bench

    output = tmp_path / "bench.jsonl"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bench_seedvr2_perf.py",
            "--device",
            "cuda:0",
            "--variant",
            "fp16_gemm_fp16_vae",
            "--out",
            str(output),
        ],
    )

    def run_once(_args, variant):
        return {"variant": variant, "seconds_total": 1.25}, []

    monkeypatch.setattr(bench, "run_once", run_once)
    assert bench.main() == 0
    assert json.loads(output.read_text())["runs_total_s"] == [1.25]


def test_turing_q4_engine_selects_fp16_kernels_and_fp32_dit(monkeypatch, tmp_path):
    from localsr.core import cuda_precision
    from localsr.video_models.seedvr2 import engine

    (tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf").write_bytes(b"test")
    device = torch.device("cuda:2")
    monkeypatch.delenv(cuda_precision.NON_NATIVE_BF16_ENV, raising=False)
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda selected: (7, 5))

    def native_bf16(selected, **_kwargs):
        assert selected == device
        return False

    monkeypatch.setattr(cuda_precision, "cuda_supports_native_bf16", native_bf16)
    monkeypatch.setattr(engine, "read_memory", lambda _device: {"device_free_memory": 14 * 2**30})
    monkeypatch.setattr(engine, "load_text_embeddings", lambda *args: {})
    monkeypatch.setattr(engine, "prepare_runner", lambda **kwargs: (object(), {}))
    loaded = engine.SeedVR2Engine(
        str(tmp_path), str(device), "fp16", total_frames=33, output_size=(704, 576)
    )
    assert loaded.ctx["compute_dtype"] == torch.float32
    assert loaded.ctx["vae_fp16_autocast"] and loaded.ctx["dit_fp16_gemm"]
    assert loaded.ctx["dit_offload_device"] is None
    assert loaded.max_temporal_window == 33

    monkeypatch.setenv("LSR_SEEDVR2_CUDA_FP16_GEMM", "0")
    monkeypatch.setenv("LSR_SEEDVR2_CUDA_FP16_VAE", "0")
    monkeypatch.setenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", "0")
    loaded = engine.SeedVR2Engine(
        str(tmp_path), str(device), "fp16", total_frames=33, output_size=(704, 576)
    )
    assert loaded.ctx["compute_dtype"] == torch.float32
    assert not loaded.ctx["vae_fp16_autocast"] and not loaded.ctx["dit_fp16_gemm"]
    assert loaded.max_temporal_window == 5


def test_fp16_linear_gemm_keeps_large_values_in_fp32(monkeypatch):
    monkeypatch.setattr(torch.version, "hip", None)
    matmul = SimpleNamespace(
        allow_fp16_reduced_precision_reduction=True,
        allow_fp16_accumulation=True,
    )
    monkeypatch.setattr(torch.backends.cuda, "matmul", matmul)
    mm = torch.mm
    calls = []

    def fp32_accumulate(lhs, rhs, *, out_dtype):
        assert lhs.dtype == rhs.dtype == torch.float16
        assert torch.isfinite(lhs).all()
        assert out_dtype == torch.float32
        assert not matmul.allow_fp16_reduced_precision_reduction
        assert not matmul.allow_fp16_accumulation
        calls.append(True)
        return mm(lhs.float(), rhs.float())

    monkeypatch.setattr(torch, "mm", fp32_accumulate)
    linear = torch.nn.Linear(2, 1, bias=False)
    linear.weight.data.fill_(2)
    model = CompatibleDiT(
        linear, Debug(enabled=False), torch.float32, device=torch.device("cuda:0"), fp16_gemm=True
    )
    actual = model(torch.full((1, 2), 100_000.0))
    torch.testing.assert_close(actual, torch.full((1, 1), 400_000.0))
    assert actual.dtype == torch.float32 and calls == [True]
    assert matmul.allow_fp16_reduced_precision_reduction and matmul.allow_fp16_accumulation


def test_seedvr2_admission_counts_its_own_cached_gpu_blocks_as_free(monkeypatch, tmp_path):
    # mem_get_info counts PyTorch's cached but unused blocks as used; the engine can
    # reuse them, so they must not make SeedVR2 refuse itself.
    from localsr.core import cuda_precision
    from localsr.video_models.seedvr2 import engine

    (tmp_path / "seedvr2_ema_3b-Q4_K_M.gguf").write_bytes(b"test")
    monkeypatch.delenv(cuda_precision.NON_NATIVE_BF16_ENV, raising=False)
    monkeypatch.setattr(torch.version, "hip", None)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _selected: (7, 5))
    monkeypatch.setattr(cuda_precision, "cuda_supports_native_bf16", lambda _selected, **_kw: False)
    gib = 2**30
    memory = {
        "device_total_memory": 8 * gib,
        "device_free_memory": 5 * gib,
        "device_reserved_memory": 3 * gib,
        "device_allocated_memory": 1 * gib,
    }
    monkeypatch.setattr(engine, "read_memory", lambda _device: dict(memory))
    monkeypatch.setattr(engine, "load_text_embeddings", lambda *args: {})
    monkeypatch.setattr(engine, "prepare_runner", lambda **kwargs: (object(), {}))
    engine.SeedVR2Engine(str(tmp_path), "cuda:0", "fp16", total_frames=33, output_size=(1920, 1080))

    memory["device_reserved_memory"] = memory["device_allocated_memory"]
    with pytest.raises(RuntimeError, match="free GPU memory"):
        engine.SeedVR2Engine(
            str(tmp_path), "cuda:0", "fp16", total_frames=33, output_size=(1920, 1080)
        )


def test_tiled_vae_forward_accumulates_overlap_ramp_in_float32_near_black():
    # Near dark scene values (-0.867 ~ 17/255), bfloat16 ULP is 1/128 (~1/255 RGB).
    # Overlap blending must accumulate in float32 before casting back to bfloat16.
    def decode_const(dtype):
        vae = SimpleNamespace(
            debug=None,
            spatial_downsample_factor=8,
            temporal_downsample_factor=4,
            use_slicing=False,
            slicing_latent_min_size=1,
            slicing_decode=lambda z: z.repeat_interleave(8, -2).repeat_interleave(8, -1),
        )
        z = torch.full((1, 3, 2, 32, 48), -0.8671875, dtype=dtype)
        return VideoAutoencoderKL.tiled_decode(vae, z, (256, 256), (64, 64))

    bf16_out = decode_const(torch.bfloat16)
    fp32_ref = decode_const(torch.float32).to(torch.bfloat16)
    assert bf16_out.dtype == torch.bfloat16
    assert torch.equal(bf16_out, fp32_ref)
