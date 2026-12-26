"""Verify bundle-trim rules in packaging/tauri_worker.spec and dependency hygiene."""

from __future__ import annotations

import ast
import json
import os
import re
import subprocess
import sys
import tomllib
from importlib import metadata
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]


def _spec_excludes(spec_path: Path) -> set[str]:
    tree = ast.parse(spec_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "Analysis":
            for keyword in node.keywords:
                if keyword.arg == "excludes" and isinstance(keyword.value, (ast.List, ast.Tuple)):
                    return {
                        elt.value
                        for elt in keyword.value.elts
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                    }
    raise AssertionError("Analysis(..., excludes=[...]) not found in tauri_worker.spec")


def test_tauri_worker_spec_excludes_unused_bundle_bloat():
    spec_path = ROOT / "packaging" / "tauri_worker.spec"
    spec_text = spec_path.read_text(encoding="utf-8")
    excludes = _spec_excludes(spec_path)

    assert "hf_xet" in excludes
    assert "coremltools.test" in excludes
    # torch/bin/protoc* is a C++ build tool (8 MB) never called at runtime; torch_shm_manager stays.
    assert "torch/bin/protoc" in spec_text
    # macOS .dSYM relocation bundles (e.g. pyobjc-core) are debug metadata, never loaded at runtime.
    assert ".dsym" in spec_text.lower()


def test_runtime_imports_succeed_without_excluded_bundle_packages():
    """Verify diffusers, huggingface_hub, and coremltools (when installed) import cleanly
    when hf_xet and coremltools tests are absent from both sys.meta_path and package metadata."""
    code = r"""
import importlib.abc
import importlib.metadata as md
import importlib.util
import json
import sys

orig_dist = md.distribution
def fake_dist(name):
    if name.lower().replace("_", "-") == "hf-xet":
        raise md.PackageNotFoundError(name)
    return orig_dist(name)
md.distribution = fake_dist

class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path, target=None):
        if fullname == "hf_xet" or fullname.startswith("hf_xet."):
            raise ModuleNotFoundError(f"Blocked: {fullname}")
        if fullname == "coremltools.test" or fullname.startswith("coremltools.test."):
            raise ModuleNotFoundError(f"Blocked: {fullname}")
        if fullname.startswith("coremltools.") and (".tests." in fullname or fullname.endswith(".tests")):
            raise ModuleNotFoundError(f"Blocked: {fullname}")
        return None

sys.meta_path.insert(0, Blocker())

checked = []
if importlib.util.find_spec("diffusers") is not None:
    import diffusers  # noqa: F401
    from diffusers.models.autoencoders.autoencoder_kl import AutoencoderKL  # noqa: F401
    from diffusers.models.transformers.transformer_kandinsky import (  # noqa: F401
        Kandinsky5Attention,
        Kandinsky5RoPE3D,
    )
    import huggingface_hub  # noqa: F401
    checked.append("diffusers")
if importlib.util.find_spec("coremltools") is not None:
    import coremltools  # noqa: F401
    import coremltools.converters.mil  # noqa: F401
    import coremltools.models  # noqa: F401
    checked.append("coremltools")
print(json.dumps({"checked": checked}))
"""
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONUTF8="1")
    completed = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=env,
        timeout=60,
        check=False,
    )
    assert completed.returncode == 0, completed.stderr[-4000:]
    result = json.loads(completed.stdout.strip().splitlines()[-1])
    assert result["checked"], "Expected at least one optional runtime package to be checked"


def _dist_name(requirement: str) -> str:
    return re.split(r"[<>=!~;\s\[]", requirement, maxsplit=1)[0].strip().lower().replace("_", "-")


def test_pyproject_optional_dependencies_do_not_duplicate_core():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    core = {_dist_name(req) for req in data["project"]["dependencies"]}
    duplicates: dict[str, list[str]] = {}
    for extra, reqs in data["project"].get("optional-dependencies", {}).items():
        overlap = sorted(core & {_dist_name(req) for req in reqs})
        if overlap:
            duplicates[extra] = overlap
    assert duplicates == {}, f"Optional extras duplicate core dependencies: {duplicates}"


def _unused_bundle_entry_rule():
    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index("def _is_unused_bundle_entry(")
    end = spec_text.index("\n\n\n", start)
    namespace = {"Path": Path, "separate_mlx": False}
    exec(spec_text[start:end], namespace)
    return namespace["_is_unused_bundle_entry"]


