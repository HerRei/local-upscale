"""Acceptance tests for the Kandinsky ImageSR Apple Silicon backend."""

from __future__ import annotations

import importlib
import json
import platform
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pytest
import test_kandinsky_memory_plan as memory_plan_tests
import torch
from test_kandinsky_memory_plan import admission, make_engine
from test_kandinsky_sr import BF16, GIB, Q8, TINY, tiny_transformer, tiny_vae, write_tiny_gguf

from localsr.core import kandinsky_sr
from localsr.core.disk_space import DiskFullError
from localsr.image_models.kandinsky_sr import engine as torch_engine
from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan

bundles_fixture = memory_plan_tests.bundles


def apple_mlx():
    return sys.platform == "darwin" and platform.machine() == "arm64"


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
@pytest.mark.parametrize(("precision", "atol"), [("float16", 0.001), ("bfloat16", 0.005)])
def test_mlx_dit_matches_torch_at_two_baked_timesteps(precision, atol, monkeypatch):
    import mlx.core as mx

    mlx_dit = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_dit")
    scaled_dot_product_attention = mx.fast.scaled_dot_product_attention
    attention_dtypes = []

    def record_attention_dtypes(query, key, value, **kwargs):
        attention_dtypes.append((query.dtype, key.dtype, value.dtype))
        return scaled_dot_product_attention(query, key, value, **kwargs)

    monkeypatch.setattr(mx.fast, "scaled_dot_product_attention", record_attention_dtypes)
    reference = tiny_transformer(23)
    with torch.no_grad():
        for name, param in reference.named_parameters():
            if "norm" in name:
                param.uniform_(0.75, 1.25)
        for name, buffer in reference.named_buffers():
            if "table" in name:
                buffer.normal_(0.0, 0.25)
    torch_dtype = getattr(torch, precision)
    for name, tensor in reference.state_dict(keep_vars=True).items():
        if not torch_engine.keeps_fp32(name) or name.endswith("visual_modulation_table"):
            tensor.data = tensor.data.to(torch_dtype)
    weight_map = {
        name: mx.array(tensor.float().numpy()).astype(
            mx.float32 if tensor.dtype == torch.float32 else getattr(mx, precision)
        )
        for name, tensor in reference.state_dict().items()
    }
    model = mlx_dit.MLXDiT(TINY, weight_map)

    latent = torch.randn(1, 1, 8, 8, 16, dtype=torch_dtype)
    for index in (1, 17):
        with torch.no_grad():
            expected = reference(latent, torch.tensor([index])).float()
        actual = model(mx.array(latent.float().numpy()).astype(getattr(mx, precision)), index)
        assert actual.dtype == getattr(mx, precision)
        torch.testing.assert_close(
            torch.from_numpy(np.array(actual.astype(mx.float32))), expected, rtol=0, atol=atol
        )
    assert attention_dtypes == [(mx.float16,) * 3] * (2 * TINY.num_visual_blocks)


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_convrot_preserves_dot_product_and_quantizes_rotated_columns():
    import mlx.core as mx

    mlx_dit = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_dit")
    rng = np.random.default_rng(71)
    x = mx.array(rng.standard_normal((11, 512), dtype=np.float32))
    weight = mx.array(rng.standard_normal((32, 512), dtype=np.float32) / 512**0.5)
    np.testing.assert_allclose(
        np.array(mlx_dit.rotate(x) @ mlx_dit.rotate(weight).T),
        np.array(x @ weight.T),
        atol=2e-6,
    )
    actual = mlx_dit.linear(
        x,
        "probe",
        mlx_dit.quantize_linear("probe", weight),
    )
    np.testing.assert_allclose(np.array(actual), np.array(x @ weight.T), rtol=0, atol=0.02)


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_cache_reuses_q8_conversion_and_invalidates_after_source_or_version_change(
    tmp_path, monkeypatch
):
    import mlx.core as mx

    cache = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_cache")
    source = tmp_path / "tiny.gguf"
    write_tiny_gguf(source, tiny_transformer(11))
    progress = []
    first = cache.prepare(source, config=TINY, status=progress.append)
    assert first == cache.prepare(source, config=TINY, status=lambda msg: pytest.fail(msg))
    stamp = json.loads(cache._fingerprint(source))
    stamp[1] += 1  # macOS can renumber the source volume after a reboot.
    assert cache._matches(first, json.dumps(stamp))
    weights = mx.load(str(first))
    assert weights["visual_embeddings.in_layer.weight"].dtype == mx.uint32
    assert weights["out_layer.modulation.out_layer.weight"].dtype == mx.float32
    assert progress
    original = np.array(weights["visual_embeddings.in_layer.weight"])

    write_tiny_gguf(source, tiny_transformer(12))
    second = cache.prepare(source, config=TINY)
    assert not np.array_equal(
        original, np.array(mx.load(str(second))["visual_embeddings.in_layer.weight"])
    )
    monkeypatch.setattr(cache, "CACHE_VERSION", cache.CACHE_VERSION + 1)
    progress.clear()
    cache.prepare(source, config=TINY, status=progress.append)
    assert progress


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_conversion_releases_cached_buffers_before_loading_the_vae(tmp_path):
    import mlx.core as mx

    cache = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_cache")
    source = tmp_path / "tiny.gguf"
    write_tiny_gguf(source, tiny_transformer())
    mx.clear_cache()
    cache.prepare(source, config=TINY)
    assert mx.get_cache_memory() == 0


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_conversion_refuses_low_disk_wrong_model_and_cancellation(tmp_path, monkeypatch):
    cache = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_cache")
    source = tmp_path / "tiny.gguf"
    write_tiny_gguf(source, tiny_transformer(), architecture="other")
    with pytest.raises(ValueError, match="not a Kandinsky ImageSR GGUF"):
        cache.prepare(source, config=TINY)

    write_tiny_gguf(source, tiny_transformer())
    cancel = threading.Event()
    cancel.set()
    with pytest.raises(InterruptedError, match="Cancelled"):
        cache.prepare(source, config=TINY, cancel_event=cancel)

    def no_room(_):
        raise DiskFullError("Not enough free disk space")

    monkeypatch.setattr(cache, "require_room", no_room)
    with pytest.raises(DiskFullError, match="Not enough free disk space"):
        cache.prepare(source, config=TINY)
    assert sorted(p.name for p in tmp_path.iterdir() if not p.name.endswith(".lock")) == [
        source.name
    ]


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_threaded_load_and_runtime_failure_use_the_same_latent(tmp_path, monkeypatch):
    import mlx.core as mx

    source = tmp_path / "tiny.gguf"
    write_tiny_gguf(source, tiny_transformer(42))
    device = torch.device("cpu")
    monkeypatch.setattr(torch_engine, "TransformerConfig", lambda: TINY)
    monkeypatch.setattr(torch_engine, "load_vae", lambda *_: tiny_vae().to(dtype=torch.bfloat16))
    read_threads = []
    load = mx.load

    def track_read(*args, **kwargs):
        read_threads.append(threading.get_ident())
        return load(*args, **kwargs)

    monkeypatch.setattr(mx, "load", track_read)
    with ThreadPoolExecutor(1) as worker:
        pipeline = worker.submit(
            torch_engine.load_mlx_bundle,
            source,
            tmp_path / "vae.safetensors",
            device=device,
            compute_dtype=torch.bfloat16,
            vae_dtype=torch.bfloat16,
            fallback_plan=LowMemoryPlan(),
        ).result()
    assert read_threads == []
    timestep = torch.tensor([3])
    latent = torch.randn(1, 1, 8, 8, 16).bfloat16()
    with torch.no_grad():
        prediction = pipeline._predict(latent, timestep)
    assert read_threads == [threading.get_ident()]
    assert pipeline.uses_mlx
    assert prediction.isfinite().all()

    def broken_mlx(*_):
        raise RuntimeError("simulated Metal allocation failure")

    monkeypatch.setattr(pipeline.transformer, "model", broken_mlx)
    with torch.no_grad():
        recovered = pipeline._predict(latent, timestep)
    with torch.no_grad(), torch.autocast("cpu", dtype=torch.bfloat16):
        expected = pipeline.transformer(latent, timestep)
    assert not pipeline.uses_mlx
    torch.testing.assert_close(recovered, expected, rtol=0, atol=0)


