"""Lane 502: the ROCm architecture gate (PA-02/WP-04), the gfx906 rocBLAS route (PA-01/OD-3)
and the RDNA3/4 family rule for the bit-identical tile queue (PA-16/WP-15)."""

from __future__ import annotations

import re
import sys
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch

from localsr.core import hardware, rocm_env
from localsr.core.cuda_tuning import (
    DISABLE_CUDA_TUNING_ENV,
    DISABLE_ROCM_TUNING_ENV,
    FLASHVSR_TCD_DTYPE_ENV,
    GPU_QUEUE_CUDA_SWITCH,
    ROCM_TILE_SIZE_SWITCH,
    RocmDeviceInfo,
    select_cuda_tile_queue,
    select_cuda_tile_size,
    select_rocm_flashvsr_tcd_dtype,
)

ROOT = Path(__file__).resolve().parents[1]
GIB = 1024**3

# torch._C._cuda_getArchFlags() of the RC2 ROCm engine's torch 2.13.0+rocm7.2 (ddp, lane 502).
WHEEL_ARCHES = (
    "gfx900 gfx906 gfx908 gfx90a gfx942 gfx1030 gfx1100 gfx1101 gfx1102 gfx1103 gfx1200 gfx1201 "
    "gfx950 gfx1150 gfx1151"
).split()
# The wheel's torch/lib/rocblas/library holds TensileLibrary_lazy_<arch>.dat for these.
WHEEL_TENSILE_ARCHES = [
    "gfx908",
    "gfx90a",
    "gfx942",
    "gfx950",
    "gfx1030",
    "gfx1100",
    "gfx1101",
    "gfx1102",
    "gfx1150",
    "gfx1151",
    "gfx1200",
    "gfx1201",
]


def _tensile_dir(path: Path, arches) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    for arch in arches:
        (path / f"TensileLibrary_lazy_{arch}.dat").write_bytes(b"\x80")
    return path


def _kfd(tmp_path: Path, targets: list[int]) -> Path:
    root = tmp_path / "kfd-sys"
    nodes = root / "kfd" / "topology" / "nodes"
    cpu = nodes / "0"
    cpu.mkdir(parents=True)
    (cpu / "gpu_id").write_text("0\n")
    (cpu / "properties").write_text("cpu_cores_count 24\ngfx_target_version 0\n")
    for index, target in enumerate(targets, start=1):
        node = nodes / str(index)
        node.mkdir()
        (node / "gpu_id").write_text(f"{1000 + index}\n")
        (node / "properties").write_text(f"cpu_cores_count 0\ngfx_target_version {target}\n")
    return root


# --- rocm_device_unsupported_reason ---------------------------------------------------------


@pytest.mark.parametrize(
    ("arch", "expected"),
    [
        ("gfx1010", "torch"),  # RX 5700 XT (RDNA1)
        ("gfx1012", "torch"),  # RX 5500
        ("gfx803", "torch"),  # Polaris, RX 580
        ("gfx1031", "torch"),  # RX 6700 XT without HSA_OVERRIDE_GFX_VERSION
        ("gfx1032", "torch"),  # RX 6600
        ("gfx1035", "torch"),  # Radeon 680M APU
        ("gfx1103", "rocblas"),  # Radeon 780M APU: torch has code, rocBLAS no GEMM library
        ("gfx900", "rocblas"),  # Vega 10: the same
        ("gfx906", "rocblas"),  # Radeon VII without the engine's gfx906 library
        ("gfx1030", None),
        ("gfx1100", None),
        ("gfx1200", None),
        ("gfx1201", None),
        ("gfx90a:sramecc+:xnack-", None),
    ],
)
def test_the_rocm_gate_names_why_a_card_cannot_run(tmp_path, arch, expected):
    wheel = _tensile_dir(tmp_path / "wheel", WHEEL_TENSILE_ARCHES)
    assert rocm_env.rocm_device_unsupported_reason(arch, WHEEL_ARCHES, wheel) == expected


