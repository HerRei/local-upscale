"""Check the native Intel runtime shipped beside a frozen worker."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

MANIFEST_NAME = "xpu-runtime.json"
ELF_X86_64_HEADER = b"\x7fELF\x02\x01"
ELF_X86_64_MACHINE = 62
SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
REQUIRED_LIBRARIES = (
    "libsycl.so",
    "libur_loader.so",
    "libur_adapter_level_zero.so",
    "libur_adapter_level_zero_v2.so",
    "libur_adapter_opencl.so",
)
REQUIRED_DISTRIBUTIONS = frozenset({"intel-cmplr-lib-ur", "intel-sycl-rt"})
# Windows: the SYCL runtime, its Unified Runtime proxy loader, the loader and its adapters,
# placed where torch's DLL loader looks (sys.exec_prefix/Library/bin, as in a pip venv).
WINDOWS_LIBRARY_DIR = "Library/bin"
WINDOWS_REQUIRED_LIBRARIES = (
    re.compile(r"^sycl[0-9]+\.dll$", re.IGNORECASE),
    re.compile(r"^ur_win_proxy_loader\.dll$", re.IGNORECASE),
    re.compile(r"^ur_loader\.dll$", re.IGNORECASE),
    re.compile(r"^ur_adapter_level_zero\.dll$", re.IGNORECASE),
    re.compile(r"^ur_adapter_level_zero_v2\.dll$", re.IGNORECASE),
    re.compile(r"^ur_adapter_opencl\.dll$", re.IGNORECASE),
)
PE_X86_64_MACHINE = 0x8664


def require_runtime_libraries(names: list[str], *, platform: str = "linux") -> None:
    if platform == "windows":
        missing = [
            pattern.pattern.strip("^$").replace("\\", "")
            for pattern in WINDOWS_REQUIRED_LIBRARIES
            if not any(pattern.fullmatch(name) for name in names)
        ]
    else:
        missing = [
            base
            for base in REQUIRED_LIBRARIES
            if not any(n == base or n.startswith(base + ".") for n in names)
        ]
    if missing:
        raise RuntimeError(f"XPU runtime is missing native libraries: {', '.join(missing)}")


def _is_pe_x86_64(path: Path) -> bool:
    """A Windows x64 DLL: MZ header, PE signature, AMD64 machine."""
    with path.open("rb") as stream:
        header = stream.read(64)
        if len(header) < 64 or header[:2] != b"MZ":
            return False
        stream.seek(int.from_bytes(header[0x3C:0x40], "little"))
        signature = stream.read(6)
    return signature[:4] == b"PE\0\0" and int.from_bytes(signature[4:6], "little") == (
        PE_X86_64_MACHINE
    )


def _is_gnu_linker_script(header: bytes) -> bool:
    """Detect GNU ld text scripts, which some runtime wheels ship as *.so."""
    stripped = header.lstrip()
    return stripped.startswith((b"/*", b"GROUP", b"INPUT"))


def verify_bundled_runtime(root: Path, torch_version: str) -> dict[str, object]:
    """Verify actual bundled files without initializing a GPU or loading a driver."""
    try:
        manifest = json.loads((root / "localsr" / MANIFEST_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError("Bundled XPU runtime manifest is missing or invalid") from exc
    if (
        not isinstance(manifest, dict)
        or manifest.get("schema_version") != 1
        or manifest.get("torch_version") != torch_version
    ):
        raise RuntimeError("Bundled XPU runtime manifest has a different runtime identity")
    distributions = manifest.get("distributions")
    if not isinstance(distributions, dict) or not REQUIRED_DISTRIBUTIONS.issubset(distributions):
        raise RuntimeError("Bundled XPU runtime lacks Intel distribution evidence")
    if not all(isinstance(version, str) and version for version in distributions.values()):
        raise RuntimeError("Bundled XPU runtime has invalid distribution versions")
    platform = manifest.get("platform", "linux")
    library_dir = manifest.get("library_dir", "")
    if (platform, library_dir) not in {("linux", ""), ("windows", WINDOWS_LIBRARY_DIR)}:
        raise RuntimeError("Bundled XPU runtime manifest names an unknown platform or folder")
    libraries, data_files = manifest.get("libraries"), manifest.get("data_files")
    if not isinstance(libraries, list) or not isinstance(data_files, list):
        raise RuntimeError("Bundled XPU runtime has no native file inventory")
    names = libraries + data_files
    if not all(
        isinstance(name, str)
        and name not in {"", ".", ".."}
        and "/" not in name
        and "\\" not in name
        for name in names
    ) or len(set(names)) != len(names):
        raise RuntimeError("Bundled XPU runtime contains unsafe or duplicate file paths")
    require_runtime_libraries(libraries, platform=platform)
    file_hashes = manifest.get("file_hashes")
    if file_hashes is not None:
        if not isinstance(file_hashes, dict) or set(file_hashes) != set(names):
            raise RuntimeError("Bundled XPU runtime file_hashes does not match its file inventory")
    root = root.resolve()
    files_root = (root / library_dir).resolve() if library_dir else root
    for name in names:
        path = (files_root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file() or path.stat().st_size == 0:
            raise RuntimeError(f"Bundled XPU runtime file is missing: {name}")
        if file_hashes is not None:
            entry = file_hashes[name]
            expected = entry.get("sha256") if isinstance(entry, dict) else None
            if not isinstance(expected, str) or not SHA256_HEX_RE.fullmatch(expected):
                raise RuntimeError(f"Bundled XPU runtime has an invalid SHA-256 entry: {name}")
            with path.open("rb") as digest_stream:
                actual = hashlib.file_digest(digest_stream, "sha256").hexdigest()
            if actual != expected:
                raise RuntimeError(
                    f"Bundled XPU runtime file was modified (SHA-256 mismatch): {name}"
                )
        if name in libraries and platform == "windows":
            if not _is_pe_x86_64(path):
                raise RuntimeError(f"Bundled XPU runtime library is not an x64 DLL: {name}")
            continue
        if name in libraries:
            with path.open("rb") as stream:
                header = stream.read(20)
            if _is_gnu_linker_script(header):
                # Intel compiler wheels ship unversioned linker scripts such as
                # libintlc.so ("GROUP ( libintlc.so.5 )") alongside the real ELF.
                continue
            if (
                header[:6] != ELF_X86_64_HEADER
                or int.from_bytes(header[18:20], "little") != ELF_X86_64_MACHINE
            ):
                raise RuntimeError(f"Bundled XPU runtime library is not x86-64 ELF: {name}")
    return {
        "xpu_runtime_platform": platform,
        "xpu_runtime_files_verified": True,
        "xpu_runtime_hashes_verified": file_hashes is not None,
        "xpu_runtime_library_count": len(libraries),
        "xpu_runtime_data_file_count": len(data_files),
        "xpu_runtime_distributions": distributions,
    }
