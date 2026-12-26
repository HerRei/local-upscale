"""The Windows ROCm edition: its GPU targets, the DirectML fallback and its packaged runtime.

Everything runs with mocks: torch reports AMD GPUs through fake HIP devices, Windows lists its
adapters through a fake DXGI listing, and the runtime collector reads fake wheels.
"""

import base64
import hashlib
import io
import sys
import tarfile
import zipfile
from contextlib import nullcontext
from importlib.metadata import PathDistribution
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core import gpu_fallback, gpu_guard, hardware, windows_rocm

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

GIB = 1024**3


def _hip_device(name: str, arch: str) -> SimpleNamespace:
    return SimpleNamespace(name=name, gcnArchName=arch, major=11, minor=0, is_integrated=False)


@pytest.fixture
def windows_rocm_engine(monkeypatch, tmp_path):
    """A Windows ROCm engine on a machine whose HIP devices and DirectML adapters are given."""
    state = {"hip": [], "hip_started": True, "directml": [], "adapters": []}
    monkeypatch.setattr(hardware.sys, "platform", "win32")
    monkeypatch.setattr(gpu_fallback.sys, "platform", "win32")
    monkeypatch.setattr(hardware.torch.version, "hip", "7.17.26434")
    monkeypatch.setattr(hardware.torch.version, "cuda", None)
    monkeypatch.setattr(hardware.torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(hardware, "_system_memory", lambda: (32 * GIB, 16 * GIB))
    monkeypatch.setattr(hardware, "_system_pressure_snapshot", lambda _t, _a: {})
    monkeypatch.setattr(hardware, "_npu_hint", lambda: None)
    monkeypatch.setattr(hardware, "cpu_brand", lambda: None)
    monkeypatch.setattr("localsr.core.media_bridge.media_capabilities", lambda: {})
    monkeypatch.setattr(hardware, "_detect_qnn", lambda *_args: None)
    monkeypatch.setattr(hardware, "_detect_openvino", lambda *_args: None)
    monkeypatch.setattr(hardware, "_resolve_rocm_device_name", lambda properties: properties.name)
    monkeypatch.setattr(hardware, "_read_verdicts", lambda: {})
    monkeypatch.setenv(gpu_guard.GATE_CACHE_ENV, str(tmp_path / "gpu-checks"))
    # Crash records also live in the process (an engine remembers its own crashes).
    monkeypatch.setattr(gpu_guard, "_CRASHED", {})
    monkeypatch.setattr(gpu_guard, "_CRASHED_RECORDS", {})

    def detect_directml(devices, _total, _available):
        for index, name in enumerate(state["directml"]):
            devices.append(
                {
                    "id": f"directml:{index}",
                    "type": "directml",
                    "name": f"{name} (DirectML)",
                    "total_memory": 16 * GIB,
                    "free_memory": 8 * GIB,
                    "supports_fp16": False,
                    "recommended_tile_sizes": [512],
                    "is_integrated": False,
                }
            )

    monkeypatch.setattr(hardware, "_detect_directml", detect_directml)
    fake_cuda = SimpleNamespace(
        is_available=lambda: state["hip_started"],
        device_count=lambda: len(state["hip"]),
        device=lambda _index: nullcontext(),
        mem_get_info=lambda _index: (14 * GIB, 16 * GIB),
        get_device_properties=lambda index: state["hip"][index],
        get_device_name=lambda index: state["hip"][index].name,
    )
    monkeypatch.setattr(hardware.torch, "cuda", fake_cuda)
    monkeypatch.setattr(hardware.torch, "xpu", SimpleNamespace(is_available=lambda: False))
    from localsr.core import windows_adapters

    monkeypatch.setattr(
        windows_adapters, "directml_adapters", lambda **_kwargs: list(state["adapters"])
    )
    windows_rocm.amd_driver_version.cache_clear()
    yield state
    windows_rocm.amd_driver_version.cache_clear()


def test_the_edition_ships_kernels_for_the_targets_its_lock_installs():
    lock = Path(__file__).resolve().parents[1] / "requirements/backend-rocm-windows.in"
    extras = {
        part.removeprefix("device-")
        for line in lock.read_text().splitlines()
        if line.startswith("torch[")
        for part in line.split("[", 1)[1].split("]", 1)[0].split(",")
    }
    assert extras == set(windows_rocm.WINDOWS_ROCM_ARCHES)
    assert windows_rocm.arch_supported("gfx1100")
    assert windows_rocm.arch_supported("gfx1201:sramecc-:xnack-")
    assert not windows_rocm.arch_supported("gfx1010")
    assert not windows_rocm.arch_supported("gfx1151")
    assert not windows_rocm.arch_supported(None)


def test_an_amd_gpu_without_rocm_kernels_runs_on_directml(windows_rocm_engine):
    windows_rocm_engine["hip"] = [_hip_device("AMD Radeon RX 5700 XT", "gfx1010:xnack-")]
    windows_rocm_engine["directml"] = ["AMD Radeon RX 5700 XT"]

    report = hardware.get_capability_report()

    assert [device["id"] for device in report["devices"]] == ["directml:0", "cpu"]
    assert report["device_choice"]["device_id"] == "directml:0"
    assert report["gpu_fallback"] == {
        "route": "rocm",
        "route_name": "AMD ROCm",
        "reason": "unsupported",
        "device_name": "AMD Radeon RX 5700 XT",
        "fallback_device_id": "directml:0",
        "fallback_name": "AMD Radeon RX 5700 XT (DirectML)",
        "detail": "no ROCm kernels for gfx1010",
    }


def test_a_supported_amd_gpu_runs_on_rocm_with_directml_beside_it(windows_rocm_engine):
    windows_rocm_engine["hip"] = [_hip_device("AMD Radeon RX 7900 XTX", "gfx1100")]
    windows_rocm_engine["directml"] = ["AMD Radeon RX 7900 XTX"]

    report = hardware.get_capability_report()

    assert [device["id"] for device in report["devices"]] == ["cuda:0", "directml:0", "cpu"]
    assert report["devices"][0]["name"] == "AMD Radeon RX 7900 XTX (ROCm)"
    assert report["device_choice"]["device_id"] == "cuda:0"
    assert "gpu_fallback" not in report


def test_hip_that_does_not_start_leaves_the_amd_gpu_to_directml(windows_rocm_engine):
    windows_rocm_engine["hip_started"] = False
    windows_rocm_engine["directml"] = ["AMD Radeon RX 9070 XT"]
    windows_rocm_engine["adapters"] = [
        {"vendor_id": 0x1002, "name": "AMD Radeon RX 9070 XT", "driver_version": "32.0.21"}
    ]

    report = hardware.get_capability_report()

    assert report["device_choice"]["device_id"] == "directml:0"
    assert report["gpu_fallback"] == {
        "route": "rocm",
        "route_name": "AMD ROCm",
        "reason": "init_failed",
        "device_name": "AMD Radeon RX 9070 XT",
        "fallback_device_id": "directml:0",
        "fallback_name": "AMD Radeon RX 9070 XT (DirectML)",
        "detail": "HIP did not start",
    }


def test_without_directml_the_amd_gpu_goes_to_the_cpu(windows_rocm_engine):
    windows_rocm_engine["hip_started"] = False
    windows_rocm_engine["adapters"] = [
        {"vendor_id": 0x1002, "name": "AMD Radeon RX 9070 XT", "driver_version": "32.0.21"}
    ]

    report = hardware.get_capability_report()

    assert [device["id"] for device in report["devices"]] == ["cpu"]
    assert report["gpu_fallback"]["device_name"] == "AMD Radeon RX 9070 XT"
    assert report["gpu_fallback"]["fallback_device_id"] == "cpu"
    assert report["gpu_fallback"]["fallback_name"] == "CPU"


def test_no_notice_without_an_amd_gpu(windows_rocm_engine):
    windows_rocm_engine["hip_started"] = False
    windows_rocm_engine["adapters"] = [{"vendor_id": 0x10DE, "name": "NVIDIA GeForce RTX 4070"}]

    assert "gpu_fallback" not in hardware.get_capability_report()


def test_only_the_card_without_kernels_is_left_out(windows_rocm_engine):
    windows_rocm_engine["hip"] = [
        _hip_device("AMD Radeon 780M Graphics", "gfx1103"),
        _hip_device("AMD Radeon RX 7800 XT", "gfx1101"),
    ]
    windows_rocm_engine["directml"] = ["AMD Radeon 780M Graphics", "AMD Radeon RX 7800 XT"]

    report = hardware.get_capability_report()

    # The ids keep HIP's indices; the iGPU stays reachable through DirectML.
    ids = [device["id"] for device in report["devices"]]
    assert ids[:1] == ["cuda:1"]
    assert "directml:0" in ids
    assert report["device_choice"]["device_id"] == "cuda:1"
    # Automatic runs on ROCm, so there is no fallback to explain.
    assert "gpu_fallback" not in report


def test_a_hip_crash_moves_automatic_to_directml_on_the_same_gpu(windows_rocm_engine):
    from localsr.worker import server

    windows_rocm_engine["hip"] = [_hip_device("AMD Radeon RX 7900 XTX", "gfx1100")]
    windows_rocm_engine["directml"] = ["AMD Radeon RX 7900 XTX"]
    windows_rocm_engine["adapters"] = [
        {"vendor_id": 0x1002, "name": "AMD Radeon RX 7900 XTX", "driver_version": "32.0.21"}
    ]
    assert hardware.get_capability_report()["device_choice"]["device_id"] == "cuda:0"

    error = RuntimeError("HIP error: an illegal memory access was encountered")
    assert server._note_device_lost(error, "cuda:0") is True

    choice = hardware.get_capability_report()["device_choice"]
    assert choice["device_id"] == "directml:0"
    assert choice["skipped_device_id"] == "cuda:0"
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    record = notes.active_crash("cuda:0")
    assert record is not None
    assert record["device_name"] == "AMD Radeon RX 7900 XTX (ROCm)"
    assert record["driver"] == "amd:32.0.21|hip:7.17.26434"


def test_a_missing_kernel_is_a_hip_failure_too(windows_rocm_engine):
    from localsr.worker import server

    windows_rocm_engine["hip"] = [_hip_device("AMD Radeon RX 7600", "gfx1102")]
    error = RuntimeError("HIP error: invalid device function")
    # Not an error that poisons the context, but the engine still restarts on DirectML.
    assert server._note_device_lost(error, "cuda:0") is True
    assert gpu_guard.CrashNotes(gpu_guard.gate_cache_directory()).active_crash("cuda:0")


def test_a_hip_error_inside_the_engine_says_directml_takes_the_next_run(
    windows_rocm_engine, monkeypatch
):
    from localsr.core.inference import InferenceEngine
    from localsr.worker import server

    windows_rocm_engine["hip"] = [_hip_device("AMD Radeon RX 7900 XTX", "gfx1100")]
    engine = InferenceEngine.__new__(InferenceEngine)
    engine._torch_route = True
    engine.available_devices = hardware.get_capability_report()["devices"]
    monkeypatch.setattr(InferenceEngine, "active_backend_id", property(lambda _self: "cuda:0"))

    failure = engine._route_failure(
        hardware.torch.device("cuda", 0), RuntimeError("HIP error: hipErrorIllegalAddress")
    )

    assert isinstance(failure, gpu_fallback.RouteFailure)
    assert str(failure).startswith("AMD ROCm stopped on AMD Radeon RX 7900 XTX (HIP error")
    assert gpu_guard.CrashNotes(gpu_guard.gate_cache_directory()).active_crash("cuda:0")
    # The server restarts the engine for the recorded failure.
    assert server._note_device_lost(failure, "cuda:0") is True


def test_other_failures_and_other_editions_record_nothing(windows_rocm_engine, monkeypatch):
    from localsr.worker import server

    windows_rocm_engine["hip"] = [_hip_device("AMD Radeon RX 7900 XTX", "gfx1100")]
    notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())
    assert server._note_device_lost(RuntimeError("Out of memory"), "cuda:0") is False
    assert server._note_device_lost(RuntimeError("illegal memory access"), "directml:0") is True
    assert notes.active_crash("cuda:0") is None
    # The Windows CUDA edition keeps its behaviour.
    monkeypatch.setattr(hardware.torch.version, "hip", None)
    assert server._note_device_lost(RuntimeError("illegal memory access"), "cuda:0") is True
    assert notes.active_crash("cuda:0") is None
    # As does the Linux ROCm edition.
    monkeypatch.setattr(hardware.torch.version, "hip", "7.2")
    monkeypatch.setattr(gpu_fallback.sys, "platform", "linux")
    assert server._note_device_lost(RuntimeError("illegal memory access"), "cuda:0") is True
    assert notes.active_crash("cuda:0") is None


