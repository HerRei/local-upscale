"""Publish a finished output without ever replacing a file that is already there."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import os
import secrets
import stat
import struct
import sys
import tempfile
import threading
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path, PureWindowsPath


class OutputExistsError(FileExistsError):
    """A file appeared at the output's name while the job ran; it was left untouched."""

    def __init__(self, destination: str | os.PathLike):
        self.destination = Path(destination)
        super().__init__(
            f'A file named "{self.destination.name}" already exists in the output folder. '
            "Nothing was replaced, and this result was not saved."
        )


class DiscardOnStop:
    """The stop signal of the steps after the last frame or tile: set only when the stop
    discards. A stop that keeps the finished part lets a result that is already complete
    be saved under its own name, instead of being thrown away at the last moment."""

    def __init__(self, cancel_event: threading.Event, keep) -> None:
        self._cancel = cancel_event
        self._keep = keep

    def is_set(self) -> bool:
        if not self._cancel.is_set():
            return False
        keep = self._keep() if callable(self._keep) else bool(self._keep)
        return not keep

    def wait(self, timeout: float = 0.1) -> bool:
        if self.is_set():
            return True
        if self._cancel.is_set():
            if timeout > 0:
                time.sleep(timeout)
            return self.is_set()
        return self._cancel.wait(timeout) and self.is_set()


def _normalize_macos_root_alias(path: Path) -> Path:
    if sys.platform != "darwin":
        return path
    text = str(path)
    for alias, real in (
        ("/var", "/private/var"),
        ("/tmp", "/private/tmp"),
        ("/etc", "/private/etc"),
    ):
        if text == alias or text.startswith(alias + "/"):
            return Path(real + text[len(alias) :])
    return path


def _open_verified_posix_dir(directory: Path) -> int:
    """Walk `directory` component-by-component from `/` with O_DIRECTORY | O_NOFOLLOW."""
    normalized = _normalize_macos_root_alias(directory)
    if not normalized.is_absolute():
        raise PermissionError("Destination folder must be absolute.")
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    cur_fd = os.open("/", flags)
    try:
        for part in normalized.parts[1:]:
            if part in ("", "."):
                continue
            if part == "..":
                raise PermissionError("Destination folder contains parent traversal.")
            next_fd = os.open(part, flags, dir_fd=cur_fd)
            os.close(cur_fd)
            cur_fd = next_fd
        return cur_fd
    except BaseException:
        os.close(cur_fd)
        raise


def _check_posix_identity(fd: int, expected: dict[str, int], label: str) -> os.stat_result:
    st = os.fstat(fd)
    if st.st_dev != int(expected["dev"]) or st.st_ino != int(expected["ino"]):
        raise PermissionError(f"{label} changed after the plugin launch was approved.")
    return st


_WIN_NT_HELPERS_CACHE = None


