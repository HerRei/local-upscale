"""Tests for gfx906 (AMD Radeon VII / Vega 20) MIOpen GEMM workaround."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _make_kfd(tmp_path: Path, nodes: list[tuple[int, int, int | None]]) -> Path:
    """Create a fake /sys/class/kfd topology tree.

    Each tuple is (node_id, gpu_id, gfx_target_version).
    """
    kfd = tmp_path / "kfd"
    topo = kfd / "kfd" / "topology" / "nodes"
    topo.mkdir(parents=True)
    for node_id, gpu_id, target in nodes:
        node_dir = topo / str(node_id)
        node_dir.mkdir()
        (node_dir / "gpu_id").write_text(f"{gpu_id}\n", encoding="utf-8")
        props = [f"cpu_cores_count {0 if gpu_id else 16}"]
        if target is not None:
            props.append(f"gfx_target_version {target}")
        (node_dir / "properties").write_text("\n".join(props) + "\n", encoding="utf-8")
    return kfd


def _fake_torch(*, hip: str | None, devices: list[tuple[str, int, int]]):
    """Minimal torch stand-in matching inference.fp16_backend_key's detection."""

    def get_device_properties(index: int):
        name, major, minor = devices[index]
        return SimpleNamespace(gcnArchName=name, major=major, minor=minor)

    return SimpleNamespace(
        version=SimpleNamespace(hip=hip),
        cuda=SimpleNamespace(
            is_available=lambda: bool(devices),
            device_count=lambda: len(devices),
            current_device=lambda: 0,
            get_device_properties=get_device_properties,
        ),
    )


def test_sets_miopen_env_for_gfx906_before_torch_load(tmp_path):
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, configure_rocm_miopen_env

    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 12345, 90006)])
    env: dict[str, str] = {}
    changed = configure_rocm_miopen_env(
        env=env, kfd_root=kfd, platform="linux", rocm_installed=True
    )
    assert changed is True
    assert env[MIOPEN_GEMM_ENV] == "0"


@pytest.mark.parametrize(
    "label,target",
    [
        ("gfx1200", 120000),
        ("gfx1100", 110000),
        ("gfx1030", 100300),
        ("gfx90a", 90010),
    ],
)
def test_leaves_non_gfx906_rocm_arches_unset_before_torch_load(tmp_path, label, target):
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, configure_rocm_miopen_env

    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 12345, target)])
    env: dict[str, str] = {}
    changed = configure_rocm_miopen_env(
        env=env, kfd_root=kfd, platform="linux", rocm_installed=True
    )
    assert changed is False, label
    assert MIOPEN_GEMM_ENV not in env