def test_the_gfx906_library_makes_the_radeon_vii_supported(tmp_path):
    shipped = _tensile_dir(tmp_path / "rocblas-gfx906" / "library", ["gfx906"])
    assert rocm_env.rocm_device_unsupported_reason("gfx906", WHEEL_ARCHES, shipped) is None


def test_an_unknown_arch_list_or_library_never_drops_a_card(tmp_path):
    assert rocm_env.rocm_device_unsupported_reason("gfx1010", None, None) is None
    assert rocm_env.rocm_device_unsupported_reason("gfx906", WHEEL_ARCHES, None) is None
    assert rocm_env.rocm_device_unsupported_reason(None, WHEEL_ARCHES, None) is None
    missing = tmp_path / "not-there"
    assert rocm_env.rocm_device_unsupported_reason("gfx906", WHEEL_ARCHES, missing) is None


# --- the gfx906 Tensile library -------------------------------------------------------------


def test_select_rocblas_tensile_libpath_only_for_gfx906_only_hosts(tmp_path):
    shipped = tmp_path / "lib"
    assert rocm_env.select_rocblas_tensile_libpath(["gfx906"], None, shipped) == str(shipped)
    assert rocm_env.select_rocblas_tensile_libpath(["gfx906", "gfx906"], None, shipped) == str(
        shipped
    )
    # rocBLAS 7.2 reads only that directory: another card would lose its own kernels.
    assert rocm_env.select_rocblas_tensile_libpath(["gfx906", "gfx1200"], None, shipped) is None
    assert rocm_env.select_rocblas_tensile_libpath(["gfx1200"], None, shipped) is None
    assert rocm_env.select_rocblas_tensile_libpath([], None, shipped) is None
    assert rocm_env.select_rocblas_tensile_libpath(None, None, shipped) is None
    assert rocm_env.select_rocblas_tensile_libpath(["gfx906"], "/mine", shipped) is None
    assert rocm_env.select_rocblas_tensile_libpath(["gfx906"], None, None) is None


def test_the_bundled_library_is_found_only_in_a_frozen_engine_that_has_it(tmp_path, monkeypatch):
    _tensile_dir(tmp_path / "rocblas-gfx906" / "library", ["gfx906"])
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert rocm_env.bundled_gfx906_tensile_dir() == tmp_path / "rocblas-gfx906" / "library"
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path / "elsewhere"), raising=False)
    assert rocm_env.bundled_gfx906_tensile_dir() is None
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert rocm_env.bundled_gfx906_tensile_dir() is None
    # A directory without the gfx906 master file is not the library.
    empty = tmp_path / "empty"
    (empty / "rocblas-gfx906" / "library").mkdir(parents=True)
    assert rocm_env.bundled_gfx906_tensile_dir(empty) is None


def test_worker_startup_points_rocblas_at_the_gfx906_library_on_a_vii_only_host(tmp_path):
    shipped = _tensile_dir(tmp_path / "rocblas-gfx906" / "library", ["gfx906"])
    vii = _kfd(tmp_path / "a", [90006])
    env: dict[str, str] = {}
    updates = rocm_env.configure_rocm_env(
        env=env,
        kfd_root=vii,
        platform="linux",
        rocm_installed=True,
        supported_aotriton_arches=(),
        bundled_tensile_dir=shipped,
        set_miopen_gemm=False,
    )
    assert env[rocm_env.ROCBLAS_TENSILE_ENV] == str(shipped)
    assert updates[rocm_env.ROCBLAS_TENSILE_ENV] == str(shipped)

    # A Radeon VII beside an RX 9060 XT keeps the wheel's library for both.
    mixed = _kfd(tmp_path / "b", [90006, 120000])
    env = {}
    rocm_env.configure_rocm_env(
        env=env,
        kfd_root=mixed,
        platform="linux",
        rocm_installed=True,
        supported_aotriton_arches=(),
        bundled_tensile_dir=shipped,
        set_miopen_gemm=False,
    )
    assert rocm_env.ROCBLAS_TENSILE_ENV not in env
    # Pinned to the VII alone (ROCR_VISIBLE_DEVICES), it is a VII-only host again.
    env = {"ROCR_VISIBLE_DEVICES": "0"}
    rocm_env.configure_rocm_env(
        env=env,
        kfd_root=mixed,
        platform="linux",
        rocm_installed=True,
        supported_aotriton_arches=(),
        bundled_tensile_dir=shipped,
        set_miopen_gemm=False,
    )
    assert env[rocm_env.ROCBLAS_TENSILE_ENV] == str(shipped)
    # The user's own setting wins.
    env = {rocm_env.ROCBLAS_TENSILE_ENV: "/opt/mine"}
    rocm_env.configure_rocm_env(
        env=env,
        kfd_root=vii,
        platform="linux",
        rocm_installed=True,
        supported_aotriton_arches=(),
        bundled_tensile_dir=shipped,
        set_miopen_gemm=False,
    )
    assert env[rocm_env.ROCBLAS_TENSILE_ENV] == "/opt/mine"


