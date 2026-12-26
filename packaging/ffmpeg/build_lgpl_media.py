#!/usr/bin/env python3
"""Build an LGPL-2.1-or-later FFmpeg and a PyAV wheel linked against it.

The component set is derived from ``codec-policy.json`` next to this script and the
pinned sources from ``sources.json``. The recipe is standard-library only; it drives
meson/cmake/make/ninja, a private build virtual environment, and the platform wheel
repair tool (``delocate-wheel`` on macOS, ``auditwheel`` on Linux, ``delvewheel`` on
Windows).

On Windows the codec libraries and FFmpeg are built with MSYS2's MinGW-w64 UCRT64
toolchain (the codec libraries statically, FFmpeg as DLLs), ``lib.exe`` from the MSVC
developer environment turns FFmpeg's export definitions into import libraries, and PyAV
is compiled with MSVC against them, the same arrangement PyAV's own Windows wheels use.

Outputs in ``--output-dir``:

* ``av-<version>-*.whl``: the repaired wheel,
* ``manifest.json``: platform, versions, hashes, configure line, runtime metadata,
* ``corresponding-source/``: exact source archives, configure line, patches, this
  script, the policy, and rebuild/relink instructions.
"""

from __future__ import annotations

import argparse
import base64
import csv
import datetime
import hashlib
import io
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path, PureWindowsPath

HERE = Path(__file__).resolve().parent
POLICY_PATH = HERE / "codec-policy.json"
SOURCES_PATH = HERE / "sources.json"
MACOS_DEPLOYMENT_TARGET = "12.0"
PYAV_VERSION = "18.1.1"

# Pinned Python build requirements for the private build virtual environment.
# Cython 3.2.9 is the last release that predates PyAV 18.1.0; 18.1.1 keeps the same
# requirement (cython>=3.1.0,<4).
BUILD_REQUIREMENTS = ["pip==26.2.1", "setuptools==80.9.0", "wheel==0.46.2", "cython==3.2.9"]
MACOS_REPAIR_REQUIREMENTS = ["delocate==0.13.0"]
LINUX_REPAIR_REQUIREMENTS = ["auditwheel==6.8.2", "patchelf==0.19.1.0"]
WINDOWS_REPAIR_REQUIREMENTS = ["delvewheel==1.13.1"]

# MSYS2 with make, perl (libvpx's configure), diffutils and the UCRT64 packages gcc,
# binutils, meson, ninja, cmake, pkgconf, nasm and zlib; GitHub's Windows runners ship it
# in C:\msys64.
MSYS2_ROOT = Path(os.environ.get("LOCALSR_MSYS2_ROOT", r"C:\msys64"))
# What FFmpeg's DLLs may import on Windows: its own DLLs, Windows system libraries and the
# Universal CRT, plus the zlib and winpthreads DLLs from MSYS2, which are copied next to
# FFmpeg (zlib and MIT/BSD-3-Clause licences). MSYS2's zlib ships its DLL under both names, and its
# import library has pointed at libz-1.dll since November 2026.
WINDOWS_SYSTEM_DLL = re.compile(
    r"^(kernel32|user32|gdi32|advapi32|bcrypt|ole32|oleaut32|shell32|shlwapi|ws2_32|secur32"
    r"|psapi|ucrtbase|msvcrt|d3d11|dxgi|d3d9|dxva2|cfgmgr32|setupapi|version|api-ms-win-[a-z0-9-]+)\.dll$",
    re.IGNORECASE,
)
WINDOWS_TOOLCHAIN_DLLS = ("zlib1.dll", "libz-1.dll", "libwinpthread-1.dll")

# Upstream licence and patent-grant files copied from each verified source archive into the
# repaired PyAV wheel's ``*.dist-info/licenses/`` directory. Target names start with COPYING
# or LICENSE so ``scripts/build_source_bundle.py`` collects them automatically.
BUNDLED_ARCHIVE_LICENSES: tuple[tuple[str, str, str], ...] = (
    ("dav1d", "COPYING", "COPYING.dav1d"),
    ("dav1d", "doc/PATENTS", "LICENSE.dav1d-PATENTS"),
    ("svt-av1", "LICENSE.md", "LICENSE.svt-av1.md"),
    ("svt-av1", "PATENTS.md", "LICENSE.svt-av1-PATENTS.md"),
    ("libvpx", "LICENSE", "LICENSE.libvpx"),
    ("libvpx", "PATENTS", "LICENSE.libvpx-PATENTS"),
    ("opus", "COPYING", "COPYING.opus"),
)

# FFmpeg's buffer/abuffer sources and sinks are part of libavfilter's public API; they are
# always compiled and registered manually, so configure has no switch for them.
ALWAYS_BUILT_FILTERS = {"buffer", "buffersink", "abuffer", "abuffersink"}

# Explicit belt-and-braces disables for the autodetected system features the policy
# forbids (``--disable-autodetect`` already covers them). Never-autodetected external
# libraries (x264, x265, openh264, lame, opencore-amr, gnutls) are not named here: they
# stay off by default, config.h is checked for them below, and naming them would embed
# "libx264"/"libx265" in the configuration string that release verifiers scan for.
EXPLICIT_DISABLES = [
    "--disable-videotoolbox",
    "--disable-audiotoolbox",
    "--disable-securetransport",
    "--disable-iconv",
    "--disable-bzlib",
    "--disable-lzma",
]

# config.h symbols that must be 0 in the configured tree.
FORBIDDEN_CONFIG_SYMBOLS = [
    "CONFIG_GPL",
    "CONFIG_NONFREE",
    "CONFIG_VERSION3",
    "CONFIG_VIDEOTOOLBOX",
    "CONFIG_AUDIOTOOLBOX",
    "CONFIG_SECURETRANSPORT",
    "CONFIG_ICONV",
    "CONFIG_BZLIB",
    "CONFIG_LZMA",
    "CONFIG_LIBX264",
    "CONFIG_LIBX265",
    "CONFIG_LIBOPENH264",
    "CONFIG_LIBMP3LAME",
    "CONFIG_LIBOPENCORE_AMRNB",
    "CONFIG_LIBOPENCORE_AMRWB",
    "CONFIG_GNUTLS",
    "CONFIG_OPENSSL",
    "CONFIG_NETWORK",
    "CONFIG_MEDIAFOUNDATION",
]

COMPONENT_KINDS = {
    # policy key -> (configure option name, config.mak suffix)
    "decoders": ("decoder", "DECODER"),
    "encoders": ("encoder", "ENCODER"),
    "parsers": ("parser", "PARSER"),
    "bsfs": ("bsf", "BSF"),
    "demuxers": ("demuxer", "DEMUXER"),
    "muxers": ("muxer", "MUXER"),
    "filters": ("filter", "FILTER"),
    "protocols": ("protocol", "PROTOCOL"),
}

# Opt-in royalty-free hardware codec headers (not fetched or enabled unless the
# coordinator passes --enable-hw-codecs after LEGAL.md review). Every header is MIT
# and FFmpeg stays strictly LGPL-2.1-or-later (no --enable-gpl/--enable-nonfree).
HW_CODEC_SOURCES = {
    "nv-codec-headers": {
        "name": "nv-codec-headers",
        "license": "MIT",
        "url": "https://github.com/FFmpeg/nv-codec-headers",
        "purpose": "Header-only dynamic loader for NVIDIA NVENC/NVDEC (AV1/VP9 only).",
    },
    "amf": {
        "name": "AMF",
        "license": "MIT",
        "url": "https://github.com/GPUOpen-LibrariesAndSDKs/AMF",
        "purpose": "Header-only dynamic loader for AMD VCN AMF (AV1 encode only).",
    },
    "libvpl": {
        "name": "libvpl",
        "license": "MIT",
        "url": "https://github.com/intel/libvpl",
        "purpose": "Intel VPL dispatcher for Quick Sync / Arc (AV1/VP9 only).",
    },
}


