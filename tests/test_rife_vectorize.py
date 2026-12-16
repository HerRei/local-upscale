"""Tests for RIFE IFNet vectorization, grid caching, memory selection, and CUDA kit cells."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest
import torch
import torch.nn.functional as F

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("height", "width", "scale"),
    [
        (64, 64, 1.0),
        (64, 128, 1.0),
        (128, 256, 0.5),
    ],
)
def test_vectorized_ifnet_matches_per_plane_cpu_fp32(height, width, scale):
    """Vectorized IFNet matches the low-memory per-plane path within 1e-5 on CPU FP32."""
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(174)
    model = IFNet().eval()
    img0 = torch.rand(1, 3, height, width, dtype=torch.float32)
    img1 = torch.rand(1, 3, height, width, dtype=torch.float32)
    scales = [level / scale for level in (16.0, 8.0, 4.0, 2.0, 1.0)]

    with torch.inference_mode():
        # Single-timestep (owns f0/f1)
        ref_single = model(img0, img1, 0.5, scales, None, None, vectorized=False)
        vec_single = model(img0, img1, 0.5, scales, None, None, vectorized=True)
        torch.testing.assert_close(vec_single, ref_single, atol=1e-5, rtol=0)

        # Multi-timestep with precomputed encoder features
        f0 = model.encode(img0)
        f1 = model.encode(img1)
        for step in (0.25, 0.5, 0.75):
            t_tensor = torch.tensor([[[[step]]]], dtype=torch.float32)
            ref = model(img0, img1, step, scales, f0, f1, vectorized=False)
            vec = model(img0, img1, t_tensor, scales, f0, f1, vectorized=True)
            torch.testing.assert_close(vec, ref, atol=1e-5, rtol=0)


@pytest.mark.parametrize(("height", "width"), [(50, 70), (33, 97), (64, 128)])
def test_synthesizer_vectorized_matches_per_plane_with_odd_padding_and_multi_timestep(
    tmp_path, monkeypatch, height, width
):
    """End-to-end RifeSynthesizer matches between LOCALSR_RIFE_VECTORIZED=1 and 0 across odd sizes."""
    from localsr.video_models.rife.engine import RifeSynthesizer
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(175)
    model = IFNet().eval()
    ckpt = tmp_path / "flownet.pkl"
    torch.save({f"module.{k}": v for k, v in model.state_dict().items()}, ckpt)

    rng = np.random.default_rng(176)
    first = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    second = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    timesteps = [0.25, 0.5, 0.75]

    monkeypatch.setenv("LOCALSR_RIFE_VECTORIZED", "0")
    synth_plane = RifeSynthesizer(ckpt, "cpu")
    out_plane = synth_plane.synthesize(first, second, timesteps)
    assert synth_plane._vectorized is False

    monkeypatch.setenv("LOCALSR_RIFE_VECTORIZED", "1")
    synth_vec = RifeSynthesizer(ckpt, "cpu")
    out_vec = synth_vec.synthesize(first, second, timesteps)
    assert synth_vec._vectorized is True

    assert len(out_plane) == len(out_vec) == 3
    for a, b in zip(out_plane, out_vec, strict=True):
        assert a.shape == b.shape == (height, width, 3)
        assert int(np.abs(a.astype(int) - b.astype(int)).max()) <= 1


def test_vectorized_cuts_ops_avoids_torch_full_and_caches_base_grid(monkeypatch):
    """Vectorized path batches all channels (incl. 8-ch feat), avoids torch.full, and caches 2D grid."""
    from localsr.video_models.rife import ifnet as ifnet_mod
    from localsr.video_models.rife.ifnet import IFNet, clear_grid_cache

    clear_grid_cache()
    torch.manual_seed(177)
    model = IFNet().eval()
    img0 = torch.rand(1, 3, 64, 64)
    img1 = torch.rand(1, 3, 64, 64)
    scales = [16.0, 8.0, 4.0, 2.0, 1.0]

    def _run_counted(vectorized: bool) -> dict[str, int]:
        counts = {"grid_sample": 0, "interpolate": 0, "full": 0, "linspace": 0}
        real_gs = F.grid_sample
        real_interp = F.interpolate
        real_full = torch.full
        real_linspace = torch.linspace

        def spy_gs(*args, **kwargs):
            counts["grid_sample"] += 1
            return real_gs(*args, **kwargs)

        def spy_interp(*args, **kwargs):
            counts["interpolate"] += 1
            return real_interp(*args, **kwargs)

        def spy_full(*args, **kwargs):
            counts["full"] += 1
            return real_full(*args, **kwargs)

        def spy_linspace(*args, **kwargs):
            counts["linspace"] += 1
            return real_linspace(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(F, "grid_sample", spy_gs)
            mp.setattr(F, "interpolate", spy_interp)
            mp.setattr(torch, "full", spy_full)
            mp.setattr(torch, "linspace", spy_linspace)
            with torch.inference_mode():
                model(img0, img1, 0.5, scales, vectorized=vectorized)
        return counts

    plane_counts = _run_counted(vectorized=False)
    clear_grid_cache()
    vec_first = _run_counted(vectorized=True)
    vec_second = _run_counted(vectorized=True)

    assert plane_counts["grid_sample"] == 62
    assert vec_first["grid_sample"] == 18
    assert plane_counts["interpolate"] >= 150
    # Fully batched 8-channel feature double-resize + 4-channel flow + batched warps <= 46 calls.
    assert vec_first["interpolate"] <= 46
    assert vec_first["full"] == 0
    assert vec_second["full"] == 0
    # Cached (H, W, device, dtype) base sampling grid eliminates linspace on repeat calls.
    assert (64, 64, "cpu", torch.float32) in ifnet_mod._BASE_GRID_CACHE
    assert vec_first["linspace"] == 2
    assert vec_second["linspace"] == 0


def test_vectorized_selection_env_switch_memory_threshold_and_defaults():
    """Selection respects LOCALSR_RIFE_VECTORIZED=0/1/auto, memory threshold, and device defaults."""
    from localsr.video_models.rife.ifnet import (
        RIFE_VECTORIZED_CPU_DEFAULT,
        RIFE_VECTORIZED_CUDA_DEFAULT,
        RIFE_VECTORIZED_ENV,
        RIFE_VECTORIZED_MEMORY_SAFETY_FACTOR,
        RIFE_VECTORIZED_MIN_FREE_BYTES,
        RIFE_VECTORIZED_MPS_DEFAULT,
        required_free_bytes_for_vectorized,
        should_vectorize_rife,
    )

    assert RIFE_VECTORIZED_ENV == "LOCALSR_RIFE_VECTORIZED"
    assert RIFE_VECTORIZED_CUDA_DEFAULT is True
    assert RIFE_VECTORIZED_MPS_DEFAULT is True
    assert RIFE_VECTORIZED_CPU_DEFAULT is True
    assert RIFE_VECTORIZED_MIN_FREE_BYTES > 0
    assert RIFE_VECTORIZED_MEMORY_SAFETY_FACTOR >= 2.0

    req_720p = required_free_bytes_for_vectorized(768, 1280, torch.float32)
    req_4k = required_free_bytes_for_vectorized(2176, 3840, torch.float32)
    req_5k = required_free_bytes_for_vectorized(4320, 5760, torch.float32)
    assert req_720p >= RIFE_VECTORIZED_MIN_FREE_BYTES
    assert req_5k > req_4k > req_720p

    # Explicit env overrides win regardless of device or memory.
    assert should_vectorize_rife(
        "cuda:0", 768, 1280, free_bytes=10 * 1024**3, env={RIFE_VECTORIZED_ENV: "0"}
    ) == (False, "disabled_by_env")
    assert should_vectorize_rife(
        "cpu", 4320, 5760, free_bytes=1, env={RIFE_VECTORIZED_ENV: "1"}
    ) == (True, "forced_by_env")
    with pytest.raises(ValueError, match=RIFE_VECTORIZED_ENV):
        should_vectorize_rife("cpu", 768, 1280, env={RIFE_VECTORIZED_ENV: "bogus"})

    # CUDA/ROCm defaults to vectorized behind the memory gate (per-plane when VRAM is short).
    assert should_vectorize_rife("cuda:0", 768, 1280, free_bytes=20 * 1024**3, env={}) == (
        True,
        "memory_threshold_met",
    )
    assert should_vectorize_rife("cuda:0", 768, 1280, free_bytes=req_720p - 1, env={}) == (
        False,
        "insufficient_free_memory",
    )
    assert should_vectorize_rife(
        "cuda:0", 768, 1280, free_bytes=20 * 1024**3, env={}, cuda_default=False
    ) == (False, "cuda_default_per_plane")
    # Explicit auto on CUDA uses memory threshold even if cuda_default=False.
    assert should_vectorize_rife(
        "cuda:0",
        768,
        1280,
        free_bytes=req_720p,
        env={RIFE_VECTORIZED_ENV: "auto"},
        cuda_default=False,
    ) == (True, "memory_threshold_met")
    assert should_vectorize_rife(
        "cuda:0",
        768,
        1280,
        free_bytes=req_720p - 1,
        env={RIFE_VECTORIZED_ENV: "auto"},
        cuda_default=False,
    ) == (False, "insufficient_free_memory")

    # Short memory forces per-plane on CPU and MPS.
    assert should_vectorize_rife(
        "mps", 1088, 1920, free_bytes=req_720p // 2, env={RIFE_VECTORIZED_ENV: "auto"}
    ) == (False, "insufficient_free_memory")
    assert should_vectorize_rife(
        "cpu", 4320, 5760, free_bytes=req_5k - 1, env={RIFE_VECTORIZED_ENV: "auto"}
    ) == (False, "insufficient_free_memory")
    assert should_vectorize_rife(
        "cpu", 768, 1280, free_bytes=req_720p + 1024, env={RIFE_VECTORIZED_ENV: "auto"}
    ) == (True, "memory_threshold_met")


def test_compile_ifnet_regional_compiles_head_and_blocks_leaving_grid_sample_eager():
    """Regional RIFE compile wraps Head + block0..block4.low only, keeping grid_sample eager."""
    from localsr.video_models.rife.ifnet import IFNet, compile_ifnet_regional

    torch.manual_seed(178)
    model = IFNet().eval()
    img0 = torch.rand(1, 3, 64, 64)
    img1 = torch.rand(1, 3, 64, 64)
    scales = [16.0, 8.0, 4.0, 2.0, 1.0]

    with torch.inference_mode():
        ref = model(img0, img1, 0.5, scales, vectorized=True)

    wrapped_targets: list[str] = []
    invoked = 0

    def fake_compile(target, *, mode="default", dynamic=False):
        assert mode == "default"
        assert dynamic is False
        wrapped_targets.append(getattr(target, "__qualname__", type(target).__name__))

        def wrapper(*args, **kwargs):
            nonlocal invoked
            invoked += 1
            return target(*args, **kwargs)

        wrapper._orig_mod = target
        return wrapper

    count = compile_ifnet_regional(model, mode="default", compile_fn=fake_compile)
    assert count == 6
    assert len(wrapped_targets) == 6
    # Outer IFNet.forward and _sampler/warp stay untouched (eager).
    assert not hasattr(model, "_orig_mod")

    with torch.inference_mode():
        out = model(img0, img1, 0.5, scales, vectorized=True)
    # 2 Head.encode calls (f0, f1) + 5 IFBlock.low calls = 7 compiled region calls.
    assert invoked == 7
    torch.testing.assert_close(out, ref, atol=1e-5, rtol=0)


def test_cuda_kit_rife_vectorize_cells_and_applied_checks():
    """l4.yaml and rtxpro6000.yaml include rife-vectorize 720p/1080p cells with applied checks."""
    from scripts.cuda_kit.engines import VariantNotAppliedError, verify_variant_applied
    from scripts.cuda_kit.plan import Case, Trial, load_manifest

    for manifest_name in ("l4", "rtxpro6000"):
        manifest = load_manifest(ROOT / f"scripts/cuda_kit/manifests/{manifest_name}.yaml")
        by_name = {case.name: case for case in manifest.cases}
        assert "rife-vectorize-720p" in by_name
        assert "rife-vectorize-1080p" in by_name

        c720 = by_name["rife-vectorize-720p"]
        assert c720.shape == (1280, 720, 33)
        t720 = {t.name: t.options for t in c720.trials}
        assert t720["baseline"]["vectorized"] is False
        assert t720["vectorized-eager"]["vectorized"] is True
        assert t720["vectorized-regional-cold"] == {
            "vectorized": True,
            "compile": "regional",
            "compile_cache": "cold",
        }
        assert t720["vectorized-regional-warm"] == {
            "vectorized": True,
            "compile": "regional",
            "compile_cache": "warm",
        }

        c1080 = by_name["rife-vectorize-1080p"]
        assert c1080.shape[:2] == (1920, 1080)
        t1080 = {t.name: t.options for t in c1080.trials}
        assert t1080["baseline"]["vectorized"] is False
        assert t1080["vectorized-eager"]["vectorized"] is True
        assert t1080["vectorized-regional-cold"]["compile"] == "regional"
        assert t1080["vectorized-regional-warm"]["compile"] == "regional"

        if manifest_name == "rtxpro6000":
            assert manifest.minutes <= 90

    case = Case(
        "rife-vectorize-720p",
        "rife",
        "rife_4_26",
        (1280, 720, 33),
        90,
        2,
        6,
        45,
        0.06274509803921569,
        (
            Trial("baseline", {"vectorized": False}),
            Trial("vectorized-eager", {"vectorized": True}),
        ),
        0,
    )
    with pytest.raises(VariantNotAppliedError, match="vectorized=True"):
        verify_variant_applied(case, case.trials[1], {"vectorized": False}, {}, {})
    ok = verify_variant_applied(
        case, case.trials[1], {"vectorized": False}, {"vectorized_applied": True}, {}
    )
    assert ok["effective"] is True


def test_synthesizer_selects_per_plane_when_memory_is_short(tmp_path, monkeypatch):
    """RifeSynthesizer selects per-plane per job when free memory is below threshold."""
    from localsr.video_models.rife import ifnet as ifnet_mod
    from localsr.video_models.rife.engine import RifeSynthesizer
    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(179)
    ckpt = tmp_path / "flownet.pkl"
    torch.save({f"module.{k}": v for k, v in IFNet().state_dict().items()}, ckpt)

    monkeypatch.delenv("LOCALSR_RIFE_VECTORIZED", raising=False)
    monkeypatch.delenv("LOCALSR_RIFE_BATCHED_IFNET", raising=False)
    monkeypatch.setattr(ifnet_mod, "_query_free_memory_bytes", lambda _device: 64 * 1024**2)

    synth = RifeSynthesizer(ckpt, "cpu")
    a = np.zeros((64, 64, 3), dtype=np.uint8)
    b = np.full((64, 64, 3), 255, dtype=np.uint8)
    synth.synthesize(a, b, [0.5])
    assert synth._vectorized is False
    assert synth.model.vectorized is False

    # With ample memory, a new synthesizer picks vectorized on CPU.
    monkeypatch.setattr(ifnet_mod, "_query_free_memory_bytes", lambda _device: 16 * 1024**3)
    synth2 = RifeSynthesizer(ckpt, "cpu")
    synth2.synthesize(a, b, [0.5])
    assert synth2._vectorized is True
    assert synth2.model.vectorized is True
    assert os.environ.get("LOCALSR_RIFE_VECTORIZED") is None
