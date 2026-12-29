"""Use the computer's C++ runtime when it is newer than the one the Linux engine bundles.

The engine is built on an older Linux and bundles that system's libstdc++. Drivers the
engine loads from the computer, such as Intel's OpenCL driver for OpenVINO, are built
against the computer's newer libstdc++ and fail to load against the bundled one, so the
GPU simply does not appear. A newer libstdc++ runs everything built for an older one, so
the newer of the two is loaded first, before any C++ library: every later library that
needs libstdc++ then uses it. Standard library only; this runs before anything else.
"""

import ctypes
import ntpath
import os
import re
import sys
from collections.abc import MutableMapping
from pathlib import Path

HOST_LIBRARY_DIRECTORIES = (
    "/usr/lib64",
    "/usr/lib/x86_64-linux-gnu",
    "/lib64",
    "/lib/x86_64-linux-gnu",
    "/usr/lib",
)
_VERSION = {
    "libstdc++.so.6": re.compile(rb"GLIBCXX_3\.4\.(\d+)\x00"),
    "libgcc_s.so.1": re.compile(rb"GCC_(\d+)\.(\d+)(?:\.(\d+))?\x00"),
}


def _newest(path: Path, name: str) -> tuple[int, ...] | None:
    try:
        data = path.read_bytes()
    except OSError:
        return None
    versions = [
        tuple(int(part) for part in match.groups() if part is not None)
        for match in _VERSION[name].finditer(data)
    ]
    return max(versions) if versions else None


def _elf_kind(path: Path) -> tuple[int, int] | None:
    """(class, machine) from the ELF header: 64-bit x86-64 is (2, 62)."""
    try:
        with path.open("rb") as stream:
            header = stream.read(20)
    except OSError:
        return None
    if len(header) < 20 or header[:4] != b"\x7fELF":
        return None
    return header[4], int.from_bytes(header[18:20], "little")


def _host_copy(name: str, directories, kind: tuple[int, int] | None) -> Path | None:
    """The first host copy built for the same class and machine as the bundled one."""
    if kind is None:
        return None
    for directory in directories:
        candidate = Path(directory) / name
        if candidate.is_file() and _elf_kind(candidate) == kind:
            return candidate
    return None


def _already_loaded(name: str) -> bool:
    try:
        return name in Path("/proc/self/maps").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def prefer_newer_host_runtime(
    bundle: Path | None = None, directories=HOST_LIBRARY_DIRECTORIES, load=None
) -> list[str]:
    """Load the host's libgcc_s and libstdc++ where they are newer than the bundled ones.
    Returns the paths it loaded."""
    if bundle is None:
        if not (sys.platform == "linux" and getattr(sys, "frozen", False)):
            return []
        bundle = Path(getattr(sys, "_MEIPASS", ""))
    load = load or (lambda path: ctypes.CDLL(path, mode=os.RTLD_NOW | os.RTLD_GLOBAL))
    candidates = {}
    for name in ("libgcc_s.so.1", "libstdc++.so.6"):
        bundled = bundle / name
        if not bundled.is_file() or _already_loaded(name):
            continue
        host = _host_copy(name, directories, _elf_kind(bundled))
        if host is None:
            continue
        host_version, bundled_version = _newest(host, name), _newest(bundled, name)
        if host_version is not None and bundled_version is not None:
            candidates[name] = (host, host_version, bundled_version)
    cxx = candidates.get("libstdc++.so.6")
    newer_cxx = cxx is not None and cxx[1] > cxx[2]
    loaded = []
    # libstdc++ needs libgcc_s, so that one goes first. A newer host libstdc++ comes with
    # the host's libgcc_s even when both libgcc_s name the same newest version.
    for name in ("libgcc_s.so.1", "libstdc++.so.6"):
        if name not in candidates:
            continue
        host, host_version, bundled_version = candidates[name]
        if not (
            host_version > bundled_version
            or (name == "libgcc_s.so.1" and newer_cxx and host_version >= bundled_version)
        ):
            continue
        try:
            load(str(host))
        except OSError:
            continue
        loaded.append(str(host))
    return loaded


_WINDOWS_ERROR_MODE = 0x0001 | 0x8000
_WINDOWS_DIR_PATH_LIMIT = 248
_WINDOWS_MAX_PATH = 260


