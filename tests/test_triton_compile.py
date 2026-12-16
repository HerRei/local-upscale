"""Tests for the unified Linux CUDA/ROCm Triton capability probe, caching, and safe compile."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import torch
from torch import nn

from localsr.core.cuda_policy import cuda_policy
from localsr.core.triton_runtime import (
    DISABLE_COMPILE_ENV,
    ENABLE_COMPILE_ENV,
    TritonCapability,
    cache_fingerprint,
    configure_triton_cache,
    probe_triton_for_device,
    safe_compile_module,
)


def _fake_torch(*, hip: str | None = None, cc: tuple[int, int] = (8, 9), gfx: str = "gfx1200"):
    props = SimpleNamespace(gcnArchName=gfx, major=cc[0], minor=cc[1])
    cuda = SimpleNamespace(
        is_available=lambda: True,
        current_device=lambda: 0,
        get_device_capability=lambda _idx=0: cc,
        get_device_properties=lambda _idx=0: props,
    )
    return SimpleNamespace(
        __version__="2.13.0+cu130" if hip is None else "2.13.0+rocm7.2",
        version=SimpleNamespace(hip=hip, cuda="13.0" if hip is None else None),
        cuda=cuda,
    )


def test_turing_and_older_cuda_policy_disables_triton_compile_floor():
    """Triton 3.3+ (PyTorch 2.13 ships Triton 3.7) requires NVIDIA sm_80+."""
    for cc in ((6, 0), (6, 1), (7, 0), (7, 5)):
        policy = cuda_policy(cc)
        assert policy.triton_supported is False
        assert policy.compilation(triton=True) == ("eager",)
    for cc in ((8, 0), (8, 6), (8, 9), (9, 0), (10, 0), (12, 0)):
        policy = cuda_policy(cc)
        assert policy.triton_supported is True
        assert "default" in policy.compilation(triton=True)
        assert "regional" in policy.compilation(triton=True)
        assert policy.compilation(triton=False) == ("eager",)


def test_probe_enforces_arch_compiler_triton_and_env_switches():
    fake_l4 = _fake_torch(hip=None, cc=(8, 9))
    ok = probe_triton_for_device(
        "cuda",
        env={},
        platform="linux",
        torch_module=fake_l4,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert ok.usable is True
    assert ok.arch == "sm_89"
    assert ok.backend == "cuda"

    # Env var off switches disable compile even on an eligible GPU.
    off_disable = probe_triton_for_device(
        "cuda",
        env={DISABLE_COMPILE_ENV: "1"},
        platform="linux",
        torch_module=fake_l4,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert off_disable.usable is False
    assert "disabled" in off_disable.reason

    off_flag = probe_triton_for_device(
        "cuda",
        env={ENABLE_COMPILE_ENV: "0"},
        platform="linux",
        torch_module=fake_l4,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert off_flag.usable is False

    # Missing C compiler disables Triton (launcher stub cannot be built).
    no_cc = probe_triton_for_device(
        "cuda",
        env={},
        platform="linux",
        torch_module=fake_l4,
        triton_version="3.7.1",
        compiler=None,
    )
    assert no_cc.usable is False
    assert "compiler" in no_cc.reason

    # Windows without Triton falls back cleanly to eager.
    win_no_triton = probe_triton_for_device(
        "cuda",
        env={},
        platform="win32",
        torch_module=fake_l4,
        triton_version=None,
        compiler=None,
    )
    assert win_no_triton.usable is False

    # Turing sm_75 and Pascal sm_60 are below Triton 3.3+'s sm_80 floor.
    for cc in ((6, 0), (7, 5)):
        old_gpu = probe_triton_for_device(
            "cuda",
            env={},
            platform="linux",
            torch_module=_fake_torch(hip=None, cc=cc),
            triton_version="3.7.1",
            compiler="/usr/bin/gcc",
        )
        assert old_gpu.usable is False
        assert old_gpu.arch == f"sm_{cc[0]}{cc[1]}"
        assert old_gpu.reason == "unsupported_cuda_arch"

    # ROCm: gfx1200 eligible, gfx906 explicitly rejected.
    rocm_9060 = probe_triton_for_device(
        "cuda",
        env={},
        platform="linux",
        torch_module=_fake_torch(hip="7.2", gfx="gfx1200"),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert rocm_9060.usable is True
    assert rocm_9060.backend == "rocm"
    assert rocm_9060.arch == "gfx1200"

    rocm_vii = probe_triton_for_device(
        "cuda",
        env={},
        platform="linux",
        torch_module=_fake_torch(hip="7.2", gfx="gfx906:sramecc+:xnack-"),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert rocm_vii.usable is False
    assert rocm_vii.arch == "gfx906"
    assert rocm_vii.reason == "unsupported_rocm_arch"


def test_configure_compile_caches_keys_by_runtime_and_preserves_user_env(tmp_path):
    k1 = cache_fingerprint(
        torch_version="2.13.0+cu130",
        triton_version="3.7.1",
        driver_version="570.12",
        arch="sm_89",
    )
    k2 = cache_fingerprint(
        torch_version="2.13.0+cu130",
        triton_version="3.7.1",
        driver_version="570.12",
        arch="sm_120",
    )
    assert k1 != k2

    env: dict[str, str] = {"TRITON_CACHE_DIR": "/custom/triton"}
    applied = configure_triton_cache(
        env=env,
        torch_version="2.13.0+cu130",
        triton_version="3.7.1",
        driver_version="570.12",
        arch="sm_89",
        cache_root=tmp_path,
        mkdir=True,
    )
    assert applied["TORCHINDUCTOR_FX_GRAPH_CACHE"] == "1"
    assert env["TORCHINDUCTOR_CACHE_DIR"].startswith(str(tmp_path / k1))
    assert "TRITON_CACHE_DIR" not in applied
    assert env["TRITON_CACHE_DIR"] == "/custom/triton"


@pytest.mark.parametrize(
    "error",
    [
        AssertionError("Guard failed on the same frame it was created"),
        TypeError("Multiple dispatch failed for 'torch._ops.aten.convolution.default'"),
        RuntimeError("Inductor/Triton backend failed on gfx906"),
    ],
)
def test_safe_compile_catches_failure_falls_back_to_eager_and_caches_verdict(tmp_path, error):
    """Forced compile failures must never fail a user job and must cache the skip verdict."""
    model = nn.Sequential(nn.Linear(8, 8), nn.SiLU()).eval()
    sample = torch.ones(2, 8)
    expected = model(sample).detach().clone()
    cap = TritonCapability(
        usable=True,
        reason="ok",
        backend="rocm",
        arch="gfx1200",
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    attempts = 0

    def failing_compile(mod, **_kwargs):
        nonlocal attempts
        attempts += 1

        def broken(_x):
            raise error

        return broken

    first = safe_compile_module(
        model,
        lambda fn: fn(sample),
        model_key="seedvr2_3b_q4_dit",
        device_key="rocm-gfx1200",
        cache_root=tmp_path,
        capability=cap,
        compile_fn=failing_compile,
        torch_version="2.13.0+rocm7.2",
        driver_version="6.12",
    )
    assert first.compiled is False
    assert first.status == "fallback_error"
    assert first.cached is False
    assert first.module is model
    assert torch.equal(first.module(sample), expected)
    assert attempts == 1

    # Second call for the same (model, device, torch, triton, driver) reads the cached verdict
    # and skips re-attempting compile.
    second = safe_compile_module(
        model,
        lambda fn: fn(sample),
        model_key="seedvr2_3b_q4_dit",
        device_key="rocm-gfx1200",
        cache_root=tmp_path,
        capability=cap,
        compile_fn=failing_compile,
        torch_version="2.13.0+rocm7.2",
        driver_version="6.12",
    )
    assert second.compiled is False
    assert second.status == "cached_skip"
    assert second.cached is True
    assert second.module is model
    assert attempts == 1

    # A new torch version invalidates the cached failure and retries.
    verdict_files = list((tmp_path / "verdicts").glob("*.json"))
    assert len(verdict_files) == 1
    assert json.loads(verdict_files[0].read_text(encoding="utf-8"))["status"] == "failed"

    third = safe_compile_module(
        model,
        lambda fn: fn(sample),
        model_key="seedvr2_3b_q4_dit",
        device_key="rocm-gfx1200",
        cache_root=tmp_path,
        capability=cap,
        compile_fn=lambda mod, **_kw: mod,
        torch_version="2.14.0+rocm7.3",
        driver_version="6.12",
    )
    assert third.compiled is True
    assert third.status == "compiled"


def test_safe_compile_regional_blocks_restores_eager_on_failure(tmp_path):
    """Regional per-block compile must restore original eager blocks if trial forward fails."""

    class _TinyDiT(nn.Module):
        def __init__(self):
            super().__init__()
            self.blocks = nn.ModuleList([nn.Linear(8, 8) for _ in range(3)])

        def forward(self, x):
            for blk in self.blocks:
                x = blk(x)
            return x

    model = _TinyDiT().eval()
    original_blocks = list(model.blocks)
    sample = torch.ones(2, 8)
    expected = model(sample).detach().clone()
    cap = TritonCapability(
        usable=True,
        reason="ok",
        backend="cuda",
        arch="sm_89",
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )

    def fail_on_call(_blk, **_kwargs):
        class _Boom(nn.Module):
            def forward(self, _x):
                raise AssertionError("Guard failed on GGUF buffer")

        return _Boom()

    outcome = safe_compile_module(
        model,
        lambda m: m(sample),
        model_key="seedvr2_3b_q4_dit",
        device_key="cuda-sm89",
        cache_root=tmp_path,
        capability=cap,
        mode="regional",
        regional_blocks=model.blocks,
        compile_fn=fail_on_call,
        torch_version="2.13.0+cu130",
    )
    assert outcome.compiled is False
    assert outcome.status == "fallback_error"
    assert list(model.blocks) == original_blocks
    assert torch.equal(model(sample), expected)


def test_safe_compile_known_unsupported_returns_unsupported_without_compiling(tmp_path):
    model = nn.Linear(4, 4).eval()
    called = False

    def should_not_run(mod, **_kw):
        nonlocal called
        called = True
        return mod

    outcome = safe_compile_module(
        model,
        lambda m: m(torch.ones(1, 4)),
        model_key="seedvr2_3b_q4_dit",
        device_key="cuda-sm89",
        cache_root=tmp_path,
        compile_fn=should_not_run,
        known_unsupported_reason="Dynamo guard failure on GGUF quantized buffers",
    )
    assert outcome.compiled is False
    assert outcome.status == "unsupported"
    assert "GGUF" in outcome.reason
    assert called is False


def test_seedvr2_vendor_does_not_check_dit_truthiness_on_optimized_module():
    """generation_phases.py and model_configuration.py must use 'is not None' on runner.dit."""
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    phases = (root / "src/localsr/video_models/seedvr2/vendor/core/generation_phases.py").read_text(
        encoding="utf-8"
    )
    config = (
        root / "src/localsr/video_models/seedvr2/vendor/core/model_configuration.py"
    ).read_text(encoding="utf-8")
    assert "if runner.dit and next(runner.dit.parameters())" not in phases
    assert "if hasattr(runner, 'dit') and runner.dit:" not in config


def test_inductor_cache_root_lives_in_app_cache_folder_never_user_home(tmp_path):
    """Inductor and Triton cache roots live under LocalSR's app cache dir on Linux/Windows."""
    from localsr.core.triton_runtime import default_triton_cache_root

    linux_root = default_triton_cache_root(
        env={"XDG_CACHE_HOME": str(tmp_path / "xdg")},
        platform="linux",
    )
    assert linux_root == tmp_path / "xdg" / "LocalSR" / "triton-cache"

    win_root = default_triton_cache_root(
        env={"LOCALAPPDATA": str(tmp_path / "localappdata")},
        platform="win32",
    )
    assert win_root == tmp_path / "localappdata" / "LocalSR" / "triton-cache"

    assert default_triton_cache_root(env={}, platform="darwin") is None