def test_respects_visible_devices_on_multi_gpu_host(tmp_path):
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, configure_rocm_miopen_env

    # Node 1: RX 9060 XT (gfx1200), Node 2: Radeon VII (gfx906).
    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 100, 120000), (2, 200, 90006)])

    # Only gfx1200 visible -> unset.
    env_9060 = {"HIP_VISIBLE_DEVICES": "0"}
    assert (
        configure_rocm_miopen_env(env=env_9060, kfd_root=kfd, platform="linux", rocm_installed=True)
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_9060

    # Only gfx906 visible -> set to "0".
    env_vii = {"HIP_VISIBLE_DEVICES": "1"}
    assert (
        configure_rocm_miopen_env(env=env_vii, kfd_root=kfd, platform="linux", rocm_installed=True)
        is True
    )
    assert env_vii[MIOPEN_GEMM_ENV] == "0"

    # Both visible -> do not globally disable GEMM before a gfx906 device is selected.
    env_both: dict[str, str] = {}
    assert (
        configure_rocm_miopen_env(env=env_both, kfd_root=kfd, platform="linux", rocm_installed=True)
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_both

    # Unparseable visibility token (UUID) -> do not guess.
    env_uuid = {"ROCR_VISIBLE_DEVICES": "GPU-0123456789abcdef"}
    assert (
        configure_rocm_miopen_env(env=env_uuid, kfd_root=kfd, platform="linux", rocm_installed=True)
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_uuid


def test_respects_hsa_override_gfx_version(tmp_path):
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, configure_rocm_miopen_env

    kfd = _make_kfd(tmp_path / "a", [(0, 0, None), (1, 100, 90006)])
    env_override_away = {"HSA_OVERRIDE_GFX_VERSION": "10.3.0"}
    assert (
        configure_rocm_miopen_env(
            env=env_override_away, kfd_root=kfd, platform="linux", rocm_installed=True
        )
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_override_away

    kfd_other = _make_kfd(tmp_path / "b", [(0, 0, None), (1, 100, 110000)])
    env_override_to_906 = {"HSA_OVERRIDE_GFX_VERSION": "9.0.6"}
    assert (
        configure_rocm_miopen_env(
            env=env_override_to_906, kfd_root=kfd_other, platform="linux", rocm_installed=True
        )
        is True
    )
    assert env_override_to_906[MIOPEN_GEMM_ENV] == "0"


def test_configure_env_with_loaded_torch_module():
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, configure_rocm_miopen_env

    # Single gfx906 ROCm device -> sets MIOPEN_DEBUG_CONV_GEMM=0.
    env_vii: dict[str, str] = {}
    assert (
        configure_rocm_miopen_env(
            env=env_vii,
            torch_module=_fake_torch(hip="7.2.0", devices=[("gfx906:sramecc+:xnack-", 9, 0)]),
        )
        is True
    )
    assert env_vii[MIOPEN_GEMM_ENV] == "0"

    # Mixed gfx1200 + gfx906 -> stays unset globally.
    env_mixed: dict[str, str] = {}
    assert (
        configure_rocm_miopen_env(
            env=env_mixed,
            torch_module=_fake_torch(hip="7.2.0", devices=[("gfx1200", 12, 0), ("gfx906", 9, 0)]),
        )
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_mixed

    # NVIDIA CUDA -> stays unset.
    env_cuda: dict[str, str] = {}
    assert (
        configure_rocm_miopen_env(
            env=env_cuda,
            torch_module=_fake_torch(hip=None, devices=[("", 8, 9)]),
        )
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_cuda


def test_leaves_cuda_mps_and_non_rocm_unset(tmp_path):
    from localsr.core.rocm_env import (
        MIOPEN_GEMM_ENV,
        configure_rocm_miopen_env,
        configure_rocm_miopen_for_device,
    )

    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 12345, 90006)])
    # Non-ROCm PyTorch build on Linux (e.g. CUDA or CPU build).
    env_cuda_build: dict[str, str] = {}
    assert (
        configure_rocm_miopen_env(
            env=env_cuda_build, kfd_root=kfd, platform="linux", rocm_installed=False
        )
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_cuda_build

    # macOS MPS.
    env_mps: dict[str, str] = {}
    assert (
        configure_rocm_miopen_for_device(
            "mps", None, env=env_mps, torch_module=_fake_torch(hip=None, devices=[])
        )
        is False
    )
    assert MIOPEN_GEMM_ENV not in env_mps

    # NVIDIA CUDA (hip is None).
    env_cuda: dict[str, str] = {}
    fake_cuda = _fake_torch(hip=None, devices=[("", 8, 9)])
    assert (
        configure_rocm_miopen_for_device("cuda", 0, env=env_cuda, torch_module=fake_cuda) is False
    )
    assert MIOPEN_GEMM_ENV not in env_cuda


def test_for_device_sets_for_gfx906_and_leaves_gfx12_gfx11_unset():
    from localsr.core.rocm_env import MIOPEN_GEMM_ENV, configure_rocm_miopen_for_device

    fake_vii = _fake_torch(hip="7.2.0", devices=[("gfx906:sramecc+:xnack-", 9, 0)])
    env_vii: dict[str, str] = {}
    assert configure_rocm_miopen_for_device("cuda", 0, env=env_vii, torch_module=fake_vii) is True
    assert env_vii[MIOPEN_GEMM_ENV] == "0"

    for arch in ("gfx1200", "gfx1100", "gfx1101", "gfx90a:sramecc+:xnack-"):
        fake_other = _fake_torch(hip="7.2.0", devices=[(arch, 12, 0)])
        env_other: dict[str, str] = {}
        assert (
            configure_rocm_miopen_for_device("cuda", 0, env=env_other, torch_module=fake_other)
            is False
        )
        assert MIOPEN_GEMM_ENV not in env_other


@pytest.mark.parametrize("user_value", ["1", "0", ""])
def test_user_explicit_setting_always_wins(tmp_path, user_value):
    from localsr.core.rocm_env import (
        MIOPEN_GEMM_ENV,
        configure_rocm_miopen_env,
        configure_rocm_miopen_for_device,
    )

    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 12345, 90006)])
    env = {MIOPEN_GEMM_ENV: user_value}
    assert (
        configure_rocm_miopen_env(env=env, kfd_root=kfd, platform="linux", rocm_installed=True)
        is False
    )
    assert env[MIOPEN_GEMM_ENV] == user_value

    fake_vii = _fake_torch(hip="7.2.0", devices=[("gfx906", 9, 0)])
    assert configure_rocm_miopen_for_device("cuda", 0, env=env, torch_module=fake_vii) is False
    assert env[MIOPEN_GEMM_ENV] == user_value


def test_worker_startup_sets_env_before_torch_imports(tmp_path):
    """Verify the worker entry point configures ROCm defaults without importing torch,
    deferring gfx906 MIOPEN_DEBUG_CONV_GEMM until a model is chosen."""
    kfd = _make_kfd(tmp_path, [(0, 0, None), (1, 12345, 90006)])
    code = (
        "import json, os, sys\n"
        "from pathlib import Path\n"
        "from localsr.core import rocm_env\n"
        f"rocm_env._DEFAULT_KFD_ROOT = Path({str(kfd)!r})\n"
        "rocm_env._is_rocm_torch_installed = lambda: True\n"
        "sys_plat = sys.platform\n"
        "rocm_env._DEFAULT_PLATFORM = 'linux'\n"
        "import localsr.worker.server\n"
        "print(json.dumps({'env': os.environ.get('MIOPEN_DEBUG_CONV_GEMM'), 'find_mode': os.environ.get('MIOPEN_FIND_MODE'), 'torch_loaded': 'torch' in sys.modules}))\n"
    )
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    env.pop("MIOPEN_DEBUG_CONV_GEMM", None)
    env.pop("MIOPEN_FIND_MODE", None)
    env.pop("HIP_VISIBLE_DEVICES", None)
    env.pop("ROCR_VISIBLE_DEVICES", None)
    env.pop("CUDA_VISIBLE_DEVICES", None)
    env.pop("HSA_OVERRIDE_GFX_VERSION", None)
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=30,
        check=True,
    )
    payload = completed.stdout.strip().splitlines()[-1]
    import json

    result = json.loads(payload)
    assert result["env"] is None
    assert result["find_mode"] == "FAST"
    assert result["torch_loaded"] is False