def test_gfx906_blas_missing_follows_the_active_library(tmp_path):
    def fake_torch(*arches):
        props = [SimpleNamespace(gcnArchName=f"{arch}:sramecc+:xnack-") for arch in arches]
        return SimpleNamespace(
            version=SimpleNamespace(hip="7.2"),
            cuda=SimpleNamespace(
                is_available=lambda: True,
                device_count=lambda: len(props),
                current_device=lambda: 0,
                get_device_properties=lambda index: props[index],
            ),
        )

    wheel_lib = _tensile_dir(tmp_path / "torch" / "lib" / "rocblas" / "library", ["gfx1200"])
    shipped = _tensile_dir(tmp_path / "rocblas-gfx906" / "library", ["gfx906"])
    vii = fake_torch("gfx906")
    both = fake_torch("gfx1200", "gfx906")
    lib = wheel_lib.parents[1]
    assert rocm_env.gfx906_blas_missing("cuda", env={}, torch_module=vii, torch_lib_dir=lib)
    env = {rocm_env.ROCBLAS_TENSILE_ENV: str(shipped)}
    assert not rocm_env.gfx906_blas_missing("cuda", env=env, torch_module=vii, torch_lib_dir=lib)
    assert rocm_env.gfx906_blas_missing("cuda:1", env={}, torch_module=both, torch_lib_dir=lib)
    assert not rocm_env.gfx906_blas_missing("cuda:0", env={}, torch_module=both, torch_lib_dir=lib)
    assert not rocm_env.gfx906_blas_missing("cpu", env={}, torch_module=vii, torch_lib_dir=lib)


# --- the capability report ------------------------------------------------------------------


def _fake_rocm_host(monkeypatch, tmp_path, cards, *, arch_list=WHEEL_ARCHES, libpath=None):
    """ROCm torch with ``cards`` = [(name, gcnArchName)]; the wheel library under tmp_path."""
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * GIB, 20 * GIB))
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware.torch.version, "hip", "7.2.53211")
    queried: list[int] = []

    def mem_get_info(index):
        queried.append(index)
        return (8 * GIB, 16 * GIB)

    attributes = {
        "is_available": lambda: True,
        "device_count": lambda: len(cards),
        "device": lambda _index: nullcontext(),
        "mem_get_info": mem_get_info,
        "get_device_properties": lambda index: SimpleNamespace(
            name=cards[index][0], gcnArchName=cards[index][1], major=9, minor=0
        ),
        "get_arch_list": lambda: list(arch_list),
    }
    monkeypatch.setattr(hardware.torch, "cuda", SimpleNamespace(**attributes))
    monkeypatch.setattr(
        hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False), raising=False
    )
    wheel = _tensile_dir(tmp_path / "wheel" / "rocblas" / "library", WHEEL_TENSILE_ARCHES)
    monkeypatch.setattr(rocm_env, "torch_rocblas_library_dir", lambda **_: wheel, raising=True)
    if libpath is None:
        monkeypatch.delenv(rocm_env.ROCBLAS_TENSILE_ENV, raising=False)
    else:
        monkeypatch.setenv(rocm_env.ROCBLAS_TENSILE_ENV, str(libpath))
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_DRM_ROOT", tmp_path / "drm")
    (tmp_path / "drm" / "card0" / "device").mkdir(parents=True)
    (tmp_path / "drm" / "card0" / "device" / "vendor").write_text("0x1002\n")
    return queried