def test_the_runtime_check_needs_kernels_for_every_target_and_directml(tmp_path, monkeypatch):
    torch_root = tmp_path / "torch"
    (torch_root / ".kpack").mkdir(parents=True)
    for arch in windows_rocm.WINDOWS_ROCM_ARCHES:
        (torch_root / ".kpack" / f"torch_{arch}.kpack").write_bytes(b"kpack")
    library = tmp_path / "amdhip64_7.dll"
    library.write_bytes(b"MZ")
    monkeypatch.setitem(
        sys.modules, "rocm_sdk", SimpleNamespace(find_libraries=lambda *names: [library])
    )
    fake_torch = SimpleNamespace(
        __version__="2.15.0+rocm10.2.0",
        __file__=str(torch_root / "__init__.py"),
        version=SimpleNamespace(hip="7.17.26434"),
    )
    dml = SimpleNamespace(get_available_providers=lambda: ["DmlExecutionProvider"])
    assert windows_rocm.runtime_check(fake_torch, dml) == []

    (torch_root / ".kpack" / "torch_gfx1201.kpack").unlink()
    cpu_only = SimpleNamespace(get_available_providers=lambda: ["CPUExecutionProvider"])
    problems = windows_rocm.runtime_check(fake_torch, cpu_only)
    assert problems == [
        "No Torch kernels for gfx1201",
        "ONNX Runtime has no DirectML provider: CPUExecutionProvider",
    ]