def test_inference_engine_load_model_sets_miopen_env_for_gfx906(monkeypatch):
    """Against the existing InferenceEngine.load_model path: gfx906 sets MIOPEN_DEBUG_CONV_GEMM=0
    before model loading, while gfx1200/CUDA/MPS leave it unset and user values win."""
    import torch.nn as nn

    import localsr.core.inference as inference
    from localsr.core.inference import InferenceEngine

    class _FakeModel(nn.Module):
        def to(self, *args, **kwargs):
            return self

        def eval(self):
            return self

    class _FakeAdapter:
        def __init__(self):
            self.status_callback = None
            self.seen_env: list[str | None] = []
            self.model_info = SimpleNamespace(
                architecture="NAFNet",
                scale=1,
                half_supported=False,
                in_channels=3,
                out_channels=3,
            )

        def load(self, path, device, precision, **_kwargs):
            self.seen_env.append(os.environ.get("MIOPEN_DEBUG_CONV_GEMM"))
            return _FakeModel(), None

    def _run_case(
        *, hip: str | None, arch: str, device_type: str = "cuda", preset: str | None = None
    ):
        monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
        if preset is not None:
            monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", preset)
        monkeypatch.setattr(inference.torch.version, "hip", hip, raising=False)
        monkeypatch.setattr(
            inference.torch.cuda,
            "get_device_properties",
            lambda _idx: SimpleNamespace(gcnArchName=arch, major=9, minor=0),
        )
        monkeypatch.setattr(inference.torch.cuda, "current_device", lambda: 0)
        monkeypatch.setattr(inference, "_apply_gpu_memory_limit", lambda _d, _s: None)
        fake_dev = SimpleNamespace(type=device_type, index=0 if device_type == "cuda" else None)
        monkeypatch.setattr(inference, "_resolve_torch_device", lambda _d: fake_dev)
        adapter = _FakeAdapter()
        engine = InferenceEngine(adapter)
        engine.load_model(
            "nafnet.pth",
            f"{device_type}:0" if device_type == "cuda" else device_type,
            "fp32",
            adapter.model_info,
        )
        return adapter.seen_env[-1], os.environ.get("MIOPEN_DEBUG_CONV_GEMM")

    # gfx906 ROCm -> set before adapter.load runs
    assert _run_case(hip="7.2.0", arch="gfx906:sramecc+:xnack-") == ("0", "0")
    # gfx1200 / gfx1100 ROCm -> unset
    assert _run_case(hip="7.2.0", arch="gfx1200") == (None, None)
    assert _run_case(hip="7.2.0", arch="gfx1100") == (None, None)
    # NVIDIA CUDA -> unset
    assert _run_case(hip=None, arch="") == (None, None)
    # Apple MPS -> unset
    assert _run_case(hip=None, arch="", device_type="mps") == (None, None)
    # User explicit setting wins even on gfx906
    assert _run_case(hip="7.2.0", arch="gfx906", preset="1") == ("1", "1")
