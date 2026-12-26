#!/usr/bin/env python3
"""Compile localsr-media.exe, the Windows helper that decodes and encodes with the system codecs.

The helper is one C++ source under packaging/windows/media-helper. It links only
Windows system libraries (Direct3D 11, DXGI, COM) and loads Media Foundation at
run time, so it adds no third-party code to a package. On Windows it is built
with CMake and MSVC; elsewhere ``--toolchain mingw`` cross-builds it with
mingw-w64 (x86_64-w64-mingw32-g++). Release builds place it next to the frozen
worker; development builds go to build/media-helper/localsr-media.exe.
"""

from __future__ import annotations

import argparse
import platform
import shutil
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = ROOT / "packaging" / "windows" / "media-helper"
DEFAULT_OUTPUT = ROOT / "build" / "media-helper" / "localsr-media.exe"
MINGW_PREFIX = {"x86_64": "x86_64-w64-mingw32", "arm64": "aarch64-w64-mingw32"}
MSVC_ARCH = {"x86_64": "x64", "arm64": "ARM64"}


def sources() -> list[Path]:
    return sorted([SOURCE_DIR / "CMakeLists.txt", *SOURCE_DIR.glob("src/*.cpp")])


def is_current(output: Path, arch: str) -> bool:
    if not output.is_file():
        return False
    with output.open("rb") as executable:
        dos = executable.read(64)
        if len(dos) != 64 or dos[:2] != b"MZ":
            return False
        executable.seek(struct.unpack_from("<I", dos, 60)[0])
        header = executable.read(6)
        if len(header) != 6 or header[:4] != b"PE\0\0":
            return False
        if struct.unpack_from("<H", header, 4)[0] != {"x86_64": 0x8664, "arm64": 0xAA64}[arch]:
            return False
    built = output.stat().st_mtime
    return all(source.stat().st_mtime <= built for source in sources() + [Path(__file__)])


def _run(command: list[str], log: list[str] | None) -> None:
    result = subprocess.run(command, capture_output=True, text=True, check=False)
    output = (result.stdout or "") + (result.stderr or "")
    if log is not None:
        log.extend(output.splitlines())
    if result.returncode != 0:
        sys.stderr.write(output)
        raise SystemExit(f"building localsr-media.exe failed: {' '.join(command)}")


def build(
    output: Path = DEFAULT_OUTPUT,
    *,
    arch: str | None = None,
    toolchain: str | None = None,
    build_dir: Path | None = None,
    force: bool = False,
    log: list[str] | None = None,
) -> Path:
    """Build the helper into ``output``; compiler messages are appended to ``log``.

    ``toolchain`` is ``"msvc"`` (the default on Windows) or ``"mingw"`` (the default
    elsewhere, a cross-build).
    """
    arch = arch or (
        "arm64"
        if sys.platform == "win32" and platform.machine().lower() in {"arm64", "aarch64"}
        else "x86_64"
    )
    toolchain = toolchain or ("msvc" if sys.platform == "win32" else "mingw")
    if toolchain not in {"msvc", "mingw"}:
        raise SystemExit(f"unknown toolchain {toolchain}; use msvc or mingw")
    if arch not in MSVC_ARCH:
        raise SystemExit(f"unknown architecture {arch}; use x86_64 or arm64")
    if toolchain == "msvc" and sys.platform != "win32":
        raise SystemExit(
            "the MSVC build of localsr-media.exe runs on Windows; use --toolchain mingw"
        )
    if not force and is_current(output, arch):
        return output
    cmake = shutil.which("cmake")
    if cmake is None:
        raise SystemExit("cmake is missing; install CMake (Visual Studio Build Tools include it)")
    work = (build_dir or (ROOT / "build" / f"windows-media-helper-{toolchain}-{arch}")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    configure = [cmake, "-S", str(SOURCE_DIR), "-B", str(work), "-DCMAKE_BUILD_TYPE=Release"]
    if toolchain == "msvc":
        configure += ["-A", MSVC_ARCH[arch]]
    else:
        prefix = MINGW_PREFIX[arch]
        compiler = shutil.which(f"{prefix}-g++") or shutil.which(f"{prefix}-clang++")
        if compiler is None:
            raise SystemExit(
                f"mingw-w64 is missing: install {prefix}-g++ (Homebrew: brew install mingw-w64)"
            )
        configure += [
            "-DCMAKE_SYSTEM_NAME=Windows",
            f"-DCMAKE_SYSTEM_PROCESSOR={'ARM64' if arch == 'arm64' else 'AMD64'}",
            f"-DCMAKE_CXX_COMPILER={compiler}",
        ]
        windres = shutil.which(f"{prefix}-windres")
        if windres:
            configure.append(f"-DCMAKE_RC_COMPILER={windres}")
        if shutil.which("ninja"):
            configure += ["-G", "Ninja"]
    _run(configure, log)
    _run(
        [cmake, "--build", str(work), "--config", "Release"] + (["--clean-first"] if force else []),
        log,
    )
    candidates = [work / "Release" / "localsr-media.exe", work / "localsr-media.exe"]
    built = next((path for path in candidates if path.is_file()), None)
    if built is None:
        raise SystemExit(f"CMake built nothing named localsr-media.exe in {work}")
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--arch", default=None, choices=sorted(MSVC_ARCH))
    parser.add_argument("--toolchain", choices=["msvc", "mingw"], default=None)
    parser.add_argument("--build-dir", type=Path, default=None)
    parser.add_argument("--force", action="store_true", help="Rebuild even when up to date")
    args = parser.parse_args()
    log: list[str] = []
    built = build(
        args.output,
        arch=args.arch,
        toolchain=args.toolchain,
        build_dir=args.build_dir,
        force=args.force,
        log=log,
    )
    for line in log:
        print(line)
    print(f"localsr-media.exe: {built}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