def test_the_worker_checks_both_runtimes_of_the_frozen_engine(monkeypatch, capsys):
    from localsr.worker.cli import main

    monkeypatch.setattr(sys, "argv", ["worker", "--check-windows-rocm"])
    monkeypatch.setattr(windows_rocm, "runtime_check", lambda _torch: ["No Torch kernels for x"])
    with pytest.raises(SystemExit) as result:
        main()
    assert result.value.code == 1
    assert "Problem: No Torch kernels for x" in capsys.readouterr().out


def _record_digest(content: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=")
    return "sha256=" + digest.decode()


def _distribution(prefix: Path, name: str, files: dict[str, bytes]) -> PathDistribution:
    site = prefix / "Lib/site-packages"
    info = site / f"{name.replace('-', '_')}-10.2.0.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 10.2.0\n")
    records = []
    for relative, content in files.items():
        path = site / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        records.append(f"{relative},{_record_digest(content)},{len(content)}\n")
    (info / "RECORD").write_text("".join(records))
    return PathDistribution(info)


@pytest.fixture
def rocm_wheels(tmp_path):
    prefix = tmp_path / "venv"
    arches = ("gfx1100", "gfx1201")
    core = {
        "_rocm_sdk_core/__init__.py": b"",
        "_rocm_sdk_core/bin/amdhip64_7.dll": b"MZ hip",
        "_rocm_sdk_core/bin/amd_comgr.dll": b"MZ comgr",
        "_rocm_sdk_core/bin/rocm-openblas.dll": b"MZ openblas",
        "_rocm_sdk_core/bin/rocm-openblas64.dll": b"MZ openblas64",
        "_rocm_sdk_core/bin/rocdecode.dll": b"MZ rocdecode",
        "_rocm_sdk_core/bin/amdocl64.dll": b"MZ opencl",
        "_rocm_sdk_core/lib/rocm_sysdeps/bin/vaon12_drv_video.dll": b"MZ mesa",
        "_rocm_sdk_core/bin/AMD.ROCM.Comgr.MANIFEST": b"<assembly/>",
        "_rocm_sdk_core/bin/hipcc.exe": b"MZ hipcc",
        "_rocm_sdk_core/lib/amdhip64.lib": b"!<arch>\n",
        "_rocm_sdk_core/lib/llvm/bin/clang.exe": b"MZ clang",
        "_rocm_sdk_core/lib/llvm/amdgcn/bitcode/ockl.bc": b"BC",
        "_rocm_sdk_core/include/hip/hip_runtime.h": b"// header",
        "_rocm_sdk_core/share/doc/amd_comgr/LICENSE.txt": b"NCSA",
    }
    libraries = {
        "_rocm_sdk_libraries/__init__.py": b"",
        "_rocm_sdk_libraries/bin/MIOpen.dll": b"MZ miopen",
        "_rocm_sdk_libraries/bin/libhipblaslt.dll": b"MZ hipblaslt",
        "_rocm_sdk_libraries/bin/rocblas.dll": b"MZ rocblas",
        "_rocm_sdk_libraries/bin/hipdnn_plugins/engines/miopen_plugin.dll": b"MZ plugin",
        "_rocm_sdk_libraries/bin/test_plugins/custom/fixture.dll": b"MZ test",
        "_rocm_sdk_libraries/lib/hipblaslt/rocisa/_rocisa.pyd": b"MZ rocisa",
    }
    distributions = [
        _distribution(prefix, "rocm-sdk-core", core),
        _distribution(prefix, "rocm-sdk-libraries", libraries),
        _distribution(prefix, "unrelated", {"unrelated/lib.dll": b"MZ other"}),
    ]
    for arch in arches:
        distributions += [
            _distribution(
                prefix,
                f"rocm-sdk-device-{arch}",
                {
                    f"_rocm_sdk_libraries/bin/MIOpenCKGroupedConv_{arch}.dll": b"MZ ck",
                    f"_rocm_sdk_libraries/bin/hipblaslt/library/{arch}/TensileLibrary_lazy_{arch}.dat": b"t",
                    f"_rocm_sdk_libraries/.kpack/blas_lib_{arch}.kpack": b"k",
                    f"_rocm_sdk_libraries/.kpack/miopen_lib_{arch}.kpack": b"k",
                    f"_rocm_sdk_libraries/.devel_links/{arch}.json": b"{}",
                },
            ),
            _distribution(
                prefix,
                f"amd-torch-device-{arch}",
                {f"torch/.kpack/torch_{arch}.kpack": arch.encode()},
            ),
        ]
    return prefix, distributions, arches