def test_an_rdna1_card_is_left_out_with_a_cpu_hint_not_a_rocm_crash(monkeypatch, tmp_path):
    queried = _fake_rocm_host(monkeypatch, tmp_path, [("AMD Radeon RX 5700 XT", "gfx1010:xnack-")])
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cpu"]
    # The card was never asked for memory: that is where a card without code can fail first.
    assert queried == []
    assert report["gpu_suggestion"] == {
        "name": "an AMD GPU",
        "download": "ROCm",
        "unusable": "arch",
        "arch": "gfx1010",
    }
    from localsr.automation import select_device

    assert select_device("auto") == "cpu"


def test_a_radeon_vii_beside_a_supported_card_is_left_out_without_its_library(
    monkeypatch, tmp_path
):
    _fake_rocm_host(
        monkeypatch,
        tmp_path,
        [("AMD Radeon RX 9060 XT", "gfx1200"), ("AMD Radeon VII", "gfx906:sramecc+:xnack-")],
    )
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cuda:0", "cpu"]
    assert report["gpu_suggestion"] is None


def test_a_radeon_vii_with_the_engines_gfx906_library_is_offered(monkeypatch, tmp_path):
    shipped = _tensile_dir(tmp_path / "rocblas-gfx906" / "library", ["gfx906"])
    _fake_rocm_host(
        monkeypatch, tmp_path, [("AMD Radeon VII", "gfx906:sramecc+:xnack-")], libpath=shipped
    )
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cuda:0", "cpu"]
    assert report["devices"][0]["type"] == "rocm"


def test_supported_rdna_cards_stay_listed(monkeypatch, tmp_path):
    _fake_rocm_host(
        monkeypatch,
        tmp_path,
        [("AMD Radeon RX 9070 XT", "gfx1201"), ("AMD Radeon RX 7900 XTX", "gfx1100")],
    )
    report = hardware.get_capability_report()
    assert [device["id"] for device in report["devices"]] == ["cuda:0", "cuda:1", "cpu"]


def test_the_cpu_edition_does_not_offer_rocm_for_a_card_rocm_cannot_run(monkeypatch, tmp_path):
    monkeypatch.setattr(hardware, "_edition_gpu_download", lambda: None)
    monkeypatch.setattr(hardware.sys, "platform", "linux")
    monkeypatch.setattr(hardware, "_DRM_ROOT", tmp_path / "drm")
    (tmp_path / "drm" / "card0" / "device").mkdir(parents=True)
    (tmp_path / "drm" / "card0" / "device" / "vendor").write_text("0x1002\n")
    monkeypatch.delenv("HSA_OVERRIDE_GFX_VERSION", raising=False)
    monkeypatch.delenv("ROCR_VISIBLE_DEVICES", raising=False)
    monkeypatch.delenv("HIP_VISIBLE_DEVICES", raising=False)
    monkeypatch.delenv("CUDA_VISIBLE_DEVICES", raising=False)
    cpu = [{"type": "cpu"}]
    for target, arch in [(100100, "gfx1010"), (80003, "gfx803"), (100302, "gfx1032")]:
        monkeypatch.setattr(hardware, "_KFD_SYSFS_ROOT", _kfd(tmp_path / arch, [target]))
        assert hardware._gpu_suggestion(cpu) == {
            "name": "an AMD GPU",
            "download": "ROCm",
            "unusable": "arch",
            "arch": arch,
        }
    # gfx1031 with the override ROCm documents runs as gfx1030: the download is offered.
    monkeypatch.setattr(hardware, "_KFD_SYSFS_ROOT", _kfd(tmp_path / "ovr", [100301]))
    monkeypatch.setenv("HSA_OVERRIDE_GFX_VERSION", "10.3.0")
    assert hardware._gpu_suggestion(cpu) == {"name": "an AMD GPU", "download": "ROCm"}
    monkeypatch.delenv("HSA_OVERRIDE_GFX_VERSION")
    for target in (90006, 110000, 120001):
        monkeypatch.setattr(hardware, "_KFD_SYSFS_ROOT", _kfd(tmp_path / str(target), [target]))
        assert hardware._gpu_suggestion(cpu) == {"name": "an AMD GPU", "download": "ROCm"}
    # No KFD reading: as before.
    monkeypatch.setattr(hardware, "_KFD_SYSFS_ROOT", tmp_path / "none")
    assert hardware._gpu_suggestion(cpu) == {"name": "an AMD GPU", "download": "ROCm"}