def hw_codec_configure_args(system: str, arch: str | None = None) -> list[str]:
    """Return LGPL-clean FFmpeg configure flags for royalty-free hardware AV1/VP9 codecs.

    Enables ONLY royalty-free AV1 hardware encoders and royalty-free decoders/hwaccels
    (AV1, VP9, MPEG-2, MJPEG). Patent-licensed formats (H.264, HEVC, AAC, ProRes) and
    Apple VideoToolbox / Windows Media Foundation stay completely excluded from FFmpeg.
    """
    raw_arch = (platform.machine() if arch is None else arch).strip().lower()
    is_x86_64 = raw_arch in {"x86_64", "amd64"}
    if system == "Darwin":
        return [
            "--enable-videotoolbox",
            "--enable-hwaccel=av1_videotoolbox,vp9_videotoolbox,mpeg2_videotoolbox",
        ]
    if system == "Linux":
        encoders = ["av1_vaapi"]
        decoders: list[str] = []
        hwaccels = ["av1_vaapi", "vp9_vaapi", "mpeg2_vaapi", "mjpeg_vaapi"]
        filters = ["hwupload", "hwdownload", "scale_vaapi"]
        flags = ["--enable-vaapi", "--enable-libdrm"]
        if is_x86_64:
            flags += [
                "--enable-ffnvcodec",
                "--enable-cuda",
                "--enable-nvenc",
                "--enable-nvdec",
                "--enable-amf",
                "--enable-libvpl",
            ]
            encoders += ["av1_nvenc", "av1_amf", "av1_qsv"]
            decoders += ["av1_qsv", "vp9_qsv"]
            hwaccels += ["av1_nvdec", "vp9_nvdec"]
            filters += ["scale_qsv"]
        flags.append(f"--enable-encoder={','.join(encoders)}")
        if decoders:
            flags.append(f"--enable-decoder={','.join(decoders)}")
        flags.append(f"--enable-hwaccel={','.join(hwaccels)}")
        flags.append(f"--enable-filter={','.join(filters)}")
        return flags
    if system == "Windows":
        encoders = []
        decoders = []
        hwaccels = [
            "av1_d3d11va",
            "av1_d3d11va2",
            "vp9_d3d11va",
            "vp9_d3d11va2",
            "mpeg2_d3d11va",
            "mpeg2_d3d11va2",
        ]
        flags = ["--enable-d3d11va"]
        if is_x86_64:
            flags += [
                "--enable-ffnvcodec",
                "--enable-cuda",
                "--enable-nvenc",
                "--enable-nvdec",
                "--enable-amf",
                "--enable-libvpl",
            ]
            encoders += ["av1_nvenc", "av1_amf", "av1_qsv"]
            decoders += ["av1_qsv", "vp9_qsv"]
            hwaccels += ["av1_nvdec", "vp9_nvdec"]
        if encoders:
            flags.append(f"--enable-encoder={','.join(encoders)}")
        if decoders:
            flags.append(f"--enable-decoder={','.join(decoders)}")
        flags.append(f"--enable-hwaccel={','.join(hwaccels)}")
        return flags
    return []


class BuildError(RuntimeError):
    """A build step failed; the message is shown to the user."""


def log(message: str) -> None:
    stamp = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_archive_member(archive_path: Path, relpath: str) -> bytes:
    """Read a file at ``<top-dir>/<relpath>`` from a verified source tar archive."""
    wanted = relpath.lstrip("/")
    with tarfile.open(archive_path, "r:*") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            normalized = member.name.lstrip("./")
            _, sep, tail = normalized.partition("/")
            if sep and tail == wanted:
                extracted = archive.extractfile(member)
                if extracted is None:
                    break
                data = extracted.read()
                if not data:
                    raise BuildError(f"{archive_path.name}: {member.name} is empty")
                return data
    raise BuildError(f"Expected license file {relpath!r} not found in {archive_path.name}")


def find_msys2_winpthreads_copying(msys2_root: Path, subdir: str) -> Path:
    """Locate MSYS2's winpthreads COPYING file for the active Windows toolchain."""
    candidates = [
        msys2_root / subdir / "share" / "licenses" / pkg / "COPYING"
        for pkg in ("libwinpthread", "winpthreads")
    ]
    for path in candidates:
        if path.is_file():
            return path
    searched = ", ".join(str(p) for p in candidates)
    raise BuildError(
        f"Bundled libwinpthread-1.dll requires winpthreads COPYING; checked {searched}"
    )


def collect_bundled_licenses(
    archives: dict[str, Path], *, winpthreads_copying: Path | None = None
) -> dict[str, bytes]:
    """Extract the exact upstream licence/patent texts for every bundled codec library."""
    notices: dict[str, bytes] = {}
    for source_name, relpath, dest_name in BUNDLED_ARCHIVE_LICENSES:
        archive_path = archives.get(source_name)
        if archive_path is None or not archive_path.is_file():
            raise BuildError(f"Missing verified source archive for {source_name!r}")
        notices[dest_name] = _read_archive_member(archive_path, relpath)
    for name, relpath in (("amf", "LICENSE.txt"), ("libvpl", "LICENSE"), ("libva", "COPYING")):
        if name in archives:
            notices[f"LICENSE.{name}"] = _read_archive_member(archives[name], relpath)
    # NVIDIA and libdrm put notices in the source headers/files themselves.
    for name in ("nv-codec-headers", "libdrm"):
        if name not in archives:
            continue
        blocks = set()
        with tarfile.open(archives[name]) as archive:
            for member in archive.getmembers():
                if not member.isfile() or not member.name.endswith((".h", ".c")):
                    continue
                with archive.extractfile(member) as content:
                    text = content.read(16000).decode("utf-8", "replace")
                for block in re.findall(r"/\*.*?\*/", text, re.DOTALL):
                    if "Permission is hereby granted" in block and "Copyright" in block:
                        blocks.add(block)
        if not blocks:
            raise BuildError(f"No upstream MIT notices in {name}")
        notices[f"LICENSE.{name}"] = ("\n\n".join(sorted(blocks)) + "\n").encode()
    if winpthreads_copying is not None:
        if not winpthreads_copying.is_file():
            raise BuildError(f"Missing winpthreads COPYING notice: {winpthreads_copying}")
        data = winpthreads_copying.read_bytes()
        if not data:
            raise BuildError(f"winpthreads COPYING notice is empty: {winpthreads_copying}")
        notices["COPYING.winpthreads"] = data
    return notices


def bundle_wheel_licenses(wheel: Path, notices: dict[str, bytes]) -> None:
    """Embed bundled library notices in ``<dist-info>/licenses/`` and update ``RECORD``."""
    with zipfile.ZipFile(wheel, "r") as src:
        record_entries = [n for n in src.namelist() if n.endswith(".dist-info/RECORD")]
        if len(record_entries) != 1:
            raise BuildError(
                f"Expected one .dist-info/RECORD in {wheel.name}, found {record_entries}"
            )
        record_name = record_entries[0]
        dist_info = record_name.rsplit("/", 1)[0]
        new_members = {f"{dist_info}/licenses/{name}": data for name, data in notices.items()}
        existing_rows = list(csv.reader(io.StringIO(src.read(record_name).decode("utf-8"))))
        kept_rows = [
            row
            for row in existing_rows
            if row and row[0] != record_name and row[0] not in new_members
        ]
        tmp_wheel = wheel.with_name(wheel.name + ".tmp")
        try:
            with zipfile.ZipFile(tmp_wheel, "w", compression=zipfile.ZIP_DEFLATED) as dst:
                for info in src.infolist():
                    if info.filename == record_name or info.filename in new_members:
                        continue
                    dst.writestr(info, src.read(info.filename))
                for member_name, data in sorted(new_members.items()):
                    dst.writestr(member_name, data)
                    digest = (
                        base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                        .rstrip(b"=")
                        .decode("ascii")
                    )
                    kept_rows.append([member_name, f"sha256={digest}", str(len(data))])
                kept_rows.append([record_name, "", ""])
                buf = io.StringIO()
                writer = csv.writer(buf, lineterminator="\n")
                writer.writerows(kept_rows)
                dst.writestr(record_name, buf.getvalue().encode("utf-8"))
        except BaseException:
            tmp_wheel.unlink(missing_ok=True)
            raise
    # Only after `src` is closed: Windows cannot replace a file that is still open.
    try:
        tmp_wheel.replace(wheel)
    except BaseException:
        tmp_wheel.unlink(missing_ok=True)
        raise