def test_the_collector_keeps_the_runtime_in_its_package_folders(tmp_path, rocm_wheels):
    from collect_win_rocm_runtime import collect_runtime

    prefix, distributions, arches = rocm_wheels
    files = collect_runtime(
        tmp_path / "staging",
        torch_version="2.15.0+rocm10.2.0",
        prefix=prefix,
        distributions=distributions,
        arches=arches,
    )

    def placed(toc):
        return {f"{directory}/{Path(source).name}" for source, directory in toc}

    assert placed(files.binaries) == {
        "_rocm_sdk_core/bin/amdhip64_7.dll",
        "_rocm_sdk_core/bin/amd_comgr.dll",
        "_rocm_sdk_core/bin/rocm-openblas.dll",
        "_rocm_sdk_libraries/bin/MIOpen.dll",
        "_rocm_sdk_libraries/bin/libhipblaslt.dll",
        "_rocm_sdk_libraries/bin/rocblas.dll",
        "_rocm_sdk_libraries/bin/hipdnn_plugins/engines/miopen_plugin.dll",
        "_rocm_sdk_libraries/bin/MIOpenCKGroupedConv_gfx1100.dll",
        "_rocm_sdk_libraries/bin/MIOpenCKGroupedConv_gfx1201.dll",
    }
    assert placed(files.datas) == {
        "_rocm_sdk_core/bin/AMD.ROCM.Comgr.MANIFEST",
        "_rocm_sdk_core/lib/llvm/amdgcn/bitcode/ockl.bc",
        "_rocm_sdk_core/share/doc/amd_comgr/LICENSE.txt",
        "_rocm_sdk_libraries/bin/hipblaslt/library/gfx1100/TensileLibrary_lazy_gfx1100.dat",
        "_rocm_sdk_libraries/bin/hipblaslt/library/gfx1201/TensileLibrary_lazy_gfx1201.dat",
        "_rocm_sdk_libraries/.kpack/blas_lib_gfx1100.kpack",
        "_rocm_sdk_libraries/.kpack/blas_lib_gfx1201.kpack",
        "_rocm_sdk_libraries/.kpack/miopen_lib_gfx1100.kpack",
        "_rocm_sdk_libraries/.kpack/miopen_lib_gfx1201.kpack",
        "torch/.kpack/torch_gfx1100.kpack",
        "torch/.kpack/torch_gfx1201.kpack",
        "localsr/windows-rocm-runtime.json",
    }
    assert "_rocm_sdk_core" in files.hiddenimports
    assert "_rocm_sdk_libraries" in files.hiddenimports