def test_cuda_bundle_drops_the_nvshmem_network_transports_but_keeps_nvshmem():
    # torch 2.15's CUDA wheels bring NVSHMEM's multi-node transport plugins. The libfabric one
    # links libfabric.so.1, which no desktop has, so linuxdeploy refused the Linux CUDA AppImage.
    unused = _unused_bundle_entry_rule()
    for name in ("libfabric", "ibrc", "ibgda", "ibdevx", "ucx"):
        assert unused(f"nvidia/nvshmem/lib/nvshmem_transport_{name}.so.6")
    # Its bootstrap plugins for MPI, PMIx and OpenSHMEM link cluster libraries the same way.
    for name in ("mpi", "pmix", "shmem", "pmi", "pmi2", "uid"):
        assert unused(f"nvidia/nvshmem/lib/nvshmem_bootstrap_{name}.so.3")
    assert not unused("nvidia/nvshmem/lib/libnvshmem_host.so.3")
    assert not unused("nvidia/cudnn/lib/libcudnn_ops.so.9")


def _run_spec_binary_filters(entries: list[tuple[str, str, str]]) -> list[tuple[str, str, str]]:
    """Execute the actual analysis.binaries filter block from packaging/tauri_worker.spec."""
    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index("# OpenCV's Windows wheel loads FFmpeg")
    end = spec_text.index("pyz = PYZ(analysis.pure)", start)

    class _FakeAnalysis:
        def __init__(self, binaries: list[tuple[str, str, str]]) -> None:
            self.binaries = binaries

    analysis = _FakeAnalysis(list(entries))
    namespace = {
        "Path": Path,
        "TOC": list,
        "analysis": analysis,
        "metadata": metadata,
        "separate_mlx": False,
        "sys": sys,
    }
    exec(spec_text[start:end], namespace)
    return list(analysis.binaries)


def test_tauri_worker_spec_excludes_windows_system_dlls_on_synthetic_toc():
    """Licence review L-6: exclude non-redistributable Windows OS system DLLs from the engine
    while keeping redistributable Microsoft VC++ runtime and DirectML DLLs. dbghelp.dll is
    excluded too (lane 434): Windows loads its own System32 copy."""
    excluded = [
        ("WINTRUST.dll", r"C:\Windows\System32\WINTRUST.dll", "BINARY"),
        (
            "api-ms-win-core-fibers-l1-1-1.dll",
            r"C:\Windows\System32\api-ms-win-core-fibers-l1-1-1.dll",
            "BINARY",
        ),
        (
            "api-ms-win-core-kernel32-legacy-l1-1-1.dll",
            r"C:\Windows\System32\api-ms-win-core-kernel32-legacy-l1-1-1.dll",
            "BINARY",
        ),
        (
            "api-ms-win-core-sysinfo-l1-2-0.dll",
            r"C:\Windows\System32\api-ms-win-core-sysinfo-l1-2-0.dll",
            "BINARY",
        ),
        (
            "api-ms-win-eventing-provider-l1-1-0.dll",
            r"C:\Windows\System32\api-ms-win-eventing-provider-l1-1-0.dll",
            "BINARY",
        ),
        (
            "api-ms-win-crt-runtime-l1-1-0.dll",
            r"C:\Program Files (x86)\Windows Kits\10\api-ms-win-crt-runtime-l1-1-0.dll",
            "BINARY",
        ),
        (
            "ext-ms-win-ntuser-window-l1-1-0.dll",
            r"C:\Windows\System32\ext-ms-win-ntuser-window-l1-1-0.dll",
            "BINARY",
        ),
        ("CRYPT32.dll", r"C:\Windows\System32\CRYPT32.dll", "BINARY"),
        (
            "dbghelp.dll",
            r"C:\Program Files (x86)\Windows Kits\10\bin\10.0.26100.0\x64\dbghelp.dll",
            "BINARY",
        ),
        (r"nested\DBGHELP.DLL", r"C:\Windows Kits\dbghelp.dll", "BINARY"),
        ("ucrtbase.dll", r"C:\Windows\System32\ucrtbase.dll", "BINARY"),
        (r"nested\WINTRUST.dll", r"C:\Windows\System32\WINTRUST.dll", "BINARY"),
    ]
    kept = [
        ("vcruntime140.dll", r"C:\Python311\vcruntime140.dll", "BINARY"),
        ("vcruntime140_1.dll", r"C:\Python311\vcruntime140_1.dll", "BINARY"),
        ("msvcp140.dll", r"C:\Windows\System32\msvcp140.dll", "BINARY"),
        ("MSVCP140_1.dll", r"C:\Windows\System32\MSVCP140_1.dll", "BINARY"),
        ("MSVCP140_ATOMIC_WAIT.dll", r"C:\Windows\System32\MSVCP140_ATOMIC_WAIT.dll", "BINARY"),
        ("MSVCP140_CODECVT_IDS.dll", r"C:\Windows\System32\MSVCP140_CODECVT_IDS.dll", "BINARY"),
        ("VCOMP140.DLL", r"C:\Windows\System32\VCOMP140.DLL", "BINARY"),
        ("concrt140.dll", r"C:\Windows\System32\concrt140.dll", "BINARY"),
        (
            "onnx.libs/msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll",
            r"C:\venv\onnx.libs\msvcp140-a4c2229bdc2a2a630acdc095b4d86008.dll",
            "BINARY",
        ),
        (
            "onnxruntime/capi/DirectML.dll",
            r"C:\venv\onnxruntime\capi\DirectML.dll",
            "BINARY",
        ),
        ("python311.dll", r"C:\Python311\python311.dll", "BINARY"),
        ("torch/lib/torch_cpu.dll", r"C:\venv\torch\lib\torch_cpu.dll", "BINARY"),
        ("av.libs/avcodec-62.dll", r"C:\venv\av.libs\avcodec-62.dll", "BINARY"),
    ]

    filtered = _run_spec_binary_filters(excluded + kept)
    filtered_names = [entry[0] for entry in filtered]

    for dest, _, _ in excluded:
        assert dest not in filtered_names, f"Windows system DLL was not excluded: {dest}"
    assert filtered_names == [dest for dest, _, _ in kept]


