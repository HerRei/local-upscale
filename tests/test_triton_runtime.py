from __future__ import annotations

import importlib
from pathlib import Path

import torch

import localsr
from localsr.core import triton_kernels, triton_runtime


def test_triton_capability_probe_matrix(tmp_path: Path):
    assert Path(localsr.__file__).resolve().is_relative_to(Path(__file__).parents[1] / "src")

    # Master off switch wins over everything.
    cap = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="rocm",
        rocm_arch="gfx1200",
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
        env={"LOCALSR_DISABLE_TRITON": "1"},
        platform="linux",
    )
    assert not cap.usable
    assert cap.reason == "disabled_by_env"

    # Non-CUDA/ROCm devices are rejected.
    for dev in ("cpu", "mps"):
        cap = triton_runtime.probe_triton_capability(
            device_type=dev, triton_version="3.7.1", compiler="/usr/bin/cc", env={}
        )
        assert not cap.usable
        assert cap.reason == "unsupported_device"

    # Missing Triton (e.g. Windows or excluded bundle) falls back cleanly.
    cap = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="cuda",
        cuda_capability=(8, 9),
        triton_version=None,
        compiler="/usr/bin/cc",
        env={},
        platform="win32",
    )
    assert not cap.usable
    assert cap.reason == "triton_not_installed"

    # ROCm gfx906 (Radeon VII) is excluded; gfx1200 (RX 9060 XT) is accepted.
    cap_vii = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="rocm",
        rocm_arch="gfx906:sramecc+:xnack-",
        triton_version="3.7.1",
        compiler="/usr/bin/cc",
        env={},
        platform="linux",
    )
    assert not cap_vii.usable
    assert cap_vii.reason == "unsupported_rocm_arch"
    assert cap_vii.arch == "gfx906"

    cap_9060 = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="rocm",
        rocm_arch="gfx1200",
        triton_version="3.7.1",
        compiler="/usr/bin/cc",
        env={},
        platform="linux",
    )
    assert cap_9060.usable
    assert cap_9060.reason == "ok"
    assert cap_9060.arch == "gfx1200"

    # CUDA Pascal (sm_60) is excluded; Ampere+ requires a C compiler or pre-populated cache.
    cap_pascal = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="cuda",
        cuda_capability=(6, 0),
        triton_version="3.7.1",
        compiler="/usr/bin/gcc",
        env={},
        platform="linux",
    )
    assert not cap_pascal.usable
    assert cap_pascal.reason == "unsupported_cuda_arch"

    cap_nocc = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="cuda",
        cuda_capability=(8, 6),
        triton_version="3.7.1",
        compiler=None,
        precompiled_cache=None,
        env={},
        platform="linux",
    )
    assert not cap_nocc.usable
    assert cap_nocc.reason == "no_c_compiler"

    cap_prepop = triton_runtime.probe_triton_capability(
        device_type="cuda",
        backend="cuda",
        cuda_capability=(8, 6),
        triton_version="3.7.1",
        compiler=None,
        precompiled_cache=str(tmp_path),
        env={},
        platform="linux",
    )
    assert cap_prepop.usable
    assert cap_prepop.reason == "ok"


def test_triton_persistent_cache_configuration(tmp_path: Path):
    env: dict[str, str] = {"XDG_CACHE_HOME": str(tmp_path)}
    updates = triton_runtime.configure_triton_cache(
        env=env,
        platform="linux",
        triton_version="3.7.1",
        arch="gfx1200",
        driver_version="rocm7.2",
    )
    assert "TRITON_CACHE_DIR" in updates
    assert "TORCHINDUCTOR_CACHE_DIR" in updates
    assert updates["TORCHINDUCTOR_FX_GRAPH_CACHE"] == "1"
    assert updates["TORCHINDUCTOR_AUTOGRAD_CACHE"] == "1"
    assert "tr3.7.1-drvrocm7.2-gfx1200" in updates["TRITON_CACHE_DIR"]
    assert env["TRITON_CACHE_DIR"].startswith(str(tmp_path))

    # User-supplied cache directories are never overwritten.
    custom_env = {
        "XDG_CACHE_HOME": str(tmp_path),
        "TRITON_CACHE_DIR": "/custom/triton",
    }
    updates2 = triton_runtime.configure_triton_cache(
        env=custom_env,
        platform="linux",
        triton_version="3.7.1",
        arch="gfx1200",
        driver_version="rocm7.2",
    )
    assert "TRITON_CACHE_DIR" not in updates2
    assert custom_env["TRITON_CACHE_DIR"] == "/custom/triton"
    assert "TORCHINDUCTOR_CACHE_DIR" in updates2

    # Disabled env or non-Linux (without explicit root override) sets nothing.
    assert (
        triton_runtime.configure_triton_cache(
            env={"LOCALSR_DISABLE_TRITON": "1"},
            platform="linux",
            triton_version="3.7.1",
            arch="gfx1200",
        )
        == {}
    )
    assert (
        triton_runtime.configure_triton_cache(
            env={},
            platform="darwin",
            triton_version="3.7.1",
            arch="mps",
        )
        == {}
    )


def test_triton_kernels_safe_cpu_fallback(monkeypatch):
    monkeypatch.setenv("LOCALSR_ENABLE_TRITON_KERNELS", "1")
    x4 = torch.randn(1, 32, 8, 8)
    g = torch.ones(32, 1, 1)
    assert triton_kernels.triton_rms_silu(x4, g, 32**0.5) is None
    w = torch.ones(32)
    b = torch.zeros(32)
    assert triton_kernels.triton_group_silu(x4, w, b, 8, 1e-6) is None
    x2 = torch.randn(2, 16, 64)
    assert triton_kernels.triton_rmsnorm_lastdim(x2, torch.ones(64)) is None


def test_worker_cli_configures_triton_cache():
    cli_src = (Path(__file__).parents[1] / "src/localsr/worker/cli.py").read_text(encoding="utf-8")
    assert "configure_triton_cache" in cli_src


def test_frozen_cuda_external_runtime_requires_explicit_matching_wheel(monkeypatch, tmp_path):
    import sys

    from localsr.core import triton_runtime

    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(triton_runtime, "_installed_torch_version", lambda: "2.15.0+cu132")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setenv("TORCHINDUCTOR_COMPILE_THREADS", "1")
    monkeypatch.delenv("LOCALSR_TRITON_RUNTIME_DIR", raising=False)
    assert not triton_runtime.configure_external_triton_runtime()
    monkeypatch.setenv("LOCALSR_TRITON_RUNTIME_DIR", str(tmp_path))
    (tmp_path / "triton").mkdir()
    (tmp_path / "triton" / "__init__.py").write_text("", encoding="utf-8")
    assert not triton_runtime.configure_external_triton_runtime()
    assert str(tmp_path) not in sys.path

    metadata = tmp_path / "triton-3.9.0.dist-info"
    metadata.mkdir()
    (metadata / "METADATA").write_text("Name: triton\nVersion: 3.9.0\n", encoding="utf-8")
    # importlib.metadata caches a folder's listing by its modification time, and Windows file
    # times move in ~16 ms steps: without this the listing from the call above can come back.
    importlib.invalidate_caches()
    assert triton_runtime.configure_external_triton_runtime()
    assert sys.path[-1] == str(tmp_path)