def test_python_and_host_list_the_same_rocm_architectures():
    source = (ROOT / "desktop/src-tauri/src/gpu_notice.rs").read_text(encoding="utf-8")
    block = re.search(r"const ROCM_ENGINE_ARCHES: &\[&str\] = &\[(.*?)\];", source, re.S)
    assert block is not None
    host = set(re.findall(r'"(gfx[0-9a-f]+)"', block.group(1)))
    assert host == set(rocm_env.ROCM_ENGINE_ARCHES)
    # Every listed architecture has torch code and a rocBLAS library in the shipped engine
    # (gfx906 through the engine's own library).
    assert set(rocm_env.ROCM_ENGINE_ARCHES) == set(WHEEL_TENSILE_ARCHES) | {"gfx906"}
    assert set(rocm_env.ROCM_ENGINE_ARCHES) <= set(WHEEL_ARCHES)


# --- the RDNA3/4 family for the bit-identical tile queue (WP-15) -----------------------------


def _rocm(arch: str) -> RocmDeviceInfo:
    return RocmDeviceInfo(arch=arch, free_vram_bytes=14 * GIB, total_vram_bytes=16 * GIB)


@pytest.fixture
def _tuning_env(monkeypatch):
    for name in (
        GPU_QUEUE_CUDA_SWITCH,
        DISABLE_ROCM_TUNING_ENV,
        DISABLE_CUDA_TUNING_ENV,
        FLASHVSR_TCD_DTYPE_ENV,
        ROCM_TILE_SIZE_SWITCH,
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    "arch", ["gfx906", "gfx1100", "gfx1101", "gfx1102", "gfx1150", "gfx1151", "gfx1200", "gfx1201"]
)
def test_the_tile_queue_runs_on_the_rdna3_and_rdna4_family(_tuning_env, arch):
    assert select_cuda_tile_queue(rocm_info=_rocm(arch)) is True


@pytest.mark.parametrize("arch", ["gfx1030", "gfx908", "gfx90a", "gfx942", "gfx1010"])
def test_the_tile_queue_stays_off_outside_the_measured_family(_tuning_env, arch):
    assert select_cuda_tile_queue(rocm_info=_rocm(arch)) is False


def test_rules_that_change_the_output_stay_on_the_measured_card(_tuning_env):
    # The FP16 TCDecoder (changes pixels) stays gfx1200-only: the RX 9070 gets none of it.
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=_rocm("gfx1201")) is (
        None
    )
    assert (
        select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=_rocm("gfx1200"))
        == torch.float16
    )
    # The 384 px tile (measured on the VII only) stays there.
    assert select_cuda_tile_size("PULSE", 256, rocm_info=_rocm("gfx1201")) == select_cuda_tile_size(
        "PULSE", 256, rocm_info=_rocm("gfx1030")
    )