def _windows_long_paths_active() -> bool:
    if sys.platform != "win32":
        return False
    try:
        ntdll = ctypes.WinDLL("ntdll")
        fn = getattr(ntdll, "RtlAreLongPathsEnabled", None)
        if fn is None:
            return False
        fn.argtypes = ()
        fn.restype = ctypes.c_ubyte
        return bool(fn())
    except OSError:
        return False


def _query_short_windows_path(get_short_path, path: str) -> str | None:
    needed = int(get_short_path(path, None, 0))
    if needed <= 0:
        return None
    buffer = ctypes.create_unicode_buffer(needed)
    written = int(get_short_path(path, buffer, needed))
    if 0 < written < needed:
        return buffer.value
    return None


def _shorten_windows_path(kernel32, path: str) -> str | None:
    get_short_path = getattr(kernel32, "GetShortPathNameW", None)
    if get_short_path is None:
        return None
    if isinstance(kernel32, ctypes.CDLL):
        get_short_path.argtypes = (ctypes.c_wchar_p, ctypes.c_wchar_p, ctypes.c_uint)
        get_short_path.restype = ctypes.c_uint
    short = _query_short_windows_path(get_short_path, path)
    if short is None and len(path) >= _WINDOWS_MAX_PATH and not path.startswith("\\\\?\\"):
        normalized = ntpath.normpath(path)
        if ntpath.isabs(normalized):
            if normalized.startswith("\\\\"):
                verbatim = "\\\\?\\UNC\\" + normalized.lstrip("\\")
            else:
                verbatim = "\\\\?\\" + normalized
            short = _query_short_windows_path(get_short_path, verbatim)
            if short is not None:
                if short.startswith("\\\\?\\UNC\\"):
                    short = "\\\\" + short[len("\\\\?\\UNC\\") :]
                elif short.startswith("\\\\?\\"):
                    short = short[len("\\\\?\\") :]
    if short and len(short) < _WINDOWS_DIR_PATH_LIMIT:
        return short
    return None


def configure_windows_loader(
    platform: str | None = None,
    kernel32=None,
    env: MutableMapping[str, str] | None = None,
    long_paths_enabled: bool | None = None,
) -> None:
    """Suppress Win32 loader dialog boxes and scrub oversized PATH entries on Windows."""
    active_platform = sys.platform if platform is None else platform
    if active_platform != "win32":
        return
    if kernel32 is None:
        if sys.platform != "win32":
            return
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    set_error_mode = getattr(kernel32, "SetErrorMode", None)
    if set_error_mode is not None:
        if isinstance(kernel32, ctypes.CDLL):
            set_error_mode.argtypes = (ctypes.c_uint,)
            set_error_mode.restype = ctypes.c_uint
        previous = int(set_error_mode(_WINDOWS_ERROR_MODE))
        set_error_mode(previous | _WINDOWS_ERROR_MODE)

    set_thread_error_mode = getattr(kernel32, "SetThreadErrorMode", None)
    if set_thread_error_mode is not None:
        if isinstance(kernel32, ctypes.CDLL):
            set_thread_error_mode.argtypes = (
                ctypes.c_uint,
                ctypes.POINTER(ctypes.c_uint),
            )
            set_thread_error_mode.restype = ctypes.c_int
        previous_thread = ctypes.c_uint(0)
        if set_thread_error_mode(_WINDOWS_ERROR_MODE, ctypes.byref(previous_thread)):
            combined_thread = int(previous_thread.value) | _WINDOWS_ERROR_MODE
            if combined_thread != _WINDOWS_ERROR_MODE:
                set_thread_error_mode(combined_thread, None)

    target_env = os.environ if env is None else env
    path_key = (
        "PATH"
        if "PATH" in target_env
        else next((key for key in target_env if key.upper() == "PATH"), None)
    )
    if path_key is None:
        return
    raw_path = target_env[path_key]
    if not raw_path:
        return
    entries = raw_path.split(";")
    long_paths = _windows_long_paths_active() if long_paths_enabled is None else long_paths_enabled
    kept: list[str] = []
    for entry in entries:
        cleaned = entry.strip().strip('"')
        if len(cleaned) < _WINDOWS_DIR_PATH_LIMIT:
            kept.append(entry)
            continue
        short = _shorten_windows_path(kernel32, cleaned)
        if short is not None:
            kept.append(short)
        elif len(cleaned) >= _WINDOWS_MAX_PATH and not long_paths:
            continue
        else:
            kept.append(entry)
    if kept != entries:
        target_env[path_key] = ";".join(kept)