def run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    log_path: Path,
    capture: bool = False,
) -> str:
    """Run a command, appending its output to ``log_path``; raise BuildError on failure."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a") as log_stream:
        log_stream.write(f"\n$ (cd {shlex.quote(str(cwd))} && {shlex.join(command)})\n")
        log_stream.flush()
        result = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        log_stream.write(result.stdout)
    if result.returncode != 0:
        tail = "\n".join(line[:400] for line in result.stdout.splitlines()[-30:])
        raise BuildError(
            f"Command failed with exit code {result.returncode}: {shlex.join(command)}\n"
            f"(full log: {log_path})\n{tail}"
        )
    return result.stdout if capture else ""


# Policy derivation


def load_policy(path: Path = POLICY_PATH) -> dict:
    return json.loads(path.read_text())


def load_sources(path: Path = SOURCES_PATH) -> dict[str, dict]:
    data = json.loads(path.read_text())
    return {entry["name"]: entry for entry in data["sources"]}


def read_source_patch(patch: dict) -> bytes:
    data = (HERE / patch["filename"]).read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(data).hexdigest() != patch["sha256"]:
        raise BuildError(f"{patch['filename']}: unexpected SHA-256")
    return data


def derive_component_selection(
    policy: dict, available: dict[str, set[str]]
) -> tuple[dict[str, list[str]], list[str]]:
    """Map the policy to configure component names.

    ``available`` maps policy kinds to the names that ``configure --list-<kind>`` reports.
    Returns the names to enable per kind and human-readable deviation notes. Unknown names
    that are not a documented special case raise BuildError so the policy gets fixed.
    """
    selected: dict[str, list[str]] = {}
    notes: list[str] = []
    unknown: list[str] = []
    for kind in COMPONENT_KINDS:
        names = []
        for name in policy.get(kind, []):
            if name in available[kind]:
                names.append(name)
            elif kind == "filters" and name in ALWAYS_BUILT_FILTERS:
                notes.append(
                    f"filter '{name}' is always built into libavfilter (no configure switch); "
                    "not passed to --enable-filter"
                )
            else:
                unknown.append(f"{kind[:-1]} '{name}'")
        selected[kind] = names
    if unknown:
        raise BuildError(
            "codec-policy.json names components FFmpeg's configure does not know: "
            + ", ".join(unknown)
        )
    return selected, notes


def msys_path(path: str | os.PathLike) -> str:
    """``C:\\work\\prefix`` -> ``/c/work/prefix``, the form MSYS2 shell tools expect."""
    pure = PureWindowsPath(path)
    if not pure.drive:
        return pure.as_posix()
    return "/" + pure.drive.rstrip(":").lower() + pure.as_posix()[len(pure.drive) :]


def windows_toolchain_config(arch: str | None = None) -> dict[str, object]:
    """MSYS2 and MSVC toolchain settings for Windows x86_64 (UCRT64) or ARM64 (CLANGARM64)."""
    raw = (platform.machine() if arch is None else arch).strip().lower()
    if raw in {"arm64", "aarch64"}:
        return {
            "arch": "aarch64",
            "msystem": "CLANGARM64",
            "subdir": "clangarm64",
            "cc": "clang",
            "cxx": "clang++",
            "objdump": "llvm-objdump",
            "lib_machine": "arm64",
            "vpx_target": "arm64-win64-gcc",
            "needs_nasm": False,
            "static_libgcc": False,
        }
    return {
        "arch": "x86_64",
        "msystem": "UCRT64",
        "subdir": "ucrt64",
        "cc": "gcc",
        "cxx": "g++",
        "objdump": "objdump",
        "lib_machine": "x64",
        "vpx_target": "x86_64-win64-gcc",
        "needs_nasm": True,
        "static_libgcc": True,
    }


def ffmpeg_configure_args(
    prefix: str | Path,
    selected: dict[str, list[str]],
    system: str,
    extra: list[str] | None = None,
    *,
    arch: str | None = None,
) -> list[str]:
    args = [
        f"--prefix={prefix}",
        "--disable-everything",
        "--disable-autodetect",
        "--disable-network",
        "--disable-programs",
        "--disable-doc",
        "--enable-shared",
        "--disable-static",
        "--enable-pic",
        "--enable-zlib",
        "--enable-libdav1d",
        "--enable-libsvtav1",
        "--enable-libvpx",
        "--enable-libopus",
        *EXPLICIT_DISABLES,
    ]
    for kind, (option, _suffix) in COMPONENT_KINDS.items():
        if selected.get(kind):
            args.append(f"--enable-{option}={','.join(selected[kind])}")
    if system == "Darwin":
        flag = f"-mmacosx-version-min={MACOS_DEPLOYMENT_TARGET}"
        target_arch = (platform.machine() if arch is None else arch).strip().lower()
        arch_flag = " -arch x86_64" if target_arch == "x86_64" else ""
        # -dead_strip_dylibs drops CoreFoundation/CoreMedia/CoreVideo, which configure
        # links into libavutil unconditionally although no Apple media API is enabled.
        args += [
            f"--extra-cflags={flag}{arch_flag}",
            f"--extra-ldflags={flag}{arch_flag} -Wl,-dead_strip_dylibs",
        ]
    if system == "Windows":
        # MinGW-w64 UCRT build (UCRT64 on x86_64, CLANGARM64 on ARM64): FFmpeg's own Win32
        # threads instead of winpthreads and static codec libraries via pkg-config --static.
        cfg = windows_toolchain_config(arch)
        args += [
            "--target-os=mingw32",
            f"--arch={cfg['arch']}",
            "--disable-pthreads",
            "--enable-w32threads",
            "--pkg-config-flags=--static",
        ]
        if cfg["cc"] != "gcc":
            args += [f"--cc={cfg['cc']}", f"--cxx={cfg['cxx']}"]
        if cfg["static_libgcc"]:
            args.append("--extra-ldflags=-static-libgcc")
    if extra:
        if "--enable-videotoolbox" in extra:
            args.remove("--disable-videotoolbox")
        args += extra
    return args


def check_forbidden_flags(args: list[str], policy: dict) -> None:
    bad = [flag for flag in args if flag.split("=")[0] in policy["configure_forbidden_flags"]]
    if bad:
        raise BuildError(f"Forbidden configure flags derived: {bad}")


def parse_enabled_components(
    config_mak: str, available: dict[str, set[str]]
) -> dict[str, list[str]]:
    """Read ``ffbuild/config.mak`` and list the enabled components per policy kind.

    Only names that configure lists as components count: internal switches such as
    ``CONFIG_FRAME_THREAD_ENCODER`` share the naming scheme but are not encoders.
    """
    enabled: dict[str, list[str]] = {kind: [] for kind in COMPONENT_KINDS}
    for kind, (_option, suffix) in COMPONENT_KINDS.items():
        pattern = re.compile(rf"^CONFIG_([A-Z0-9_]+)_{suffix}=yes$", re.MULTILINE)
        names = {match.group(1).lower() for match in pattern.finditer(config_mak)}
        enabled[kind] = sorted(names & available[kind])
    return enabled


def configure_warnings(output: str) -> list[str]:
    """Return configure warnings that indicate a policy/derivation mismatch."""
    problems = []
    for line in output.splitlines():
        lowered = line.strip().lower()
        if "did not match anything" in lowered or lowered.startswith("warning: disabled "):
            problems.append(line.strip())
        elif lowered.startswith("unknown option") or "is not a valid option" in lowered:
            problems.append(line.strip())
    return problems


# Sources


def _download(url: str, partial: Path) -> None:
    """Download with Python, or with curl when Python cannot verify the server's
    certificate (uv's Python and some Xiph mirrors, #181). Either way the archive's
    pinned SHA-256 decides whether it is used."""
    request = urllib.request.Request(url, headers={"User-Agent": "LocalSR-build/1"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            with partial.open("wb") as out:
                shutil.copyfileobj(response, out)
        return
    except OSError as exc:
        curl = shutil.which("curl")
        if curl is None or "CERTIFICATE_VERIFY_FAILED" not in str(exc):
            raise
        log(f"Python could not verify {url} ({exc}); retrying with curl")
    partial.unlink(missing_ok=True)
    completed = subprocess.run(
        [
            curl,
            "--fail",
            "--location",
            "--silent",
            "--show-error",
            "--proto",
            "=https",
            "--max-time",
            "600",
            "-A",
            "LocalSR-build/1",
            "-o",
            str(partial),
            url,
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        raise OSError(f"curl exit {completed.returncode}: {completed.stderr.strip()}")


def fetch_source(entry: dict, cache: Path) -> Path:
    """Return a verified archive path, downloading it into the cache if absent."""
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / entry["filename"]
    if target.exists():
        actual = sha256_file(target)
        if actual == entry["sha256"]:
            return target
        raise BuildError(
            f"{target} has SHA-256 {actual}, expected {entry['sha256']}. "
            "Remove the file to re-download it."
        )
    errors = []
    for url in [entry["url"], *entry.get("mirrors", [])]:
        partial = target.with_name(target.name + ".part")
        log(f"downloading {entry['name']} from {url}")
        try:
            _download(url, partial)
        except OSError as exc:
            errors.append(f"{url}: {exc}")
            partial.unlink(missing_ok=True)
            continue
        actual = sha256_file(partial)
        if actual != entry["sha256"]:
            errors.append(f"{url}: SHA-256 {actual} != {entry['sha256']}")
            partial.unlink(missing_ok=True)
            continue
        partial.rename(target)
        return target
    raise BuildError(f"Could not fetch a verified {entry['name']} archive: " + "; ".join(errors))


def fetch_amf_headers(entry: dict, cache: Path) -> Path:
    target = cache / entry["filename"]
    if not target.exists():
        upstream = fetch_source(
            {**entry, "filename": entry["upstream_filename"], "sha256": entry["upstream_sha256"]},
            cache,
        )
        partial = target.with_suffix(".part")
        try:
            with (
                tarfile.open(upstream) as src,
                tarfile.open(partial, "w", format=tarfile.GNU_FORMAT) as out,
            ):
                members = sorted(
                    (
                        member
                        for member in src.getmembers()
                        if member.isfile()
                        and (
                            (member.name.endswith("/LICENSE.txt") and member.name.count("/") == 1)
                            or "/amf/public/include/" in member.name
                        )
                    ),
                    key=lambda member: member.name,
                )
                for member in members:
                    header = tarfile.TarInfo(member.name)
                    header.size = member.size
                    header.mode = 0o644
                    with src.extractfile(member) as content:
                        out.addfile(header, content)
            if sha256_file(partial) != entry["sha256"]:
                raise BuildError("AMF header archive has an unexpected digest")
            partial.rename(target)
        finally:
            partial.unlink(missing_ok=True)
    if sha256_file(target) != entry["sha256"]:
        raise BuildError("AMF header archive has an unexpected digest")
    return target


def extract_fresh(archive: Path, destination: Path) -> Path:
    """Extract an archive with a single top-level directory; return that directory."""
    if destination.exists():
        shutil.rmtree(destination)
    destination.mkdir(parents=True)
    with tarfile.open(archive) as tar:
        tar.extractall(destination, filter="data")
    children = [child for child in destination.iterdir() if not child.name.startswith(".")]
    if len(children) != 1 or not children[0].is_dir():
        raise BuildError(f"{archive.name} does not have a single top-level directory")
    return children[0]


# Builder


class Builder:
    def __init__(self, args: argparse.Namespace) -> None:
        self.system = platform.system()
        self.windows = self.system == "Windows"
        self.machine = platform.machine().lower()
        self.windows_toolchain = windows_toolchain_config(self.machine)
        self.work = args.work_dir.resolve()
        self.output = args.output_dir.resolve()
        self.cache = args.source_cache.resolve()
        self.jobs = args.jobs
        self.enable_hw_codecs = bool(getattr(args, "enable_hw_codecs", False))
        self.prefix = self.work / "prefix"
        self.logs = self.work / "logs"
        self.stamps = self.work / "stamps"
        self.policy = load_policy()
        self.sources = {
            name: entry
            for name, entry in load_sources().items()
            if "hardware_platforms" not in entry
            or (
                self.enable_hw_codecs
                and self.system in entry["hardware_platforms"]
                and (not entry.get("hardware_x86_only") or self.machine in {"x86_64", "amd64"})
            )
        }
        self.patches = {
            name: entry["windows_patch"]
            for name, entry in self.sources.items()
            if self.windows and "windows_patch" in entry
        }
        self.archives: dict[str, Path] = {}
        self.notes: list[str] = []
        self.ffmpeg_args: list[str] = []
        self.enabled_components: dict[str, list[str]] = {}
        self.available_components: dict[str, set[str]] = {}

    # -- helpers -----------------------------------------------------------

    def env(self) -> dict[str, str]:
        env = {
            key: value
            for key, value in os.environ.items()
            if key
            not in {
                "CPATH",
                "C_INCLUDE_PATH",
                "CPLUS_INCLUDE_PATH",
                "LIBRARY_PATH",
                "PKG_CONFIG_PATH",
                "PKG_CONFIG_LIBDIR",
                "CFLAGS",
                "CXXFLAGS",
                "LDFLAGS",
                "CMAKE_PREFIX_PATH",
                "DYLD_LIBRARY_PATH",
                "DYLD_FALLBACK_LIBRARY_PATH",
                "LD_LIBRARY_PATH",
                "PYTHONPATH",
                "VIRTUAL_ENV",
            }
        }
        pkgconfig = str(self.prefix / "lib" / "pkgconfig")
        # PKG_CONFIG_LIBDIR replaces the default search path so that Homebrew or distro
        # copies of dav1d/SVT-AV1/libvpx/opus (or x264/x265) can never be picked up.
        env["PKG_CONFIG_LIBDIR"] = pkgconfig
        env["PKG_CONFIG_PATH"] = pkgconfig
        env["SOURCE_DATE_EPOCH"] = env.get("SOURCE_DATE_EPOCH", "1767225600")
        if self.system == "Darwin":
            env["MACOSX_DEPLOYMENT_TARGET"] = MACOS_DEPLOYMENT_TARGET
        if self.system == "Linux":
            env["LD_LIBRARY_PATH"] = str(self.prefix / "lib")
        return env

    def path(self, path: Path) -> str:
        """A path argument for the native build tools (MSYS2 form on Windows)."""
        return msys_path(path) if self.windows else str(path)

    def sh(
        self,
        command: list[str],
        *,
        cwd: Path,
        env: dict[str, str],
        log_path: Path,
        capture: bool = False,
    ) -> str:
        """Run a native build tool; on Windows inside an MSYS2 UCRT64 login shell."""
        if not self.windows:
            return run(command, cwd=cwd, env=env, log_path=log_path, capture=capture)
        shell_env = dict(env)
        pkgconfig = msys_path(self.prefix / "lib" / "pkgconfig")
        shell_env.update(
            {
                "MSYSTEM": str(self.windows_toolchain["msystem"]),
                "CHERE_INVOKING": "1",
                # A minimal PATH keeps MSVC's cl.exe and link.exe away from meson and cmake.
                "MSYS2_PATH_TYPE": "minimal",
                "CC": str(self.windows_toolchain["cc"]),
                "CXX": str(self.windows_toolchain["cxx"]),
                "PKG_CONFIG_LIBDIR": pkgconfig,
                "PKG_CONFIG_PATH": pkgconfig,
            }
        )
        script = f"cd {shlex.quote(msys_path(cwd))} && {shlex.join(command)}"
        bash = str(MSYS2_ROOT / "usr" / "bin" / "bash.exe")
        return run(
            [bash, "-lc", script], cwd=cwd, env=shell_env, log_path=log_path, capture=capture
        )

    def stamp_ok(self, step: str, signature: object) -> bool:
        stamp = self.stamps / f"{step}.json"
        return stamp.exists() and json.loads(stamp.read_text()) == signature

    def write_stamp(self, step: str, signature: object) -> None:
        self.stamps.mkdir(parents=True, exist_ok=True)
        (self.stamps / f"{step}.json").write_text(json.dumps(signature, indent=2))

    def tool(self, name: str) -> str:
        path = shutil.which(name)
        if path is None:
            raise BuildError(f"Required build tool '{name}' was not found on PATH")
        return path

    def tool_version(self, command: list[str]) -> str:
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=False)
        except OSError:
            return "unavailable"
        text = (result.stdout or result.stderr).strip().splitlines()
        return text[0] if text else "unknown"

    # -- steps -------------------------------------------------------------

    def check_tools(self) -> None:
        if self.windows:
            if not (MSYS2_ROOT / "usr" / "bin" / "bash.exe").exists():
                raise BuildError(f"MSYS2 was not found in {MSYS2_ROOT} (set LOCALSR_MSYS2_ROOT)")
            self.tool("lib.exe")  # from the MSVC developer environment
            if self.patches:
                self.tool("git")
            tool_list = [
                str(self.windows_toolchain["cc"]),
                "make",
                "perl",
                "meson",
                "ninja",
                "cmake",
                "pkg-config",
                str(self.windows_toolchain["objdump"]),
            ]
            if self.windows_toolchain["needs_nasm"]:
                tool_list.append("nasm")
            tools = " ".join(tool_list)
            missing = self.sh(
                ["sh", "-c", f"for t in {tools}; do command -v $t >/dev/null || echo $t; done"],
                cwd=self.work,
                env=self.env(),
                log_path=self.logs / "tools.log",
                capture=True,
            ).split()
            if missing:
                raise BuildError(
                    f"MSYS2 {self.windows_toolchain['msystem']} is missing build tools: "
                    + ", ".join(missing)
                )
            return
        required = ["meson", "ninja", "cmake", "make", "pkg-config", "cc"]
        if self.machine in {"x86_64", "amd64", "i686", "i386"}:
            required.append("nasm")
        if self.system == "Darwin":
            required += ["install_name_tool", "otool", "codesign"]
        else:
            required += ["readelf"]
        for name in required:
            self.tool(name)

    def fetch(self) -> None:
        for name, entry in self.sources.items():
            self.archives[name] = (
                fetch_amf_headers(entry, self.cache)
                if name == "amf"
                else fetch_source(entry, self.cache)
            )
            log(f"verified {entry['filename']} ({entry['sha256'][:12]}...)")

    def build_hardware_dependencies(self) -> None:
        if "nv-codec-headers" in self.archives:
            src = extract_fresh(
                self.archives["nv-codec-headers"], self.work / "src" / "nv-codec-headers"
            )
            shutil.copytree(
                src / "include" / "ffnvcodec",
                self.prefix / "include" / "ffnvcodec",
                dirs_exist_ok=True,
            )
            pc = self.prefix / "lib" / "pkgconfig" / "ffnvcodec.pc"
            pc.parent.mkdir(parents=True, exist_ok=True)
            pc.write_text(
                (src / "ffnvcodec.pc.in").read_text().replace("@@PREFIX@@", self.path(self.prefix))
            )
        if "amf" in self.archives:
            src = extract_fresh(self.archives["amf"], self.work / "src" / "amf")
            shutil.copytree(
                src / "amf" / "public" / "include",
                self.prefix / "include" / "AMF",
                dirs_exist_ok=True,
            )
        if "libdrm" in self.archives:
            self.build_hardware_meson(
                "libdrm",
                [
                    *[
                        f"-D{name}=disabled"
                        for name in (
                            "intel",
                            "radeon",
                            "amdgpu",
                            "nouveau",
                            "vmwgfx",
                            "omap",
                            "exynos",
                            "freedreno",
                            "tegra",
                            "vc4",
                            "etnaviv",
                            "cairo-tests",
                            "man-pages",
                            "valgrind",
                        )
                    ],
                    "-Dtests=false",
                    "-Dinstall-test-programs=false",
                ],
            )
            driver_dir = "/usr/lib/x86_64-linux-gnu/dri:/usr/lib64/dri:/usr/lib/aarch64-linux-gnu/dri:/usr/lib/dri"
            self.build_hardware_meson(
                "libva",
                [
                    "-Dwith_x11=no",
                    "-Dwith_glx=no",
                    "-Dwith_wayland=no",
                    "-Dwith_win32=no",
                    f"-Ddriverdir={driver_dir}",
                ],
            )
        if "libvpl" in self.archives:
            self.build_cmake_package(
                "libvpl",
                [
                    "-DBUILD_EXAMPLES=OFF",
                    "-DINSTALL_EXAMPLES=OFF",
                    "-DBUILD_TESTS=OFF",
                    # The dispatcher loads the installed Intel implementation dynamically.
                    *(
                        [
                            "-DBUILD_SHARED_LIBS=ON",
                            "-DCMAKE_SHARED_LINKER_FLAGS=-static-libgcc -static-libstdc++",
                        ]
                        if self.windows
                        else []
                    ),
                ],
            )

    def build_hardware_meson(self, name: str, options: list[str]) -> None:
        signature = {"sha256": self.sources[name]["sha256"], "options": options}
        if self.stamp_ok(name, signature):
            return
        src = extract_fresh(self.archives[name], self.work / "src" / name)
        build = src / "build"
        log_path = self.logs / f"{name}.log"
        env = self.env()
        self.sh(
            [
                "meson",
                "setup",
                self.path(build),
                f"--prefix={self.path(self.prefix)}",
                "--libdir=lib",
                "--buildtype=release",
                *options,
            ],
            cwd=src,
            env=env,
            log_path=log_path,
        )
        self.sh(
            ["ninja", "-C", self.path(build), f"-j{self.jobs}"], cwd=src, env=env, log_path=log_path
        )
        self.sh(["ninja", "-C", self.path(build), "install"], cwd=src, env=env, log_path=log_path)
        self.write_stamp(name, signature)

    def build_dav1d(self) -> None:
        signature = {
            "sha256": self.sources["dav1d"]["sha256"],
            "target": MACOS_DEPLOYMENT_TARGET,
            "system": self.system,
            "machine": self.machine,
        }
        if self.stamp_ok("dav1d", signature):
            return
        log("building dav1d")
        env = self.env()
        src = extract_fresh(self.archives["dav1d"], self.work / "src" / "dav1d")
        build = src / "build"
        lp = self.logs / "dav1d.log"
        # On Windows the codec libraries are linked statically into FFmpeg's DLLs.
        library = "static" if self.windows else "shared"
        cross_args: list[str] = []
        if self.system == "Darwin" and self.machine == "x86_64":
            # Homebrew's meson and ninja are arm64 binaries, so meson's native probe
            # would target aarch64 under Rosetta unless given an explicit x86_64 file.
            cross = self.work / "meson-darwin-x86_64.ini"
            cross.write_text(
                "[binaries]\n"
                "c = ['clang', '-arch', 'x86_64']\n"
                "ar = 'ar'\n"
                "strip = 'strip'\n\n"
                "[host_machine]\n"
                "system = 'darwin'\n"
                "cpu_family = 'x86_64'\n"
                "cpu = 'x86_64'\n"
                "endian = 'little'\n"
            )
            cross_args = ["--cross-file", self.path(cross)]
        self.sh(
            [
                "meson",
                "setup",
                self.path(build),
                f"--prefix={self.path(self.prefix)}",
                "--libdir=lib",
                "--buildtype=release",
                f"-Ddefault_library={library}",
                "-Denable_tools=false",
                "-Denable_tests=false",
                "-Denable_examples=false",
                "-Denable_docs=false",
                *cross_args,
            ],
            cwd=src,
            env=env,
            log_path=lp,
        )
        self.sh(["ninja", "-C", self.path(build), f"-j{self.jobs}"], cwd=src, env=env, log_path=lp)
        self.sh(["ninja", "-C", self.path(build), "install"], cwd=src, env=env, log_path=lp)
        self.fix_install_names()
        self.write_stamp("dav1d", signature)

    def cmake_common(self) -> list[str]:
        args = [
            "-G",
            "Ninja",
            "-DCMAKE_BUILD_TYPE=Release",
            f"-DCMAKE_INSTALL_PREFIX={self.path(self.prefix)}",
            "-DCMAKE_INSTALL_LIBDIR=lib",
            f"-DBUILD_SHARED_LIBS={'OFF' if self.windows else 'ON'}",
            "-DCMAKE_POSITION_INDEPENDENT_CODE=ON",
        ]
        if self.system == "Darwin":
            args += [
                f"-DCMAKE_OSX_DEPLOYMENT_TARGET={MACOS_DEPLOYMENT_TARGET}",
                f"-DCMAKE_OSX_ARCHITECTURES={platform.machine()}",
                f"-DCMAKE_INSTALL_NAME_DIR={self.prefix / 'lib'}",
            ]
        return args

    def build_cmake_package(self, name: str, options: list[str]) -> None:
        signature = {
            "sha256": self.sources[name]["sha256"],
            "options": options,
            "common": self.cmake_common(),
        }
        patch = self.patches.get(name)
        if patch:
            patch_data = read_source_patch(patch)
            signature["patch"] = patch["sha256"]
        if self.stamp_ok(name, signature):
            return
        log(f"building {name}")
        env = self.env()
        src = extract_fresh(self.archives[name], self.work / "src" / name)
        build = src / "_build"
        lp = self.logs / f"{name}.log"
        if patch:
            # The pinned libvpl backport restores MinGW's secure wide-string functions.
            patch_path = src.parent / patch["filename"]
            patch_path.write_bytes(patch_data)
            run(
                ["git", "apply", "--no-index", str(patch_path)],
                cwd=src,
                env={**env, "GIT_CEILING_DIRECTORIES": str(src.parent)},
                log_path=lp,
            )
        self.sh(
            [
                "cmake",
                "-S",
                self.path(src),
                "-B",
                self.path(build),
                *self.cmake_common(),
                *options,
            ],
            cwd=src,
            env=env,
            log_path=lp,
        )
        self.sh(
            ["cmake", "--build", self.path(build), "--parallel", str(self.jobs)],
            cwd=src,
            env=env,
            log_path=lp,
        )
        self.sh(["cmake", "--install", self.path(build)], cwd=src, env=env, log_path=lp)
        self.fix_install_names()
        self.write_stamp(name, signature)

    def build_svtav1(self) -> None:
        self.build_cmake_package(
            "svt-av1",
            [
                "-DBUILD_APPS=OFF",
                "-DBUILD_DEC=OFF",
                "-DBUILD_ENC=ON",
                "-DBUILD_TESTING=OFF",
                "-DREPRODUCIBLE_BUILDS=ON",
                # EXCLUDE_HASH adds -Wl,--build-id=none, which Apple's linker rejects.
                *(["-DEXCLUDE_HASH=ON"] if self.system == "Linux" else []),
            ],
        )

    def build_opus(self) -> None:
        self.build_cmake_package(
            "opus",
            [
                f"-DOPUS_BUILD_SHARED_LIBRARY={'OFF' if self.windows else 'ON'}",
                "-DOPUS_BUILD_TESTING=OFF",
                "-DOPUS_BUILD_PROGRAMS=OFF",
                "-DOPUS_INSTALL_PKG_CONFIG_MODULE=ON",
            ],
        )

    def build_libvpx(self) -> None:
        windows_vpx = [
            f"--target={self.windows_toolchain['vpx_target']}",
            *(["--as=nasm"] if self.windows_toolchain["needs_nasm"] else []),
            "--disable-shared",
            "--enable-static",
        ]
        options = [
            f"--prefix={self.path(self.prefix)}",
            *(windows_vpx if self.windows else ["--enable-shared", "--disable-static"]),
            "--disable-examples",
            "--disable-tools",
            "--disable-docs",
            "--disable-unit-tests",
            "--enable-vp9-highbitdepth",
            "--enable-pic",
            "--disable-dependency-tracking",
        ]
        if self.system == "Darwin":
            flag = f"-mmacosx-version-min={MACOS_DEPLOYMENT_TARGET}"
            options += [f"--extra-cflags={flag}", f"--extra-cxxflags={flag}"]
            if self.machine in {"arm64", "x86_64"}:
                # libvpx 1.16 knows Darwin up to 25; on a newer macOS its guess falls back to
                # generic-gnu and links with GNU ld options. The deployment target above still
                # decides the oldest macOS the library runs on.
                options.append(f"--target={self.machine}-darwin25-gcc")
        signature = {"sha256": self.sources["libvpx"]["sha256"], "options": options}
        if self.stamp_ok("libvpx", signature):
            return
        log("building libvpx")
        env = self.env()
        if self.system == "Darwin":
            env["LDFLAGS"] = f"-mmacosx-version-min={MACOS_DEPLOYMENT_TARGET}"
        src = extract_fresh(self.archives["libvpx"], self.work / "src" / "libvpx")
        build = src / "_build"
        build.mkdir()
        lp = self.logs / "libvpx.log"
        self.sh([self.path(src / "configure"), *options], cwd=build, env=env, log_path=lp)
        self.sh(["make", f"-j{self.jobs}"], cwd=build, env=env, log_path=lp)
        self.sh(["make", "install"], cwd=build, env=env, log_path=lp)
        self.fix_install_names()
        self.write_stamp("libvpx", signature)

    def fix_install_names(self) -> None:
        """macOS: give every dylib in the prefix an absolute install name.

        CMake defaults to ``@rpath/`` ids and libvpx uses a bare file name; delocate
        (and FFmpeg's link step) need ids that resolve without an rpath.
        """
        if self.system != "Darwin":
            return
        lib = self.prefix / "lib"
        env = self.env()
        lp = self.logs / "install-names.log"
        for dylib in sorted(lib.glob("*.dylib")):
            if dylib.is_symlink():
                continue
            ident = run(["otool", "-D", str(dylib)], cwd=lib, env=env, log_path=lp, capture=True)
            lines = [line.strip() for line in ident.splitlines()[1:] if line.strip()]
            if not lines:
                continue
            current = lines[0]
            wanted = str(lib / Path(current).name)
            if current != wanted and (lib / Path(current).name).exists():
                run(
                    ["install_name_tool", "-id", wanted, str(dylib)],
                    cwd=lib,
                    env=env,
                    log_path=lp,
                )
                run(
                    ["codesign", "--force", "--sign", "-", str(dylib)],
                    cwd=lib,
                    env=env,
                    log_path=lp,
                )

    def list_configure_components(self, src: Path, env: dict[str, str]) -> dict[str, set[str]]:
        available = {}
        for kind, (option, _suffix) in COMPONENT_KINDS.items():
            out = self.sh(
                [self.path(src / "configure"), f"--list-{option}s"],
                cwd=src,
                env=env,
                log_path=self.logs / "ffmpeg-list.log",
                capture=True,
            )
            available[kind] = set(out.split())
        return available

    def build_ffmpeg(self) -> None:
        env = self.env()
        src_root = self.work / "src" / "ffmpeg"
        # Always derive against a pristine tree so the component lists match the archive.
        src = extract_fresh(self.archives["ffmpeg"], src_root)
        available = self.list_configure_components(src, env)
        self.available_components = available
        selected, notes = derive_component_selection(self.policy, available)
        self.notes += notes
        extra_hw = (
            hw_codec_configure_args(self.system, self.machine) if self.enable_hw_codecs else None
        )
        if extra_hw:
            if "amf" in self.archives:
                extra_hw.append(f"--extra-cflags=-I{self.path(self.prefix / 'include')}")
            if self.windows and "libvpl" in self.archives:
                extra_hw.append("--extra-ldflags=-static-libgcc -static-libstdc++")
            dependencies = ", ".join(
                f"{entry['name']} ({entry['license']})"
                for entry in self.sources.values()
                if "hardware_platforms" in entry
            )
            self.notes.append(
                f"opt-in royalty-free hardware codecs enabled ({dependencies or 'OS frameworks'})"
            )
        args = ffmpeg_configure_args(
            self.path(self.prefix), selected, self.system, extra=extra_hw, arch=self.machine
        )
        check_forbidden_flags(args, self.policy)
        self.ffmpeg_args = [self.path(src / "configure"), *args]
        build = self.work / "build-ffmpeg"
        signature = {
            "sha256": self.sources["ffmpeg"]["sha256"],
            "args": args,
            "deps": [
                entry["sha256"]
                for name, entry in self.sources.items()
                if name not in {"ffmpeg", "pyav"}
            ],
        }
        if self.patches:
            signature["patches"] = {name: patch["sha256"] for name, patch in self.patches.items()}
        config_mak = build / "ffbuild" / "config.mak"
        if self.stamp_ok("ffmpeg", signature) and config_mak.exists():
            self.inspect_ffmpeg_configuration(build, (build / "configure.out").read_text())
            return
        log("configuring FFmpeg")
        if build.exists():
            shutil.rmtree(build)
        build.mkdir(parents=True)
        lp = self.logs / "ffmpeg.log"
        try:
            output = self.sh(self.ffmpeg_args, cwd=build, env=env, log_path=lp, capture=True)
        except BuildError as exc:
            raise BuildError(f"{exc}\nSee {build / 'ffbuild' / 'config.log'}") from exc
        (build / "configure.out").write_text(output)
        self.inspect_ffmpeg_configuration(build, output)
        log("building FFmpeg")
        self.sh(["make", f"-j{self.jobs}"], cwd=build, env=env, log_path=lp)
        self.sh(["make", "install"], cwd=build, env=env, log_path=lp)
        self.fix_install_names()
        self.write_stamp("ffmpeg", signature)

    def inspect_ffmpeg_configuration(self, build: Path, output: str) -> None:
        problems = configure_warnings(output)
        if problems:
            raise BuildError(
                "FFmpeg configure reported component mismatches:\n  " + "\n  ".join(problems)
            )
        for line in output.splitlines():
            if (
                line.strip().startswith("WARNING:")
                and f"configure {line.strip()}" not in self.notes
            ):
                self.notes.append(f"configure {line.strip()}")
        license_match = re.search(r"^License:\s*(.+)$", output, re.MULTILINE)
        license_text = license_match.group(1).strip() if license_match else None
        if license_text != self.policy["expected_license"]:
            raise BuildError(
                f"FFmpeg configure license is {license_text!r}, "
                f"expected {self.policy['expected_license']!r}"
            )
        config_h = (build / "config.h").read_text()
        enabled_symbols = [
            symbol
            for symbol in FORBIDDEN_CONFIG_SYMBOLS
            if not (
                symbol == "CONFIG_VIDEOTOOLBOX"
                and self.enable_hw_codecs
                and self.system == "Darwin"
            )
            if re.search(rf"^#define {symbol} 1$", config_h, re.MULTILINE)
        ]
        if enabled_symbols:
            raise BuildError(f"Forbidden features enabled in config.h: {enabled_symbols}")
        enabled = parse_enabled_components(
            (build / "ffbuild" / "config.mak").read_text(), self.available_components
        )
        self.enabled_components = enabled
        forbidden = [re.compile(p) for p in self.policy["forbidden_codec_patterns"]]
        bad = [
            name
            for kind in ("decoders", "encoders")
            for name in enabled[kind]
            if any(p.search(name) for p in forbidden)
        ]
        if bad:
            raise BuildError(f"Configure enabled forbidden codecs: {bad}")
        for kind in COMPONENT_KINDS:
            wanted = set(self.policy.get(kind, []))
            if kind == "filters":
                wanted -= ALWAYS_BUILT_FILTERS
            optional = (
                set(self.policy.get("optional_hardware_codecs", {}).get(kind, []))
                if self.enable_hw_codecs
                else set()
            )
            extras = sorted(set(enabled[kind]) - wanted - optional)
            missing = sorted(wanted - set(enabled[kind]))
            if missing:
                raise BuildError(f"Policy {kind} not enabled after configure: {missing}")
            if extras:
                note = (
                    f"configure auto-selected {kind} outside the policy (dependency 'select' "
                    f"of an enabled component): {', '.join(extras)}"
                )
                if note not in self.notes:
                    self.notes.append(note)

    def check_prefix_linkage(self) -> None:
        """Fail if any installed library links outside the prefix and the OS."""
        env = self.env()
        lp = self.logs / "linkage.log"
        lib = self.prefix / "lib"
        problems = []
        if self.windows:
            problems = self.check_windows_linkage(env, lp)
        elif self.system == "Darwin":
            allowed = (str(lib) + "/", "/usr/lib/", "/System/Library/")
            for dylib in sorted(lib.glob("*.dylib")):
                if dylib.is_symlink():
                    continue
                out = run(["otool", "-L", str(dylib)], cwd=lib, env=env, log_path=lp, capture=True)
                for line in out.splitlines()[1:]:
                    dep = line.strip().split(" (")[0]
                    if dep and not dep.startswith(allowed):
                        problems.append(f"{dylib.name} -> {dep}")
        else:
            for so in sorted(lib.glob("*.so*")):
                if so.is_symlink():
                    continue
                out = run(["readelf", "-d", str(so)], cwd=lib, env=env, log_path=lp, capture=True)
                for needed in re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", out):
                    if (lib / needed).exists():
                        continue
                    if re.match(
                        r"^(libc|libm|libdl|libpthread|librt|libz|libgcc_s|libstdc\+\+|"
                        r"ld-linux[^.]*|libmvec)\.so",
                        needed,
                    ):
                        continue
                    problems.append(f"{so.name} -> {needed}")
        if problems:
            raise BuildError("Unexpected library linkage:\n  " + "\n  ".join(problems))

    def check_windows_linkage(self, env: dict[str, str], log_path: Path) -> list[str]:
        """Copy the MSYS2 runtime DLLs FFmpeg needs next to it; report any other import."""
        bin_dir = self.prefix / "bin"
        problems = []
        for _ in range(2):  # a copied toolchain DLL may itself import another one
            problems = []
            for dll in sorted(bin_dir.glob("*.dll")):
                out = self.sh(
                    [str(self.windows_toolchain["objdump"]), "-p", self.path(dll)],
                    cwd=bin_dir,
                    env=env,
                    log_path=log_path,
                    capture=True,
                )
                for needed in re.findall(r"DLL Name: (\S+)", out):
                    if (bin_dir / needed).exists() or WINDOWS_SYSTEM_DLL.match(needed):
                        continue
                    toolchain = MSYS2_ROOT / str(self.windows_toolchain["subdir"]) / "bin" / needed
                    if needed.lower() in WINDOWS_TOOLCHAIN_DLLS and toolchain.exists():
                        shutil.copy2(toolchain, bin_dir / needed)
                        note = f"copied the MSYS2 runtime library {needed} next to FFmpeg"
                        if note not in self.notes:
                            self.notes.append(note)
                        continue
                    problems.append(f"{dll.name} -> {needed}")
        return problems

    def make_import_libraries(self) -> None:
        """Windows: turn FFmpeg's export definitions into MSVC import libraries for PyAV."""
        if not self.windows:
            return
        lib = self.prefix / "lib"
        definitions = sorted(lib.glob("*-*.def"))
        if not definitions:
            raise BuildError(f"FFmpeg installed no .def export files in {lib}")
        for definition in definitions:
            name = re.sub(r"-\d+$", "", definition.stem)
            run(
                [
                    self.tool("lib.exe"),
                    "/nologo",
                    f"/machine:{self.windows_toolchain['lib_machine']}",
                    f"/def:{definition}",
                    f"/out:{lib / (name + '.lib')}",
                ],
                cwd=lib,
                env=self.env(),
                log_path=self.logs / "import-libraries.log",
            )

    def uv_python_request(self) -> str:
        """An exact uv interpreter request for the host architecture.

        A bare ``3.11`` may resolve to an x86_64 interpreter under Rosetta on Apple
        Silicon, which silently produces an x86_64 wheel.
        """
        arch = {"arm64": "aarch64", "aarch64": "aarch64", "amd64": "x86_64"}.get(
            self.machine, self.machine
        )
        if self.system == "Darwin":
            return f"cpython-3.11-macos-{arch}-none"
        if self.windows:
            return f"cpython-3.11-windows-{arch}-none"
        return f"cpython-3.11-linux-{arch}-gnu"

    def create_venv(self, path: Path, requirements: list[str]) -> Path:
        python = path / ("Scripts/python.exe" if self.windows else "bin/python")
        if not python.exists():
            uv = shutil.which("uv")
            lp = self.logs / "venv.log"
            if uv:
                run(
                    [uv, "venv", "--python", self.uv_python_request(), "--seed", str(path)],
                    cwd=self.work,
                    env=self.env(),
                    log_path=lp,
                )
            else:
                run(
                    [sys.executable, "-m", "venv", str(path)],
                    cwd=self.work,
                    env=self.env(),
                    log_path=lp,
                )
        probe = run(
            [
                str(python),
                "-c",
                "import platform, sys; print(platform.machine(), *sys.version_info[:2])",
            ],
            cwd=self.work,
            env=self.env(),
            log_path=self.logs / "venv.log",
            capture=True,
        ).split()
        machine = {"aarch64": "arm64", "amd64": "x86_64"}.get(probe[0].lower(), probe[0].lower())
        host = {"aarch64": "arm64", "amd64": "x86_64"}.get(self.machine, self.machine)
        if machine != host or probe[1:] != ["3", "11"]:
            raise BuildError(
                f"{python} is {probe[0]} Python {'.'.join(probe[1:])}; "
                f"expected native {host} Python 3.11"
            )
        if requirements:
            run(
                [str(python), "-m", "pip", "install", "--disable-pip-version-check", *requirements],
                cwd=self.work,
                env=self.env(),
                log_path=self.logs / "venv.log",
            )
        return python

    def build_pyav(self) -> Path:
        python = self.create_venv(
            self.work / "buildenv", BUILD_REQUIREMENTS + self.repair_requirements()
        )
        env = self.env()
        env["PATH"] = str(python.parent) + os.pathsep + env["PATH"]
        env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        env["PIP_NO_CACHE_DIR"] = "1"
        lp = self.logs / "pyav.log"
        build_options = []
        if self.windows:
            # PyAV compiles with MSVC against the import libraries in <prefix>/lib.
            self.make_import_libraries()
            env["DISTUTILS_USE_SDK"] = "1"
            env["MSSdk"] = "1"
            # setuptools splits build options with shlex, which would eat backslashes.
            prefix = self.prefix.as_posix()
            build_options = [f"--config-settings=--build-option=--ffmpeg-dir={prefix}"]
        else:
            # pkg-config must resolve the private prefix and nothing else.
            run(
                ["pkg-config", "--cflags", "--libs", "libavcodec", "libavformat", "libavdevice"],
                cwd=self.work,
                env=env,
                log_path=lp,
            )
        src = extract_fresh(self.archives["pyav"], self.work / "src" / "pyav")
        raw = self.work / "wheel-raw"
        if raw.exists():
            shutil.rmtree(raw)
        raw.mkdir(parents=True)
        log("building PyAV wheel")
        run(
            [
                str(python),
                "-m",
                "pip",
                "wheel",
                "--no-deps",
                "--no-build-isolation",
                "--no-binary",
                "av",
                "--wheel-dir",
                str(raw),
                "--verbose",
                *build_options,
                str(src),
            ],
            cwd=src,
            env=env,
            log_path=lp,
        )
        wheels = sorted(raw.glob(f"av-{PYAV_VERSION}-*.whl"))
        if len(wheels) != 1:
            raise BuildError(f"Expected one raw PyAV wheel in {raw}, found {wheels}")
        self.output.mkdir(parents=True, exist_ok=True)
        for old in self.output.glob("av-*.whl"):
            old.unlink()
        log("repairing wheel")
        if self.system == "Darwin":
            run(
                [
                    str(python.parent / "delocate-wheel"),
                    "--require-archs",
                    platform.machine(),
                    "--require-target-macos-version",
                    MACOS_DEPLOYMENT_TARGET,
                    "-w",
                    str(self.output),
                    "-v",
                    str(wheels[0]),
                ],
                cwd=self.work,
                env=env,
                log_path=lp,
            )
        elif self.windows:
            # Original DLL names keep FFmpeg replaceable, as the relinking notes describe.
            run(
                [
                    str(python),
                    "-m",
                    "delvewheel",
                    "repair",
                    "--add-path",
                    str(self.prefix / "bin"),
                    "--no-mangle-all",
                    "-w",
                    str(self.output),
                    str(wheels[0]),
                ],
                cwd=self.work,
                env=env,
                log_path=lp,
            )
        else:
            command = [str(python.parent / "auditwheel"), "repair", "-w", str(self.output)]
            if os.environ.get("AUDITWHEEL_PLAT"):
                command += ["--plat", os.environ["AUDITWHEEL_PLAT"]]
            run(command + [str(wheels[0])], cwd=self.work, env=env, log_path=lp)
        repaired = sorted(self.output.glob(f"av-{PYAV_VERSION}-*.whl"))
        if len(repaired) != 1:
            raise BuildError(f"Expected one repaired wheel in {self.output}, found {repaired}")
        winpthreads_copying: Path | None = None
        if self.windows and (self.prefix / "bin" / "libwinpthread-1.dll").exists():
            winpthreads_copying = find_msys2_winpthreads_copying(
                MSYS2_ROOT, str(self.windows_toolchain["subdir"])
            )
        notices = collect_bundled_licenses(self.archives, winpthreads_copying=winpthreads_copying)
        bundle_wheel_licenses(repaired[0], notices)
        return repaired[0]

    def repair_requirements(self) -> list[str]:
        if self.system == "Darwin":
            return MACOS_REPAIR_REQUIREMENTS
        return WINDOWS_REPAIR_REQUIREMENTS if self.windows else LINUX_REPAIR_REQUIREMENTS

    def probe_wheel(self, wheel: Path) -> dict:
        """Install the repaired wheel into a clean venv and read its runtime metadata."""
        probe_env_dir = self.work / "probeenv"
        if probe_env_dir.exists():
            shutil.rmtree(probe_env_dir)
        python = self.create_venv(probe_env_dir, [])
        env = self.env()
        env.pop("LD_LIBRARY_PATH", None)  # the repaired wheel must be self-contained
        lp = self.logs / "probe.log"
        run(
            [str(python), "-m", "pip", "install", "--no-deps", "--no-index", str(wheel)],
            cwd=self.work,
            env=env,
            log_path=lp,
        )
        script = (
            "import json, av, av._core as core\n"
            "print(json.dumps({'av_version': av.__version__,"
            " 'ffmpeg_version_info': core.ffmpeg_version_info,"
            " 'library_versions': {k: list(v) for k, v in av.library_versions.items()},"
            " 'library_meta': {k: {'version': list(m['version']),"
            " 'configuration': m['configuration'], 'license': m['license']}"
            " for k, m in core.library_meta.items()},"
            " 'codecs_available': sorted(av.codecs_available)}))\n"
        )
        out = run(
            [str(python), "-I", "-c", script], cwd=self.work, env=env, log_path=lp, capture=True
        )
        return json.loads(out.strip().splitlines()[-1])

    def check_runtime(self, runtime: dict) -> None:
        """Fail closed if the repaired wheel's runtime disagrees with the policy.

        This mirrors scripts/verify_codec_allowlist.py so the recipe stays self-contained
        when copied into the corresponding-source directory.
        """
        policy = self.policy
        runtime_names = policy.get("runtime_codec_names", {})
        allowed = set(policy["decoders"]) | set(policy["encoders"])
        if self.enable_hw_codecs:
            for kind in ("decoders", "encoders"):
                allowed.update(policy.get("optional_hardware_codecs", {}).get(kind, []))
        allowed |= {runtime_names[name] for name in allowed if name in runtime_names}
        patterns = [re.compile(pattern) for pattern in policy["forbidden_codec_patterns"]]
        codecs = runtime["codecs_available"]
        problems = [f"forbidden codec {n}" for n in codecs if any(p.search(n) for p in patterns)]
        problems += [f"codec {n} not in policy" for n in codecs if n not in allowed]
        for name, meta in runtime["library_meta"].items():
            if meta["license"] != policy["expected_license"]:
                problems.append(f"{name} license {meta['license']!r}")
            flags = {token.split("=", 1)[0] for token in meta["configuration"].split()}
            problems += [
                f"{name} configured with {flag}"
                for flag in policy["configure_forbidden_flags"]
                if flag in flags
            ]
        if problems:
            raise BuildError("Built wheel violates codec-policy.json:\n  " + "\n  ".join(problems))

    def write_outputs(self, wheel: Path, runtime: dict) -> None:
        corresponding = self.output / "corresponding-source"
        if corresponding.exists():
            shutil.rmtree(corresponding)
        corresponding.mkdir(parents=True)
        for archive in self.archives.values():
            shutil.copy2(archive, corresponding / archive.name)
        configure_line = shlex.join(self.ffmpeg_args)
        (corresponding / "ffmpeg-configure.txt").write_text(configure_line + "\n")
        # No FFmpeg or PyAV patches are applied; keep the file so the set is explicit.
        (corresponding / "changes.diff").write_text("")
        for patch in self.patches.values():
            (corresponding / patch["filename"]).write_bytes(read_source_patch(patch))
        shutil.copy2(Path(__file__).resolve(), corresponding / "build_lgpl_media.py")
        shutil.copy2(POLICY_PATH, corresponding / "codec-policy.json")
        shutil.copy2(SOURCES_PATH, corresponding / "sources.json")
        (corresponding / "README.md").write_text(self.readme(wheel, configure_line))

        licenses = {
            meta["license"] for meta in runtime["library_meta"].values() if meta.get("license")
        }
        manifest = {
            "schema_version": 1,
            "generated_utc": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
            "platform": {
                "system": self.system,
                "machine": platform.machine(),
                "release": platform.release(),
                "mac_ver": platform.mac_ver()[0] or None,
                "libc": "-".join(platform.libc_ver()) if self.system == "Linux" else None,
                "macos_deployment_target": MACOS_DEPLOYMENT_TARGET
                if self.system == "Darwin"
                else None,
            },
            "license": self.policy["expected_license"],
            "ffmpeg_reported_licenses": sorted(licenses),
            "sources": [
                {
                    "name": entry["name"],
                    "version": entry["version"],
                    "url": entry["url"],
                    "filename": entry["filename"],
                    "sha256": sha256_file(self.archives[name]),
                    "license": entry["license"],
                }
                for name, entry in self.sources.items()
            ],
            "wheel": {"filename": wheel.name, "sha256": sha256_file(wheel)},
            "ffmpeg_configure_command": configure_line,
            "ffmpeg_configure_argv": self.ffmpeg_args,
            "enabled_components": self.enabled_components,
            "policy_deviations": self.notes,
            "patches": list(self.patches.values()),
            "python_build_requirements": BUILD_REQUIREMENTS + self.repair_requirements(),
            "build_tools": self.build_tool_versions(),
            "av_version": runtime["av_version"],
            "ffmpeg_version_info": runtime["ffmpeg_version_info"],
            "av_library_versions": runtime["library_versions"],
            "av_library_meta": runtime["library_meta"],
            "codecs_available": runtime["codecs_available"],
        }
        (self.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    def build_tool_versions(self) -> dict[str, str]:
        commands = {
            "cc": [str(self.windows_toolchain["cc"]) if self.windows else "cc", "--version"],
            "meson": ["meson", "--version"],
            "ninja": ["ninja", "--version"],
            "cmake": ["cmake", "--version"],
            "make": ["make", "--version"],
            "pkg-config": ["pkg-config", "--version"],
            **(
                {"nasm": ["nasm", "-v"]}
                if (not self.windows or self.windows_toolchain["needs_nasm"])
                else {}
            ),
        }
        if not self.windows:
            return {name: self.tool_version(command) for name, command in commands.items()}
        bash = str(MSYS2_ROOT / "usr" / "bin" / "bash.exe")
        env = {
            **self.env(),
            "MSYSTEM": str(self.windows_toolchain["msystem"]),
            "MSYS2_PATH_TYPE": "minimal",
        }
        versions = {}
        for name, command in commands.items():
            result = subprocess.run(
                [bash, "-lc", shlex.join(command)], capture_output=True, text=True, env=env
            )
            text = (result.stdout or result.stderr).strip().splitlines()
            versions[name] = text[0] if text else "unknown"
        versions["lib.exe"] = shutil.which("lib.exe") or "unavailable"
        return versions

    def readme(self, wheel: Path, configure_line: str) -> str:
        names = "\n".join(
            f"- `{self.archives[name].name}`: {entry['name']} {entry['version']} "
            f"({entry['license']}), sha256 `{entry['sha256']}`, from <{entry['url']}>"
            for name, entry in self.sources.items()
        )
        for name, patch in self.patches.items():
            names += (
                f"\n- `{patch['filename']}`: {name} build patch, sha256 `{patch['sha256']}`, "
                f"from <{patch['url']}>"
            )
        return f"""# Corresponding source for `{wheel.name}`

This directory is the complete corresponding source for the FFmpeg libraries
(LGPL-2.1-or-later) bundled in the PyAV wheel `{wheel.name}`, together with the
permissively licensed codec libraries and PyAV itself.

## Contents

{names}
- `ffmpeg-configure.txt`: the exact FFmpeg configure command line used.
- `changes.diff`: modifications to FFmpeg or PyAV sources (empty: none were made).
- `build_lgpl_media.py`, `codec-policy.json`, `sources.json`: the build recipe and its inputs.

## Rebuilding

Requirements: a C/C++ toolchain, meson, ninja, cmake, make, pkg-config, Python 3.11+ and
(optionally) uv; nasm on x86. On Windows: Git, MSYS2 with the UCRT64 toolchain for the native
libraries and the MSVC build tools (`lib.exe`, `cl.exe`) for PyAV. Place the archives above in a directory and run:

```
python3 build_lgpl_media.py --source-cache <this directory> \\
    --work-dir /tmp/lgpl-media-work --output-dir /tmp/lgpl-media-dist{" --enable-hw-codecs" if self.enable_hw_codecs else ""}
```

The script verifies every archive's SHA-256 before use (it downloads missing archives
from the recorded URLs), builds dav1d, SVT-AV1, libvpx and Opus (as shared libraries, or static ones linked into
FFmpeg on Windows),
configures FFmpeg with exactly the command in `ffmpeg-configure.txt` (paths differ by
work directory), builds PyAV {PYAV_VERSION} against it and repairs the wheel.

## Relinking with a modified FFmpeg

The FFmpeg libraries are shared libraries that PyAV loads dynamically. To use a modified
FFmpeg, rebuild it with the same configure options (or any compatible ones) and replace
the bundled `libav*`/`libsw*` libraries inside the installed wheel:

- macOS: the libraries live in `av/.dylibs/`; keep the file names, then re-sign
  ad hoc (`codesign --force --sign - <file>`).
- Linux: the libraries live in `av.libs/` with hashed names; replace them keeping the
  names, or rebuild PyAV against your FFmpeg with `pip wheel --no-binary av`.
- Windows: the DLLs (`avcodec-*.dll` and the others) live in `av.libs/` under their
  original names; build FFmpeg with MSYS2 UCRT64 as the script does and replace them.

Alternatively rebuild the whole stack with the script after editing the FFmpeg sources
and recording your patch in `changes.diff`.
"""

    def run_all(self) -> None:
        self.work.mkdir(parents=True, exist_ok=True)
        self.check_tools()
        self.fetch()
        self.build_dav1d()
        self.build_svtav1()
        self.build_libvpx()
        self.build_opus()
        if self.enable_hw_codecs:
            self.build_hardware_dependencies()
        self.build_ffmpeg()
        self.check_prefix_linkage()
        wheel = self.build_pyav()
        runtime = self.probe_wheel(wheel)
        self.check_runtime(runtime)
        self.write_outputs(wheel, runtime)
        log(f"wheel: {wheel}")
        log(f"manifest: {self.output / 'manifest.json'}")
        for note in self.notes:
            log(f"deviation: {note}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--work-dir", type=Path, required=True, help="Build tree and prefix")
    parser.add_argument("--output-dir", type=Path, required=True, help="Wheel and manifest")
    parser.add_argument(
        "--source-cache", type=Path, required=True, help="Directory of verified source archives"
    )
    parser.add_argument("--jobs", type=int, default=os.cpu_count() or 2, help="Parallel jobs")
    parser.add_argument(
        "--enable-hw-codecs",
        action="store_true",
        help="Opt-in royalty-free hardware AV1/VP9 flags (nv-codec-headers, AMF, libvpl, VA-API, D3D11VA)",
    )
    args = parser.parse_args(argv)
    system = platform.system()
    if system not in {"Darwin", "Linux", "Windows"}:
        print(f"Unsupported build platform: {system}", file=sys.stderr)
        return 2
    try:
        Builder(args).run_all()
    except BuildError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
