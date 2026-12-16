#!/usr/bin/env python3
"""Compile localsr-media.exe, the Windows Media Foundation system-codec helper.

Links only standard Windows SDK libraries (mfplat, mfreadwrite, mfuuid, mf,
d3d11, dxgi, ole32, shlwapi, wmcodecdspuuid), so it adds no third-party codec
code to a Windows package. Outputs build/media-helper/localsr-media.exe.
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = ROOT / "packaging" / "windows" / "media-helper"
DEFAULT_OUTPUT = ROOT / "build" / "media-helper" / "localsr-media.exe"


def sources() -> list[Path]:
    return sorted([SOURCE_DIR / "CMakeLists.txt", *SOURCE_DIR.glob("src/*.cpp")])


def is_current(output: Path) -> bool:
    if not output.is_file():
        return False
    built = output.stat().st_mtime
    return all(source.stat().st_mtime <= built for source in sources() + [Path(__file__)])


def build(
    output: Path = DEFAULT_OUTPUT,
    *,
    build_dir: Path | None = None,
    force: bool = False,
) -> Path:
    if sys.platform != "win32":
        raise SystemExit("localsr-media.exe is built on Windows only")
    if not force and is_current(output):
        return output
    cmake = shutil.which("cmake")
    if cmake is None:
        raise SystemExit("cmake is missing; install Visual Studio Build Tools or CMake")
    work = (build_dir or (ROOT / "build" / "windows-media-helper-cmake")).resolve()
    work.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [cmake, "-S", str(SOURCE_DIR), "-B", str(work), "-DCMAKE_BUILD_TYPE=Release"],
        check=True,
    )
    subprocess.run(
        [cmake, "--build", str(work), "--config", "Release"],
        check=True,
    )
    candidates = [
        work / "Release" / "localsr-media.exe",
        work / "localsr-media.exe",
    ]
    built = next((path for path in candidates if path.is_file()), None)
    if built is None:
        raise SystemExit(f"CMake build succeeded but localsr-media.exe was not found in {work}")
    output.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(built, output)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--build-dir", type=Path, default=None)
    parser.add_argument("--force", action="store_true", help="Rebuild even when up to date")
    args = parser.parse_args()
    built = build(args.output, build_dir=args.build_dir, force=args.force)
    print(f"localsr-media.exe: {built}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
