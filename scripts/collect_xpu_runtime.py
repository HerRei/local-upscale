"""Collect the explicit runtime allowlist of Intel oneAPI libraries outside torch/lib.

The UR adapters and oneMKL CPU ISA dispatch kernels are loaded dynamically via
dlopen, so PyInstaller's ELF dependency scan cannot discover all of them. Rather
than taking every .so from every Intel distribution, this collector enforces an
explicit per-distribution runtime allowlist verified from ELF DT_NEEDED and
dlopen inspection of torch+xpu and its pinned Intel wheels, and verifies every
collected file's SHA-256 against its wheel RECORD hash.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from importlib.metadata import Distribution
from pathlib import Path

from localsr.core.xpu_runtime import (
    MANIFEST_NAME,
    REQUIRED_DISTRIBUTIONS,
    WINDOWS_LIBRARY_DIR,
    require_runtime_libraries,
)

# Explicit per-distribution runtime library allowlist, verified from ELF DT_NEEDED
# and dlopen inspection of torch==2.15.0+xpu and its pinned Intel wheels.
# Patterns match only the runtime SONAME (no unversioned/patch duplicates, no
# compiler plugins such as icx-lto.so, no sanitizers, no CPU OpenCL runtime
# intel-opencl-rt, no intel-openmp, no impi-rt, no tbb, no libccl.so.1).
ALLOWED_RUNTIME_LIBRARIES: dict[str, tuple[re.Pattern[str], ...]] = {
    "intel-sycl-rt": (re.compile(r"^libsycl\.so\.[0-9]+$"),),
    "intel-cmplr-lib-ur": (
        re.compile(r"^libur_loader\.so\.[0-9]+$"),
        re.compile(r"^libur_adapter_level_zero\.so\.[0-9]+$"),
        re.compile(r"^libur_adapter_level_zero_v2\.so\.[0-9]+$"),
        re.compile(r"^libur_adapter_opencl\.so\.[0-9]+$"),
    ),
    "intel-cmplr-lib-rt": (
        re.compile(r"^libimf\.so$"),
        re.compile(r"^libintlc\.so\.[0-9]+$"),
        re.compile(r"^libirng\.so$"),
        re.compile(r"^libsvml\.so$"),
    ),
    "mkl": (
        # Direct DT_NEEDED of libtorch_xpu.so
        re.compile(r"^libmkl_core\.so\.[0-9]+$"),
        re.compile(r"^libmkl_intel_lp64\.so\.[0-9]+$"),
        re.compile(r"^libmkl_gnu_thread\.so\.[0-9]+$"),
        # CPU ISA dispatch kernels dlopen'd by libmkl_core at runtime
        re.compile(r"^libmkl_(?:def|mc3|avx2|avx512|avx10)\.so\.[0-9]+$"),
        re.compile(r"^libmkl_vml_(?:def|mc3|avx2|avx512|avx10|cmpt)\.so\.[0-9]+$"),
    ),
    "onemkl-sycl-blas": (re.compile(r"^libmkl_sycl_blas\.so\.[0-9]+$"),),
    "onemkl-sycl-dft": (re.compile(r"^libmkl_sycl_dft\.so\.[0-9]+$"),),
    "onemkl-sycl-lapack": (re.compile(r"^libmkl_sycl_lapack\.so\.[0-9]+$"),),
    # 140 KB dispatcher shim (direct DT_NEEDED of libtorch_xpu.so); excludes 206 MB libccl.so.1.
    "oneccl": (re.compile(r"^libccl\.so\.2$"),),
    "intel-pti": (re.compile(r"^libpti_view\.so\.[0-9]+$"),),
    "umf": (re.compile(r"^libumf\.so\.[0-9]+$"),),
    # Direct DT_NEEDED of libumf.so.1; excludes libtcm*.so* and libtcm_debug*.so*.
    "tcmlib": (re.compile(r"^libhwloc\.so\.[0-9]+$"),),
}

# Windows x64 (windows-x86_64-xpu): the PE import closure of torch==2.15.0+xpu's torch/lib
# DLLs into the pinned Intel wheels' Library/bin, read from their import and delay-import
# tables, plus the DLLs that are loaded by name at run time:
#   torch_xpu.dll  -> sycl9, mkl_sycl_{blas,dft,lapack}.6, libmmd
#   torch_cpu.dll  -> sycl9, pti_view-1 (libiomp5md and uv come from torch/lib itself)
#   sycl9.dll      -> ur_win_proxy_loader, libmmd; it loads ur_loader, which loads the
#                     Level Zero (v1 and v2) and OpenCL adapters (each -> umf -> libhwloc-15)
#   mkl_sycl_*.dll -> mkl_core.3, delay-loaded mkl_tbb_thread.3 (-> tbb12); mkl_core loads
#                     the CPU ISA kernels (mkl_def/mc3/avx2/avx512/avx10, vml) by name
# Left out: debug builds (*d.dll), SYCL preview and JIT libraries (sycl-jit.dll is 139 MB),
# XPTI tracing, Intel's CPU OpenCL runtime and its OpenCL.dll (the GPU driver installs the
# system ICD loader), intel-openmp (torch/lib ships its own libiomp5md.dll), oneMKL's MPI,
# ScaLAPACK, RNG and sparse SYCL libraries, and the tcm/tbbbind/tbbmalloc libraries.
ALLOWED_WINDOWS_RUNTIME_LIBRARIES: dict[str, tuple[re.Pattern[str], ...]] = {
    "intel-sycl-rt": (re.compile(r"^sycl[0-9]+\.dll$"),),
    "intel-cmplr-lib-ur": (
        re.compile(r"^ur_win_proxy_loader\.dll$"),
        re.compile(r"^ur_loader\.dll$"),
        re.compile(r"^ur_adapter_level_zero\.dll$"),
        re.compile(r"^ur_adapter_opencl\.dll$"),
    ),
    "intel-cmplr-lib-rt": (
        re.compile(r"^ur_adapter_level_zero_v2\.dll$"),
        re.compile(r"^libmmd\.dll$"),
    ),
    "mkl": (
        re.compile(r"^mkl_core\.[0-9]+\.dll$"),
        re.compile(r"^mkl_tbb_thread\.[0-9]+\.dll$"),
        re.compile(r"^mkl_(?:def|mc3|avx2|avx512|avx10)\.[0-9]+\.dll$"),
        re.compile(r"^mkl_vml_(?:def|mc3|avx2|avx512|avx10|cmpt)\.[0-9]+\.dll$"),
    ),
    "onemkl-sycl-blas": (re.compile(r"^mkl_sycl_blas\.[0-9]+\.dll$"),),
    "onemkl-sycl-dft": (re.compile(r"^mkl_sycl_dft\.[0-9]+\.dll$"),),
    "onemkl-sycl-lapack": (re.compile(r"^mkl_sycl_lapack\.[0-9]+\.dll$"),),
    "intel-pti": (re.compile(r"^pti_view-[0-9]+\.dll$"),),
    "umf": (re.compile(r"^umf\.dll$"),),
    "tcmlib": (re.compile(r"^libhwloc-[0-9]+\.dll$"),),
    "tbb": (re.compile(r"^tbb12\.dll$"),),
}

# Notice-only distributions whose licence/third-party-programs texts are bundled
# without collecting any native binaries.
NOTICE_ONLY_DISTRIBUTIONS = frozenset(
    {
        "dpcpp-cpp-rt",
        "intel-cmplr-lic-rt",
        "onemkl-license",
    }
)

# Explicit device data allowlist (empty for torch==2.15.0+xpu: all .bc/.o/.spv files
# in the pinned wheels are sanitizers, OpenMP offload, CPU OpenCL, MPI, or legacy oneCCL).
ALLOWED_DEVICE_DATA: dict[str, tuple[re.Pattern[str], ...]] = {}


@dataclass
class RuntimeFiles:
    binaries: list[tuple[str, str]]
    datas: list[tuple[str, str]]
    metadata_names: list[str]


def _allowlist(platform: str) -> dict[str, tuple[re.Pattern[str], ...]]:
    return ALLOWED_WINDOWS_RUNTIME_LIBRARIES if platform == "windows" else ALLOWED_RUNTIME_LIBRARIES


def _is_allowed_library(dist_name: str, filename: str, platform: str = "linux") -> bool:
    patterns = _allowlist(platform).get(dist_name, ())
    return any(pattern.fullmatch(filename) is not None for pattern in patterns)


def _is_allowed_device_data(dist_name: str, filename: str) -> bool:
    patterns = ALLOWED_DEVICE_DATA.get(dist_name, ())
    return any(pattern.fullmatch(filename) is not None for pattern in patterns)


def _record_sha256_hex(record, dist_name: str) -> str:
    """Decode the PEP 376 wheel RECORD sha256 digest to lowercase hex."""
    record_hash = getattr(record, "hash", None)
    if record_hash is None or getattr(record_hash, "mode", None) != "sha256":
        raise RuntimeError(
            f"Intel runtime wheel RECORD is missing a sha256 hash for {dist_name}:{record}"
        )
    value = getattr(record_hash, "value", "")
    if not isinstance(value, str) or not value:
        raise RuntimeError(
            f"Intel runtime wheel RECORD has an empty sha256 hash for {dist_name}:{record}"
        )
    padding = "=" * ((4 - len(value) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(value + padding)
    except ValueError as exc:
        raise RuntimeError(
            f"Intel runtime wheel RECORD has an invalid sha256 hash for {dist_name}:{record}"
        ) from exc
    if len(raw) != 32:
        raise RuntimeError(
            f"Intel runtime wheel RECORD sha256 length is invalid for {dist_name}:{record}"
        )
    return raw.hex()


def _file_sha256_hex(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def collect_runtime(
    output: Path,
    *,
    torch_version: str,
    prefix: Path,
    distributions: Iterable[Distribution],
    platform: str = "linux",
) -> RuntimeFiles:
    """Collect the allowlisted Intel runtime of ``platform`` ("linux" or "windows").

    Linux libraries go to the engine's root folder; Windows DLLs go to Library/bin, where
    torch's own DLL loader looks (sys.exec_prefix/Library/bin), as in a pip environment.
    """
    if platform not in {"linux", "windows"}:
        raise ValueError(f"Unknown XPU runtime platform: {platform}")
    allowlist = _allowlist(platform)
    library_dir = WINDOWS_LIBRARY_DIR if platform == "windows" else ""
    prefix = prefix.resolve()
    libraries: dict[str, Path] = {}
    device_data: dict[str, Path] = {}
    file_hashes: dict[str, dict[str, str]] = {}
    notices: list[tuple[str, str]] = []
    versions: dict[str, str] = {}
    for distribution in distributions:
        name = re.sub(r"[-_.]+", "-", distribution.metadata.get("Name", "")).lower()
        if name not in allowlist and name not in NOTICE_ONLY_DISTRIBUTIONS:
            continue
        records = distribution.files
        if records is None:
            raise RuntimeError(f"Intel runtime distribution has no installed file records: {name}")
        versions[name] = distribution.version
        for record in records:
            record_path = Path(record)
            filename = record_path.name
            is_library = _is_allowed_library(name, filename, platform)
            is_device_data = (
                platform == "linux" and not is_library and _is_allowed_device_data(name, filename)
            )
            parts = [part.lower() for part in record_path.parts]
            # copy_metadata retains dist-info licenses; Intel also installs
            # compiler and oneMKL third-party notices outside site-packages.
            is_notice = not any(part.endswith(".dist-info") for part in parts) and (
                any(part in {"licensing", "licenses", "license"} for part in parts)
                or filename.lower().startswith(
                    ("license", "copying", "notice", "third-party", "third_party")
                )
            )
            if not is_library and not is_device_data and not is_notice:
                continue
            source = Path(distribution.locate_file(record)).resolve()
            if not source.is_relative_to(prefix) or not source.is_file():
                raise RuntimeError(
                    f"Intel runtime record is missing or outside the build environment: {record}"
                )
            if is_notice:
                notice_directory = Path("licenses/intel") / name / source.relative_to(prefix).parent
                notices.append((str(source), notice_directory.as_posix()))
                continue
            expected_sha256 = _record_sha256_hex(record, name)
            actual_sha256 = _file_sha256_hex(source)
            if actual_sha256 != expected_sha256:
                raise RuntimeError(
                    f"Intel runtime file was modified (SHA-256 differs from wheel RECORD): "
                    f"{name}:{filename} (expected {expected_sha256}, got {actual_sha256})"
                )
            destination = libraries if is_library else device_data
            previous = libraries.get(filename) or device_data.get(filename)
            if previous is not None and previous != source:
                if _file_sha256_hex(previous) != actual_sha256:
                    raise RuntimeError(f"Intel runtime files collide after relocation: {filename}")
            destination[filename] = source
            file_hashes[filename] = {
                "sha256": expected_sha256,
                "distribution": name,
                "record_path": record_path.as_posix(),
            }
    if not REQUIRED_DISTRIBUTIONS.issubset(versions):
        raise RuntimeError(
            "XPU packaging requires the installed Intel SYCL and UR runtime distributions"
        )
    require_runtime_libraries(list(libraries), platform=platform)
    output.mkdir(parents=True, exist_ok=True)
    manifest = output / MANIFEST_NAME
    placement = {"platform": "windows", "library_dir": library_dir} if library_dir else {}
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                **placement,
                "torch_version": torch_version,
                "distributions": versions,
                "libraries": sorted(libraries),
                "data_files": sorted(device_data),
                "file_hashes": dict(sorted(file_hashes.items())),
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )
    return RuntimeFiles(
        binaries=[(str(source), library_dir or ".") for _, source in sorted(libraries.items())],
        datas=[(str(source), ".") for _, source in sorted(device_data.items())]
        + [(str(manifest), "localsr")]
        + sorted(notices),
        metadata_names=sorted(versions),
    )


def keep_windows_binaries(
    entries: Iterable[tuple[str, str, str]], library_bin: Path, runtime_names: set[str]
) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Filter PyInstaller's binaries for the Windows XPU edition; return (kept, dropped).

    From the build environment's Library/bin only the allowlisted copies under
    Library/bin ship (the ones xpu-runtime.json hashes). Everything else from there is
    dropped: the PE dependency scan's second copies at the top of _internal, and the
    torch hook's sweep of every mkl, intel-openmp and tbb DLL (pyinstaller-hooks-contrib
    hook-torch collects all of Library/bin when torch depends on mkl). ur_adapter_opencl.dll
    imports OpenCL.dll, which comes from the GPU driver in System32; torch/lib carries its
    own libiomp5md.dll. A DLL the engine needs but the allowlist lacks shows up as a failed
    import in the packaged smoke test, never as an unreviewed file in the package.
    """
    library_bin = library_bin.resolve()
    kept: list[tuple[str, str, str]] = []
    dropped: list[str] = []
    for entry in entries:
        destination = entry[0].replace("\\", "/")
        name = Path(destination).name.lower()
        if not Path(entry[1]).resolve().is_relative_to(library_bin):
            kept.append(entry)
        elif destination.lower() == f"library/bin/{name}" and name in runtime_names:
            kept.append(entry)
        else:
            dropped.append(destination)
    return kept, sorted(set(dropped))