def test_torch_compile_supported_for_device_blocks_gfx906_and_pre_ampere():
    """Single device-support helper rejects gfx906, Turing/Pascal, and non-NVIDIA when requested."""
    from localsr.core.triton_runtime import torch_compile_supported_for_device

    ok_l4, reason_l4, _ = torch_compile_supported_for_device(
        "cuda:0",
        env={},
        torch_module=_fake_torch(hip=None, cc=(8, 9)),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
        require_nvidia_cuda=True,
    )
    assert ok_l4 is True
    assert reason_l4 == "ok"

    ok_t4, reason_t4, _ = torch_compile_supported_for_device(
        "cuda:0",
        env={},
        torch_module=_fake_torch(hip=None, cc=(7, 5)),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
        require_nvidia_cuda=True,
    )
    assert ok_t4 is False
    assert reason_t4 == "unsupported_cuda_arch"

    ok_vii, reason_vii, _ = torch_compile_supported_for_device(
        "cuda:0",
        env={},
        torch_module=_fake_torch(hip="7.2", gfx="gfx906:sramecc+:xnack-"),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert ok_vii is False
    assert reason_vii == "unsupported_rocm_arch"

    ok_rocm_nvidia_only, reason_rocm, _ = torch_compile_supported_for_device(
        "cuda:0",
        env={},
        torch_module=_fake_torch(hip="7.2", gfx="gfx1200"),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
        require_nvidia_cuda=True,
    )
    assert ok_rocm_nvidia_only is False
    assert "rocm" in reason_rocm


def test_kandinsky_imagesr_per_job_compile_threshold_and_default_off():
    """ImageSR compile stays off by default and gates on cold vs warm tile count under auto."""
    from localsr.image_models.kandinsky_sr.engine import (
        KANDINSKY_IMAGESR_COMPILE_MIN_TILES_COLD,
        KANDINSKY_IMAGESR_COMPILE_MIN_TILES_WARM,
        KANDINSKY_IMAGESR_CUDA_COMPILE_DEFAULT,
        should_compile_kandinsky_imagesr,
    )

    assert KANDINSKY_IMAGESR_CUDA_COMPILE_DEFAULT is False
    assert KANDINSKY_IMAGESR_COMPILE_MIN_TILES_COLD > KANDINSKY_IMAGESR_COMPILE_MIN_TILES_WARM >= 1

    # Default off even on a large multi-tile photo until measurements confirm.
    mode, reason = should_compile_kandinsky_imagesr(64, cache_warm=True, env={})
    assert mode is None
    assert reason == "default_off"

    # Under auto (or when default_enabled is flipped True), cold vs warm thresholds apply.
    mode_small_cold, _ = should_compile_kandinsky_imagesr(
        KANDINSKY_IMAGESR_COMPILE_MIN_TILES_COLD - 1,
        cache_warm=False,
        env={"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "auto"},
    )
    assert mode_small_cold is None

    mode_big_cold, _ = should_compile_kandinsky_imagesr(
        KANDINSKY_IMAGESR_COMPILE_MIN_TILES_COLD,
        cache_warm=False,
        env={"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "auto"},
    )
    assert mode_big_cold == "regional"

    mode_warm, _ = should_compile_kandinsky_imagesr(
        KANDINSKY_IMAGESR_COMPILE_MIN_TILES_WARM,
        cache_warm=True,
        env={"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "auto"},
    )
    assert mode_warm == "regional"

    # Explicit off-switch wins even when default_enabled=True.
    mode_off, _ = should_compile_kandinsky_imagesr(
        64,
        cache_warm=True,
        env={"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "0"},
        default_enabled=True,
    )
    assert mode_off is None


def test_rife_per_job_compile_threshold_and_variable_shape_fallback():
    """RIFE compile stays off by default, gates on frame count, and falls back on variable sizes."""
    import numpy as np

    from localsr.video_models.rife.engine import (
        RIFE_COMPILE_MIN_FRAMES_COLD,
        RIFE_COMPILE_MIN_FRAMES_WARM,
        RIFE_CUDA_COMPILE_DEFAULT,
        RifeSynthesizer,
        should_compile_rife,
    )

    assert RIFE_CUDA_COMPILE_DEFAULT is False
    assert RIFE_COMPILE_MIN_FRAMES_COLD > RIFE_COMPILE_MIN_FRAMES_WARM >= 1

    mode, reason = should_compile_rife(100000, cache_warm=True, env={})
    assert mode is None
    assert reason == "default_off"

    assert (
        should_compile_rife(
            RIFE_COMPILE_MIN_FRAMES_COLD - 1,
            cache_warm=False,
            env={"LOCALSR_RIFE_COMPILE": "auto"},
        )[0]
        is None
    )
    assert (
        should_compile_rife(
            RIFE_COMPILE_MIN_FRAMES_COLD,
            cache_warm=False,
            env={"LOCALSR_RIFE_COMPILE": "auto"},
        )[0]
        == "reduce-overhead"
    )
    assert (
        should_compile_rife(
            RIFE_COMPILE_MIN_FRAMES_WARM,
            cache_warm=True,
            env={"LOCALSR_RIFE_COMPILE": "auto"},
        )[0]
        == "reduce-overhead"
    )

    # Variable-size frames must fall back cleanly from static-shape compiled model to eager.
    class _StubIFNet(nn.Module):
        def __init__(self):
            super().__init__()
            self.calls = 0

        def encode(self, x):
            return x

        def forward(self, img0, img1, step, _scales, _f0, _f1):
            self.calls += 1
            return img0 * (1.0 - step) + img1 * step

    eager = _StubIFNet()
    compiled_calls = 0

    def fake_compiled(img0, img1, step, scales, f0, f1):
        nonlocal compiled_calls
        compiled_calls += 1
        return img0 * (1.0 - step) + img1 * step

    synth = object.__new__(RifeSynthesizer)
    synth.status_callback = None
    synth.note_callback = None
    synth.memory_relief = None
    synth._relieve_each_pair = False
    synth.device = torch.device("cpu")
    synth.half = False
    synth.model = eager
    synth._compiled_model = fake_compiled
    synth._compiled_signature = (64, 64, False, 1.0)
    synth._compile_attempted = True
    synth._compile_disabled = False
    synth._expected_frames = 20000
    synth._compile_cache_root = None
    synth._compile_env = None
    synth._shape_fallback_logged = False

    frame_a = np.full((64, 64, 3), 100, dtype=np.uint8)
    frame_b = np.full((64, 64, 3), 200, dtype=np.uint8)
    out_match = synth.synthesize(frame_a, frame_b, [0.5])
    assert len(out_match) == 1
    assert compiled_calls == 1
    assert eager.calls == 0

    # Different resolution -> must NOT invoke the static-shape compiled runner; runs eager.
    var_a = np.full((128, 64, 3), 100, dtype=np.uint8)
    var_b = np.full((128, 64, 3), 200, dtype=np.uint8)
    out_var = synth.synthesize(var_a, var_b, [0.5])
    assert len(out_var) == 1 and out_var[0].shape == (128, 64, 3)
    assert compiled_calls == 1
    assert eager.calls == 1

    # Runtime error in compiled runner (e.g. CUDA graph replay failure) -> disables and retries eager.
    def broken_compiled(*_args):
        raise RuntimeError("CUDA graph replay shape mismatch")

    synth._compiled_model = broken_compiled
    out_recover = synth.synthesize(frame_a, frame_b, [0.5])
    assert len(out_recover) == 1
    assert synth._compiled_model is None
    assert eager.calls == 2
