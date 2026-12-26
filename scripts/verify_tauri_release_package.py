#!/usr/bin/env python3
"""Verify the native container and bundled binaries of a Tauri release package."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shlex
import shutil
import struct
import subprocess
import tempfile
from pathlib import Path

from verify_macho_tree import inspect as inspect_macho_tree
from verify_macho_tree import macho_arches

ELF_ARCHES = {62: "x86_64", 183: "arm64"}
PE_ARCHES = {0x014C: "x86", 0x8664: "x86_64", 0xAA64: "arm64"}
FORBIDDEN_DEB_BINARIES = frozenset({"engine-chunks"})
BASELINE_PRE_AVX2_CPU_BACKENDS = {
    "linux": frozenset({"libggml-cpu-x64.so", "libggml-cpu-sse42.so"}),
    "windows": frozenset({"ggml-cpu-x64.dll", "ggml-cpu-sse42.dll"}),
}


def read_elf_arch(path: Path) -> str:
    with path.open("rb") as stream:
        header = stream.read(64)
    if len(header) < 20 or header[:4] != b"\x7fELF":
        raise ValueError(f"{path.name} is not an ELF package")
    endian = "<" if header[5] == 1 else ">" if header[5] == 2 else None
    if endian is None:
        raise ValueError(f"{path.name} has invalid ELF endianness")
    machine = struct.unpack_from(endian + "H", header, 18)[0]
    return ELF_ARCHES.get(machine, f"elf-machine-{machine}")


def read_pe_arch(path: Path) -> str:
    with path.open("rb") as stream:
        header = stream.read(65536)
    if len(header) < 64 or header[:2] != b"MZ":
        raise ValueError(f"{path.name} is not a PE package")
    offset = struct.unpack_from("<I", header, 0x3C)[0]
    if offset + 6 > len(header) or header[offset : offset + 4] != b"PE\0\0":
        raise ValueError(f"{path.name} has an invalid PE header")
    machine = struct.unpack_from("<H", header, offset + 4)[0]
    return PE_ARCHES.get(machine, f"pe-machine-0x{machine:04x}")


def mount_dmg(path: Path) -> tuple[Path, str]:
    result = subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-plist", str(path)],
        check=True,
        capture_output=True,
    )
    payload = plistlib.loads(result.stdout)
    entities = payload.get("system-entities", [])
    mounts = [entry.get("mount-point") for entry in entities if entry.get("mount-point")]
    devices = [entry.get("dev-entry") for entry in entities if entry.get("dev-entry")]
    if not mounts or not devices:
        raise ValueError("hdiutil did not report a mounted volume")
    return Path(mounts[-1]), str(devices[-1])


def verify_macos(path: Path, architecture: str) -> dict[str, object]:
    with path.open("rb") as stream:
        stream.seek(-512, 2)
        if stream.read(4) != b"koly":
            raise ValueError(f"{path.name} is not an Apple UDIF disk image")
    mount, device = mount_dmg(path)
    try:
        apps = sorted(mount.glob("*.app"))
        if len(apps) != 1:
            raise ValueError(f"expected exactly one app in {path.name}, found {len(apps)}")
        with (apps[0] / "Contents" / "Info.plist").open("rb") as stream:
            executable_name = plistlib.load(stream).get("CFBundleExecutable")
        if not executable_name:
            raise ValueError("the bundled app has no CFBundleExecutable")
        main = apps[0] / "Contents" / "MacOS" / str(executable_name)
        report = inspect_macho_tree(apps[0], {architecture}, main)
        deflate = _tree_deflate_report(apps[0], path.name, suffixes=(".so",))
        if deflate is not None:
            for rel in deflate:
                with (apps[0] / rel).open("rb") as stream:
                    arches = macho_arches(stream.read(4096))
                if arches is None or (
                    report.get("result") == "PASS" and architecture not in arches
                ):
                    raise ValueError(
                        f"{path.name} deflate extension {rel} is not a {architecture} Mach-O binary"
                    )
            report["deflate_extension"] = deflate
        report["container"] = "Apple UDIF disk image"
        report["artifact"] = path.name
        return report
    finally:
        subprocess.run(["hdiutil", "detach", device], check=True, capture_output=True)


def verify_edit_runtime_inventory(
    platform: str,
    architecture: str,
    executable_name: str | None,
    executable_arch: str | None,
    libraries: dict[str, str],
) -> dict[str, object]:
    """Verify that a packaged edit runtime matches architecture and includes a pre-AVX2 x86_64 backend."""
    expected_exe = "sd-cli.exe" if platform == "windows" else "sd-cli"
    if executable_name != expected_exe or not executable_arch:
        raise ValueError(f"{platform} edit runtime is missing {expected_exe}")
    if executable_arch != architecture:
        raise ValueError(f"{expected_exe} is {executable_arch}, expected {architecture}")

    normalized = (
        {name.lower(): (name, arch) for name, arch in libraries.items()}
        if platform == "windows"
        else {name: (name, arch) for name, arch in libraries.items()}
    )
    cpu_backends = sorted(
        orig_name
        for key, (orig_name, _) in normalized.items()
        if key.startswith(("libggml-cpu-", "ggml-cpu-"))
    )
    for key, (orig_name, lib_arch) in normalized.items():
        if key.startswith(("libggml-cpu-", "ggml-cpu-")) and lib_arch != architecture:
            raise ValueError(f"{orig_name} is {lib_arch}, expected {architecture}")

    baseline_found: list[str] = []
    if architecture == "x86_64" and platform in BASELINE_PRE_AVX2_CPU_BACKENDS:
        candidates = BASELINE_PRE_AVX2_CPU_BACKENDS[platform]
        baseline_found = sorted(
            orig_name for key, (orig_name, _) in normalized.items() if key in candidates
        )
        if not baseline_found:
            raise ValueError(
                f"x86_64 {platform} edit runtime is missing a baseline pre-AVX2 ggml-cpu library "
                f"(expected one of {sorted(candidates)}; found CPU backends: {cpu_backends})"
            )

    return {
        "executable": executable_name,
        "architecture": executable_arch,
        "cpu_backends": cpu_backends,
        "baseline_pre_avx2_backends": baseline_found,
        "result": "PASS",
    }


def verify_edit_runtime(edit_dir: Path, platform: str, architecture: str) -> dict[str, object]:
    """Verify an extracted or staged edit runtime directory on disk."""
    expected_exe = "sd-cli.exe" if platform == "windows" else "sd-cli"
    exe_path = edit_dir / expected_exe
    if not exe_path.is_file():
        raise ValueError(f"edit runtime in {edit_dir} is missing {expected_exe}")
    read_arch = read_pe_arch if platform == "windows" else read_elf_arch
    exe_arch = read_arch(exe_path)
    libraries: dict[str, str] = {}
    for item in sorted(edit_dir.iterdir()):
        if not item.is_file():
            continue
        lower = item.name.lower()
        is_cpu_lib = (
            platform == "windows" and lower.startswith("ggml-cpu-") and lower.endswith(".dll")
        ) or (
            platform == "linux"
            and item.name.startswith("libggml-cpu-")
            and item.name.endswith(".so")
        )
        if is_cpu_lib:
            libraries[item.name] = read_arch(item)
    return verify_edit_runtime_inventory(platform, architecture, expected_exe, exe_arch, libraries)


def deflate_extensions(
    paths: list[str], *, suffixes: tuple[str, ...] = (".so", ".pyd")
) -> list[str]:
    """The deflate wheel's extension among a frozen engine's files (POSIX relative paths).

    PyInstaller keeps it as ``_internal/deflate/_deflate.abi3.so`` (Linux, macOS) or
    ``_internal/deflate/_deflate.pyd`` (Windows).
    """
    found = []
    for raw in paths:
        parts = raw.replace("\\", "/").rstrip("/").split("/")
        if (
            len(parts) >= 3
            and parts[-3:-1] == ["_internal", "deflate"]
            and parts[-1].startswith("_deflate.")
            and parts[-1].endswith(suffixes)
        ):
            found.append(raw)
    return sorted(found)


def require_deflate_extension(
    paths: list[str], package: str, *, suffixes: tuple[str, ...] = (".so", ".pyd")
) -> list[str]:
    """TIFF strips are deflated by libdeflate only when the engine carries the pinned deflate
    wheel (png_writer.py); without it they silently fall back to zlib-ng or zlib."""
    found = deflate_extensions(paths, suffixes=suffixes)
    if not found:
        raise ValueError(
            f"{package} has a frozen engine (_internal) without the deflate wheel's extension "
            "(_internal/deflate/_deflate.*), so TIFF export would not use libdeflate"
        )
    return found


def _tree_deflate_report(
    tree: Path, package: str, *, suffixes: tuple[str, ...] = (".so", ".pyd")
) -> list[str] | None:
    has_internal = False
    files: list[str] = []
    for path in sorted(tree.rglob("*")):
        rel = path.relative_to(tree).as_posix()
        if "_internal" in rel.split("/"):
            has_internal = True
        if path.is_file():
            files.append(rel)
    if not has_internal:
        return None
    return require_deflate_extension(files, package, suffixes=suffixes)


def _find_edit_runtimes_in_tree(tree: Path, platform: str) -> tuple[list[Path], bool]:
    exe_name = "sd-cli.exe" if platform == "windows" else "sd-cli"
    edit_dirs: list[Path] = []
    seen: set[Path] = set()
    has_internal = False
    for path in sorted(tree.rglob("*")):
        if path.is_dir() and path.name == "_internal":
            has_internal = True
        elif path.is_file() and path.name == exe_name:
            resolved = path.parent.resolve()
            if resolved not in seen:
                seen.add(resolved)
                edit_dirs.append(path.parent)
        elif path.is_dir() and path.name == "edit" and path.parent.name == "_internal":
            resolved = path.resolve()
            if resolved not in seen:
                seen.add(resolved)
                edit_dirs.append(path)
    return edit_dirs, has_internal


def _verify_tree_edit_runtimes(
    tree: Path, platform: str, architecture: str
) -> dict[str, object] | None:
    edit_dirs, has_internal = _find_edit_runtimes_in_tree(tree, platform)
    if not edit_dirs:
        if architecture == "x86_64" and has_internal:
            raise ValueError(
                f"x86_64 {platform} package contains a frozen worker (_internal) without an edit runtime"
            )
        return None
    reports = [verify_edit_runtime(edit_dir, platform, architecture) for edit_dir in edit_dirs]
    return reports[0]


def verify_windows(path: Path, architecture: str, smoke_report: Path | None) -> dict[str, object]:
    container_architecture = read_pe_arch(path)
    if smoke_report is None or not smoke_report.is_file():
        raise ValueError("Windows NSIS verification requires the installed-package smoke report")
    smoke = json.loads(smoke_report.read_text(encoding="utf-8"))
    evidence = smoke.get("package_architecture")
    if not isinstance(evidence, dict) or evidence.get("package_type") != "nsis":
        raise ValueError("Windows smoke report has no NSIS payload architecture evidence")
    container = evidence.get("container")
    if not isinstance(container, dict) or container.get("architecture") != container_architecture:
        raise ValueError("Windows smoke report does not match the NSIS PE bootstrap")
    payloads = evidence.get("native_payloads")
    if not isinstance(payloads, list):
        raise ValueError("Windows smoke report has no native payload list")
    by_role = {
        item.get("role"): item
        for item in payloads
        if isinstance(item, dict) and isinstance(item.get("role"), str)
    }
    missing = sorted({"host", "worker"} - set(by_role))
    mismatches = [
        {
            "role": role,
            "path": item.get("path"),
            "actual": item.get("architecture"),
            "expected": architecture,
        }
        for role, item in sorted(by_role.items())
        if item.get("format") != "PE" or item.get("architecture") != architecture
    ]
    if missing:
        mismatches.append({"missing_roles": missing})
    edit_report: dict[str, object] | None = None
    if architecture == "x86_64" and "edit_runtime" in evidence:
        raw_edit = evidence.get("edit_runtime")
        if not isinstance(raw_edit, dict) or raw_edit.get("present") is False:
            raise ValueError("Windows x86_64 package is missing its edit runtime")
        libraries = raw_edit.get("libraries")
        if not isinstance(libraries, dict):
            raise ValueError(
                "Windows x86_64 edit runtime evidence is missing library architectures"
            )
        edit_report = verify_edit_runtime_inventory(
            "windows",
            architecture,
            raw_edit.get("executable"),
            raw_edit.get("executable_architecture"),
            {str(k): str(v) for k, v in libraries.items()},
        )
    report: dict[str, object] = {
        "schema_version": 1,
        "artifact": path.name,
        "container": "NSIS PE installer",
        "container_architecture": container_architecture,
        "required_architectures": [architecture],
        "native_binary_count": len(payloads),
        "main": by_role.get("host"),
        "payloads": payloads,
        "mismatches": mismatches,
        "result": "PASS" if not mismatches else "FAIL",
    }
    if edit_report is not None:
        report["edit_runtime"] = edit_report
    if "edit_runtime" in evidence:
        # The smoke report saw the installed engine's _internal folder.
        deflate = evidence.get("deflate_extension")
        if not isinstance(deflate, list):
            raise ValueError("Windows smoke report has no deflate extension evidence")
        found = require_deflate_extension(
            [str(item.get("path", "")) for item in deflate if isinstance(item, dict)], path.name
        )
        for item in deflate:
            if isinstance(item, dict) and item.get("architecture") != architecture:
                mismatches.append(
                    {
                        "role": "deflate",
                        "path": item.get("path"),
                        "actual": item.get("architecture"),
                        "expected": architecture,
                    }
                )
        report["deflate_extension"] = found
        report["result"] = "PASS" if not mismatches else "FAIL"
    if mismatches:
        raise ValueError(f"Windows NSIS payload architecture verification failed: {mismatches}")
    return report


def _desktop_exec_program(desktop_path: Path) -> str:
    in_entry = False
    for raw_line in desktop_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            in_entry = line == "[Desktop Entry]"
            continue
        if in_entry and line.startswith("Exec="):
            value = line.split("=", 1)[1].strip()
            parts = shlex.split(value)
            if not parts:
                raise ValueError(f"{desktop_path.name} has an empty Exec= entry")
            return parts[0]
    raise ValueError(f"{desktop_path.name} is missing Exec= in [Desktop Entry]")


def verify_deb_tree(
    tree: Path, architecture: str, *, artifact_name: str | None = None
) -> dict[str, object]:
    usr_bin = tree / "usr" / "bin"
    if not usr_bin.is_dir():
        raise ValueError("the .deb tree has no /usr/bin directory")
    entries = sorted(path for path in usr_bin.iterdir() if path.is_symlink() or path.is_file())
    forbidden = [path for path in entries if path.name in FORBIDDEN_DEB_BINARIES]
    if forbidden:
        names = ", ".join(f"/usr/bin/{path.name}" for path in forbidden)
        raise ValueError(f"the .deb must not ship release tool(s): {names}")
    programs = [path for path in entries if os.access(path, os.X_OK)]
    if len(programs) != 1:
        names = [f"/usr/bin/{path.name}" for path in programs]
        raise ValueError(f"the .deb must install one executable in /usr/bin, not {names}")
    host = programs[0]
    actual = read_elf_arch(host)
    applications_dir = tree / "usr" / "share" / "applications"
    desktop_files = sorted(applications_dir.glob("*.desktop")) if applications_dir.is_dir() else []
    if not desktop_files:
        raise ValueError("the .deb installs no .desktop entry under /usr/share/applications")
    expected_execs = {host.name, f"/usr/bin/{host.name}"}
    desktop_execs: dict[str, str] = {}
    for desktop_file in desktop_files:
        exec_program = _desktop_exec_program(desktop_file)
        if exec_program not in expected_execs:
            raise ValueError(
                f"{desktop_file.name} Exec={exec_program!r} does not point at host {host.name!r}"
            )
        desktop_execs[desktop_file.name] = exec_program
    mismatches = [] if actual == architecture else [{"actual": actual, "expected": architecture}]
    edit_report = _verify_tree_edit_runtimes(tree, "linux", architecture)
    deflate = _tree_deflate_report(tree, artifact_name or tree.name)
    report: dict[str, object] = {
        "schema_version": 1,
        "artifact": artifact_name or tree.name,
        "container": "Debian package",
        "required_architectures": [architecture],
        "native_binary_count": 1,
        "main": {"path": f"/usr/bin/{host.name}", "architectures": [actual]},
        "desktop_exec": desktop_execs,
        "mismatches": mismatches,
        "result": "PASS" if not mismatches else "FAIL",
    }
    if edit_report is not None:
        report["edit_runtime"] = edit_report
    if deflate is not None:
        report["deflate_extension"] = deflate
    if mismatches:
        raise ValueError(f"/usr/bin/{host.name} is {actual}, expected {architecture}")
    return report


def verify_deb(path: Path, architecture: str, deb_tree: Path | None = None) -> dict[str, object]:
    if deb_tree is not None:
        return verify_deb_tree(deb_tree, architecture, artifact_name=path.name)
    with tempfile.TemporaryDirectory(prefix="localsr-verify-deb-") as temporary:
        extracted = Path(temporary) / "tree"
        extracted.mkdir()
        subprocess.run(["dpkg-deb", "-x", str(path), str(extracted)], check=True)
        return verify_deb_tree(extracted, architecture, artifact_name=path.name)


def _find_squashfs_offset(path: Path) -> int | None:
    """The squashfs image starts where the AppImage's ELF runtime ends (its section headers
    come last). Searching for the magic instead finds the copy in the runtime's own code."""
    try:
        with path.open("rb") as stream:
            header = stream.read(64)
            if len(header) < 64 or header[:4] != b"\x7fELF" or header[4] not in (1, 2):
                return None
            order = "<" if header[5] == 1 else ">"
            if header[4] == 2:
                (shoff,) = struct.unpack_from(order + "Q", header, 0x28)
                shentsize, shnum = struct.unpack_from(order + "HH", header, 0x3A)
            else:
                (shoff,) = struct.unpack_from(order + "I", header, 0x20)
                shentsize, shnum = struct.unpack_from(order + "HH", header, 0x2E)
            offset = shoff + shentsize * shnum
            stream.seek(offset)
            magic = stream.read(4)
    except OSError:
        return None
    return offset if magic == b"hsqs" else None


