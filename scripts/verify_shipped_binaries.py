#!/usr/bin/env python3
"""Fail-closed allowlist gate for every native binary in a shipped LocalSR tree.

Every native file (detected by ELF/PE/Mach-O magic bytes or native file extension)
must match exactly one entry in ``packaging/third-party/binaries.json`` for the target
platform. Unknown files, overlapping manifest globs, Windows PE / ELF / Mach-O vendor
mismatches, and entries marked ``UNKNOWN`` always fail. Entries marked ``PENDING-OWNER``
and new files matching ``review_on_new`` entries fail in release mode and warn in
``--preview`` mode.
"""

from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MANIFEST = ROOT / "packaging" / "third-party" / "binaries.json"
VALID_PLATFORMS = frozenset({"windows", "linux", "macos"})
TRACKED_VENDORS = frozenset({"NVIDIA", "Intel", "Microsoft", "Qualcomm", "AMD", "Arm"})

MACHO_FIXED_MAGICS = (
    b"\xfe\xed\xfa\xce",  # MH_MAGIC
    b"\xce\xfa\xed\xfe",  # MH_CIGAM
    b"\xfe\xed\xfa\xcf",  # MH_MAGIC_64
    b"\xcf\xfa\xed\xfe",  # MH_CIGAM_64
    b"\xca\xfe\xba\xbf",  # FAT_MAGIC_64
    b"\xbf\xba\xfe\xca",  # FAT_CIGAM_64
)
MACHO_FAT_MAGICS = (
    b"\xca\xfe\xba\xbe",  # FAT_MAGIC (shared with Java class files; check nfat_arch)
    b"\xbe\xba\xfe\xca",  # FAT_CIGAM
)

PE_EXTENSIONS = frozenset({".dll", ".exe", ".pyd", ".sys", ".ocx", ".cpl", ".drv"})
NATIVE_EXTENSIONS = frozenset(
    {
        ".dll",
        ".pyd",
        ".exe",
        ".dylib",
        ".node",
        ".a",
        ".lib",
        ".bc",
        ".ptx",
        ".cubin",
        ".fatbin",
        ".metallib",
        ".hsaco",
        ".co",  # ROCm compressed code object (CCOB)
        ".aks2",  # AOTriton kernel image
    }
)
VERSIONED_SO_RE = re.compile(r"\.so(\.[0-9][0-9A-Za-z._-]*)?$")

COMPANY_VENDOR_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("NVIDIA", re.compile(r"\bnvidia\b", re.IGNORECASE)),
    ("Intel", re.compile(r"\bintel\b", re.IGNORECASE)),
    ("Microsoft", re.compile(r"\bmicrosoft\b", re.IGNORECASE)),
    ("Qualcomm", re.compile(r"\bqualcomm\b", re.IGNORECASE)),
    ("AMD", re.compile(r"\b(?:amd|advanced micro devices)\b", re.IGNORECASE)),
    ("Arm", re.compile(r"\barm\b(?:\s+(?:limited|ltd|holdings|inc))?", re.IGNORECASE)),
)

# Filename/path provenance patterns so broad globs cannot hide vendor runtimes on ELF/Mach-O.
VENDOR_FILENAME_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "NVIDIA",
        re.compile(
            r"^(?:lib)?(?:cudart|cublas|cufft|curand|cusolver|cusparse|cudnn|cupti|cufile|"
            r"nvrtc|nvjitlink|nvtoolsext|nvtx|nvshmem|nccl|npp|nvjpeg|nvblas|nvvm|nvperf|"
            r"nvfatbin|nvptxcompiler|cudla|cuobjclient|checkpoint|pcsamplingutil|nvcuda|"
            r"nvml|nvidia-|cuda\.so|ptxas|cuobjdump|nvdisasm|nvlink|fatbinary|nvcc|libdevice)",
            re.IGNORECASE,
        ),
    ),
    (
        "Intel",
        re.compile(
            r"^(?:lib)?(?:iomp|mkl|openvino|tbb|sycl|ur_loader|ur_adapter_|ze_|"
            r"imf\.so|intlc\.so|irng\.so|svml\.so|ccl(?:_|\.so)|pti(?:_|\.so)|"
            r"umf(?:_|\.so)|icx-lto|intelocl|omptarget|archer|xptifw|tcm(?:_|\.so))",
            re.IGNORECASE,
        ),
    ),
    (
        "Microsoft",
        re.compile(
            r"^(?:directml|wintrust|crypt32|api-ms-win-|ext-ms-win-|ucrtbase|"
            r"vcruntime|msvcp|vcomp|concrt|dbghelp|webview2loader)",
            re.IGNORECASE,
        ),
    ),
    (
        "Qualcomm",
        re.compile(r"^(?:lib)?(?:qnn|htp|snpe)", re.IGNORECASE),
    ),
    (
        "AMD",
        re.compile(
            r"^(?:lib)?(?:roc(?:blas|fft|m|profiler|rand|roller|solver|sparse|tracer|tx)|"
            r"hip(?:blas|fft|rand|rtc|solver|sparse)|hsa-|miopen|rccl|aotriton|"
            r"amd_comgr|amdhip|drm_amdgpu)",
            re.IGNORECASE,
        ),
    ),
    (
        "Arm",
        re.compile(r"^(?:lib)?armpl", re.IGNORECASE),
    ),
)

# Windows OS system DLLs shipped in System32 on every Windows 10/11 installation
# (not redistributable; licence review finding L-6 in release-review-1220/opus-L-licences.md).
# Kept in sync with packaging/tauri_worker.spec. Redistributable VC++ runtime DLLs
# (vcruntime140*, msvcp140*, vcomp140.dll, concrt140.dll), DirectML.dll,
# and WebView2Loader.dll are intentionally excluded from this set.
WINDOWS_SYSTEM_DLL_PREFIXES: tuple[str, ...] = (
    "api-ms-win-",
    "ext-ms-win-",
)
WINDOWS_SYSTEM_DLLS: frozenset[str] = frozenset(
    {
        "ucrtbase.dll",
        "wintrust.dll",
        "crypt32.dll",
        "cryptbase.dll",
        "cryptsp.dll",
        "bcrypt.dll",
        "bcryptprimitives.dll",
        "ncrypt.dll",
        "secur32.dll",
        "sspicli.dll",
        "advapi32.dll",
        "cabinet.dll",
        "cfgmgr32.dll",
        "combase.dll",
        "comctl32.dll",
        "comdlg32.dll",
        "coredll.dll",
        "d3d9.dll",
        "d3d11.dll",
        "d3d12.dll",
        "d3d12core.dll",
        "dbghelp.dll",
        "dnsapi.dll",
        "dwmapi.dll",
        "dxgi.dll",
        "dxva2.dll",
        "gdi32.dll",
        "gdi32full.dll",
        "imagehlp.dll",
        "imm32.dll",
        "iphlpapi.dll",
        "kernel32.dll",
        "kernelbase.dll",
        "mf.dll",
        "mfplat.dll",
        "mfreadwrite.dll",
        "mfuuid.dll",
        "mpr.dll",
        "msimg32.dll",
        "msvcrt.dll",
        "mswsock.dll",
        "netapi32.dll",
        "ntdll.dll",
        "ole32.dll",
        "oleacc.dll",
        "oleaut32.dll",
        "powrprof.dll",
        "profapi.dll",
        "propsys.dll",
        "psapi.dll",
        "rpcrt4.dll",
        "sechost.dll",
        "setupapi.dll",
        "shcore.dll",
        "shell32.dll",
        "shlwapi.dll",
        "user32.dll",
        "userenv.dll",
        "usp10.dll",
        "uxtheme.dll",
        "version.dll",
        "wevtapi.dll",
        "win32u.dll",
        "winhttp.dll",
        "wininet.dll",
        "winmm.dll",
        "wldap32.dll",
        "ws2_32.dll",
        "wtsapi32.dll",
    }
)