def _win_nt_helpers():
    """Lazily initialize and cache Win32/NT ctypes types and signatures once per process so
    nested calls never redefine Structure classes or overwrite global `argtypes`."""
    global _WIN_NT_HELPERS_CACHE
    if _WIN_NT_HELPERS_CACHE is not None:
        return _WIN_NT_HELPERS_CACHE

    import ctypes.wintypes as wintypes

    class FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", wintypes.DWORD), ("dwHighDateTime", wintypes.DWORD)]

    class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("dwFileAttributes", wintypes.DWORD),
            ("ftCreationTime", FILETIME),
            ("ftLastAccessTime", FILETIME),
            ("ftLastWriteTime", FILETIME),
            ("dwVolumeSerialNumber", wintypes.DWORD),
            ("nFileSizeHigh", wintypes.DWORD),
            ("nFileSizeLow", wintypes.DWORD),
            ("nNumberOfLinks", wintypes.DWORD),
            ("nFileIndexHigh", wintypes.DWORD),
            ("nFileIndexLow", wintypes.DWORD),
        ]

    class UNICODE_STRING(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.USHORT),
            ("MaximumLength", wintypes.USHORT),
            ("Buffer", ctypes.c_void_p),
        ]

    class OBJECT_ATTRIBUTES(ctypes.Structure):
        _fields_ = [
            ("Length", wintypes.ULONG),
            ("RootDirectory", wintypes.HANDLE),
            ("ObjectName", ctypes.POINTER(UNICODE_STRING)),
            ("Attributes", wintypes.ULONG),
            ("SecurityDescriptor", ctypes.c_void_p),
            ("SecurityQualityOfService", ctypes.c_void_p),
        ]

    class IO_STATUS_BLOCK(ctypes.Structure):
        _fields_ = [
            ("StatusOrPointer", ctypes.c_size_t),
            ("Information", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32
    ntdll = ctypes.windll.ntdll
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    kernel32.GetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(BY_HANDLE_FILE_INFORMATION),
    ]
    kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.SetFileInformationByHandle.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
    kernel32.ReadFile.argtypes = [
        wintypes.HANDLE,
        ctypes.c_void_p,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        ctypes.c_void_p,
    ]
    kernel32.ReadFile.restype = wintypes.BOOL
    ntdll.NtCreateFile.argtypes = [
        ctypes.POINTER(wintypes.HANDLE),
        wintypes.ULONG,
        ctypes.POINTER(OBJECT_ATTRIBUTES),
        ctypes.POINTER(IO_STATUS_BLOCK),
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        wintypes.ULONG,
        ctypes.c_void_p,
        wintypes.ULONG,
    ]
    ntdll.NtCreateFile.restype = ctypes.c_long
    ntdll.NtSetInformationFile.argtypes = [
        wintypes.HANDLE,
        ctypes.POINTER(IO_STATUS_BLOCK),
        ctypes.c_void_p,
        wintypes.ULONG,
        wintypes.ULONG,
    ]
    ntdll.NtSetInformationFile.restype = ctypes.c_long
    _WIN_NT_HELPERS_CACHE = (
        wintypes,
        kernel32,
        ntdll,
        BY_HANDLE_FILE_INFORMATION,
        UNICODE_STRING,
        OBJECT_ATTRIBUTES,
        IO_STATUS_BLOCK,
    )
    return _WIN_NT_HELPERS_CACHE


def _pack_win_file_rename_info(
    dst_dir_handle_val: int, dst_name: str, *, ptr_size: int | None = None
) -> bytearray:
    """Serialize `FILE_RENAME_INFORMATION` (`ReplaceIfExists=0`) at exact Windows ABI offsets
    (inline `FileName` starting at byte 20 on 64-bit, byte 12 on 32-bit, with raw UTF-16LE bytes
    that are never truncated at NUL)."""
    width = ctypes.sizeof(ctypes.c_void_p) if ptr_size is None else int(ptr_size)
    encoded = dst_name.encode("utf-16-le")
    if width == 8:
        name_offset = 20
        min_size = 24
        buf = bytearray(max(min_size, name_offset + len(encoded)))
        struct.pack_into("<B7xQI", buf, 0, 0, int(dst_dir_handle_val), len(encoded))
    elif width == 4:
        name_offset = 12
        min_size = 16
        buf = bytearray(max(min_size, name_offset + len(encoded)))
        struct.pack_into("<B3xII", buf, 0, 0, int(dst_dir_handle_val), len(encoded))
    else:
        raise RuntimeError(f"Unsupported pointer width: {width}")
    buf[name_offset : name_offset + len(encoded)] = encoded
    return buf


def _win_set_delete_on_close(handle) -> None:
    _, kernel32, _, _, _, _, _ = _win_nt_helpers()
    FILE_DISPOSITION_INFO = 4
    flag = ctypes.c_ubyte(1)
    if not kernel32.SetFileInformationByHandle(
        handle, FILE_DISPOSITION_INFO, ctypes.byref(flag), 1
    ):
        raise OSError("Could not mark Windows handle for deletion.")


def _win_file_info(handle, kernel32, info_cls):
    info = info_cls()
    if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
        raise PermissionError("Could not inspect Windows handle identity.")
    return info


def _win_identity_from_info(info) -> dict[str, int]:
    return {
        "volume_serial": int(info.dwVolumeSerialNumber),
        "file_index": (int(info.nFileIndexHigh) << 32) | int(info.nFileIndexLow),
    }


def _win_check_identity(info, expected: dict[str, int], label: str) -> None:
    actual = _win_identity_from_info(info)
    if actual["volume_serial"] != int(expected["volume_serial"]) or actual["file_index"] != int(
        expected["file_index"]
    ):
        raise PermissionError(f"{label} changed after the plugin launch was approved.")


def _win_nt_create_relative(
    parent_handle,
    leaf: str,
    desired_access: int,
    file_attributes: int,
    share_access: int,
    disposition: int,
    create_options: int,
):
    (
        wintypes,
        _kernel32,
        ntdll,
        _info_cls,
        UNICODE_STRING,
        OBJECT_ATTRIBUTES,
        IO_STATUS_BLOCK,
    ) = _win_nt_helpers()
    encoded = leaf.encode("utf-16-le")
    buf = ctypes.create_string_buffer(encoded, len(encoded))
    uname = UNICODE_STRING(len(encoded), len(encoded), ctypes.addressof(buf))
    uname_ptr = ctypes.pointer(uname)
    obj_attr = OBJECT_ATTRIBUTES(
        ctypes.sizeof(OBJECT_ATTRIBUTES),
        parent_handle,
        uname_ptr,
        0x0000_0040,  # OBJ_CASE_INSENSITIVE
        None,
        None,
    )
    io_status = IO_STATUS_BLOCK(0, 0)
    out_handle = wintypes.HANDLE()
    status = ntdll.NtCreateFile(
        ctypes.byref(out_handle),
        desired_access,
        ctypes.byref(obj_attr),
        ctypes.byref(io_status),
        None,
        file_attributes,
        share_access,
        disposition,
        create_options,
        None,
        0,
    )
    return status, out_handle


def _open_verified_windows_dir(
    directory: Path,
    expected: dict[str, int] | None = None,
    label: str = "Output directory",
):
    """Walk `directory` strictly relative to each verified parent handle via `NtCreateFile` and
    return the OPEN `(handle, identity)` for `directory` without closing it."""
    (
        wintypes,
        kernel32,
        _ntdll,
        BY_HANDLE_FILE_INFORMATION,
        _u,
        _o,
        _io,
    ) = _win_nt_helpers()
    FILE_ATTRIBUTE_DIRECTORY = 0x10
    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    FILE_FLAG_BACKUP_SEMANTICS = 0x0200_0000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x0020_0000
    FILE_READ_ATTRIBUTES = 0x0080
    FILE_TRAVERSE = 0x0020
    SYNCHRONIZE = 0x0010_0000
    FILE_SHARE_ALL = 0x7
    FILE_OPEN = 0x1
    FILE_DIRECTORY_FILE = 0x1
    FILE_SYNCHRONOUS_IO_NONALERT = 0x20
    FILE_OPEN_REPARSE_POINT_OPT = 0x0020_0000
    OPEN_EXISTING = 3
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    parts = directory.parts
    if not parts:
        raise PermissionError(f"{label} is empty.")
    handle = kernel32.CreateFileW(
        str(Path(parts[0])),
        FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE,
        FILE_SHARE_ALL,
        None,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
        None,
    )
    if handle is None or handle == INVALID_HANDLE_VALUE:
        raise PermissionError(f"Could not open root of {label}.")
    try:
        info = _win_file_info(handle, kernel32, BY_HANDLE_FILE_INFORMATION)
        if (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 or (
            info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY
        ) == 0:
            raise PermissionError(f"{label} root is a reparse point or not a directory.")
        for part in parts[1:]:
            if part in ("", "."):
                continue
            if part == "..":
                raise PermissionError(f"{label} contains parent traversal.")
            status, child = _win_nt_create_relative(
                handle,
                part,
                FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE,
                FILE_ATTRIBUTE_DIRECTORY,
                FILE_SHARE_ALL,
                FILE_OPEN,
                FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
            )
            if status < 0:
                raise PermissionError(
                    f"Could not open component {part!r} of {label} (NTSTATUS 0x{status & 0xFFFFFFFF:08x})."
                )
            kernel32.CloseHandle(handle)
            handle = child
            info = _win_file_info(handle, kernel32, BY_HANDLE_FILE_INFORMATION)
            if (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 or (
                info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY
            ) == 0:
                raise PermissionError(f"{label} component {part!r} is a link or not a directory.")
        if expected is not None:
            _win_check_identity(info, expected, label)
        return handle, _win_identity_from_info(info)
    except BaseException:
        kernel32.CloseHandle(handle)
        raise


def is_valid_child_name(name: str, *, windows: bool | None = None) -> bool:
    """True when `name` is one plain entry name inside its folder on this OS.

    A path separator, an empty name, "." and ".." are refused everywhere. A backslash is a
    separator only on Windows; on Linux and macOS it is an ordinary character a file name may
    contain (A2-03), so it is refused only there. The Windows-reserved characters stay a
    Windows-only rule: the OS refuses them itself, and elsewhere they are legal."""
    if windows is None:
        windows = sys.platform == "win32"
    if not name or name in (".", "..") or "/" in name or "\x00" in name:
        return False
    if windows and ("\\" in name or any(ch in name for ch in ':*?"<>|')):
        return False
    return True


@contextmanager
def open_verified_source_file(path: str | os.PathLike, expected_identity: dict[str, int]):
    """Context manager yielding a live read-only binary stream over `path` without following
    symlinks/junctions or blocking on a FIFO, after proving its open handle matches
    `expected_identity` and is a plain single-link regular file."""
    source = Path(path)
    name = source.name
    if not is_valid_child_name(name):
        raise PermissionError("Invalid source photo filename.")
    if os.name == "posix":
        parent_fd = _open_verified_posix_dir(source.parent)
        fd: int | None = None
        try:
            flags = (
                os.O_RDONLY
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
                | getattr(os, "O_NONBLOCK", 0)
            )
            fd = os.open(name, flags, dir_fd=parent_fd)
            st = _check_posix_identity(fd, expected_identity, "Source photo")
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise PermissionError("Source photo is not a plain single-link regular file.")
            with os.fdopen(fd, "rb") as handle:
                fd = None
                yield handle
                return
        finally:
            if fd is not None:
                os.close(fd)
            os.close(parent_fd)
    if sys.platform == "win32":
        import msvcrt

        (
            _wintypes,
            kernel32,
            _ntdll,
            BY_HANDLE_FILE_INFORMATION,
            _u,
            _o,
            _io,
        ) = _win_nt_helpers()
        FILE_ATTRIBUTE_DIRECTORY = 0x10
        FILE_ATTRIBUTE_NORMAL = 0x80
        FILE_ATTRIBUTE_REPARSE_POINT = 0x400
        FILE_GENERIC_READ = 0x0012_0089
        FILE_SHARE_ALL = 0x7
        FILE_OPEN = 0x1
        FILE_SYNCHRONOUS_IO_NONALERT = 0x20
        FILE_NON_DIRECTORY_FILE = 0x40
        FILE_OPEN_REPARSE_POINT_OPT = 0x0020_0000
        parent_handle, _ = _open_verified_windows_dir(source.parent, label="Source photo folder")
        file_handle = None
        try:
            status, file_handle = _win_nt_create_relative(
                parent_handle,
                name,
                FILE_GENERIC_READ,
                FILE_ATTRIBUTE_NORMAL,
                FILE_SHARE_ALL,
                FILE_OPEN,
                FILE_NON_DIRECTORY_FILE
                | FILE_OPEN_REPARSE_POINT_OPT
                | FILE_SYNCHRONOUS_IO_NONALERT,
            )
            if status < 0:
                raise PermissionError(
                    f"Could not open source photo relative to handle (NTSTATUS 0x{status & 0xFFFFFFFF:08x})."
                )
            info = _win_file_info(file_handle, kernel32, BY_HANDLE_FILE_INFORMATION)
            if (
                (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                or (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0
                or info.nNumberOfLinks != 1
            ):
                raise PermissionError("Source photo is not a plain single-link regular file.")
            _win_check_identity(info, expected_identity, "Source photo")
            crt_fd = msvcrt.open_osfhandle(int(file_handle.value), os.O_RDONLY | os.O_BINARY)
            file_handle = None
            with os.fdopen(crt_fd, "rb") as handle:
                yield handle
                return
        finally:
            if file_handle is not None:
                kernel32.CloseHandle(file_handle)
            kernel32.CloseHandle(parent_handle)
    with open(source, "rb") as handle:
        yield handle


def open_verified_source_bytes(path: str | os.PathLike, expected_identity: dict[str, int]) -> bytes:
    """Open `path` without following symlinks/junctions, prove its live handle matches
    `expected_identity` and is a plain single-link regular file, and return its exact bytes."""
    with open_verified_source_file(path, expected_identity) as handle:
        return handle.read()


def file_identity_of_open_file(file_obj) -> dict[str, int] | None:
    """Return the stable filesystem identity of an already-open file object without touching any
    pathname on disk."""
    fd = file_obj.fileno()
    if os.name == "posix":
        st = os.fstat(fd)
        return {"dev": int(st.st_dev), "ino": int(st.st_ino)}
    if sys.platform == "win32":
        import msvcrt

        _, kernel32, _, BY_HANDLE_FILE_INFORMATION, _, _, _ = _win_nt_helpers()
        handle = msvcrt.get_osfhandle(fd)
        info = _win_file_info(handle, kernel32, BY_HANDLE_FILE_INFORMATION)
        return _win_identity_from_info(info)
    return None


def delete_open_verified_file(
    directory: str | os.PathLike,
    name: str,
    file_obj,
    *,
    expected_dir_identity: dict[str, int] | None,
    expected_file_identity: dict[str, int] | None,
) -> None:
    """Safely delete a temporary file we still hold open without unlinking a replacement entry."""
    if sys.platform == "win32":
        import msvcrt

        try:
            handle = msvcrt.get_osfhandle(file_obj.fileno())
            _win_set_delete_on_close(handle)
        finally:
            file_obj.close()
        return
    try:
        try:
            expected_file_identity = file_identity_of_open_file(file_obj) or expected_file_identity
        except (OSError, ValueError):
            pass
        unlink_verified_child(
            directory,
            name,
            expected_dir_identity=expected_dir_identity,
            expected_file_identity=expected_file_identity,
        )
    finally:
        file_obj.close()


def unlink_verified_child(
    directory: str | os.PathLike,
    name: str,
    *,
    expected_dir_identity: dict[str, int] | None,
    expected_file_identity: dict[str, int] | None,
) -> None:
    """Unlink direct child `name` inside `directory` ONLY if `directory` still matches
    `expected_dir_identity` and `name` is still a plain single-link regular file matching
    `expected_file_identity`."""
    folder = Path(directory)
    if not is_valid_child_name(name):
        return
    if expected_dir_identity is None:
        try:
            (folder / name).unlink()
        except OSError:
            pass
        return
    if os.name == "posix":
        dir_fd: int | None = None
        try:
            dir_fd = _open_verified_posix_dir(folder)
            _check_posix_identity(dir_fd, expected_dir_identity, "Scratch directory")
            st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                return
            if expected_file_identity is not None and (
                st.st_dev != int(expected_file_identity["dev"])
                or st.st_ino != int(expected_file_identity["ino"])
            ):
                return
            os.unlink(name, dir_fd=dir_fd)
        except OSError:
            pass
        finally:
            if dir_fd is not None:
                os.close(dir_fd)
        return
    if sys.platform == "win32":
        _, kernel32, _, BY_HANDLE_FILE_INFORMATION, _, _, _ = _win_nt_helpers()
        FILE_ATTRIBUTE_DIRECTORY = 0x10
        FILE_ATTRIBUTE_NORMAL = 0x80
        FILE_ATTRIBUTE_REPARSE_POINT = 0x400
        DELETE = 0x0001_0000
        FILE_READ_ATTRIBUTES = 0x0080
        SYNCHRONIZE = 0x0010_0000
        FILE_SHARE_ALL = 0x7
        FILE_OPEN = 0x1
        FILE_SYNCHRONOUS_IO_NONALERT = 0x20
        FILE_NON_DIRECTORY_FILE = 0x40
        FILE_OPEN_REPARSE_POINT_OPT = 0x0020_0000
        dir_handle = None
        file_handle = None
        try:
            dir_handle, _ = _open_verified_windows_dir(
                folder, expected=expected_dir_identity, label="Scratch directory"
            )
            status, file_handle = _win_nt_create_relative(
                dir_handle,
                name,
                DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                FILE_ATTRIBUTE_NORMAL,
                FILE_SHARE_ALL,
                FILE_OPEN,
                FILE_NON_DIRECTORY_FILE
                | FILE_OPEN_REPARSE_POINT_OPT
                | FILE_SYNCHRONOUS_IO_NONALERT,
            )
            if status < 0:
                return
            info = _win_file_info(file_handle, kernel32, BY_HANDLE_FILE_INFORMATION)
            if (
                (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                or (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0
                or info.nNumberOfLinks != 1
            ):
                return
            if expected_file_identity is not None:
                _win_check_identity(info, expected_file_identity, "Temporary file")
            _win_set_delete_on_close(file_handle)
        except OSError:
            pass
        finally:
            if file_handle is not None:
                kernel32.CloseHandle(file_handle)
            if dir_handle is not None:
                kernel32.CloseHandle(dir_handle)


def open_owned_temporary_verified(
    directory: str | os.PathLike,
    phase: str,
    *,
    expected_dir_identity: dict[str, int] | None = None,
    mode: str = "wb",
):
    """Exclusively create a temporary file inside `directory` strictly relative to a verified
    directory handle (checking `expected_dir_identity` when provided), returning `(Path, file_obj)`
    so callers write directly through the open file descriptor without reopening by pathname."""
    folder = Path(directory)
    if expected_dir_identity is None:
        tmp_path = owned_temporary(folder, phase)
        return tmp_path, open(tmp_path, "w+b" if mode == "w+b" else "wb")
    name = f".localsr-{phase}-{secrets.token_hex(8)}.tmp"
    if os.name == "posix":
        dir_fd = _open_verified_posix_dir(folder)
        fd: int | None = None
        try:
            _check_posix_identity(dir_fd, expected_dir_identity, "Scratch directory")
            flags = (
                os.O_RDWR
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            fd = os.open(name, flags, 0o600, dir_fd=dir_fd)
            handle = os.fdopen(fd, mode)
            fd = None
            return folder / name, handle
        finally:
            if fd is not None:
                os.close(fd)
            os.close(dir_fd)
    if sys.platform == "win32":
        import msvcrt

        (
            _wintypes,
            kernel32,
            _ntdll,
            _info_cls,
            _u,
            _o,
            _io,
        ) = _win_nt_helpers()
        FILE_ATTRIBUTE_NORMAL = 0x80
        FILE_GENERIC_READ = 0x0012_0089
        FILE_GENERIC_WRITE = 0x0012_0116
        DELETE = 0x0001_0000
        FILE_SHARE_ALL = 0x7
        FILE_CREATE = 0x2
        FILE_SYNCHRONOUS_IO_NONALERT = 0x20
        FILE_NON_DIRECTORY_FILE = 0x40
        FILE_OPEN_REPARSE_POINT_OPT = 0x0020_0000
        dir_handle, _ = _open_verified_windows_dir(
            folder, expected=expected_dir_identity, label="Scratch directory"
        )
        file_handle = None
        try:
            status, file_handle = _win_nt_create_relative(
                dir_handle,
                name,
                FILE_GENERIC_READ | FILE_GENERIC_WRITE | DELETE,
                FILE_ATTRIBUTE_NORMAL,
                FILE_SHARE_ALL,
                FILE_CREATE,
                FILE_NON_DIRECTORY_FILE
                | FILE_OPEN_REPARSE_POINT_OPT
                | FILE_SYNCHRONOUS_IO_NONALERT,
            )
            if status < 0:
                raise PermissionError(
                    f"Could not create verified temporary file (NTSTATUS 0x{status & 0xFFFFFFFF:08x})."
                )
            crt_fd = msvcrt.open_osfhandle(int(file_handle.value), os.O_RDWR | os.O_BINARY)
            file_handle = None
            return folder / name, os.fdopen(crt_fd, mode)
        finally:
            if file_handle is not None:
                kernel32.CloseHandle(file_handle)
            kernel32.CloseHandle(dir_handle)
    tmp_path = owned_temporary(folder, phase)
    return tmp_path, open(tmp_path, "w+b" if mode == "w+b" else "wb")


def _posix_try_rename_noreplace(
    src_dir_fd: int, src_name: str, dst_dir_fd: int, dst_name: str, destination: Path
) -> bool:
    if sys.platform.startswith("linux"):
        library = ctypes.CDLL(None, use_errno=True)
        ctypes.set_errno(0)
        rc = library.renameat2(
            src_dir_fd, os.fsencode(src_name), dst_dir_fd, os.fsencode(dst_name), 1
        )
        if rc == 0:
            return True
        if ctypes.get_errno() == errno.EEXIST:
            raise OutputExistsError(destination) from None
    elif sys.platform == "darwin":
        library = ctypes.CDLL(None, use_errno=True)
        ctypes.set_errno(0)
        rc = library.renameatx_np(
            src_dir_fd, os.fsencode(src_name), dst_dir_fd, os.fsencode(dst_name), 0x4
        )
        if rc == 0:
            return True
        if ctypes.get_errno() == errno.EEXIST:
            raise OutputExistsError(destination) from None
    return False


def _posix_unlink_if_identity(dir_fd: int, name: str, expected_dev: int, expected_ino: int) -> None:
    try:
        st = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if st.st_dev == expected_dev and st.st_ino == expected_ino:
            os.unlink(name, dir_fd=dir_fd)
    except OSError:
        pass


def _posix_unlink_if_open_file(dir_fd: int, name: str, fd: int) -> None:
    """Remove `name` only while it is still the file open as `fd`. The number is read now:
    FAT32 and exFAT give a file a new number when it first gets data."""
    try:
        st = os.fstat(fd)
    except OSError:
        return
    _posix_unlink_if_identity(dir_fd, name, st.st_dev, st.st_ino)


def _posix_hash_fd(fd: int) -> str:
    hasher = hashlib.sha256()
    os.lseek(fd, 0, os.SEEK_SET)
    while chunk := os.read(fd, 1 << 20):
        hasher.update(chunk)
    os.lseek(fd, 0, os.SEEK_SET)
    return hasher.hexdigest()


def _posix_verify_published_entry(
    dst_dir_fd: int, dst_name: str, expected_dev: int, expected_ino: int
) -> None:
    """Open the published destination entry without following symlinks or blocking on a FIFO and
    prove it is a plain regular file with the exact expected `(dev, ino)`."""
    flags = (
        os.O_RDONLY
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    dst_fd = os.open(dst_name, flags, dir_fd=dst_dir_fd)
    try:
        dst_st = os.fstat(dst_fd)
        if (
            not stat.S_ISREG(dst_st.st_mode)
            or dst_st.st_dev != expected_dev
            or dst_st.st_ino != expected_ino
        ):
            raise PermissionError("Temporary output file was replaced during publication.")
    finally:
        os.close(dst_fd)


def _posix_try_link_open_fd(src_fd: int, dst_dir_fd: int, dst_name: str, destination: Path) -> bool:
    """On Linux, link directly from the verified open descriptor via `/proc/self/fd/<fd>` so no
    staging directory entry name is re-resolved during publication."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        os.link(
            f"/proc/self/fd/{src_fd}",
            dst_name,
            dst_dir_fd=dst_dir_fd,
            follow_symlinks=True,
        )
        return True
    except FileExistsError:
        raise OutputExistsError(destination) from None
    except OSError:
        return False


def _publish_posix_anchored(
    temporary: Path,
    destination: Path,
    expected_dir_identity: dict[str, int],
    expected_scratch_dir_identity: dict[str, int] | None = None,
    expected_staged_file_identity: dict[str, int] | None = None,
) -> str:
    """Publish `temporary` into `destination.parent` using verified `dir_fd` handles only,
    verifying the staging file identity and setting its mode via `fchmod` on the open fd before
    linking/renaming, verifying the published entry on every path, and returning its SHA-256."""
    dst_dir_fd = _open_verified_posix_dir(destination.parent)
    src_dir_fd: int | None = None
    src_fd: int | None = None
    try:
        _check_posix_identity(dst_dir_fd, expected_dir_identity, "Output directory")
        src_dir_fd = _open_verified_posix_dir(temporary.parent)
        if expected_scratch_dir_identity is not None:
            _check_posix_identity(src_dir_fd, expected_scratch_dir_identity, "Scratch directory")

        src_name = temporary.name
        dst_name = destination.name
        if not src_name or not dst_name or "/" in dst_name or dst_name in (".", ".."):
            raise ValueError("Invalid output filename.")

        # Open and pin the staged source file relative to `src_dir_fd` with O_NONBLOCK so a
        # substituted FIFO cannot stall the worker; keeping `src_fd` open guarantees its (dev, ino)
        # cannot be recycled.
        src_flags = (
            os.O_RDONLY
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_CLOEXEC", 0)
            | getattr(os, "O_NONBLOCK", 0)
        )
        src_fd = os.open(src_name, src_flags, dir_fd=src_dir_fd)
        src_st = os.fstat(src_fd)
        if not stat.S_ISREG(src_st.st_mode) or src_st.st_nlink != 1:
            raise PermissionError("Temporary output file is not a plain single-link regular file.")
        if expected_staged_file_identity is not None:
            _check_posix_identity(src_fd, expected_staged_file_identity, "Temporary output file")
        _fchmod_new_file_mode(src_fd)
        digest = _posix_hash_fd(src_fd)

        # Path 1: On Linux, link directly from the verified open `src_fd` without touching `src_name`.
        if _posix_try_link_open_fd(src_fd, dst_dir_fd, dst_name, destination):
            _posix_verify_published_entry(dst_dir_fd, dst_name, src_st.st_dev, src_st.st_ino)
            _posix_unlink_if_identity(src_dir_fd, src_name, src_st.st_dev, src_st.st_ino)
            return digest

        try:
            os.link(src_name, dst_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        except FileExistsError:
            raise OutputExistsError(destination) from None
        except OSError:
            # Fallback 1: handle-relative atomic no-replace rename (`renameat2` / `renameatx_np`),
            # followed by strict identity verification of the published entry.
            if _posix_try_rename_noreplace(src_dir_fd, src_name, dst_dir_fd, dst_name, destination):
                _posix_verify_published_entry(dst_dir_fd, dst_name, src_st.st_dev, src_st.st_ino)
                return digest

            # Fallback 2a (Linux O_TMPFILE cross-device): stage into an unnamed inode inside
            # `dst_dir_fd` so no directory entry can be swapped before publication.
            o_tmpfile = getattr(os, "O_TMPFILE", 0)
            if sys.platform.startswith("linux") and o_tmpfile:
                tmp_fd: int | None = None
                try:
                    tmp_fd = os.open(
                        ".",
                        os.O_WRONLY | o_tmpfile | getattr(os, "O_CLOEXEC", 0),
                        0o600,
                        dir_fd=dst_dir_fd,
                    )
                    tmp_st = os.fstat(tmp_fd)
                    os.lseek(src_fd, 0, os.SEEK_SET)
                    while chunk := os.read(src_fd, 1 << 20):
                        view = memoryview(chunk)
                        while view:
                            written = os.write(tmp_fd, view)
                            view = view[written:]
                    os.fsync(tmp_fd)
                    _fchmod_new_file_mode(tmp_fd)
                    if _posix_try_link_open_fd(tmp_fd, dst_dir_fd, dst_name, destination):
                        _posix_verify_published_entry(
                            dst_dir_fd, dst_name, tmp_st.st_dev, tmp_st.st_ino
                        )
                        _posix_unlink_if_identity(
                            src_dir_fd, src_name, src_st.st_dev, src_st.st_ino
                        )
                        return digest
                except OutputExistsError:
                    raise
                except OSError:
                    pass
                finally:
                    if tmp_fd is not None:
                        os.close(tmp_fd)

            # Fallback 2b (cross-device / EXDEV): stage into a hidden sibling inside `dst_dir_fd`
            # strictly from the already-open verified `src_fd`, then link or no-replace rename
            # inside `dst_dir_fd` and verify the published entry matches `stage_st`.
            stage_name = f".localsr-stage-{secrets.token_hex(8)}.tmp"
            stage_flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            stage_fd = os.open(stage_name, stage_flags, 0o600, dir_fd=dst_dir_fd)
            staged_published = False
            try:
                os.lseek(src_fd, 0, os.SEEK_SET)
                while chunk := os.read(src_fd, 1 << 20):
                    view = memoryview(chunk)
                    while view:
                        written = os.write(stage_fd, view)
                        view = view[written:]
                os.fsync(stage_fd)
                _fchmod_new_file_mode(stage_fd)
                # Read once the data is in: FAT32 and exFAT number a file by its first cluster.
                stage_st = os.fstat(stage_fd)
                if _posix_try_link_open_fd(stage_fd, dst_dir_fd, dst_name, destination):
                    staged_published = True
                else:
                    try:
                        os.link(stage_name, dst_name, src_dir_fd=dst_dir_fd, dst_dir_fd=dst_dir_fd)
                        staged_published = True
                    except FileExistsError:
                        raise OutputExistsError(destination) from None
                    except OSError:
                        if _posix_try_rename_noreplace(
                            dst_dir_fd, stage_name, dst_dir_fd, dst_name, destination
                        ):
                            staged_published = True
                if staged_published:
                    _posix_verify_published_entry(
                        dst_dir_fd, dst_name, stage_st.st_dev, stage_st.st_ino
                    )
            finally:
                try:
                    _posix_unlink_if_open_file(dst_dir_fd, stage_name, stage_fd)
                finally:
                    os.close(stage_fd)
            if staged_published:
                _posix_unlink_if_identity(src_dir_fd, src_name, src_st.st_dev, src_st.st_ino)
                return digest

            # Fallback 2c (filesystem supporting neither link nor RENAME_NOREPLACE inside
            # `dst_dir_fd`): create `dst_name` exclusively and copy strictly from verified `src_fd`,
            # verifying `dst_name` matches our exclusive claim before returning.
            claim_flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            try:
                claim_fd = os.open(dst_name, claim_flags, 0o666, dir_fd=dst_dir_fd)
            except FileExistsError:
                raise OutputExistsError(destination) from None
            try:
                os.lseek(src_fd, 0, os.SEEK_SET)
                while chunk := os.read(src_fd, 1 << 20):
                    view = memoryview(chunk)
                    while view:
                        written = os.write(claim_fd, view)
                        view = view[written:]
                os.fsync(claim_fd)
                claim_st = os.fstat(claim_fd)
                _posix_verify_published_entry(
                    dst_dir_fd, dst_name, claim_st.st_dev, claim_st.st_ino
                )
            except BaseException:
                _posix_unlink_if_open_file(dst_dir_fd, dst_name, claim_fd)
                os.close(claim_fd)
                raise
            os.close(claim_fd)
            _posix_unlink_if_identity(src_dir_fd, src_name, src_st.st_dev, src_st.st_ino)
            return digest

        _posix_verify_published_entry(dst_dir_fd, dst_name, src_st.st_dev, src_st.st_ino)
        _posix_unlink_if_identity(src_dir_fd, src_name, src_st.st_dev, src_st.st_ino)
        return digest
    finally:
        if src_fd is not None:
            os.close(src_fd)
        if src_dir_fd is not None:
            os.close(src_dir_fd)
        os.close(dst_dir_fd)


def _win_hash_handle(handle, kernel32, wintypes) -> str:
    hasher = hashlib.sha256()
    buf_size = 1 << 20
    buf = ctypes.create_string_buffer(buf_size)
    read_bytes = wintypes.DWORD(0)
    while True:
        if not kernel32.ReadFile(handle, buf, buf_size, ctypes.byref(read_bytes), None):
            raise OSError("Could not read staged output handle for SHA-256 verification.")
        if read_bytes.value == 0:
            break
        hasher.update(memoryview(buf)[: read_bytes.value])
    return hasher.hexdigest()


def _publish_windows_anchored(
    temporary: Path,
    destination: Path,
    expected_dir_identity: dict[str, int],
    expected_scratch_dir_identity: dict[str, int] | None = None,
    expected_staged_file_identity: dict[str, int] | None = None,
) -> str:
    """Publish `temporary` into `destination.parent` strictly through OPEN verified Windows
    directory handles via `NtSetInformationFile(FileRenameInformation, ReplaceIfExists=False)`,
    returning the SHA-256 hex digest computed directly from the verified open handle."""
    (
        wintypes,
        kernel32,
        ntdll,
        BY_HANDLE_FILE_INFORMATION,
        _u,
        _o,
        IO_STATUS_BLOCK,
    ) = _win_nt_helpers()
    FILE_ATTRIBUTE_DIRECTORY = 0x10
    FILE_ATTRIBUTE_NORMAL = 0x80
    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    FILE_GENERIC_READ = 0x0012_0089
    DELETE = 0x0001_0000
    SYNCHRONIZE = 0x0010_0000
    FILE_SHARE_ALL = 0x7
    FILE_OPEN = 0x1
    FILE_SYNCHRONOUS_IO_NONALERT = 0x20
    FILE_NON_DIRECTORY_FILE = 0x40
    FILE_OPEN_REPARSE_POINT_OPT = 0x0020_0000
    FILE_RENAME_INFORMATION = 10
    STATUS_OBJECT_NAME_COLLISION = -1073741771

    src_name = temporary.name
    dst_name = destination.name
    if (
        not src_name
        or not dst_name
        or "/" in dst_name
        or "\\" in dst_name
        or dst_name in (".", "..")
    ):
        raise ValueError("Invalid output filename.")

    dst_dir_handle, _ = _open_verified_windows_dir(
        destination.parent, expected=expected_dir_identity, label="Output directory"
    )
    src_dir_handle = None
    src_file_handle = None
    try:
        src_dir_handle, _ = _open_verified_windows_dir(
            temporary.parent,
            expected=expected_scratch_dir_identity,
            label="Scratch directory",
        )
        status, src_file_handle = _win_nt_create_relative(
            src_dir_handle,
            src_name,
            FILE_GENERIC_READ | DELETE | SYNCHRONIZE,
            FILE_ATTRIBUTE_NORMAL,
            FILE_SHARE_ALL,
            FILE_OPEN,
            FILE_NON_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
        )
        if status < 0:
            raise PermissionError(
                f"Could not open temporary file relative to scratch handle (NTSTATUS 0x{status & 0xFFFFFFFF:08x})."
            )
        info = _win_file_info(src_file_handle, kernel32, BY_HANDLE_FILE_INFORMATION)
        if (
            (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
            or (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0
            or info.nNumberOfLinks != 1
        ):
            raise PermissionError("Temporary output file is not a plain single-link regular file.")
        if expected_staged_file_identity is not None:
            _win_check_identity(info, expected_staged_file_identity, "Temporary output file")
        digest = _win_hash_handle(src_file_handle, kernel32, wintypes)

        dst_handle_val = (
            dst_dir_handle.value if hasattr(dst_dir_handle, "value") else int(dst_dir_handle)
        )
        rename_bytes = _pack_win_file_rename_info(dst_handle_val, dst_name)
        rename_buf = (ctypes.c_char * len(rename_bytes)).from_buffer(rename_bytes)
        io_status = IO_STATUS_BLOCK(0, 0)
        rename_status = ntdll.NtSetInformationFile(
            src_file_handle,
            ctypes.byref(io_status),
            ctypes.byref(rename_buf),
            len(rename_bytes),
            FILE_RENAME_INFORMATION,
        )
        if rename_status == STATUS_OBJECT_NAME_COLLISION:
            raise OutputExistsError(destination)
        if rename_status < 0:
            raise OSError(
                f"Handle-anchored Windows output publish failed (NTSTATUS 0x{rename_status & 0xFFFFFFFF:08x})."
            )
        return digest
    finally:
        if src_file_handle is not None:
            kernel32.CloseHandle(src_file_handle)
        if src_dir_handle is not None:
            kernel32.CloseHandle(src_dir_handle)
        kernel32.CloseHandle(dst_dir_handle)


def publish_output(
    temporary: str | os.PathLike,
    destination: str | os.PathLike,
    cancel_event: threading.Event | None = None,
    *,
    expected_dir_identity: dict[str, int] | None = None,
    expected_scratch_dir_identity: dict[str, int] | None = None,
    expected_staged_file_identity: dict[str, int] | None = None,
) -> str | None:
    """Give a finished temporary file its final name, failing if that name is taken.

    When ``expected_dir_identity`` is provided (plugin launch outputs), verifies the
    destination, scratch, and staged file identities without following links, publishes
    strictly through OPEN verified directory handles on both POSIX and Windows, and returns
    the lowercase SHA-256 hex digest computed directly from the verified open handle.
    """
    temporary, destination = Path(temporary), Path(destination)
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled before the output was saved.")
    if expected_dir_identity is not None:
        if os.name == "posix":
            return _publish_posix_anchored(
                temporary,
                destination,
                expected_dir_identity,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
                expected_staged_file_identity=expected_staged_file_identity,
            )
        if sys.platform == "win32":
            return _publish_windows_anchored(
                temporary,
                destination,
                expected_dir_identity,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
                expected_staged_file_identity=expected_staged_file_identity,
            )
    _give_new_file_mode(temporary)
    try:
        os.link(temporary, destination)
    except FileExistsError:
        raise OutputExistsError(destination) from None
    except OSError:
        if not _rename_without_replacing(temporary, destination):
            _claim_then_replace(temporary, destination)
        return None
    # The callers remove the temporary again if this fails.
    try:
        temporary.unlink()
    except OSError:
        pass
    return None


# os.umask is read by setting it; one read at a time, so two never undo each other.
_UMASK_READ = threading.Lock()


def _fchmod_new_file_mode(fd: int) -> None:
    """Apply `0o666 & ~umask` strictly to an already-open verified file descriptor."""
    if os.name != "posix":
        return
    with _UMASK_READ:
        umask = os.umask(0o077)
        os.umask(umask)
    try:
        os.fchmod(fd, 0o666 & ~umask)
    except OSError:
        pass


def _give_new_file_mode(temporary: Path) -> None:
    """On POSIX, give ``temporary`` (``owned_temporary`` makes it 0600) the mode a newly
    created file gets: 0666 less the process umask. A file system without POSIX modes
    (exFAT, some network shares) keeps the mode it reports; Windows is left as it is."""
    if os.name != "posix":
        return
    with _UMASK_READ:
        # For this moment a file another thread creates is private, never more open.
        umask = os.umask(0o077)
        os.umask(umask)
    try:
        os.chmod(temporary, 0o666 & ~umask)
    except OSError:
        pass


# "Not supported here" answers of the no-replace rename calls; anything else is a real error.
_UNSUPPORTED = {
    code
    for code in (
        getattr(errno, name, None) for name in ("ENOSYS", "EINVAL", "ENOTSUP", "EOPNOTSUPP")
    )
    if code is not None
}


def _rename_without_replacing(temporary: Path, destination: Path) -> bool:
    """Step 2. False when this system or file system cannot do it."""
    try:
        return _native_rename_noreplace(temporary, destination)
    except FileExistsError:
        raise OutputExistsError(destination) from None
    except OSError as error:
        if error.errno in _UNSUPPORTED:
            return False
        raise


def _native_rename_noreplace(temporary: Path, destination: Path) -> bool:
    """Rename without replacement; return False when the native call is unavailable."""
    if sys.platform == "win32":
        os.rename(temporary, destination)  # Windows refuses an existing destination.
        return True
    if sys.platform != "darwin" and not sys.platform.startswith("linux"):
        return False
    try:
        library = ctypes.CDLL(None, use_errno=True)
        old, new = os.fsencode(temporary), os.fsencode(destination)
        if sys.platform == "darwin":
            call, arguments = library.renamex_np, (old, new, 0x4)  # RENAME_EXCL
        elif sys.platform.startswith("linux"):
            # AT_FDCWD is -100; RENAME_NOREPLACE is 1.
            call, arguments = library.renameat2, (-100, old, -100, new, 1)
        else:
            return False
    except (AttributeError, OSError):
        return False
    ctypes.set_errno(0)
    if call(*arguments) == 0:
        return True
    code = ctypes.get_errno()
    if code == errno.EEXIST:
        raise FileExistsError(code, os.strerror(code))
    raise OSError(code, os.strerror(code))


def _claim_then_replace(temporary: Path, destination: Path) -> None:
    """Step 3: an empty file this call created holds the name until the result replaces it."""
    try:
        claim = open(destination, "xb")
    except FileExistsError:
        raise OutputExistsError(destination) from None
    with claim:
        made = os.fstat(claim.fileno())
    try:
        os.replace(temporary, destination)
    except BaseException:
        # Remove the placeholder only while it is still the empty file created above.
        try:
            now = os.stat(destination)
            if (now.st_ino, now.st_dev) == (made.st_ino, made.st_dev) and now.st_size == 0:
                destination.unlink()
        except OSError:
            pass
        raise


def owned_temporary(directory: str | os.PathLike, phase: str) -> Path:
    """Create an empty, hidden temporary file that LocalSR owns, next to the output.

    The name is short and never contains the destination's name, so an output name the
    file system accepts is not made unusable by the temporary beside it. The same
    directory keeps the final publication on one volume.
    """
    descriptor, name = tempfile.mkstemp(prefix=f".localsr-{phase}-", suffix=".tmp", dir=directory)
    os.close(descriptor)
    return Path(name)


# What most file systems allow for one name when the folder does not say otherwise.
DEFAULT_NAME_LIMIT = 255


def output_name_length(name: str) -> int:
    """The length the file system counts: UTF-16 units on APFS and NTFS, bytes on Linux."""
    if sys.platform in ("darwin", "win32"):
        return len(name.encode("utf-16-le")) // 2
    return len(os.fsencode(name))


def output_name_limit(directory: str | os.PathLike) -> int:
    """The longest file name ``directory`` can hold; the usual 255 where it cannot be asked."""
    try:
        return int(os.pathconf(directory, "PC_NAME_MAX"))
    except (AttributeError, ValueError, OSError):
        return DEFAULT_NAME_LIMIT


def fit_stem_bytes(stem: str, limit: int) -> str:
    """``stem`` cut to at most ``limit`` UTF-8 bytes, without splitting a character."""
    if limit <= 0:
        return ""
    encoded = stem.encode("utf-8")
    if len(encoded) <= limit:
        return stem
    end = limit
    while end > 0 and (encoded[end] & 0xC0) == 0x80:
        end -= 1
    return encoded[:end].decode("utf-8")


def _fit_stem_utf16_units(stem: str, limit: int) -> str:
    """``stem`` cut to at most ``limit`` UTF-16 code units, without splitting a character."""
    if limit <= 0:
        return ""
    units = 0
    for index, ch in enumerate(stem):
        units += 2 if ord(ch) > 0xFFFF else 1
        if units > limit:
            return stem[:index]
    return stem


def _fit_stem_nfd_utf16_units(stem: str, limit: int) -> str:
    """``stem`` cut so its NFD UTF-16 decomposition uses at most ``limit`` units (for HFS+)."""
    if limit <= 0:
        return ""
    units = 0
    for index, ch in enumerate(stem):
        decomposed = unicodedata.normalize("NFD", ch)
        units += len(decomposed.encode("utf-16-le")) // 2
        if units > limit:
            return stem[:index]
    return stem


def fit_output_stem(directory: str | os.PathLike, stem: str, ending: str) -> str:
    """Shorten ``stem`` so ``f"{stem}{ending}"`` fits the filesystem name (and Windows path) limit.

    Counts UTF-8 bytes and HFS+ NFD UTF-16 units so the result fits ext4, APFS, HFS+, NTFS and
    exFAT alike without splitting a character.
    """
    byte_limit = min(DEFAULT_NAME_LIMIT, output_name_limit(directory))
    trimmed = fit_stem_bytes(stem, max(0, byte_limit - len(ending.encode("utf-8"))))
    nfd_ending_units = len(unicodedata.normalize("NFD", ending).encode("utf-16-le")) // 2
    trimmed = _fit_stem_nfd_utf16_units(trimmed, max(0, byte_limit - nfd_ending_units))
    if sys.platform == "win32":
        folder_text = os.path.abspath(directory)
        if not folder_text.startswith("\\\\?\\"):
            folder = str(PureWindowsPath(folder_text)).rstrip("\\")
            room = (
                windows_path_limit()
                - 1
                - (len(folder.encode("utf-16-le")) // 2 + 1)
                - (len(ending.encode("utf-16-le")) // 2)
            )
            trimmed = _fit_stem_utf16_units(trimmed, max(0, room))
    return trimmed


# Windows counts the whole path, with its terminating NUL, against this unless long paths work.
WINDOWS_PATH_LIMIT = 260
WINDOWS_LONG_PATH_LIMIT = 32767
# The longest hidden temporary name ``owned_temporary`` makes: ".localsr-" + phase + "-" + 8 + ".tmp".
LONGEST_TEMPORARY_NAME = 40


def windows_path_limit() -> int:
    """The path length (with NUL) Windows accepts for this process.

    The larger limit needs the registry switch and a long-path-aware process; if either
    cannot be established, the classic 260 applies.
    """
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\FileSystem"
        ) as key:
            enabled = winreg.QueryValueEx(key, "LongPathsEnabled")[0] == 1
        if enabled and ctypes.windll.ntdll.RtlAreLongPathsEnabled():
            return WINDOWS_LONG_PATH_LIMIT
    except (ImportError, OSError, AttributeError):
        pass
    return WINDOWS_PATH_LIMIT


def require_output_path_fits(path: str, platform: str, limit: int) -> None:
    """Refuse a destination, or the temporary beside it, whose full path Windows cannot open.

    ``limit`` counts UTF-16 units including the terminating NUL. Other platforms are
    limited by the name only, which ``require_output_name`` checks.
    """
    if platform != "win32" or path.startswith("\\\\?\\"):
        return
    folder = str(PureWindowsPath(path).parent).rstrip("\\")
    longest = max(
        len(path.encode("utf-16-le")) // 2,
        len(folder.encode("utf-16-le")) // 2 + 1 + LONGEST_TEMPORARY_NAME,
    )
    if longest + 1 > limit:
        shown = path if len(path) <= 60 else path[:28] + "..." + path[-29:]
        raise ValueError(
            f'The output path "{shown}" is too long for Windows, which allows '
            f"{limit - 1} characters for a full path (and the temporary file beside the "
            "result needs room too). Choose a shorter folder or file name."
        )


def require_output_name(path: str | os.PathLike) -> None:
    """Refuse an output name the file system cannot hold, before any work is done."""
    name = Path(path).name
    length, limit = output_name_length(name), output_name_limit(Path(path).parent)
    if length > limit:
        shown = name if len(name) <= 40 else name[:37] + "..."
        raise ValueError(
            f'The output file name "{shown}" is {length} characters long, but this folder '
            f"allows at most {limit}. Shorten the name and try again."
        )
    if sys.platform == "win32":
        require_output_path_fits(os.path.abspath(path), sys.platform, windows_path_limit())
        return
    try:
        os.lstat(path)
    except FileNotFoundError:
        pass
    except OSError as error:
        if error.errno == errno.ENAMETOOLONG:
            shown = name if len(name) <= 40 else name[:37] + "..."
            raise ValueError(
                f'The output file name "{shown}" is too long for this folder '
                f"(at most {limit} characters). Shorten the name and try again."
            ) from None


def save_status_message(width: int, height: int, output_format: str) -> str:
    """The status line shown while a finished picture is written, for every kind of job."""
    megapixels = width * height / 1_000_000
    # A large result takes long to write; the old model message would read as still running.
    size = f"{megapixels:.1f}" if megapixels < 10 else f"{megapixels:.0f}"
    return (
        f"Writing a {width:,} \N{MULTIPLICATION SIGN} {height:,} "
        f"{str(output_format).upper()} ({size} MP)."
    )