def test_the_collector_refuses_a_changed_file_or_a_missing_target(tmp_path, rocm_wheels):
    from collect_win_rocm_runtime import collect_runtime

    prefix, distributions, arches = rocm_wheels
    with pytest.raises(RuntimeError, match="torch_gfx1030.kpack"):
        collect_runtime(
            tmp_path / "a",
            torch_version="2.15.0+rocm10.2.0",
            prefix=prefix,
            distributions=distributions,
            arches=(*arches, "gfx1030"),
        )
    (prefix / "Lib/site-packages/_rocm_sdk_core/bin/amdhip64_7.dll").write_bytes(b"MZ changed")
    with pytest.raises(RuntimeError, match="differs from its wheel RECORD"):
        collect_runtime(
            tmp_path / "b",
            torch_version="2.15.0+rocm10.2.0",
            prefix=prefix,
            distributions=distributions,
            arches=arches,
        )


def _tar(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def _conda(dll: bytes) -> bytes:
    # A .conda package is a zip of zstd tars; the test's "zstd" passes the tar through.
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as package:
        package.writestr("metadata.json", "{}")
        package.writestr("pkg-llvm-openmp.tar.zst", _tar({"Library/bin/libomp.dll": dll}))
        package.writestr(
            "info-llvm-openmp.tar.zst",
            _tar({"info/licenses/openmp/LICENSE.TXT": b"Apache License v2.0 with LLVM Exceptions"}),
        )
    return buffer.getvalue()


def test_the_engine_ships_llvms_openmp_runtime_in_place_of_microsofts(tmp_path, monkeypatch):
    import collect_win_rocm_runtime as collector

    package = _conda(b"MZ llvm libomp")
    monkeypatch.setattr(collector, "LLVM_OPENMP_SHA256", hashlib.sha256(package).hexdigest())
    monkeypatch.setattr(
        collector, "LLVM_OPENMP_DLL_SHA256", hashlib.sha256(b"MZ llvm libomp").hexdigest()
    )
    urls = []

    def download(url):
        urls.append(url)
        return package

    dll, licence = collector.llvm_openmp(tmp_path, download=download, decompress=lambda d: d)
    assert urls == [collector.LLVM_OPENMP_URL]
    assert urls[0].startswith("https://conda.anaconda.org/conda-forge/win-64/llvm-openmp-23.1.7-")
    assert dll.name == "libomp140.x86_64.dll"
    assert dll.read_bytes() == b"MZ llvm libomp"
    assert "LLVM Exceptions" in licence.read_text()

    analysis = [
        ("torch\\lib\\torch_cpu.dll", "C:/venv/torch/lib/torch_cpu.dll", "BINARY"),
        ("torch\\lib\\libomp140.x86_64.dll", "C:/venv/torch/lib/libomp140.x86_64.dll", "BINARY"),
    ]
    assert collector.replace_microsoft_openmp(analysis, dll) == [
        analysis[0],
        ("torch\\lib\\libomp140.x86_64.dll", str(dll), "BINARY"),
    ]
    with pytest.raises(RuntimeError, match="Expected one torch/lib/libomp140.x86_64.dll"):
        collector.replace_microsoft_openmp(analysis[:1], dll)


def test_the_openmp_runtime_must_match_its_pins(tmp_path, monkeypatch):
    import collect_win_rocm_runtime as collector

    package = _conda(b"MZ other build")
    with pytest.raises(RuntimeError, match="package differs from its pinned hash"):
        collector.llvm_openmp(tmp_path, download=lambda _url: package, decompress=lambda d: d)
    monkeypatch.setattr(collector, "LLVM_OPENMP_SHA256", hashlib.sha256(package).hexdigest())
    with pytest.raises(RuntimeError, match="DLL differs from its pinned hash"):
        collector.llvm_openmp(tmp_path, download=lambda _url: package, decompress=lambda d: d)


def test_the_windows_rocm_editing_runtime_is_upstreams_vulkan_build():
    import build_edit_runtime

    asset = build_edit_runtime.prebuilt_asset("win32", "VULKAN", arch="x86_64")
    assert asset == (
        "sd-master-f036d77-bin-win-vulkan-x64.zip",
        "2f5baa151464545569d28b6c930aae47af92354aa0089e988151b1659279cfd2",
    )
    assert build_edit_runtime.prebuilt_asset("win32", "ROCM", arch="x86_64") is None


def test_the_rocm_engine_payload_names_its_own_backend(monkeypatch) -> None:
    import build_tauri_preview

    monkeypatch.setenv("LOCALSR_UPDATE_BACKEND", "rocm")
    assert build_tauri_preview.external_payload_backend() == "ROCM"
    monkeypatch.setenv("LOCALSR_UPDATE_BACKEND", "cuda")
    assert build_tauri_preview.external_payload_backend() == "CUDA"
    # A local build without CI's edition variables is the CUDA edition.
    monkeypatch.delenv("LOCALSR_UPDATE_BACKEND")
    assert build_tauri_preview.external_payload_backend() == "CUDA"


def test_packaged_probe_checks_directml_beside_rocm_on_a_runner_without_an_amd_gpu(
    windows_rocm_engine, monkeypatch
):
    # The installer smoke test's --backend-probe AMD-ROCm: no HIP device, no AMD adapter.
    import onnxruntime

    from localsr.core import backend_validation

    windows_rocm_engine["hip_started"] = False
    monkeypatch.setattr(windows_rocm, "runtime_check", lambda _torch, _ort: [])
    # The OpenVINO plugin check has its own tests (tests/test_onnx_runtime.py).
    monkeypatch.setattr(backend_validation, "_check_openvino_plugin", lambda *_a, **_k: None)
    monkeypatch.setattr(onnxruntime, "disable_telemetry_events", lambda: None)
    monkeypatch.setattr(
        onnxruntime,
        "get_available_providers",
        lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
    )

    result = backend_validation.probe("AMD-ROCm")

    assert result["devices"] == ["cpu"]
    assert result["gpu_fallback"] is None
    assert result["fallback_device"] == "cpu"
    assert result["runtime_verified"] is True

    monkeypatch.setattr(onnxruntime, "get_available_providers", lambda: ["CPUExecutionProvider"])
    with pytest.raises(RuntimeError, match="Windows ROCm artifact lacks its DirectML fallback"):
        backend_validation.probe("AMD-ROCm")