def test_tauri_worker_spec_drops_torch_bin_tests_on_all_platforms():
    # Native executables may enter Analysis as BINARY or DATA. The shared rule
    # is applied to both TOCs, independent of the build platform.
    unused = _unused_bundle_entry_rule()
    excluded = (
        "torch/bin/FileStoreTest",
        "torch/bin/TCPStoreTest",
        "torch/test/basic",
        "torch/test/ActivityProfilerControllerTest",
        r"torch\test\c10_ArrayRef_test.exe",
        "torch/bin/test_api",
        r"torch\bin\FileStoreTest.exe",
        r"torch\bin\test_api.exe",
    )
    for dest in excluded:
        assert unused(dest), dest
        assert not _run_spec_binary_filters([(dest, dest, "BINARY")]), dest
    kept = ("torch/bin/torch_shm_manager", r"torch\bin\torch_shm_manager.exe")
    for dest in kept:
        assert not unused(dest)
        assert _run_spec_binary_filters([(dest, dest, "BINARY")])

    # Exercise the data TOC too: the PyInstaller torch hook collects extensionless
    # test executables via collect_data_files, then Analysis classifies the entries.
    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index("kept_analysis_datas = [")
    end = spec_text.index("analysis.datas = TOC(", start)
    analysis = SimpleNamespace(datas=[(dest, dest, "DATA") for dest in excluded + kept])
    namespace = {"analysis": analysis, "_is_unused_bundle_entry": unused}
    exec(spec_text[start:end], namespace)
    assert namespace["kept_analysis_datas"] == [(dest, dest, "DATA") for dest in kept]


def test_tauri_worker_spec_xpu_rewrites_venv_libopencl_to_system_ocl_icd(tmp_path: Path):
    """On Linux XPU builds, tauri_worker.spec must swap the venv's intel-opencl-rt
    libOpenCL.so.1 for Ubuntu's /usr/lib/x86_64-linux-gnu/libOpenCL.so.1."""
    venv_root = tmp_path / "venv"
    venv_opencl = venv_root / "lib" / "libOpenCL.so.1"
    venv_opencl.parent.mkdir(parents=True)
    venv_opencl.write_bytes(b"\x7fELFintel-opencl")

    system_opencl_real = tmp_path / "usr" / "lib" / "x86_64-linux-gnu" / "libOpenCL.so.1.0.0"
    system_opencl_real.parent.mkdir(parents=True)
    system_opencl_real.write_bytes(b"\x7fELFubuntu-ocl-icd")
    system_opencl = system_opencl_real.with_name("libOpenCL.so.1")
    system_opencl.symlink_to(system_opencl_real.name)

    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    start = spec_text.index("# OpenCV's Windows wheel loads FFmpeg")
    end = spec_text.index("pyz = PYZ(analysis.pure)", start)

    def _mapped_path(raw):
        text = str(raw)
        if text == "/usr/lib/x86_64-linux-gnu/libOpenCL.so.1":
            return system_opencl
        return Path(raw)

    analysis = SimpleNamespace(
        binaries=[
            ("libOpenCL.so.1", str(venv_opencl), "BINARY"),
            ("libsycl.so.9", str(venv_root / "lib" / "libsycl.so.9"), "BINARY"),
        ]
    )
    namespace = {
        "Path": _mapped_path,
        "TOC": list,
        "analysis": analysis,
        "metadata": SimpleNamespace(version=lambda name: "2.15.0+xpu"),
        "separate_mlx": False,
        "sys": SimpleNamespace(platform="linux", prefix=str(venv_root)),
    }
    exec(spec_text[start:end], namespace)

    assert analysis.binaries == [
        ("libOpenCL.so.1", str(system_opencl_real.resolve()), "BINARY"),
        ("libsycl.so.9", str(venv_root / "lib" / "libsycl.so.9"), "BINARY"),
    ]