def is_windows_system_dll(path_or_name: str) -> bool:
    """Return True if ``path_or_name`` names a Windows OS system DLL shipped in System32."""
    name = Path(path_or_name.replace("\\", "/")).name.lower()
    if not name.endswith(".dll"):
        return False
    return name.startswith(WINDOWS_SYSTEM_DLL_PREFIXES) or name in WINDOWS_SYSTEM_DLLS


# Ubuntu host packages that must never pass under a dpkg-owned host library rule: patent
# encumbered media, vendor drivers, *-dev build packages (static archives and unversioned
# linker symlinks are not runtime dependencies), and GPL-only libraries (the rule ships host
# libraries as LGPL-2.1-or-later; GNU readline, binutils' libbfd/libctf, gpm, pciutils'
# libpci, FFTW, Ghostscript, Poppler, libcdio, MySQL's client, Samba's clients, GSL,
# cryptsetup, parted, gdbm, JBIG-KIT's libjbig and S-Lang are GPL, and libcaca needs S-Lang).
FORBIDDEN_DPKG_PACKAGES = re.compile(
    r"^(?:libavcodec|libavformat|libavfilter|libavutil|libavdevice|libswscale|libswresample|"
    r"libpostproc|libx264|libx265|libopenh264|libfdk-aac|libfaad|liba52|libmpeg2|libdvdread|"
    r"libxvidcore|libopencore-amr|libvo-amrwbenc|libtwolame|libdca|libde265|"
    r"nvidia-|libnvidia-|cuda-|libcuda|gstreamer1\.0-libav|gstreamer1\.0-plugins-ugly|"
    r"libreadline|libbinutils|libctf|libgpm|libpci[0-9]|libfftw3|libgs[0-9]|libpoppler|"
    r"libcdio|libiso9660|libudf|libmysqlclient|libsmbclient|libwbclient|libgsl|"
    r"libcryptsetup|libparted|libgdbm|libjbig|libslang|libcaca)"
    r"|-dev$",
    re.IGNORECASE,
)

REQUIRED_ENTRY_FIELDS = (
    "id",
    "glob",
    "platforms",
    "component",
    "licence",
    "vendor",
    "basis",
    "notice",
    "source",
    "reviewed",
)


class GateError(RuntimeError):
    """Configuration or invocation error (exit code 2)."""


