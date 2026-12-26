#!/usr/bin/env python3
"""Build the pinned native Qwen runtime; never download weights or run inference."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

REVISION = "f036d778c08c8dc7173adda072848cd89f22e47f"
ROOT = Path(__file__).resolve().parents[1]
TAG = "master-1195-f036d77"
RELEASE_BASE = f"https://github.com/leejet/stable-diffusion.cpp/releases/download/{TAG}/"
PREBUILT = {
    ("win32", "CPU"): (
        "sd-master-f036d77-bin-win-cpu-x64.zip",
        "8b6446e99c00d800a109c2d47ef3ffb2b9ac8c9478a219ddef4e67770bc00c23",
    ),
    ("win32", "CUDA"): (
        "sd-master-f036d77-bin-win-cuda12-x64.zip",
        "3a30181439cd144d99e59fe4cfe9ea818634a0da5a3427291bbb8763c5774993",
    ),
    # The Windows ROCm edition: upstream's Vulkan build (the CPU archive plus ggml-vulkan.dll),
    # 32 MB, where its ROCm 10.1 build would bring a second HIP runtime of 295 MB beside the
    # engine's ROCm 10.2. The Linux CUDA and ROCm editions use Vulkan too.
    ("win32", "VULKAN"): (
        "sd-master-f036d77-bin-win-vulkan-x64.zip",
        "2f5baa151464545569d28b6c930aae47af92354aa0089e988151b1659279cfd2",
    ),
}
WINDOWS_CUDA_RUNTIME = (
    "cudart-sd-bin-win-cu12-x64.zip",
    "fe20366827d357c00797eebb58244dddab7fd9a348d70090c3871004c320f38d",
)
# The licence files each pinned archive carries (its root-level *.txt files), read from the
# archives themselves. Upstream's Windows build links BoringSSL statically into sd-cli.exe
# (SD_OPENSSL=ON, SD_BUILD_BORINGSSL=ON) and, for cuda12, CUTLASS into stable-diffusion.dll.
# These files ship beside the runtime; an archive whose set differs is refused, so a new pin
# cannot silently drop or add a licence. THIRD_PARTY_NOTICES.md quotes each of them.
ARCHIVE_NOTICES = {
    "sd-master-f036d77-bin-win-cpu-x64.zip": frozenset(
        {"boringssl.txt", "ggml.txt", "libwebm.txt", "libwebp.txt", "stable-diffusion.cpp.txt"}
    ),
    "sd-master-f036d77-bin-win-cuda12-x64.zip": frozenset(
        {
            "boringssl.txt",
            "cutlass.txt",
            "ggml.txt",
            "libwebm.txt",
            "libwebp.txt",
            "stable-diffusion.cpp.txt",
        }
    ),
    "sd-master-f036d77-bin-win-rocm-10.1.0-x64.zip": frozenset(
        {"boringssl.txt", "libwebm.txt", "libwebp.txt"}
    ),
    "sd-master-f036d77-bin-win-vulkan-x64.zip": frozenset(
        {"boringssl.txt", "ggml.txt", "libwebm.txt", "libwebp.txt", "stable-diffusion.cpp.txt"}
    ),
    "cudart-sd-bin-win-cu12-x64.zip": frozenset(),
}


def prebuilt_asset(
    platform_name: str, backend: str, arch: str | None = None
) -> tuple[str, str] | None:
    """Return a verified prebuilt archive only when its CPU architecture matches.

    Upstream stable-diffusion.cpp Windows archives are x64-only; never unpack one for ARM64.
    """
    raw_arch = (platform.machine() if arch is None else arch).strip().lower()
    if raw_arch not in {"x86_64", "amd64"}:
        return None
    return PREBUILT.get((platform_name, backend))


# LocalSR's change to the pinned source: the --cond-file and --one-step options that Remove
# reflections (WindowSeat) runs with. Applied to the runtimes built here (Metal, Linux CPU and
# Vulkan); the prebuilt Windows archives are upstream's own and do not have them.
SOURCE_PATCH = ROOT / "packaging/patches/stable-diffusion-cpp-cond-file-one-step.patch"
SOURCE_PATCH_SHA256 = "2061a14b6d419482559b378ddd77eb18a8796859f43e83ebd76ea45e8ce2684b"


def _is_runtime_library(filename: str) -> bool:
    return filename.endswith((".dll", ".dylib", ".so", ".metallib")) or ".so." in filename


def cmake_options(
    backend: str,
    *,
    platform_name: str | None = None,
    arch: str | None = None,
    osx_sysroot: str | None = None,
) -> list[str]:
    """Return CMake flags for building sd-cli without host-native CPU tuning."""
    resolved_platform = sys.platform if platform_name is None else platform_name
    is_darwin = resolved_platform == "darwin"
    options = [
        "-DCMAKE_BUILD_TYPE=Release",
        f"-DSD_BUILD_SHARED_LIBS={'OFF' if is_darwin else 'ON'}",
        f"-DSD_BUILD_SHARED_GGML_LIB={'OFF' if is_darwin else 'ON'}",
        "-DGGML_NATIVE=OFF",
        "-DSD_WEBP=OFF",
        "-DSD_WEBM=OFF",
        "-DSD_OPENSSL=OFF",
        "-DGGML_METAL_EMBED_LIBRARY=ON",
    ]
    if not is_darwin:
        # In pinned ggml, GGML_NATIVE=OFF alone turns INS_ENB=ON and bakes AVX2/FMA/F16C
        # into a static ggml-cpu. Dynamic backends + all variants ship pre-AVX2 baselines
        # (x64, sse42) alongside AVX2/AVX-512 variants and select the best match at runtime.
        options += [
            "-DGGML_BACKEND_DL=ON",
            "-DGGML_CPU_ALL_VARIANTS=ON",
        ]
        if resolved_platform.startswith("linux"):
            options += [
                "-DCMAKE_BUILD_WITH_INSTALL_RPATH=ON",
                "-DCMAKE_INSTALL_RPATH=$ORIGIN",
            ]
    flag = {
        "MPS": "SD_METAL",
        "CUDA": "SD_CUDA",
        "ROCM": "SD_HIPBLAS",
        "XPU": "SD_SYCL",
        "VULKAN": "SD_VULKAN",
    }.get(backend)
    if flag:
        options += [f"-D{flag}=ON"]
    if arch and is_darwin:
        options += [f"-DCMAKE_OSX_ARCHITECTURES={arch}"]
    if is_darwin:
        options += ["-DCMAKE_OSX_DEPLOYMENT_TARGET=12.0"]
        if osx_sysroot:
            options += [f"-DCMAKE_OSX_SYSROOT={osx_sysroot}"]
    return options


def unpack_verified_release(asset, destination: Path):
    name, expected = asset
    notices = ARCHIVE_NOTICES.get(name)
    if notices is None:
        raise ValueError(f"Native runtime archive has no reviewed licence notice list: {name}")
    cache = ROOT / ".cache" / name
    cache.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    if cache.is_file():
        with cache.open("rb") as stream:
            while chunk := stream.read(1024**2):
                digest.update(chunk)
    if digest.hexdigest() != expected:
        digest = hashlib.sha256()
        with (
            urllib.request.urlopen(RELEASE_BASE + name, timeout=60) as source,
            cache.open("wb") as target,
        ):
            while chunk := source.read(1024**2):
                digest.update(chunk)
                target.write(chunk)
    if digest.hexdigest() != expected:
        raise ValueError(f"Native runtime archive checksum mismatch: {name}")
    extracted = set()
    with zipfile.ZipFile(cache) as archive:
        entries = []
        for entry in archive.infolist():
            path = PurePosixPath(entry.filename.replace("\\", "/"))
            if path.is_absolute() or ".." in path.parts or any(":" in part for part in path.parts):
                raise ValueError("Unsafe native runtime archive")
            if not entry.is_dir():
                entries.append((entry, path.name))
        found = {filename for _, filename in entries if filename.lower().endswith(".txt")}
        if found != notices:
            changes = sorted(notices - found) + sorted(found - notices)
            raise ValueError(
                f"Native runtime archive licence notices changed ({', '.join(changes)}): {name}. "
                "Review them and update ARCHIVE_NOTICES and THIRD_PARTY_NOTICES.md."
            )
        for entry, filename in entries:
            wanted = (
                filename in {"sd-cli", "sd-cli.exe"}
                or _is_runtime_library(filename)
                or filename in notices
            )
            if wanted:
                if filename in extracted:
                    raise ValueError("Duplicate native runtime archive filename")
                extracted.add(filename)
                with archive.open(entry) as source, (destination / filename).open("wb") as target:
                    shutil.copyfileobj(source, target, 1024**2)
                if filename == "sd-cli":
                    (destination / filename).chmod(0o755)
    return extracted


def run(args):
    subprocess.run([str(arg) for arg in args], check=True)


def patched_files(patch: bytes) -> set[str]:
    """The source files a patch changes, from its ``diff --git a/PATH b/PATH`` lines."""
    return {
        line.split(" b/", 1)[1]
        for line in patch.decode("utf-8").splitlines()
        if line.startswith("diff --git a/")
    }


def apply_source_patch(source: Path) -> str:
    """Apply LocalSR's reviewed patch to the pinned source once and return its digest.

    A checkout that already carries it is used as it is; one with any other change to the
    tracked files is refused, so the runtime is always the pinned revision plus this patch.
    """
    patch = SOURCE_PATCH.read_bytes()
    digest = hashlib.sha256(patch).hexdigest()
    if digest != SOURCE_PATCH_SHA256:
        raise ValueError("The editing runtime patch does not match the reviewed digest")

    def git_apply(*options: str) -> bool:
        command = ["git", "-C", str(source), "apply", *options, "-"]
        return subprocess.run(command, input=patch, capture_output=True).returncode == 0

    if git_apply("--check"):
        if not git_apply():
            raise RuntimeError("The editing runtime patch could not be applied")
    elif not git_apply("--check", "--reverse"):
        raise ValueError(
            "The editing runtime source has other changes. Remove .cache/sd-src and build again."
        )
    status = subprocess.check_output(
        ["git", "-C", str(source), "status", "--porcelain", "--untracked-files=no"], text=True
    )
    changed = {line[3:] for line in status.splitlines() if line.strip()}
    if changed != patched_files(patch):
        raise ValueError(
            "The editing runtime source has other changes. Remove .cache/sd-src and build again."
        )
    return digest


def build(backend: str, destination: Path, source: Path | None = None, arch: str | None = None):
    if backend not in {"MPS", "CUDA", "ROCM", "CPU", "XPU"}:
        raise ValueError("Unsupported editing backend")
    source = source or ROOT / ".cache/sd-src"
    if not source.exists():
        source.mkdir(parents=True)
        run(["git", "-C", source, "init"])
        run(
            [
                "git",
                "-C",
                source,
                "remote",
                "add",
                "origin",
                "https://github.com/leejet/stable-diffusion.cpp.git",
            ]
        )
        run(["git", "-C", source, "fetch", "--depth", "1", "origin", REVISION])
        run(["git", "-C", source, "checkout", "--detach", REVISION])
        run(["git", "-C", source, "submodule", "update", "--init", "--recursive"])
    revision = subprocess.check_output(
        ["git", "-C", str(source), "rev-parse", "HEAD"], text=True
    ).strip()
    if revision != REVISION:
        raise ValueError(f"Native runtime source must be pinned to {REVISION}")
    metadata = destination / "runtime.json"
    actual_backend = (
        "VULKAN"
        if (sys.platform == "linux" and backend in {"CUDA", "ROCM"})
        or (sys.platform == "win32" and backend == "ROCM")
        else backend
    )
    if metadata.is_file() and json.loads(metadata.read_text()).get("backend") != actual_backend:
        raise ValueError("Use a fresh editing runtime destination when changing native backends")
    destination.mkdir(parents=True, exist_ok=True)
    asset = prebuilt_asset(sys.platform, actual_backend, arch=arch)
    if asset:
        files = unpack_verified_release(asset, destination)
        if ("sd-cli.exe" if sys.platform == "win32" else "sd-cli") not in files:
            raise RuntimeError("The verified native archive contains no editing executable")
        if sys.platform == "win32" and backend == "CUDA":
            unpack_verified_release(WINDOWS_CUDA_RUNTIME, destination)
        write_notices(
            source, destination, revision, actual_backend, archive_notices=ARCHIVE_NOTICES[asset[0]]
        )
        print(f"Prepared pinned editing runtime ({actual_backend}); no models were loaded.")
        return
    patch_digest = apply_source_patch(source)
    build_dir = ROOT / ".cache" / f"sd-build-{backend.lower()}"
    # Linux CUDA/ROCm editions use the native Vulkan backend, built here like the CPU edition: the
    # project's own Linux builds need Ubuntu 24.04's C library (glibc 2.38), and the AppImages must run on
    # the oldest supported LTS. Vulkan needs only glslc and headers (a Vulkan SDK), no GPU compiler; the
    # worker still measures the selected GPU through PyTorch.
    if actual_backend == "VULKAN" and not shutil.which("glslc"):
        raise RuntimeError(
            "Building the Vulkan editing runtime needs glslc: install a Vulkan SDK and set VULKAN_SDK"
        )
    osx_sysroot: str | None = None
    cache = build_dir / "CMakeCache.txt"
    if sys.platform == "darwin":
        # Link against the SDK of the selected toolchain. A build directory configured against
        # a newer Xcode SDK fails at link time ("tapi error: unknown
        # architecture"), so a changed SDK starts a fresh build directory.
        osx_sysroot = subprocess.check_output(["xcrun", "--show-sdk-path"], text=True).strip()
        if cache.is_file() and f"CMAKE_OSX_SYSROOT:STRING={osx_sysroot}\n" not in cache.read_text():
            shutil.rmtree(build_dir)
    elif cache.is_file() and "GGML_CPU_ALL_VARIANTS:BOOL=ON\n" not in cache.read_text():
        shutil.rmtree(build_dir)
    options = cmake_options(actual_backend, arch=arch, osx_sysroot=osx_sysroot)
    run(["cmake", "-S", source, "-B", build_dir, *options])
    # Bound compilation concurrency on both developer machines and release runners.
    run(
        [
            "cmake",
            "--build",
            build_dir,
            "--config",
            "Release",
            "--target",
            "sd-cli",
            "--parallel",
            "2",
        ]
    )
    name = "sd-cli.exe" if os.name == "nt" else "sd-cli"
    executable = next(
        (p for p in (build_dir / "bin" / name, build_dir / "bin/Release" / name) if p.is_file()),
        None,
    )
    if executable is None:
        raise RuntimeError("The native editing executable was not built")
    shutil.copy2(executable, destination / name)
    # Copy backend runtime libraries (including versioned .so.* SONAMEs) emitted beside the binary.
    for file in executable.parent.iterdir():
        if _is_runtime_library(file.name):
            shutil.copy2(file, destination / file.name)
    write_notices(source, destination, revision, actual_backend, patch_digest)
    print(f"Built editing runtime ({actual_backend}); no models were loaded.")


def write_notices(
    source, destination, revision, backend, patch_digest=None, archive_notices=frozenset()
):
    for relative in (
        "LICENSE",
        "ggml/LICENSE",
        "thirdparty/oniguruma/COPYING",
        "thirdparty/utf8proc/LICENSE.md",
        "thirdparty/LICENSE.darts_clone.txt",
    ):
        shutil.copy2(source / relative, destination / relative.replace("/", "-"))
    optional_notices = (
        "thirdparty/libwebp/COPYING",
        "thirdparty/libwebp/PATENTS",
        "thirdparty/libwebm/LICENSE.TXT",
        "thirdparty/libwebm/PATENTS.TXT",
    )
    copied_optional = []
    for relative in optional_notices:
        candidate = source / relative
        if candidate.is_file():
            shutil.copy2(candidate, destination / relative.replace("/", "-"))
            copied_optional.append(relative)
    notice = (
        f"stable-diffusion.cpp {revision}, https://github.com/leejet/stable-diffusion.cpp\n"
        "Includes GGML, Oniguruma, utf8proc, miniz/zip, stb, nlohmann/json and darts-clone.\n"
        "Their retained license notices are in the corresponding source files.\n"
        f"Source and submodule revisions: https://github.com/leejet/stable-diffusion.cpp/tree/{revision}\n"
    )
    if copied_optional:
        notice += (
            "Prebuilt Windows archives also bundle libwebp and libwebm (BSD-3-Clause with WebM\n"
            "Additional IP Rights Grant); their license and patent notices are copied beside this file.\n"
        )
    if "boringssl.txt" in archive_notices:
        notice += (
            "The prebuilt sd-cli.exe statically links BoringSSL (Apache-2.0, boringssl.txt) and\n"
            "cpp-httplib (MIT) for downloads over HTTPS.\n"
        )
    if "cutlass.txt" in archive_notices:
        notice += (
            "The prebuilt CUDA stable-diffusion.dll contains NVIDIA CUTLASS kernels "
            "(BSD-3-Clause, cutlass.txt).\n"
        )
    if archive_notices:
        notice += (
            "The archive's own license files are kept beside this file: "
            + ", ".join(sorted(archive_notices))
            + ". THIRD_PARTY_NOTICES.md quotes them.\n"
        )
    if patch_digest:
        # The MIT license asks for the notice to stay with the software; the change is LocalSR's.
        notice += (
            f"Modified by LocalSR with {SOURCE_PATCH.name} (SHA-256 {patch_digest}), which adds\n"
            "the --cond-file and --one-step options: "
            "https://github.com/HerRei/local-upscale/tree/main/packaging/patches\n"
        )
    (destination / "SOURCE-NOTICES.txt").write_text(notice, encoding="utf-8")
    # Preserve embedded third-party license texts in their original source files.
    headers = destination / "third-party-notices"
    headers.mkdir(exist_ok=True)
    for filename in ("miniz.h", "zip.h", "zip.c", "stb_image.h", "stb_image_write.h", "json.hpp"):
        shutil.copy2(source / "thirdparty" / filename, headers / filename)
    metadata = {"revision": revision, "backend": backend}
    if patch_digest:
        metadata["patch_sha256"] = patch_digest
    (destination / "runtime.json").write_text(json.dumps(metadata) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backend", choices=["MPS", "CUDA", "ROCM", "CPU", "XPU"], required=True)
    parser.add_argument("--destination", type=Path, default=ROOT / ".cache/edit-runtime")
    parser.add_argument("--source", type=Path)
    parser.add_argument("--arch")
    args = parser.parse_args()
    build(args.backend, args.destination, args.source, args.arch)


if __name__ == "__main__":
    main()
