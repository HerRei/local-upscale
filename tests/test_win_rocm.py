"""Tests for the disabled-by-default Windows ROCm detection stub and probe script."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core.win_rocm import (
    WIN_ROCM_BLOCKED_ARCHES,
    WIN_ROCM_ENABLE_ENV,
    WIN_ROCM_RELEASE_READY_ARCHES,
    WinRocmDevice,
    classify_win_rocm_arch,
    detect_win_rocm_devices,
    resolve_win_amd_backend,
    win_rocm_enabled,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
PROBE_SCRIPT = REPO_ROOT / "scripts" / "probe_win_rocm.py"


def _fake_rocm_torch(
    *,
    hip: str | None = "10.2.0",
    available: bool = True,
    devices: list[tuple[str, str, int, int, bool]] | None = None,
) -> SimpleNamespace:
    specs = (
        devices
        if devices is not None
        else [
            ("AMD Radeon RX 9060 XT", "gfx1200:sramecc-:xnack-", 16 * 1024**3, 15 * 1024**3, False)
        ]
    )

    def get_props(index: int) -> SimpleNamespace:
        name, arch, total, _free, integrated = specs[index]
        return SimpleNamespace(
            name=name,
            gcnArchName=arch,
            total_memory=total,
            is_integrated=integrated,
        )

    def mem_get_info(index: int) -> tuple[int, int]:
        _name, _arch, total, free, _integrated = specs[index]
        return (free, total)

    return SimpleNamespace(
        version=SimpleNamespace(hip=hip, cuda=None),
        cuda=SimpleNamespace(
            is_available=lambda: available,
            device_count=lambda: len(specs),
            get_device_properties=get_props,
            mem_get_info=mem_get_info,
        ),
    )


def test_win_rocm_is_disabled_by_default() -> None:
    assert win_rocm_enabled({}) is False
    assert win_rocm_enabled({WIN_ROCM_ENABLE_ENV: "0"}) is False
    assert win_rocm_enabled({WIN_ROCM_ENABLE_ENV: "false"}) is False
    assert win_rocm_enabled({WIN_ROCM_ENABLE_ENV: "1"}) is True
    assert win_rocm_enabled({WIN_ROCM_ENABLE_ENV: "true"}) is True

    fake_torch = _fake_rocm_torch()
    assert detect_win_rocm_devices(platform="win32", env={}, torch_module=fake_torch) == []


@pytest.mark.parametrize(
    ("raw_arch", "expected_arch", "expected_family", "expected_ready", "expected_aotriton"),
    [
        ("gfx1200:sramecc-:xnack-", "gfx1200", "rdna4", True, True),
        ("gfx1201", "gfx1201", "rdna4", True, True),
        ("gfx1100", "gfx1100", "rdna3", True, True),
        ("gfx1151", "gfx1151", "rdna3_5", True, True),
        ("gfx1030", "gfx1030", "rdna2", True, False),
        ("gfx906:sramecc+:xnack-", "gfx906", "gcn5_1", False, False),
        ("gfx1010", "gfx1010", "rdna1", False, False),
        ("gfx90a", "gfx90a", "gcn_cdna", False, False),
        (None, None, "unknown", False, False),
    ],
)
def test_classify_win_rocm_arch_table(
    raw_arch: str | None,
    expected_arch: str | None,
    expected_family: str,
    expected_ready: bool,
    expected_aotriton: bool,
) -> None:
    status = classify_win_rocm_arch(raw_arch)
    assert status.arch == expected_arch
    assert status.family == expected_family
    assert status.release_ready is expected_ready
    assert status.aotriton_supported is expected_aotriton
    assert "gfx1200" in WIN_ROCM_RELEASE_READY_ARCHES
    assert "gfx906" in WIN_ROCM_BLOCKED_ARCHES
    assert "gfx906" not in WIN_ROCM_RELEASE_READY_ARCHES


def test_detect_win_rocm_devices_when_enabled() -> None:
    fake_torch = _fake_rocm_torch(
        devices=[
            ("AMD Radeon RX 9060 XT", "gfx1200:sramecc-:xnack-", 16 * 1024**3, 14 * 1024**3, False),
            ("AMD Radeon VII", "gfx906:sramecc+:xnack-", 16 * 1024**3, 15 * 1024**3, False),
        ]
    )
    # Still empty on non-Windows unless explicitly allowed for probe mode
    assert (
        detect_win_rocm_devices(
            platform="linux",
            env={WIN_ROCM_ENABLE_ENV: "1"},
            torch_module=fake_torch,
        )
        == []
    )
    devices = detect_win_rocm_devices(
        platform="win32",
        env={WIN_ROCM_ENABLE_ENV: "1"},
        torch_module=fake_torch,
    )
    assert len(devices) == 2
    assert devices[0].device_id == "cuda:0"
    assert devices[0].arch == "gfx1200"
    assert devices[0].status.release_ready is True
    assert devices[1].device_id == "cuda:1"
    assert devices[1].arch == "gfx906"
    assert devices[1].status.release_ready is False


def test_fallback_ladder_rocm_directml_cpu() -> None:
    rx9060 = WinRocmDevice(
        index=0,
        device_id="cuda:0",
        name="AMD Radeon RX 9060 XT",
        raw_arch="gfx1200",
        arch="gfx1200",
        total_memory=16 * 1024**3,
        free_memory=14 * 1024**3,
        is_integrated=False,
        status=classify_win_rocm_arch("gfx1200"),
    )
    radeon7 = WinRocmDevice(
        index=0,
        device_id="cuda:0",
        name="AMD Radeon VII",
        raw_arch="gfx906",
        arch="gfx906",
        total_memory=16 * 1024**3,
        free_memory=15 * 1024**3,
        is_integrated=False,
        status=classify_win_rocm_arch("gfx906"),
    )

    # Disabled by default: photo SR falls back to DirectML, diffusion falls back to CPU
    d_disabled_sr = resolve_win_amd_backend(
        model_kind="spandrel_image",
        rocm_devices=[rx9060],
        directml_available=True,
        env={},
    )
    assert d_disabled_sr.backend == "directml"
    assert d_disabled_sr.device_id == "directml:0"
    assert "win_rocm_disabled" in d_disabled_sr.reason

    d_disabled_diff = resolve_win_amd_backend(
        model_kind="kandinsky_sr",
        rocm_devices=[rx9060],
        directml_available=True,
        env={},
    )
    assert d_disabled_diff.backend == "cpu"

    # Enabled + release-ready gfx1200: picks ROCm for both photo SR and diffusion
    env_on = {WIN_ROCM_ENABLE_ENV: "1"}
    d_rocm_sr = resolve_win_amd_backend(
        model_kind="spandrel_image",
        rocm_devices=[rx9060],
        directml_available=True,
        env=env_on,
    )
    assert d_rocm_sr.backend == "rocm"
    assert d_rocm_sr.device_id == "cuda:0"
    assert d_rocm_sr.arch == "gfx1200"

    d_rocm_diff = resolve_win_amd_backend(
        model_kind="seedvr2",
        rocm_devices=[rx9060],
        directml_available=True,
        env=env_on,
    )
    assert d_rocm_diff.backend == "rocm"

    # Enabled + blocked gfx906: falls back to DirectML for photo SR and CPU for diffusion
    d_906_sr = resolve_win_amd_backend(
        model_kind="spandrel_image",
        rocm_devices=[radeon7],
        directml_available=True,
        env=env_on,
    )
    assert d_906_sr.backend == "directml"
    assert "gfx906" in d_906_sr.reason

    d_906_cpu = resolve_win_amd_backend(
        model_kind="spandrel_image",
        rocm_devices=[radeon7],
        directml_available=False,
        env=env_on,
    )
    assert d_906_cpu.backend == "cpu"


def test_probe_script_emits_valid_jsonl_on_cpu_fallback(tmp_path: Path) -> None:
    out_file = tmp_path / "probe.jsonl"
    completed = subprocess.run(
        [
            sys.executable,
            str(PROBE_SCRIPT),
            "--allow-cpu-fallback",
            "--tile-size",
            "32",
            "--dit-latent-size",
            "16",
            "--dit-blocks",
            "1",
            "--dit-dim",
            "64",
            "--warmup",
            "1",
            "--iters",
            "1",
            "--output",
            str(out_file),
        ],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    lines = [line for line in out_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    records = [json.loads(line) for line in lines]
    events = [record["event"] for record in records]
    for required in (
        "environment",
        "devices",
        "dtype_support",
        "sdpa_backends",
        "microbench",
        "photo_sr",
        "diffusion_sr",
        "summary",
    ):
        assert required in events
    photo_models = {r["model"] for r in records if r["event"] == "photo_sr"}
    assert {"SPAN", "PULSE"}.issubset(photo_models)
    diff_records = [r for r in records if r["event"] == "diffusion_sr"]
    assert diff_records[0]["model"] == "KandinskyImageSRBakedTransformer"
    assert diff_records[0]["finite"] is True