def _verify_appimage_deflate(path: Path) -> list[str] | None:
    """The deflate extension inside an AppImage with a frozen engine (unsquashfs listing)."""
    offset = _find_squashfs_offset(path)
    if offset is None:
        return None
    unsquashfs = shutil.which("unsquashfs")
    if not unsquashfs:
        raise RuntimeError(f"unsquashfs is required to verify the engine inside {path.name}")
    listing = subprocess.run(
        [unsquashfs, "-l", "-o", str(offset), str(path)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    files = [line.strip() for line in listing if line.strip()]
    if not any("/_internal/" in name or name.endswith("/_internal") for name in files):
        return None
    return require_deflate_extension(files, path.name)


def _verify_appimage_edit_runtime(path: Path, architecture: str) -> dict[str, object] | None:
    offset = _find_squashfs_offset(path)
    if offset is None:
        return None
    unsquashfs = shutil.which("unsquashfs")
    if not unsquashfs:
        raise RuntimeError(f"unsquashfs is required to verify edit runtime inside {path.name}")
    listing = subprocess.run(
        [unsquashfs, "-l", "-o", str(offset), str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    edit_paths: list[str] = []
    has_internal = False
    for raw_line in listing.stdout.splitlines():
        line = raw_line.strip()
        if "/_internal/" in line or line.endswith("/_internal"):
            has_internal = True
        if "/_internal/edit/" in line or line.endswith("/sd-cli"):
            # unsquashfs -l prefixes entries with "squashfs-root/"
            rel = line.split("/", 1)[1] if "/" in line else line
            if rel:
                edit_paths.append(rel)
    if not edit_paths:
        if architecture == "x86_64" and has_internal:
            raise ValueError(
                f"x86_64 AppImage {path.name} contains a frozen worker (_internal) without an edit runtime"
            )
        return None
    with tempfile.TemporaryDirectory(prefix="localsr-verify-appimage-") as temporary:
        extracted = Path(temporary) / "tree"
        extracted.mkdir()
        subprocess.run(
            [
                unsquashfs,
                "-n",
                "-f",
                "-q",
                "-d",
                str(extracted),
                "-o",
                str(offset),
                str(path),
                *edit_paths,
            ],
            check=True,
        )
        return _verify_tree_edit_runtimes(extracted, "linux", architecture)


def verify(
    path: Path,
    platform: str,
    architecture: str,
    smoke_report: Path | None = None,
    deb_tree: Path | None = None,
    *,
    app_tree: Path | None = None,
    edit_runtime: Path | None = None,
) -> dict[str, object]:
    if edit_runtime is not None:
        return verify_edit_runtime(edit_runtime, platform, architecture)
    if platform == "macos":
        report = verify_macos(path, architecture)
        if report.get("result") != "PASS":
            raise ValueError(f"Mach-O verification failed: {report.get('mismatches')}")
        return report
    if platform == "windows":
        return verify_windows(path, architecture, smoke_report)
    elif platform == "linux":
        if deb_tree is not None or path.suffix.lower() == ".deb":
            return verify_deb(path, architecture, deb_tree)
        actual = read_elf_arch(path)
        container = "ELF"
    else:
        raise ValueError(f"unsupported platform: {platform}")
    edit_report: dict[str, object] | None = None
    deflate: list[str] | None = None
    if actual == architecture:
        if app_tree is not None:
            edit_report = _verify_tree_edit_runtimes(app_tree, "linux", architecture)
            deflate = _tree_deflate_report(app_tree, path.name)
        else:
            edit_report = _verify_appimage_edit_runtime(path, architecture)
            deflate = _verify_appimage_deflate(path)
    report: dict[str, object] = {
        "schema_version": 1,
        "artifact": path.name,
        "container": container,
        "required_architectures": [architecture],
        "native_binary_count": 1,
        "main": {"path": str(path), "architectures": [actual]},
        "mismatches": [] if actual == architecture else [{"actual": actual}],
        "result": "PASS" if actual == architecture else "FAIL",
    }
    if edit_report is not None:
        report["edit_runtime"] = edit_report
    if deflate is not None:
        report["deflate_extension"] = deflate
    if report["result"] != "PASS":
        raise ValueError(f"{path.name} is {actual}, expected {architecture}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("artifact", type=Path)
    parser.add_argument("--platform", choices=("linux", "windows", "macos"), required=True)
    parser.add_argument("--architecture", choices=("x86_64", "arm64"), required=True)
    parser.add_argument("--smoke-report", type=Path)
    parser.add_argument("--deb-tree", type=Path)
    parser.add_argument("--app-tree", type=Path)
    parser.add_argument("--edit-runtime", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    report = verify(
        args.artifact.resolve(),
        args.platform,
        args.architecture,
        args.smoke_report,
        args.deb_tree.resolve() if args.deb_tree else None,
        app_tree=args.app_tree.resolve() if args.app_tree else None,
        edit_runtime=args.edit_runtime.resolve() if args.edit_runtime else None,
    )
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
