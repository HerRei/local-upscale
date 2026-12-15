"""Tests for the Linux CUDA/ROCm Triton compile capability probe, caching, and safe fallback."""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
import torch
from torch import nn

from localsr.core.cuda_policy import cuda_policy
from localsr.core.triton_compile import (
    DISABLE_COMPILE_ENV,
    ENABLE_COMPILE_ENV,
    TritonCapability,
    compile_cache_key,
    configure_compile_caches,
    probe_triton_capability,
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
    ok = probe_triton_capability(
        "cuda",
        env={},
        platform_name="linux",
        torch_module=fake_l4,
        triton_importable=True,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert ok.eligible is True
    assert ok.arch == "sm_89"
    assert ok.backend == "cuda"

    # Env var off switches disable compile even on an eligible GPU.
    off_disable = probe_triton_capability(
        "cuda",
        env={DISABLE_COMPILE_ENV: "1"},
        platform_name="linux",
        torch_module=fake_l4,
        triton_importable=True,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert off_disable.eligible is False
    assert "disabled" in off_disable.reason

    off_flag = probe_triton_capability(
        "cuda",
        env={ENABLE_COMPILE_ENV: "0"},
        platform_name="linux",
        torch_module=fake_l4,
        triton_importable=True,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert off_flag.eligible is False

    # Missing C compiler disables Triton (launcher stub cannot be built).
    no_cc = probe_triton_capability(
        "cuda",
        env={},
        platform_name="linux",
        torch_module=fake_l4,
        triton_importable=True,
        triton_version="3.7.1",
        compiler=None,
    )
    assert no_cc.eligible is False
    assert "compiler" in no_cc.reason

    # Windows without Triton falls back cleanly to eager.
    win_no_triton = probe_triton_capability(
        "cuda",
        env={},
        platform_name="win32",
        torch_module=fake_l4,
        triton_importable=False,
        triton_version=None,
        compiler=None,
    )
    assert win_no_triton.eligible is False

    # Turing sm_75 and Pascal sm_60 are below Triton 3.3+'s sm_80 floor.
    for cc in ((6, 0), (7, 5)):
        old_gpu = probe_triton_capability(
            "cuda",
            env={},
            platform_name="linux",
            torch_module=_fake_torch(hip=None, cc=cc),
            triton_importable=True,
            triton_version="3.7.1",
            compiler="/usr/bin/gcc",
        )
        assert old_gpu.eligible is False
        assert f"sm_{cc[0]}{cc[1]}" in old_gpu.reason

    # ROCm: gfx1200 eligible, gfx906 explicitly rejected.
    rocm_9060 = probe_triton_capability(
        "cuda",
        env={},
        platform_name="linux",
        torch_module=_fake_torch(hip="7.2", gfx="gfx1200"),
        triton_importable=True,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert rocm_9060.eligible is True
    assert rocm_9060.backend == "rocm"
    assert rocm_9060.arch == "gfx1200"

    rocm_vii = probe_triton_capability(
        "cuda",
        env={},
        platform_name="linux",
        torch_module=_fake_torch(hip="7.2", gfx="gfx906:sramecc+:xnack-"),
        triton_importable=True,
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
    )
    assert rocm_vii.eligible is False
    assert "gfx906" in rocm_vii.reason


def test_configure_compile_caches_keys_by_runtime_and_preserves_user_env(tmp_path):
    k1 = compile_cache_key(
        torch_version="2.13.0+cu130",
        triton_version="3.7.1",
        backend="cuda",
        arch="sm_89",
        driver_version="570.12",
    )
    k2 = compile_cache_key(
        torch_version="2.13.0+cu130",
        triton_version="3.7.1",
        backend="cuda",
        arch="sm_120",
        driver_version="570.12",
    )
    assert k1 != k2

    env: dict[str, str] = {"TRITON_CACHE_DIR": "/custom/triton"}
    applied = configure_compile_caches(tmp_path, k1, env=env)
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
        eligible=True,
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
        eligible=True,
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
