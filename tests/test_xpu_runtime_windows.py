"""The Windows Intel XPU edition collects and checks the oneAPI DLLs from Library/bin."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import sys
from importlib.metadata import PathDistribution
from pathlib import Path

import pytest

from localsr.core.xpu_runtime import MANIFEST_NAME, verify_bundled_runtime

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from collect_xpu_runtime import collect_runtime, keep_windows_binaries
from verify_shipped_binaries import _verify_intel_xpu_byte_identity

TORCH_VERSION = "2.15.0+xpu"


def pe(machine: int = 0x8664, payload: bytes = b"") -> bytes:
    header = bytearray(0x80)
    header[:2] = b"MZ"
    header[0x3C:0x40] = (0x40).to_bytes(4, "little")
    header[0x40:0x44] = b"PE\0\0"
    header[0x44:0x46] = machine.to_bytes(2, "little")
    return bytes(header) + payload


def _record_digest(content: bytes) -> str:
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode("ascii")
    return f"sha256={digest}"


def windows_distribution(prefix: Path, name: str, files: dict[str, bytes]) -> PathDistribution:
    """A wheel installed into a Windows venv: data files land in <prefix>/Library/bin."""
    site = prefix / "Lib/site-packages"
    info = site / f"{name.replace('-', '_')}-2026.1.2.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: 2026.1.2\n")
    records = []
    for rel_name, content in files.items():
        path = prefix / rel_name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        records.append(
            f"{os.path.relpath(path, site).replace(os.sep, '/')},{_record_digest(content)},"
            f"{len(content)}\n"
        )
    (info / "RECORD").write_text("".join(records))
    return PathDistribution(info)


def dlls(*names: str) -> dict[str, bytes]:
    return {f"Library/bin/{name}": pe(payload=name.encode()) for name in names}


# File names as listed in the pinned win_amd64 wheels (2026-12-24).
WHEELS = {
    "intel-sycl-rt": (
        "sycl9.dll",
        "sycl9d.dll",
        "sycl9-preview.dll",
        "sycl9-previewd.dll",
        "sycl-jit.dll",
        "pstloffload.dll",
        "pstloffloadd.dll",
    ),
    "intel-cmplr-lib-ur": (
        "ur_adapter_level_zero.dll",
        "ur_adapter_opencl.dll",
        "ur_loader.dll",
        "ur_win_proxy_loader.dll",
        "ur_win_proxy_loaderd.dll",
    ),
    "intel-cmplr-lib-rt": (
        "libircmd.dll",
        "libirngmd.dll",
        "libmmd.dll",
        "libmmdd.dll",
        "qkmalloc.dll",
        "svml_dispmd.dll",
        "ur_adapter_level_zero_v2.dll",
        "xptifw.dll",
        "xptifwd.dll",
    ),
    "intel-openmp": ("libiomp5md.dll", "libiompstubs5md.dll"),
    "intel-opencl-rt": ("intelocl64.dll", "OpenCL.dll"),
    "mkl": (
        "libimalloc.dll",
        "mkl_avx10.3.dll",
        "mkl_avx2.3.dll",
        "mkl_avx512.3.dll",
        "mkl_blacs_lp64.2.dll",
        "mkl_cdft_core.2.dll",
        "mkl_core.3.dll",
        "mkl_def.3.dll",
        "mkl_intel_thread.3.dll",
        "mkl_mc3.3.dll",
        "mkl_rt.3.dll",
        "mkl_scalapack_lp64.2.dll",
        "mkl_sequential.3.dll",
        "mkl_tbb_thread.3.dll",
        "mkl_vml_avx10.3.dll",
        "mkl_vml_avx2.3.dll",
        "mkl_vml_avx512.3.dll",
        "mkl_vml_cmpt.3.dll",
        "mkl_vml_def.3.dll",
        "mkl_vml_mc3.3.dll",
    ),
    "onemkl-sycl-blas": ("mkl_sycl_blas.6.dll",),
    "onemkl-sycl-dft": ("mkl_sycl_dft.6.dll",),
    "onemkl-sycl-lapack": ("mkl_sycl_lapack.6.dll",),
    "onemkl-sycl-rng": ("mkl_sycl_rng.6.dll",),
    "intel-pti": ("pti_view-1.dll", "pti.dll"),
    "umf": ("umf.dll", "umfd.dll"),
    "tcmlib": ("libhwloc-15.dll", "tcm.dll", "tcm_debug.dll"),
    "tbb": ("tbb12.dll", "tbbbind_2_5.dll", "tbbmalloc.dll", "tbbmalloc_proxy.dll"),
}

EXPECTED = {
    "sycl9.dll",
    "ur_win_proxy_loader.dll",
    "ur_loader.dll",
    "ur_adapter_level_zero.dll",
    "ur_adapter_level_zero_v2.dll",
    "ur_adapter_opencl.dll",
    "libmmd.dll",
    "mkl_core.3.dll",
    "mkl_tbb_thread.3.dll",
    "mkl_def.3.dll",
    "mkl_mc3.3.dll",
    "mkl_avx2.3.dll",
    "mkl_avx512.3.dll",
    "mkl_avx10.3.dll",
    "mkl_vml_def.3.dll",
    "mkl_vml_mc3.3.dll",
    "mkl_vml_avx2.3.dll",
    "mkl_vml_avx512.3.dll",
    "mkl_vml_avx10.3.dll",
    "mkl_vml_cmpt.3.dll",
    "mkl_sycl_blas.6.dll",
    "mkl_sycl_dft.6.dll",
    "mkl_sycl_lapack.6.dll",
    "pti_view-1.dll",
    "umf.dll",
    "libhwloc-15.dll",
    "tbb12.dll",
}


@pytest.fixture
def windows_runtime(tmp_path: Path):
    prefix = tmp_path / "venv"
    notices = {"intel-pti": {"Library/share/doc/intel-pti/LICENSE.txt": b"MIT License"}}
    distributions = [
        windows_distribution(prefix, name, {**dlls(*names), **notices.get(name, {})})
        for name, names in WHEELS.items()
    ]
    return prefix, distributions


def collect(tmp_path: Path, windows_runtime):
    prefix, distributions = windows_runtime
    return collect_runtime(
        tmp_path / "staging",
        torch_version=TORCH_VERSION,
        prefix=prefix,
        distributions=distributions,
        platform="windows",
    )


def assemble(tmp_path: Path, windows_runtime) -> Path:
    files = collect(tmp_path, windows_runtime)
    root = tmp_path / "engine/_internal"
    for source, directory in files.binaries + files.datas:
        destination = root / directory / Path(source).name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    return root


def test_collects_the_measured_dll_closure_into_library_bin(
    tmp_path: Path, windows_runtime
) -> None:
    files = collect(tmp_path, windows_runtime)

    assert {Path(source).name for source, _ in files.binaries} == EXPECTED
    assert {directory for _, directory in files.binaries} == {"Library/bin"}
    # Debug builds, SYCL JIT and preview, tracing, CPU OpenCL, a second OpenMP and the
    # unused oneMKL and TBB libraries stay out.
    collected = {Path(source).name for source, _ in files.binaries}
    for left_out in (
        "sycl9d.dll",
        "sycl-jit.dll",
        "sycl9-preview.dll",
        "ur_win_proxy_loaderd.dll",
        "xptifw.dll",
        "svml_dispmd.dll",
        "libiomp5md.dll",
        "OpenCL.dll",
        "mkl_rt.3.dll",
        "mkl_intel_thread.3.dll",
        "mkl_sycl_rng.6.dll",
        "pti.dll",
        "tcm.dll",
        "tbbmalloc.dll",
    ):
        assert left_out not in collected
    assert "intel-openmp" not in files.metadata_names
    assert "intel-opencl-rt" not in files.metadata_names

    manifest = json.loads((tmp_path / "staging" / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert manifest["platform"] == "windows"
    assert manifest["library_dir"] == "Library/bin"
    assert set(manifest["file_hashes"]) == EXPECTED
    assert manifest["file_hashes"]["sycl9.dll"]["record_path"] == "../../Library/bin/sycl9.dll"
    assert ("licenses/intel/intel-pti/Library/share/doc/intel-pti") in {
        directory for _, directory in files.datas
    }


def test_the_frozen_engine_checks_the_windows_dlls_without_a_gpu(
    tmp_path: Path, windows_runtime
) -> None:
    root = assemble(tmp_path, windows_runtime)

    result = verify_bundled_runtime(root, TORCH_VERSION)

    assert result["xpu_runtime_platform"] == "windows"
    assert result["xpu_runtime_files_verified"] is True


def test_the_frozen_engine_rejects_a_changed_or_wrong_architecture_dll(
    tmp_path: Path, windows_runtime
) -> None:
    root = assemble(tmp_path, windows_runtime)
    (root / "Library/bin/ur_loader.dll").write_bytes(pe(payload=b"patched"))
    with pytest.raises(RuntimeError, match="ur_loader.dll"):
        verify_bundled_runtime(root, TORCH_VERSION)

    root = assemble(tmp_path / "arm", windows_runtime)
    manifest_path = root / "localsr" / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    arm64 = pe(machine=0xAA64, payload=b"sycl9.dll")
    (root / "Library/bin/sycl9.dll").write_bytes(arm64)
    manifest["file_hashes"]["sycl9.dll"]["sha256"] = hashlib.sha256(arm64).hexdigest()
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(RuntimeError, match="not an x64 DLL: sycl9.dll"):
        verify_bundled_runtime(root, TORCH_VERSION)


def test_the_frozen_engine_rejects_a_manifest_that_moves_the_dlls(
    tmp_path: Path, windows_runtime
) -> None:
    root = assemble(tmp_path, windows_runtime)
    manifest_path = root / "localsr" / MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["library_dir"] = "../outside"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(RuntimeError, match="unknown platform or folder"):
        verify_bundled_runtime(root, TORCH_VERSION)


def test_collection_refuses_a_windows_runtime_without_the_level_zero_adapter(
    tmp_path: Path,
) -> None:
    prefix = tmp_path / "venv"
    distributions = [
        windows_distribution(prefix, "intel-sycl-rt", dlls("sycl9.dll")),
        windows_distribution(
            prefix,
            "intel-cmplr-lib-ur",
            dlls("ur_loader.dll", "ur_win_proxy_loader.dll", "ur_adapter_opencl.dll"),
        ),
    ]
    with pytest.raises(RuntimeError, match="ur_adapter_level_zero"):
        collect_runtime(
            tmp_path / "staging",
            torch_version=TORCH_VERSION,
            prefix=prefix,
            distributions=distributions,
            platform="windows",
        )


def test_release_gate_checks_the_library_bin_copies_byte_for_byte(
    tmp_path: Path, windows_runtime
) -> None:
    root = assemble(tmp_path, windows_runtime)
    tree = root.parent.parent
    sycl = root / "Library/bin/sycl9.dll"

    assert (
        _verify_intel_xpu_byte_identity(
            [tree], [("engine/_internal/Library/bin/sycl9.dll", sycl, "intel-xpu")]
        )
        == []
    )

    (root / "Library/bin/umf.dll").write_bytes(pe(payload=b"changed"))
    mismatches = _verify_intel_xpu_byte_identity([tree], [])
    assert [item["file"] for item in mismatches] == ["engine/_internal/Library/bin/umf.dll"]


def test_the_build_ships_only_the_allowlisted_library_bin_copies(tmp_path: Path) -> None:
    library_bin = tmp_path / "venv/Library/bin"
    torch_lib = tmp_path / "venv/Lib/site-packages/torch/lib"
    for folder, name in (
        (library_bin, "sycl9.dll"),
        (library_bin, "OpenCL.dll"),
        (library_bin, "mkl_intel_thread.3.dll"),
        (library_bin, "libiomp5md.dll"),
        (torch_lib, "torch_xpu.dll"),
        (torch_lib, "libiomp5md.dll"),
    ):
        folder.mkdir(parents=True, exist_ok=True)
        (folder / name).write_bytes(pe())
    entries = [
        ("Library\\bin\\sycl9.dll", str(library_bin / "sycl9.dll"), "BINARY"),
        # The PE dependency scan's second copy.
        ("sycl9.dll", str(library_bin / "sycl9.dll"), "BINARY"),
        ("OpenCL.dll", str(library_bin / "OpenCL.dll"), "BINARY"),
        # What hook-torch sweeps from mkl and intel-openmp (seen on the 24 Dec CI run).
        ("mkl_intel_thread.3.dll", str(library_bin / "mkl_intel_thread.3.dll"), "BINARY"),
        ("libiomp5md.dll", str(library_bin / "libiomp5md.dll"), "BINARY"),
        ("torch/lib/torch_xpu.dll", str(torch_lib / "torch_xpu.dll"), "BINARY"),
        ("torch/lib/libiomp5md.dll", str(torch_lib / "libiomp5md.dll"), "BINARY"),
    ]

    kept, dropped = keep_windows_binaries(entries, library_bin, {"sycl9.dll"})

    assert [entry[0] for entry in kept] == [
        "Library\\bin\\sycl9.dll",
        "torch/lib/torch_xpu.dll",
        "torch/lib/libiomp5md.dll",
    ]
    assert dropped == ["OpenCL.dll", "libiomp5md.dll", "mkl_intel_thread.3.dll", "sycl9.dll"]


def test_the_worker_spec_collects_the_windows_runtime_only_for_an_xpu_torch() -> None:
    spec = (Path(__file__).resolve().parents[1] / "packaging/tauri_worker.spec").read_text(
        encoding="utf-8"
    )
    windows_block = spec[spec.index('if sys.platform == "win32" and "+xpu"') :]
    assert 'platform="windows"' in windows_block.split("analysis = Analysis(")[0]
    assert "keep_windows_binaries(" in spec


def test_every_collected_dll_has_exactly_one_licence_entry() -> None:
    from verify_shipped_binaries import compile_glob

    manifest = json.loads(
        (Path(__file__).resolve().parents[1] / "packaging/third-party/binaries.json").read_text(
            encoding="utf-8"
        )
    )
    windows = [
        (entry, compile_glob(entry["glob"], case_insensitive=True))
        for entry in manifest["entries"]
        if "windows" in entry["platforms"]
    ]
    for name in sorted(EXPECTED) + ["../../torch/lib/torch_xpu.dll", "../../torch/lib/c10_xpu.dll"]:
        canonical = os.path.normpath(f"engine/_internal/Library/bin/{name}").replace(os.sep, "/")
        hits = [entry for entry, regex in windows if regex.match(canonical)]
        assert len(hits) == 1, (canonical, [entry["id"] for entry in hits])
        if "Library/bin" in canonical:
            assert hits[0]["id"].startswith("intel-xpu-") and hits[0]["review_on_new"] is True
            assert "Windows Intel XPU Labs edition" in hits[0]["notice"]