def detect_binary_format(path: Path) -> str | None:
    """Detect ELF, Mach-O, or PE binary format from file header magic bytes."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        with path.open("rb") as stream:
            head = stream.read(64)
            if len(head) < 4:
                return None
            if head[:4] == b"\x7fELF":
                return "ELF"
            if head[:4] in MACHO_FIXED_MAGICS:
                return "Mach-O"
            if head[:4] in MACHO_FAT_MAGICS and len(head) >= 8:
                endian = "big" if head[:4] == b"\xca\xfe\xba\xbe" else "little"
                nfat_arch = int.from_bytes(head[4:8], endian)
                if 1 <= nfat_arch <= 20:
                    return "Mach-O"
            if head[:2] == b"MZ":
                if len(head) >= 64:
                    pe_off = struct.unpack_from("<I", head, 0x3C)[0]
                    if 0x40 <= pe_off <= 16 * 1024 * 1024:
                        stream.seek(pe_off)
                        if stream.read(4) == b"PE\x00\x00":
                            return "PE"
                if path.suffix.lower() in PE_EXTENSIONS:
                    return "PE"
    except OSError:
        return None
    return None


def is_native_extension(name: str) -> bool:
    """Return True when the filename carries a native library, executable, or object suffix."""
    lower = name.lower()
    suffix = Path(lower).suffix
    if suffix in NATIVE_EXTENSIONS:
        return True
    return bool(VERSIONED_SO_RE.search(name))


def is_native_file(path: Path, rel_posix: str) -> tuple[bool, str | None]:
    """Return (is_native, detected_format) using magic bytes first and extension second."""
    fmt = detect_binary_format(path)
    if fmt is not None:
        return True, fmt
    name = Path(rel_posix).name
    if is_native_extension(name):
        if Path(name.lower()).suffix in ARCHIVE_EXTENSIONS and not _has_archive_magic(path):
            # A ".lib"/".a" name without the ar header is text, e.g. WebKit's COPYING.LIB.
            return False, None
        return True, None
    return False, None


ARCHIVE_EXTENSIONS = frozenset({".a", ".lib"})


def _has_archive_magic(path: Path) -> bool:
    """True when the file starts like a Unix or MSVC static library (``!<arch>``)."""
    if path.is_symlink() or not path.is_file():
        return True  # cannot read it: keep treating it as native
    try:
        with path.open("rb") as stream:
            return stream.read(8) in (b"!<arch>\n", b"!<thin>\n")
    except OSError:
        return True


def _rva_to_offset(rva: int, sections: list[tuple[int, int, int, int]]) -> int | None:
    for vsize, vrva, raw_size, raw_ptr in sections:
        span = max(vsize, raw_size)
        if vrva <= rva < vrva + span:
            offset = raw_ptr + (rva - vrva)
            return offset
    return None


def _align4(pos: int) -> int:
    return (pos + 3) & ~3


def _read_utf16z(data: bytes, offset: int, limit: int) -> tuple[str, int] | None:
    pos = offset
    while pos + 1 < limit:
        if data[pos] == 0 and data[pos + 1] == 0:
            try:
                text = data[offset:pos].decode("utf-16-le")
            except UnicodeDecodeError:
                return None
            return text, pos + 2
        pos += 2
    return None


def _parse_version_strings(data: bytes) -> dict[str, str]:
    """Extract StringFileInfo key/value pairs from a VS_VERSION_INFO resource payload."""
    strings: dict[str, str] = {}

    def walk_node(start: int, limit: int) -> None:
        if start + 6 > limit:
            return
        w_length, w_value_length, w_type = struct.unpack_from("<HHH", data, start)
        if w_length < 6 or start + w_length > limit:
            return
        node_end = start + w_length
        key_res = _read_utf16z(data, start + 6, node_end)
        if key_res is None:
            return
        key, after_key = key_res
        val_pos = _align4(after_key)
        val_bytes = (w_value_length * 2) if w_type == 1 else w_value_length
        val_end = min(val_pos + val_bytes, node_end)
        child_pos = _align4(val_end)

        if key in {"VS_VERSION_INFO", "StringFileInfo"}:
            pos = child_pos
            while pos + 6 <= node_end:
                child_len = struct.unpack_from("<H", data, pos)[0]
                if child_len < 6 or pos + child_len > node_end:
                    break
                walk_node(pos, node_end)
                pos = _align4(pos + child_len)
        elif key != "VarFileInfo" and w_value_length == 0 and child_pos < node_end:
            # Language/codepage StringTable block (e.g. 040904b0).
            pos = child_pos
            while pos + 6 <= node_end:
                child_len = struct.unpack_from("<H", data, pos)[0]
                if child_len < 6 or pos + child_len > node_end:
                    break
                walk_node(pos, node_end)
                pos = _align4(pos + child_len)
        elif w_type == 1 and w_value_length > 0 and val_pos < val_end:
            raw = data[val_pos:val_end]
            try:
                value = raw.decode("utf-16-le").rstrip("\x00").strip()
            except UnicodeDecodeError:
                value = ""
            if key and value and key not in strings:
                strings[key] = value

    walk_node(0, len(data))
    if "CompanyName" not in strings:
        marker = "CompanyName".encode("utf-16-le") + b"\x00\x00"
        idx = data.find(marker)
        if idx >= 0:
            val_pos = _align4(idx + len(marker))
            val_res = _read_utf16z(data, val_pos, len(data))
            if val_res and val_res[0].strip():
                strings["CompanyName"] = val_res[0].strip()
    return strings


def read_pe_company_name(path: Path) -> str | None:
    """Read PE RT_VERSION CompanyName from a Windows PE32/PE32+ file without external tools."""
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = path.read_bytes()
    except OSError:
        return None
    if len(data) < 0x40 or data[:2] != b"MZ":
        return None
    pe_off = struct.unpack_from("<I", data, 0x3C)[0]
    if pe_off + 24 > len(data) or data[pe_off : pe_off + 4] != b"PE\x00\x00":
        return None
    num_sections = struct.unpack_from("<H", data, pe_off + 6)[0]
    size_opt = struct.unpack_from("<H", data, pe_off + 20)[0]
    opt_off = pe_off + 24
    if opt_off + size_opt > len(data) or size_opt < 2:
        return None
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic == 0x10B:  # PE32
        dd_count_off, dd_off = opt_off + 92, opt_off + 96
    elif magic == 0x20B:  # PE32+
        dd_count_off, dd_off = opt_off + 108, opt_off + 112
    else:
        return None
    if dd_count_off + 4 > opt_off + size_opt:
        return None
    num_rva = struct.unpack_from("<I", data, dd_count_off)[0]
    if num_rva <= 2 or dd_off + 24 > opt_off + size_opt:
        return None
    rsrc_rva, rsrc_size = struct.unpack_from("<II", data, dd_off + 16)
    if rsrc_rva == 0 or rsrc_size == 0:
        return None

    sec_off = opt_off + size_opt
    sections: list[tuple[int, int, int, int]] = []
    for idx in range(num_sections):
        entry_off = sec_off + idx * 40
        if entry_off + 40 > len(data):
            break
        vsize, vrva, raw_size, raw_ptr = struct.unpack_from("<IIII", data, entry_off + 8)
        sections.append((vsize, vrva, raw_size, raw_ptr))

    rsrc_file_off = _rva_to_offset(rsrc_rva, sections)
    if rsrc_file_off is None or rsrc_file_off + 16 > len(data):
        return None

    def read_dir_entries(dir_off: int) -> list[tuple[int, int]]:
        if dir_off + 16 > len(data):
            return []
        num_named, num_id = struct.unpack_from("<HH", data, dir_off + 12)
        entries: list[tuple[int, int]] = []
        base = dir_off + 16
        for i in range(num_named + num_id):
            pos = base + i * 8
            if pos + 8 > len(data):
                break
            entries.append(struct.unpack_from("<II", data, pos))
        return entries

    # Level 1: resource type 16 (RT_VERSION).
    for type_id, type_data in read_dir_entries(rsrc_file_off):
        if type_id != 16 or not (type_data & 0x80000000):
            continue
        lvl2_off = rsrc_file_off + (type_data & 0x7FFFFFFF)
        for _res_id, res_data in read_dir_entries(lvl2_off):
            if not (res_data & 0x80000000):
                continue
            lvl3_off = rsrc_file_off + (res_data & 0x7FFFFFFF)
            for _lang_id, leaf_data in read_dir_entries(lvl3_off):
                if leaf_data & 0x80000000:
                    continue
                leaf_off = rsrc_file_off + leaf_data
                if leaf_off + 16 > len(data):
                    continue
                ver_rva, ver_size = struct.unpack_from("<II", data, leaf_off)
                ver_off = _rva_to_offset(ver_rva, sections)
                if ver_off is None or ver_off + ver_size > len(data):
                    continue
                strings = _parse_version_strings(data[ver_off : ver_off + ver_size])
                if "CompanyName" in strings:
                    return strings["CompanyName"]
    return None


def detect_tracked_vendor_from_company(company_name: str) -> str | None:
    """Map a PE CompanyName string to a tracked vendor name, or None."""
    for vendor, pattern in COMPANY_VENDOR_RULES:
        if pattern.search(company_name):
            return vendor
    return None


def normalize_relpath(rel_posix: str) -> str:
    """Normalize bundle-specific engine prefixes to canonical ``engine/...`` paths."""
    norm = rel_posix.replace("\\", "/")
    # Only a leading "./" goes: lstrip would also eat the dot of `.dylibs/` or `.DirIcon`.
    while norm.startswith("./"):
        norm = norm[2:]
    for prefix in ("Contents/Resources/engine/", "usr/lib/LocalSR/engine/"):
        if norm.startswith(prefix):
            return "engine/" + norm[len(prefix) :]
    if norm.startswith("engine/"):
        return norm
    if norm.startswith("_internal/"):
        return "engine/" + norm
    if norm in {"localsr-worker", "localsr-worker.exe", "localsr-media", "localsr-media.exe"}:
        return "engine/" + norm
    return norm


def _glob_to_regex(pattern: str) -> str:
    """Translate a POSIX glob with ``**`` and nested ``{a,b}`` directly to a linear regex."""
    out: list[str] = ["^"]
    brace_depth = 0
    i = 0
    n = len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "*":
            if i + 1 < n and pattern[i + 1] == "*":
                if i + 2 < n and pattern[i + 2] == "/":
                    out.append("(?:.*/)?")
                    i += 3
                else:
                    out.append(".*")
                    i += 2
            else:
                out.append("[^/]*")
                i += 1
        elif ch == "?":
            out.append("[^/]")
            i += 1
        elif ch == "{":
            brace_depth += 1
            out.append("(?:")
            i += 1
        elif ch == "," and brace_depth > 0:
            out.append("|")
            i += 1
        elif ch == "}" and brace_depth > 0:
            brace_depth -= 1
            out.append(")")
            i += 1
        elif ch == "[":
            end = pattern.find("]", i + 1)
            if end == -1:
                out.append(re.escape(ch))
                i += 1
            else:
                body = pattern[i + 1 : end]
                if body.startswith("!"):
                    body = "^" + body[1:]
                out.append(f"[{body}]")
                i = end + 1
        else:
            out.append(re.escape(ch))
            i += 1
    if brace_depth != 0:
        raise GateError(f"unbalanced braces in glob pattern: {pattern!r}")
    out.append("$")
    return "".join(out)


def compile_glob(pattern: str, *, case_insensitive: bool = False) -> re.Pattern[str]:
    """Compile a POSIX glob pattern with ``**`` and ``{a,b}`` support to a regex."""
    flags = re.IGNORECASE if case_insensitive else 0
    return re.compile(_glob_to_regex(pattern), flags)


def parse_dist_info_owners(tree: Path) -> dict[str, str]:
    """Map canonical relative file paths inside ``tree`` to their owning Python dist name."""
    owners: dict[str, str] = {}
    if not tree.is_dir():
        return owners
    for record in tree.rglob("*.dist-info/RECORD"):
        dist_dir = record.parent
        dist_name = dist_dir.name.removesuffix(".dist-info").split("-", 1)[0].lower()
        site_root = dist_dir.parent
        try:
            site_rel = site_root.relative_to(tree).as_posix()
        except ValueError:
            continue
        try:
            with record.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                for row in csv.reader(handle):
                    if not row:
                        continue
                    member = row[0].replace("\\", "/")
                    while member.startswith("./"):
                        member = member[2:]
                    if not member or member == ".." or member.startswith(("../", "/")):
                        continue
                    joined = f"{site_rel}/{member}" if site_rel != "." else member
                    owners[normalize_relpath(joined)] = dist_name
        except OSError:
            continue
    return owners


def parse_relocated_dist_info_owners(tree: Path) -> dict[tuple[str, str], str]:
    """Map ``(basename, sha256_hex)`` for ``../`` PEP 376 RECORD entries to their dist name.

    Files installed outside ``site-packages`` (such as wheel ``.data/data/lib/...``
    libraries recorded as ``../../libFoo.so``) cannot be attributed by path alone
    because a build may swap in a system copy under the same basename. Matching by
    content SHA-256 attributes a wheel copy only when its bytes match the RECORD.
    """
    owners: dict[tuple[str, str], str] = {}
    if not tree.is_dir():
        return owners
    for record in sorted(tree.rglob("*.dist-info/RECORD")):
        dist_dir = record.parent
        dist_name = dist_dir.name.removesuffix(".dist-info").split("-", 1)[0].lower()
        try:
            with record.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                for row in csv.reader(handle):
                    if len(row) < 2 or not row[0]:
                        continue
                    member = row[0].replace("\\", "/")
                    while member.startswith("./"):
                        member = member[2:]
                    if not (member == ".." or member.startswith(("../", "/"))):
                        continue
                    digest = _decode_record_sha256(row[1].strip())
                    if digest is None:
                        continue
                    basename = Path(member).name
                    if basename:
                        owners[(basename, digest)] = dist_name
        except OSError:
            continue
    return owners


def _normalize_dist_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _decode_record_sha256(hash_field: str) -> str | None:
    if not hash_field.startswith("sha256="):
        return None
    value = hash_field[len("sha256=") :]
    if not value:
        return None
    padding = "=" * ((4 - len(value) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(value + padding)
    except ValueError:
        return None
    return raw.hex() if len(raw) == 32 else None


def parse_dist_info_hashes(
    tree: Path,
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], set[str]]]:
    """Read PEP 376 RECORD sha256 digests bundled under ``tree``.

    Returns ``(by_record_path, by_basename)`` keyed by normalized distribution name.
    """
    by_record_path: dict[tuple[str, str], str] = {}
    by_basename: dict[tuple[str, str], set[str]] = {}
    if not tree.is_dir():
        return by_record_path, by_basename
    for record in sorted(tree.rglob("*.dist-info/RECORD")):
        dist_dir = record.parent
        raw_dist = dist_dir.name.removesuffix(".dist-info").split("-", 1)[0]
        dist_name = _normalize_dist_name(raw_dist)
        try:
            with record.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                for row in csv.reader(handle):
                    if len(row) < 2 or not row[0]:
                        continue
                    digest = _decode_record_sha256(row[1].strip())
                    if digest is None:
                        continue
                    rec_path = row[0].replace("\\", "/")
                    by_record_path[(dist_name, rec_path)] = digest
                    by_basename.setdefault((dist_name, Path(rec_path).name), set()).add(digest)
        except OSError:
            continue
    return by_record_path, by_basename


def _find_xpu_runtime_manifests(trees: list[Path]) -> list[Path]:
    manifests: list[Path] = []
    for tree in trees:
        if not tree.is_dir():
            continue
        for rel in (
            "localsr/xpu-runtime.json",
            "engine/_internal/localsr/xpu-runtime.json",
            "usr/lib/LocalSR/engine/_internal/localsr/xpu-runtime.json",
        ):
            candidate = tree / rel
            if candidate.is_file() and candidate not in manifests:
                manifests.append(candidate)
    return manifests


def _verify_intel_xpu_byte_identity(
    trees: list[Path],
    xpu_matched_files: list[tuple[str, Path, str]],
) -> list[dict]:
    """Verify every bundled Intel XPU runtime file is byte-identical to its wheel RECORD SHA-256."""
    manifests = _find_xpu_runtime_manifests(trees)
    if not xpu_matched_files and not manifests:
        return []

    mismatches: list[dict] = []
    if not manifests:
        for canonical, _path, entry_id in xpu_matched_files:
            mismatches.append(
                {
                    "file": canonical,
                    "entry": entry_id,
                    "reason": "missing localsr/xpu-runtime.json wheel RECORD hash manifest",
                }
            )
        return mismatches

    by_record_path: dict[tuple[str, str], str] = {}
    by_basename: dict[tuple[str, str], set[str]] = {}
    for tree in trees:
        rp, bn = parse_dist_info_hashes(tree)
        by_record_path.update(rp)
        for key, digests in bn.items():
            by_basename.setdefault(key, set()).update(digests)

    manifest_file_hashes: dict[str, dict] = {}
    manifest_roots: dict[str, tuple[Path, str]] = {}
    for manifest_path in manifests:
        try:
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            mismatches.append(
                {
                    "file": manifest_path.as_posix(),
                    "entry": "xpu-runtime.json",
                    "reason": f"invalid xpu-runtime.json: {exc}",
                }
            )
            continue
        fh = data.get("file_hashes")
        if not isinstance(fh, dict) or not fh:
            mismatches.append(
                {
                    "file": manifest_path.as_posix(),
                    "entry": "xpu-runtime.json",
                    "reason": "xpu-runtime.json is missing wheel RECORD file_hashes",
                }
            )
            continue
        internal_root = manifest_path.parent.parent
        # Windows XPU puts its DLLs in Library/bin (core/xpu_runtime.py WINDOWS_LIBRARY_DIR).
        library_dir = data.get("library_dir") if data.get("platform") == "windows" else ""
        if not isinstance(library_dir, str) or library_dir not in {"", "Library/bin"}:
            mismatches.append(
                {
                    "file": manifest_path.as_posix(),
                    "entry": "xpu-runtime.json",
                    "reason": f"xpu-runtime.json names an unknown library_dir: {library_dir!r}",
                }
            )
            continue
        for filename, info in fh.items():
            manifest_file_hashes[filename] = info
            manifest_roots[filename] = (internal_root / library_dir, library_dir)

    sha_re = re.compile(r"^[0-9a-f]{64}$")
    checked_names: set[str] = set()

    def check_one(canonical: str, file_path: Path, entry_id: str) -> None:
        filename = file_path.name
        checked_names.add(filename)
        info = manifest_file_hashes.get(filename)
        if not isinstance(info, dict):
            mismatches.append(
                {
                    "file": canonical,
                    "entry": entry_id,
                    "reason": f"no wheel RECORD SHA-256 entry for {filename} in xpu-runtime.json",
                }
            )
            return
        expected = info.get("sha256")
        dist_name = _normalize_dist_name(str(info.get("distribution", "")))
        record_path = str(info.get("record_path", "")).replace("\\", "/")
        if not isinstance(expected, str) or not sha_re.fullmatch(expected):
            mismatches.append(
                {
                    "file": canonical,
                    "entry": entry_id,
                    "reason": f"invalid SHA-256 in xpu-runtime.json for {filename}",
                }
            )
            return
        if not file_path.is_file():
            mismatches.append(
                {
                    "file": canonical,
                    "entry": entry_id,
                    "reason": f"listed XPU runtime file is missing on disk: {filename}",
                }
            )
            return
        with file_path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected:
            mismatches.append(
                {
                    "file": canonical,
                    "entry": entry_id,
                    "expected_sha256": expected,
                    "actual_sha256": actual,
                    "reason": (
                        "bundled Intel file SHA-256 differs from wheel RECORD hash "
                        "(file was modified after collection)"
                    ),
                }
            )
            return
        # Cross-check against bundled .dist-info/RECORD whenever present in the tree.
        record_digest = by_record_path.get((dist_name, record_path)) if record_path else None
        if record_digest is not None:
            if actual != record_digest or expected != record_digest:
                mismatches.append(
                    {
                        "file": canonical,
                        "entry": entry_id,
                        "record_sha256": record_digest,
                        "actual_sha256": actual,
                        "reason": (
                            f"bundled Intel file SHA-256 differs from {dist_name} dist-info/RECORD"
                        ),
                    }
                )
        elif (dist_name, filename) in by_basename:
            allowed_digests = by_basename[(dist_name, filename)]
            if actual not in allowed_digests:
                mismatches.append(
                    {
                        "file": canonical,
                        "entry": entry_id,
                        "record_sha256s": sorted(allowed_digests),
                        "actual_sha256": actual,
                        "reason": (
                            f"bundled Intel file SHA-256 differs from {dist_name} dist-info/RECORD"
                        ),
                    }
                )

    for canonical, full_path, entry_id in xpu_matched_files:
        check_one(canonical, full_path, entry_id)
    for filename, (files_root, library_dir) in sorted(manifest_roots.items()):
        if filename not in checked_names:
            folder = f"engine/_internal/{library_dir}/" if library_dir else "engine/_internal/"
            check_one(f"{folder}{filename}", files_root / filename, "xpu-runtime.json")
    return mismatches


def detect_tracked_vendor(
    canonical: str,
    path: Path,
    binary_format: str | None,
    owning_dist: str | None,
) -> tuple[str | None, str | None]:
    """Identify whether a file belongs to a tracked vendor (NVIDIA, Intel, Microsoft, Qualcomm, AMD, Arm)."""
    if binary_format == "PE" or path.suffix.lower() in PE_EXTENSIONS:
        company = read_pe_company_name(path)
        if company:
            vendor = detect_tracked_vendor_from_company(company)
            if vendor:
                return vendor, f"PE CompanyName={company!r}"

    if owning_dist:
        norm_dist = _normalize_dist_name(owning_dist)
        if norm_dist.startswith("nvidia-"):
            return "NVIDIA", f"dist-info={owning_dist}"
        if norm_dist in {"mkl", "tbb", "umf", "dpcpp-cpp-rt", "impi-rt"} or norm_dist.startswith(
            ("intel-", "onemkl-", "oneccl")
        ):
            return "Intel", f"dist-info={owning_dist}"
        if norm_dist == "onnxruntime-qnn":
            return "Qualcomm", f"dist-info={owning_dist}"

    if "/nvidia/" in f"/{canonical}" or canonical.startswith("nvidia/"):
        return "NVIDIA", "path under nvidia/"

    name = Path(canonical).name
    if is_windows_system_dll(name):
        return "Microsoft", f"windows-system-dll={name}"
    for vendor, pattern in VENDOR_FILENAME_RULES:
        if pattern.search(name):
            return vendor, f"filename={name}"
    return None, None


def load_previous_files(path: Path) -> set[str]:
    """Load previous-release file paths from a newline list or an ``engine-files.json`` file."""
    if not path.is_file():
        raise GateError(f"previous-files path does not exist: {path}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
        entries = data.get("files", data) if isinstance(data, dict) else data
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            raw_paths = [str(item["path"]) for item in entries if "path" in item]
        elif isinstance(entries, dict):
            raw_paths = [str(k) for k in entries]
        else:
            raw_paths = [str(item) for item in entries]
    else:
        raw_paths = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
    return {normalize_relpath(item) for item in raw_paths}


def dpkg_owner(canonical_path: str) -> str | None:
    """Return the Ubuntu package owning a host library path under ``usr/lib/``, or None."""
    name = Path(canonical_path).name
    candidates = [f"/{canonical_path}"]
    if canonical_path.startswith("usr/lib/") and not canonical_path.startswith(
        "usr/lib/x86_64-linux-gnu/"
    ):
        candidates.append(f"/usr/lib/x86_64-linux-gnu/{canonical_path[len('usr/lib/') :]}")
    candidates.extend([f"/usr/lib/x86_64-linux-gnu/{name}", f"/lib/x86_64-linux-gnu/{name}"])
    # linuxdeploy's GTK plugin flattens these package-owned modules into usr/lib.
    if canonical_path == f"usr/lib/{name}":
        for prefix, directory in (
            ("im-", "gtk-3.0/3.0.0/immodules"),
            ("libprintbackend-", "gtk-3.0/3.0.0/printbackends"),
            ("libpixbufloader-", "gdk-pixbuf-2.0/2.10.0/loaders"),
            ("libpulsecommon-", "pulseaudio"),
        ):
            if name.startswith(prefix):
                candidates.append(f"/usr/lib/x86_64-linux-gnu/{directory}/{name}")
    for candidate in candidates:
        try:
            proc = subprocess.run(
                ["dpkg", "-S", candidate],
                capture_output=True,
                text=True,
                check=False,
            )
        except FileNotFoundError:
            return None
        if proc.returncode != 0:
            continue
        for line in proc.stdout.splitlines():
            if line.startswith("diversion by ") or ": " not in line:
                continue
            pkg = line.split(": ", 1)[0].split(",", 1)[0].split(":", 1)[0].strip()
            if not pkg or FORBIDDEN_DPKG_PACKAGES.search(pkg):
                return None
            return pkg
    return None


def validate_manifest(manifest: dict) -> list[str]:
    """Validate the structure of ``packaging/third-party/binaries.json``."""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest root must be a JSON object"]
    if manifest.get("schema_version") != 1:
        errors.append("manifest schema_version must be 1")
    entries = manifest.get("entries")
    if not isinstance(entries, list) or not entries:
        return errors + ["manifest must contain a non-empty 'entries' list"]
    seen_ids: set[str] = set()
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            errors.append(f"entry[{index}] must be an object")
            continue
        for field in REQUIRED_ENTRY_FIELDS:
            val = entry.get(field)
            if val is None or (isinstance(val, str) and not val.strip()):
                errors.append(f"entry[{index}] ({entry.get('id', '?')}) missing '{field}'")
        entry_id = entry.get("id")
        if isinstance(entry_id, str):
            if entry_id in seen_ids:
                errors.append(f"duplicate entry id: {entry_id}")
            seen_ids.add(entry_id)
        platforms = entry.get("platforms")
        if not isinstance(platforms, list) or not platforms:
            errors.append(f"entry[{index}] ({entry_id}) platforms must be a non-empty list")
        else:
            bad = sorted(set(platforms) - VALID_PLATFORMS)
            if bad:
                errors.append(f"entry[{index}] ({entry_id}) invalid platforms: {bad}")
        exclusions = entry.get("exclude_globs", [])
        if not isinstance(exclusions, list) or any(
            not isinstance(pattern, str) or not pattern for pattern in exclusions
        ):
            errors.append(f"entry[{index}] ({entry_id}) exclude_globs must contain glob strings")
        reviewed_new = entry.get("reviewed_new_files", [])
        if not isinstance(reviewed_new, list) or any(
            not isinstance(rel, str) or not rel.strip() or any(ch in rel for ch in "*?{}[]")
            for rel in reviewed_new
        ):
            errors.append(
                f"entry[{index}] ({entry_id}) reviewed_new_files must contain exact paths "
                "without wildcards"
            )
        owner = entry.get("require_dpkg_owner", False)
        if not isinstance(owner, (bool, str)) or owner == "":
            errors.append(f"entry[{index}] ({entry_id}) invalid require_dpkg_owner")
        licence = str(entry.get("licence", ""))
        basis = str(entry.get("basis", ""))
        if (
            licence not in {"UNKNOWN", "PENDING-OWNER"}
            and "http://" not in basis
            and "https://" not in basis
        ):
            errors.append(
                f"entry[{index}] ({entry_id}) basis must include a URL when licence is {licence!r}"
            )
    return errors


def load_manifest(path: Path) -> dict:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GateError(f"cannot read manifest {path}: {exc}") from exc
    errors = validate_manifest(manifest)
    if errors:
        raise GateError("invalid manifest:\n  - " + "\n  - ".join(errors))
    return manifest


def _load_notices_text(trees: list[Path], repo_root: Path) -> str:
    for tree in trees:
        for candidate in (
            tree / "THIRD_PARTY_NOTICES.md",
            tree / "Contents/Resources/THIRD_PARTY_NOTICES.md",
            tree / "usr/lib/LocalSR/THIRD_PARTY_NOTICES.md",
            tree / "engine/_internal/THIRD_PARTY_NOTICES.md",
            tree / "usr/lib/LocalSR/engine/_internal/THIRD_PARTY_NOTICES.md",
        ):
            if candidate.is_file():
                return candidate.read_text(encoding="utf-8", errors="replace")
    # Only the package's own copy counts: the repository's copy (repo_root) proves nothing
    # about what ships, so it is no fallback.
    return ""


def _notice_present(notice: str, trees: list[Path], notices_text: str) -> bool:
    if notice == "none":
        return True
    if notice.startswith("THIRD_PARTY_NOTICES.md#"):
        heading = notice.split("#", 1)[1].strip().lower()
        return bool(heading) and heading in notices_text.lower()
    if notice == "THIRD_PARTY_NOTICES.md":
        return bool(notices_text)
    if notice == "LICENSE":
        return any(
            (tree / rel).is_file()
            for tree in trees
            for rel in (
                "LICENSE",
                "Contents/Resources/LICENSE",
                "usr/lib/LocalSR/LICENSE",
                "engine/_internal/LICENSE",
                "usr/lib/LocalSR/engine/_internal/LICENSE",
            )
        )
    if notice == "RUST_CRATES_NOTICES.md":
        return any(
            (tree / rel).is_file()
            for tree in trees
            for rel in (
                "RUST_CRATES_NOTICES.md",
                "Contents/Resources/RUST_CRATES_NOTICES.md",
                "usr/lib/LocalSR/RUST_CRATES_NOTICES.md",
                "Contents/Resources/engine/_internal/RUST_CRATES_NOTICES.md",
                "engine/_internal/RUST_CRATES_NOTICES.md",
                "usr/lib/LocalSR/engine/_internal/RUST_CRATES_NOTICES.md",
            )
        )
    # Glob or relative path inside one of the scanned trees.
    pattern = compile_glob(notice, case_insensitive=False)
    for tree in trees:
        if not tree.is_dir():
            continue
        for candidate in tree.rglob("*"):
            if not candidate.is_file():
                continue
            rel = normalize_relpath(candidate.relative_to(tree).as_posix())
            if pattern.match(rel):
                return True
    return False


def verify_trees(
    trees: list[Path],
    *,
    platform_name: str,
    manifest: dict,
    preview: bool = False,
    previous_files: set[str] | None = None,
    verify_dpkg: bool = False,
    check_notices: bool = False,
    source_report: dict | None = None,
    repo_root: Path = ROOT,
) -> dict:
    """Scan ``trees`` and verify every native file against ``manifest``."""
    case_insensitive = platform_name == "windows"
    compiled_entries: list[tuple[dict, re.Pattern[str], list[re.Pattern[str]]]] = [
        (
            entry,
            compile_glob(entry["glob"], case_insensitive=case_insensitive),
            [
                compile_glob(pattern, case_insensitive=case_insensitive)
                for pattern in entry.get("exclude_globs", [])
            ],
        )
        for entry in manifest["entries"]
        if platform_name in entry["platforms"]
    ]

    dist_owners: dict[str, str] = {}
    relocated_dist_owners: dict[tuple[str, str], str] = {}
    for tree in trees:
        if tree.is_dir():
            dist_owners.update(parse_dist_info_owners(tree))
            relocated_dist_owners.update(parse_relocated_dist_info_owners(tree))
    relocated_basenames = {basename for basename, _ in relocated_dist_owners}

    def _owning_dist(canonical: str, full_path: Path) -> str | None:
        owner = dist_owners.get(canonical)
        if owner is not None:
            return owner
        basename = full_path.name
        if basename not in relocated_basenames or full_path.is_symlink() or not full_path.is_file():
            return None
        try:
            with full_path.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
        except OSError:
            return None
        return relocated_dist_owners.get((basename, digest))

    native_files: list[tuple[str, str, Path, str | None]] = []
    seen_canonical: set[str] = set()
    for tree in trees:
        if not tree.exists():
            raise GateError(f"path does not exist: {tree}")
        if tree.is_file():
            rel = tree.name
            is_nat, fmt = is_native_file(tree, rel)
            if is_nat:
                canonical = normalize_relpath(rel)
                if canonical not in seen_canonical:
                    seen_canonical.add(canonical)
                    native_files.append((rel, canonical, tree, fmt))
            continue
        for dirpath, dirnames, filenames in os.walk(tree, followlinks=False):
            dirnames.sort()
            for filename in sorted(filenames):
                full = Path(dirpath) / filename
                rel = full.relative_to(tree).as_posix()
                is_nat, fmt = is_native_file(full, rel)
                if not is_nat:
                    continue
                canonical = normalize_relpath(rel)
                if canonical in seen_canonical:
                    continue
                seen_canonical.add(canonical)
                native_files.append((rel, canonical, full, fmt))

    if not native_files:
        # A wrong path or an empty build is no clean package.
        raise GateError("no native files found in " + ", ".join(str(tree) for tree in trees))

    matched_counts: dict[str, int] = {}
    unmatched: list[str] = []
    ambiguous: list[dict] = []
    forbidden_system_dlls: list[dict] = []
    vendor_mismatches: list[dict] = []
    unknown_licence: list[dict] = []
    pending_owner: list[dict] = []
    warnings: list[dict] = []
    new_native_files: list[str] = []
    new_review_required: list[dict] = []
    missing_notices: list[dict] = []
    missing_sources: list[dict] = []
    host_packages: dict[str, str] = {}
    xpu_matched_files: list[tuple[str, Path, str]] = []

    notices_text = _load_notices_text(trees, repo_root) if check_notices else ""
    checked_notice_ids: set[str] = set()
    source_components = set((source_report or {}).get("components", {}).keys())

    prev_normalized: set[str] | None = None
    if previous_files is not None:
        prev_normalized = {p.lower() if case_insensitive else p for p in previous_files}

    for _rel, canonical, full_path, fmt in native_files:
        if platform_name == "windows" and is_windows_system_dll(canonical):
            detected_vendor, evidence = detect_tracked_vendor(
                canonical, full_path, fmt, _owning_dist(canonical, full_path)
            )
            forbidden_system_dlls.append(
                {
                    "file": canonical,
                    "vendor": detected_vendor or "Microsoft",
                    "evidence": evidence or f"windows-system-dll={Path(canonical).name}",
                    "reason": (
                        "Windows OS system DLL shipped in System32 on Windows 10/11 "
                        "(not redistributable; licence review L-6)"
                    ),
                }
            )
            continue

        hits: list[dict] = []
        for entry, regex, exclusions in compiled_entries:
            if not regex.match(canonical) or any(
                pattern.match(canonical) for pattern in exclusions
            ):
                continue
            owner = entry.get("require_dpkg_owner")
            if owner:
                if not verify_dpkg:
                    continue
                pkg = dpkg_owner(canonical)
                if pkg is None or (isinstance(owner, str) and pkg != owner):
                    continue
                # Which package each host library came from, for review.
                host_packages[canonical] = pkg
            hits.append(entry)

        if not hits:
            unmatched.append(canonical)
            continue
        if len(hits) > 1:
            ambiguous.append({"file": canonical, "entries": [e["id"] for e in hits]})
            continue

        entry = hits[0]
        entry_id = entry["id"]
        matched_counts[entry_id] = matched_counts.get(entry_id, 0) + 1
        if entry_id.startswith("intel-xpu-"):
            xpu_matched_files.append((canonical, full_path, entry_id))

        detected_vendor, evidence = detect_tracked_vendor(
            canonical, full_path, fmt, _owning_dist(canonical, full_path)
        )
        if detected_vendor in TRACKED_VENDORS:
            if entry["vendor"].strip().lower() != detected_vendor.lower():
                vendor_mismatches.append(
                    {
                        "file": canonical,
                        "entry": entry_id,
                        "detected_vendor": detected_vendor,
                        "manifest_vendor": entry["vendor"],
                        "evidence": evidence,
                    }
                )

        licence = entry["licence"]
        if licence == "UNKNOWN":
            unknown_licence.append(
                {"file": canonical, "entry": entry_id, "component": entry["component"]}
            )
        elif licence == "PENDING-OWNER":
            record = {
                "file": canonical,
                "entry": entry_id,
                "component": entry["component"],
                "vendor": entry["vendor"],
                "reason": "PENDING-OWNER",
            }
            if preview:
                warnings.append(record)
            else:
                pending_owner.append(record)

        if prev_normalized is not None:
            lookup = canonical.lower() if case_insensitive else canonical
            if lookup not in prev_normalized:
                new_native_files.append(canonical)
                reviewed_new_set = {
                    normalize_relpath(p).lower() if case_insensitive else normalize_relpath(p)
                    for p in entry.get("reviewed_new_files", [])
                }
                if entry.get("review_on_new") and lookup not in reviewed_new_set:
                    review_record = {
                        "file": canonical,
                        "entry": entry_id,
                        "component": entry["component"],
                        "vendor": entry["vendor"],
                        "reason": "new native file matched review_on_new entry",
                    }
                    if preview:
                        warnings.append(review_record)
                    else:
                        new_review_required.append(review_record)

        if check_notices and entry_id not in checked_notice_ids:
            checked_notice_ids.add(entry_id)
            if not _notice_present(entry["notice"], trees, notices_text):
                missing_notices.append({"entry": entry_id, "notice": entry["notice"]})
            if entry_id == "localsr-host" and not _notice_present(
                "RUST_CRATES_NOTICES.md", trees, notices_text
            ):
                missing_notices.append({"entry": entry_id, "notice": "RUST_CRATES_NOTICES.md"})
            if entry_id == "intel-openmp-runtime-macos" and _notice_present(
                entry["notice"], trees, notices_text
            ):
                collapsed = " ".join(notices_text.split())
                missing_intel_tokens = [
                    token
                    for token in (
                        "libiomp5.dylib",
                        "1997-2022",
                        "libtorch_cpu.dylib",
                        "Intel Simplified Software License",
                        "7.3",
                        "$100",
                        "ONNX Runtime 1.23.2",
                        "rawpy 0.25.1",
                    )
                    if token not in collapsed
                ]
                if missing_intel_tokens:
                    missing_notices.append(
                        {
                            "entry": entry_id,
                            "notice": entry["notice"],
                            "missing_tokens": missing_intel_tokens,
                        }
                    )

        if source_report is not None:
            src_key = entry["source"]
            if src_key not in {"none", "wheel-sdist", "localsr", "stable-diffusion.cpp"}:
                # build_source_bundle.py --apt-sources records Ubuntu's source packages here.
                expected_key = "ubuntu-source-packages" if src_key == "ubuntu-src" else src_key
                if expected_key not in source_components:
                    missing_sources.append(
                        {"file": canonical, "entry": entry_id, "source": src_key}
                    )

    byte_identity_mismatches = _verify_intel_xpu_byte_identity(trees, xpu_matched_files)

    passed = not (
        unmatched
        or ambiguous
        or forbidden_system_dlls
        or vendor_mismatches
        or unknown_licence
        or pending_owner
        or new_review_required
        or missing_notices
        or missing_sources
        or byte_identity_mismatches
    )
    return {
        "passed": passed,
        "platform": platform_name,
        "mode": "preview" if preview else "release",
        "native_files_checked": len(native_files),
        "matched_entries": matched_counts,
        "unmatched": unmatched,
        "ambiguous": ambiguous,
        "forbidden_system_dlls": forbidden_system_dlls,
        "vendor_mismatches": vendor_mismatches,
        "unknown_licence": unknown_licence,
        "pending_owner": pending_owner,
        "new_native_files": new_native_files,
        "new_review_required": new_review_required,
        "missing_notices": missing_notices,
        "missing_sources": missing_sources,
        "host_packages": dict(sorted(host_packages.items())),
        "byte_identity_mismatches": byte_identity_mismatches,
        "warnings": warnings,
    }


def _infer_platform() -> str:
    if sys.platform == "win32":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "trees",
        nargs="+",
        type=Path,
        help="Shipped tree(s) or executable file(s) to verify",
    )
    parser.add_argument(
        "--platform",
        choices=sorted(VALID_PLATFORMS),
        default=_infer_platform(),
        help="Target platform (defaults to current OS)",
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="Path to packaging/third-party/binaries.json",
    )
    parser.add_argument(
        "--output",
        type=Path,
        help="Write the JSON report directly to this file (never pipe through tee/Out-File)",
    )
    parser.add_argument(
        "--preview",
        action="store_true",
        help="Warn instead of failing on PENDING-OWNER entries and new review_on_new files",
    )
    parser.add_argument(
        "--previous-files",
        type=Path,
        help="Optional previous-release file list (.txt or .engine-files.json) to diff new natives",
    )
    parser.add_argument(
        "--verify-dpkg",
        action="store_true",
        help="On Linux, verify require_dpkg_owner entries against Ubuntu dpkg -S",
    )
    parser.add_argument(
        "--check-notices",
        action="store_true",
        help="Verify that declared notice paths/headings exist",
    )
    parser.add_argument(
        "--source-report",
        type=Path,
        help="Optional build_source_bundle.py JSON report for checking copyleft source keys",
    )
    args = parser.parse_args(argv)

    try:
        manifest = load_manifest(args.manifest)
        prev = load_previous_files(args.previous_files) if args.previous_files else None
        src_rep = (
            json.loads(args.source_report.read_text(encoding="utf-8"))
            if args.source_report
            else None
        )
        report = verify_trees(
            args.trees,
            platform_name=args.platform,
            manifest=manifest,
            preview=args.preview,
            previous_files=prev,
            verify_dpkg=args.verify_dpkg,
            check_notices=args.check_notices,
            source_report=src_rep,
        )
    except (GateError, OSError, json.JSONDecodeError) as exc:
        err_report = {"passed": False, "error": str(exc)}
        text = json.dumps(err_report, indent=2) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_text(text, encoding="utf-8")
        print(text, end="")
        print(f"shipped-binaries gate error: {exc}", file=sys.stderr)
        return 2

    text = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        print(text, end="")

    if report["new_native_files"]:
        print(
            f"New native files vs previous release ({len(report['new_native_files'])}):",
            file=sys.stderr,
        )
        for item in report["new_native_files"][:40]:
            print(f"  + {item}", file=sys.stderr)
    if report["warnings"]:
        print(f"Warnings ({len(report['warnings'])}):", file=sys.stderr)
        for item in report["warnings"][:40]:
            print(
                f"  WARN [{item.get('entry')}] {item.get('file')}: {item.get('reason')}",
                file=sys.stderr,
            )

    if not report["passed"]:
        print("FAIL: shipped-binaries licence gate failed:", file=sys.stderr)
        for label, key in (
            ("unmatched native files", "unmatched"),
            ("ambiguous multi-entry matches", "ambiguous"),
            ("forbidden Microsoft Windows system DLLs", "forbidden_system_dlls"),
            ("vendor mismatches", "vendor_mismatches"),
            ("UNKNOWN licence entries", "unknown_licence"),
            ("PENDING-OWNER entries (release mode)", "pending_owner"),
            ("new review_on_new files (release mode)", "new_review_required"),
            ("missing notices", "missing_notices"),
            ("missing sources", "missing_sources"),
            ("Intel XPU wheel RECORD byte-identity mismatches", "byte_identity_mismatches"),
        ):
            items = report[key]
            if items:
                print(f"  {label} ({len(items)}):", file=sys.stderr)
                for item in items:
                    print(f"    - {item}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
