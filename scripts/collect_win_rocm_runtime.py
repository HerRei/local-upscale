"""Collect AMD's ROCm runtime for the frozen Windows ROCm engine (windows-x86_64-rocm).

AMD's Windows PyTorch build keeps the HIP runtime and the math libraries outside torch, in the
``_rocm_sdk_core`` and ``_rocm_sdk_libraries`` packages, and loads them by path at import time
(``torch._rocm_init`` -> ``rocm_sdk.initialize_process``, which globs ``<package>/bin``). The
device kernels sit beside them in hidden ``.kpack`` folders and the Tensile library folders,
which the libraries find relative to their own DLLs. So every file keeps its place in the
package, and only an explicit allowlist goes in: the compiler toolchain (2.1 GB of LLVM
programs), headers, import libraries and AMD's test plugins stay out. Each collected file must
match its wheel RECORD hash, and every supported GPU target must have its kernel packs.

AMD's torch_cpu.dll is built with MSVC's /openmp:llvm and imports Microsoft's
libomp140.x86_64.dll, which the wheel bundles. Microsoft does not allow that DLL to be
redistributed: Visual Studio's redistribution list puts Microsoft.VC143.OpenMP.LLVM under
debug_nonredist (https://learn.microsoft.com/en-us/visualstudio/releases/2022/redistribution),
and the /openmp documentation says "the required libomp DLLs aren't redistributable". So the
engine ships LLVM's own OpenMP runtime under that file name instead: the conda-forge
llvm-openmp build of LLVM 23.1.7 (Apache-2.0 WITH LLVM-exception), which exports every
__kmpc_* and omp_* function torch_cpu.dll imports by name.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import urllib.request
import zipfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from importlib.metadata import Distribution
from pathlib import Path, PurePosixPath

from localsr.core.windows_rocm import WINDOWS_ROCM_ARCHES

MANIFEST_NAME = "windows-rocm-runtime.json"
# The longest kept path below _internal (a hipBLASLt FP8 kernel table is 174 characters); an
# installed engine stays within Windows' 260-character path limit for ordinary user folders.
MAX_RELATIVE_PATH = 180

_DLL = r"[^/]+\.dll"
# Per distribution: (pattern on the RECORD path, "binary" or "data").
ALLOWED: dict[str, tuple[tuple[re.Pattern[str], str], ...]] = {
    "rocm-sdk-core": (
        # HIP, the code-object manager, HIPRTC, the kernel-pack reader and the OpenBLAS that
        # torch_cpu.dll imports (rocm_sdk preloads the first rocm-openblas*.dll by name, so
        # never rocm-openblas64.dll). Left out because nothing in the engine loads them:
        # rocDecode with its VA-API layer and Mesa's VA-on-D3D12 driver, and the OpenCL
        # runtime (amdocl64.dll, cltrace.dll).
        (
            re.compile(
                r"_rocm_sdk_core/bin/(?:amd_comgr|amdhip64_\d+|hiprtc\d+|hiprtc-builtins\d+"
                r"|rocm-openblas|rocm_kpack)\.dll"
            ),
            "binary",
        ),
        # The device library bitcode HIPRTC links into kernels it compiles at run time.
        (re.compile(r"_rocm_sdk_core/lib/llvm/amdgcn/bitcode/[^/]+\.bc"), "data"),
        (
            re.compile(
                r"_rocm_sdk_core/(?:\.info/version|bin/\.hipVersion|bin/AMD\.ROCM\.Comgr\.MANIFEST"
                r"|lib/\.hipInfo|share/hip/version|share/therock/[^/]+\.json"
                r"|share/doc/(?:amd_comgr|hipcc)/LICENSE\.txt)"
            ),
            "data",
        ),
    ),
    "rocm-sdk-libraries": (
        (re.compile(rf"_rocm_sdk_libraries/bin/{_DLL}"), "binary"),
        (re.compile(rf"_rocm_sdk_libraries/bin/hipdnn_plugins/engines/{_DLL}"), "binary"),
    ),
    "rocm-sdk-device": (
        (re.compile(rf"_rocm_sdk_libraries/bin/{_DLL}"), "binary"),
        (re.compile(r"_rocm_sdk_libraries/bin/(?:hipblaslt|rocblas)/library/.+"), "data"),
        (re.compile(r"_rocm_sdk_libraries/\.kpack/[^/]+\.kpack"), "data"),
    ),
    "amd-torch-device": (
        (re.compile(r"torch/\.kpack/[^/]+\.kpack"), "data"),
        (re.compile(r"torch/lib/aotriton\.images/.+"), "data"),
    ),
    "amd-torchvision-device": ((re.compile(r"torchvision/\.kpack/[^/]+\.kpack"), "data"),),
}
REQUIRED = ("rocm-sdk-core", "rocm-sdk-libraries")
# torch._rocm_init preloads these through rocm_sdk.find_libraries (its DLL patterns).
REQUIRED_DLLS = (
    "_rocm_sdk_core/bin/amdhip64_7.dll",
    "_rocm_sdk_core/bin/amd_comgr.dll",
    "_rocm_sdk_libraries/bin/MIOpen.dll",
    "_rocm_sdk_libraries/bin/libhipblaslt.dll",
    "_rocm_sdk_libraries/bin/rocblas.dll",
)
# Python packages rocm_sdk imports by name (importlib), so the analysis cannot see them.
HIDDEN_IMPORTS = (
    "rocm_sdk",
    "rocm_sdk._dist_info",
    "_rocm_sdk_core",
    "_rocm_sdk_libraries",
)


# LLVM's OpenMP runtime in place of Microsoft's libomp140.x86_64.dll (see the module docstring).
MICROSOFT_OPENMP = "torch/lib/libomp140.x86_64.dll"
LLVM_OPENMP_URL = (
    "https://conda.anaconda.org/conda-forge/win-64/llvm-openmp-23.1.7-ha52be66_0.conda"
)
LLVM_OPENMP_SHA256 = "1061b2e62b871b6b4849ec434ebd0f51381a399bf74ee83af57cefd4acd947a5"
LLVM_OPENMP_DLL_SHA256 = "c849aad3c34b6e4be7fcf309378afb3accd7a5e21daf44c43ae875ce231e0317"
_LLVM_OPENMP_MEMBERS = {
    "pkg": "Library/bin/libomp.dll",
    "info": "info/licenses/openmp/LICENSE.TXT",
}


@dataclass
class RuntimeFiles:
    binaries: list[tuple[str, str]]
    datas: list[tuple[str, str]]
    hiddenimports: list[str]
    total_bytes: int


def _family(name: str) -> str | None:
    """The ALLOWED key of a distribution name (device wheels share one per kind)."""
    if name in ALLOWED:
        return name
    for prefix in ("rocm-sdk-device", "amd-torch-device", "amd-torchvision-device"):
        if name.startswith(prefix + "-"):
            return prefix
    return None


def _record_sha256(record, name: str) -> str:
    record_hash = getattr(record, "hash", None)
    if record_hash is None or record_hash.mode != "sha256" or not record_hash.value:
        raise RuntimeError(f"ROCm wheel RECORD has no SHA-256 for {name}:{record}")
    value = record_hash.value
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    if len(raw) != 32:
        raise RuntimeError(f"ROCm wheel RECORD has an invalid SHA-256 for {name}:{record}")
    return raw.hex()


def _sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def collect_runtime(
    output: Path,
    *,
    torch_version: str,
    prefix: Path,
    distributions: Iterable[Distribution],
    arches: tuple[str, ...] = WINDOWS_ROCM_ARCHES,
) -> RuntimeFiles:
    prefix = prefix.resolve()
    binaries: dict[str, tuple[Path, str]] = {}
    datas: dict[str, tuple[Path, str]] = {}
    versions: dict[str, str] = {}
    total = 0
    for distribution in distributions:
        name = re.sub(r"[-_.]+", "-", distribution.metadata.get("Name", "")).lower()
        family = _family(name)
        if family is None:
            continue
        records = distribution.files
        if records is None:
            raise RuntimeError(f"ROCm distribution has no installed file records: {name}")
        versions[name] = distribution.version
        for record in records:
            relative = PurePosixPath(record).as_posix()
            kind = next(
                (kind for pattern, kind in ALLOWED[family] if pattern.fullmatch(relative)), None
            )
            if kind is None:
                continue
            source = Path(distribution.locate_file(record)).resolve()
            if not source.is_relative_to(prefix) or not source.is_file():
                raise RuntimeError(
                    f"ROCm file is missing or outside the build environment: {record}"
                )
            expected = _record_sha256(record, name)
            if _sha256(source) != expected:
                raise RuntimeError(
                    f"ROCm file differs from its wheel RECORD: {name}:{relative} "
                    f"(expected {expected})"
                )
            if len(f"_internal/{relative}") > MAX_RELATIVE_PATH:
                raise RuntimeError(f"ROCm file path is too long for Windows: {relative}")
            destination = binaries if kind == "binary" else datas
            if relative in binaries or relative in datas:
                raise RuntimeError(f"Two ROCm distributions install {relative}")
            destination[relative] = (source, expected)
            total += source.stat().st_size
    missing_distributions = [name for name in REQUIRED if name not in versions]
    if missing_distributions:
        raise RuntimeError(f"The ROCm build needs {', '.join(missing_distributions)}")
    missing = [path for path in REQUIRED_DLLS if path not in binaries]
    for arch in arches:
        missing += [
            path
            for path in (
                f"torch/.kpack/torch_{arch}.kpack",
                f"_rocm_sdk_libraries/.kpack/blas_lib_{arch}.kpack",
                f"_rocm_sdk_libraries/.kpack/miopen_lib_{arch}.kpack",
            )
            if path not in datas
        ]
    if missing:
        raise RuntimeError("The ROCm runtime is incomplete: " + ", ".join(missing))
    output.mkdir(parents=True, exist_ok=True)
    manifest = output / MANIFEST_NAME
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "torch_version": torch_version,
                "arches": list(arches),
                "distributions": dict(sorted(versions.items())),
                "files": {path: sha for path, (_, sha) in sorted({**binaries, **datas}.items())},
                "bytes": total,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )

    def toc(files: dict[str, tuple[Path, str]]) -> list[tuple[str, str]]:
        return [
            (str(source), PurePosixPath(path).parent.as_posix())
            for path, (source, _) in sorted(files.items())
        ]

    return RuntimeFiles(
        binaries=toc(binaries),
        datas=toc(datas) + [(str(manifest), "localsr")],
        hiddenimports=list(HIDDEN_IMPORTS),
        total_bytes=total,
    )


def _download(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=120) as response:
        return response.read()


def _zstd_executable() -> str:
    # The Windows runners have zstd through MSYS2, whose pacman depends on it.
    found = shutil.which("zstd") or next(
        (
            str(path)
            for path in (Path(r"C:\msys64\usr\bin\zstd.exe"),)
            if os.name == "nt" and path.is_file()
        ),
        None,
    )
    if found is None:
        raise RuntimeError("The Windows ROCm build needs zstd to unpack LLVM's OpenMP runtime")
    return found


def _unzstd(data: bytes) -> bytes:
    return subprocess.run(
        [_zstd_executable(), "-d", "-c", "-q"], input=data, capture_output=True, check=True
    ).stdout


def llvm_openmp(
    work: Path,
    *,
    download: Callable[[str], bytes] = _download,
    decompress: Callable[[bytes], bytes] = _unzstd,
) -> tuple[Path, Path]:
    """Fetch the pinned LLVM OpenMP runtime: (libomp.dll, its LLVM licence)."""
    package = download(LLVM_OPENMP_URL)
    if hashlib.sha256(package).hexdigest() != LLVM_OPENMP_SHA256:
        raise RuntimeError(f"LLVM OpenMP package differs from its pinned hash: {LLVM_OPENMP_URL}")
    out = work / "llvm-openmp"
    out.mkdir(parents=True, exist_ok=True)
    found: dict[str, Path] = {}
    with zipfile.ZipFile(io.BytesIO(package)) as conda:
        for part, member in _LLVM_OPENMP_MEMBERS.items():
            inner = next(
                (
                    name
                    for name in conda.namelist()
                    if name.startswith(f"{part}-") and name.endswith(".tar.zst")
                ),
                None,
            )
            if inner is None:
                raise RuntimeError(f"LLVM OpenMP package has no {part} archive")
            with tarfile.open(fileobj=io.BytesIO(decompress(conda.read(inner)))) as archive:
                stream = archive.extractfile(member)
                if stream is None:
                    raise RuntimeError(f"LLVM OpenMP package has no {member}")
                target = out / ("libomp140.x86_64.dll" if part == "pkg" else "LICENSE.TXT")
                target.write_bytes(stream.read())
                found[part] = target
    if _sha256(found["pkg"]) != LLVM_OPENMP_DLL_SHA256:
        raise RuntimeError("LLVM OpenMP DLL differs from its pinned hash")
    return found["pkg"], found["info"]


def replace_microsoft_openmp(entries: Iterable[tuple], llvm_dll: Path) -> list[tuple]:
    """Point the analysis' libomp140.x86_64.dll at LLVM's runtime (exactly one entry)."""
    replaced: list[tuple] = []
    count = 0
    for entry in entries:
        if entry[0].replace("\\", "/").lower() == MICROSOFT_OPENMP.lower():
            entry = (entry[0], str(llvm_dll), *entry[2:])
            count += 1
        replaced.append(entry)
    if count != 1:
        raise RuntimeError(f"Expected one {MICROSOFT_OPENMP} in the analysis, found {count}")
    return replaced