@pytest.mark.parametrize(
    ("model", "kind", "memory", "enabled", "apple", "available", "attempt"),
    [
        (Q8, "mps", 12, "1", True, True, True),
        (Q8, "mps", 12, "0", True, True, False),
        (Q8, "mps", 6, "1", True, True, False),
        (Q8, "mps", 12, "1", False, True, False),
        (Q8, "mps", 12, "1", True, False, False),
        (Q8, "cuda", 12, "1", True, True, False),
        (BF16, "mps", 12, "1", True, True, False),
    ],
)
def test_engine_selects_mlx_only_for_enabled_supported_q8_and_falls_back(
    bundles_fixture, monkeypatch, model, kind, memory, enabled, apple, available, attempt
):
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", enabled)
    monkeypatch.setattr(kandinsky_sr, "_apple_silicon", lambda: apple, raising=False)
    monkeypatch.setattr(kandinsky_sr, "_mlx_available", lambda: available, raising=False)
    attempts = []

    def fail_mlx(*args, **kwargs):
        attempts.append((args, kwargs))
        raise OSError("cache is read-only")

    monkeypatch.setattr(torch_engine, "load_mlx_bundle", fail_mlx, raising=False)
    messages = []
    pipeline = kandinsky_sr.load(
        make_engine(),
        model,
        bundles_fixture.directory,
        admission(kind),
        memory_budget=memory * GIB,
        log=messages.append,
    )
    assert len(attempts) == int(attempt)
    assert len(bundles_fixture.calls) == 1
    assert pipeline is not None
    assert any("cache is read-only" in message for message in messages) == attempt


def test_engine_selects_and_caches_mlx_by_default_and_honors_explicit_disable(
    bundles_fixture, monkeypatch
):
    monkeypatch.delenv("LOCALSR_KANDINSKY_MLX", raising=False)
    monkeypatch.setattr(kandinsky_sr, "_apple_silicon", lambda: True, raising=False)
    monkeypatch.setattr(kandinsky_sr, "_mlx_available", lambda: True, raising=False)
    attempts = []

    def successful_load(*args, **kwargs):
        from test_kandinsky_sr import StubPipeline

        assert kwargs["fallback_plan"].stream_blocks
        pipeline = StubPipeline()
        pipeline.uses_mlx = True
        pipeline.vae_dtype = torch.bfloat16
        attempts.append(pipeline)
        return pipeline

    monkeypatch.setattr(torch_engine, "load_mlx_bundle", successful_load, raising=False)
    engine = make_engine()
    device = admission("mps")
    pipeline = kandinsky_sr.load(engine, Q8, bundles_fixture.directory, device)
    assert pipeline.uses_mlx
    assert kandinsky_sr.load(engine, Q8, bundles_fixture.directory, device) is pipeline
    assert len(attempts) == 1
    assert not bundles_fixture.calls
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    assert kandinsky_sr.load(engine, Q8, bundles_fixture.directory, device) is not pipeline
    assert len(bundles_fixture.calls) == 1
