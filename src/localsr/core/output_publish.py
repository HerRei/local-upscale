"""Publish a finished output without ever replacing a file that is already there."""

from __future__ import annotations

import contextlib
import ctypes
import errno
import os
import secrets
import shutil
import stat
import sys
import tempfile
import threading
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


def _win_nt_helpers():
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
    return (
        wintypes,
        kernel32,
        ntdll,
        BY_HANDLE_FILE_INFORMATION,
        UNICODE_STRING,
        OBJECT_ATTRIBUTES,
        IO_STATUS_BLOCK,
    )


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
    obj_attr = OBJECT_ATTRIBUTES(
        ctypes.sizeof(OBJECT_ATTRIBUTES),
        parent_handle,
        ctypes.byref(uname),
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


def open_verified_source_bytes(path: str | os.PathLike, expected_identity: dict[str, int]) -> bytes:
    """Open `path` without following symlinks/junctions, prove its live handle matches
    `expected_identity` and is a plain single-link regular file, and return its exact bytes."""
    source = Path(path)
    name = source.name
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise PermissionError("Invalid source photo filename.")
    if os.name == "posix":
        parent_fd = _open_verified_posix_dir(source.parent)
        fd: int | None = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(name, flags, dir_fd=parent_fd)
            st = _check_posix_identity(fd, expected_identity, "Source photo")
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise PermissionError("Source photo is not a plain single-link regular file.")
            with os.fdopen(fd, "rb") as handle:
                fd = None
                return handle.read()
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
                return handle.read()
        finally:
            if file_handle is not None:
                kernel32.CloseHandle(file_handle)
            kernel32.CloseHandle(parent_handle)
    return source.read_bytes()


def verify_source_file_identity(path: str | os.PathLike, expected_identity: dict[str, int]) -> None:
    """Verify `path` without following symlinks/junctions still matches `expected_identity`."""
    source = Path(path)
    name = source.name
    if not name or "/" in name or "\\" in name or name in (".", ".."):
        raise PermissionError("Invalid source photo filename.")
    if os.name == "posix":
        parent_fd = _open_verified_posix_dir(source.parent)
        fd: int | None = None
        try:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            fd = os.open(name, flags, dir_fd=parent_fd)
            st = _check_posix_identity(fd, expected_identity, "Source photo")
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise PermissionError("Source photo is not a plain single-link regular file.")
        finally:
            if fd is not None:
                os.close(fd)
            os.close(parent_fd)
        return
    if sys.platform == "win32":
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
        FILE_READ_ATTRIBUTES = 0x0080
        SYNCHRONIZE = 0x0010_0000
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
                FILE_READ_ATTRIBUTES | SYNCHRONIZE,
                FILE_ATTRIBUTE_NORMAL,
                FILE_SHARE_ALL,
                FILE_OPEN,
                FILE_NON_DIRECTORY_FILE
                | FILE_OPEN_REPARSE_POINT_OPT
                | FILE_SYNCHRONOUS_IO_NONALERT,
            )
            if status < 0:
                raise PermissionError(
                    f"Could not inspect source photo relative to handle (NTSTATUS 0x{status & 0xFFFFFFFF:08x})."
                )
            info = _win_file_info(file_handle, kernel32, BY_HANDLE_FILE_INFORMATION)
            if (
                (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0
                or (info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY) != 0
                or info.nNumberOfLinks != 1
            ):
                raise PermissionError("Source photo is not a plain single-link regular file.")
            _win_check_identity(info, expected_identity, "Source photo")
        finally:
            if file_handle is not None:
                kernel32.CloseHandle(file_handle)
            kernel32.CloseHandle(parent_handle)


def open_owned_temporary_verified(
    directory: str | os.PathLike,
    phase: str,
    *,
    expected_dir_identity: dict[str, int] | None = None,
):
    """Exclusively create a temporary file inside `directory` strictly relative to a verified
    directory handle (checking `expected_dir_identity` when provided), returning `(Path, file_obj)`
    so callers write directly through the open file descriptor without reopening by pathname."""
    folder = Path(directory)
    if expected_dir_identity is None:
        tmp_path = owned_temporary(folder, phase)
        return tmp_path, open(tmp_path, "wb")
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
            handle = os.fdopen(fd, "wb")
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
                FILE_GENERIC_READ | FILE_GENERIC_WRITE,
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
            return folder / name, os.fdopen(crt_fd, "wb")
        finally:
            if file_handle is not None:
                kernel32.CloseHandle(file_handle)
            kernel32.CloseHandle(dir_handle)
    tmp_path = owned_temporary(folder, phase)
    return tmp_path, open(tmp_path, "wb")


@contextlib.contextmanager
def verified_temp_subdir(
    directory: str | os.PathLike,
    prefix: str,
    *,
    expected_dir_identity: dict[str, int] | None = None,
):
    """Create a private working subdirectory inside `directory`, verifying `expected_dir_identity`
    and creating relative to the verified parent directory handle when provided. Yields
    `(work_path, work_dir_identity)` and removes the subdir without following links on exit."""
    folder = Path(directory)
    if expected_dir_identity is None:
        with tempfile.TemporaryDirectory(prefix=prefix, dir=folder) as work:
            yield Path(work), None
        return
    name = f"{prefix}{secrets.token_hex(8)}"
    if os.name == "posix":
        parent_fd = _open_verified_posix_dir(folder)
        work_fd: int | None = None
        try:
            _check_posix_identity(parent_fd, expected_dir_identity, "Scratch directory")
            os.mkdir(name, 0o700, dir_fd=parent_fd)
            dir_flags = (
                os.O_RDONLY
                | getattr(os, "O_DIRECTORY", 0)
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            work_fd = os.open(name, dir_flags, dir_fd=parent_fd)
            st = os.fstat(work_fd)
            work_id = {"dev": int(st.st_dev), "ino": int(st.st_ino)}
            work_path = folder / name
            try:
                yield work_path, work_id
            finally:
                _posix_empty_dir_fd(work_fd)
                try:
                    os.rmdir(name, dir_fd=parent_fd)
                except OSError:
                    pass
        finally:
            if work_fd is not None:
                os.close(work_fd)
            os.close(parent_fd)
        return
    if sys.platform == "win32":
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
        FILE_READ_ATTRIBUTES = 0x0080
        FILE_TRAVERSE = 0x0020
        SYNCHRONIZE = 0x0010_0000
        FILE_SHARE_ALL = 0x7
        FILE_CREATE = 0x2
        FILE_DIRECTORY_FILE = 0x1
        FILE_SYNCHRONOUS_IO_NONALERT = 0x20
        FILE_OPEN_REPARSE_POINT_OPT = 0x0020_0000
        parent_handle, _ = _open_verified_windows_dir(
            folder, expected=expected_dir_identity, label="Scratch directory"
        )
        work_handle = None
        try:
            status, work_handle = _win_nt_create_relative(
                parent_handle,
                name,
                FILE_READ_ATTRIBUTES | FILE_TRAVERSE | SYNCHRONIZE,
                FILE_ATTRIBUTE_DIRECTORY,
                FILE_SHARE_ALL,
                FILE_CREATE,
                FILE_DIRECTORY_FILE | FILE_OPEN_REPARSE_POINT_OPT | FILE_SYNCHRONOUS_IO_NONALERT,
            )
            if status < 0:
                raise PermissionError(
                    f"Could not create verified work directory (NTSTATUS 0x{status & 0xFFFFFFFF:08x})."
                )
            info = _win_file_info(work_handle, kernel32, BY_HANDLE_FILE_INFORMATION)
            work_id = _win_identity_from_info(info)
            work_path = folder / name
            try:
                yield work_path, work_id
            finally:
                kernel32.CloseHandle(work_handle)
                work_handle = None
                try:
                    # Verify identity before removing the work directory on Windows.
                    check_h, _ = _open_verified_windows_dir(
                        work_path, expected=work_id, label="Edit work directory"
                    )
                    kernel32.CloseHandle(check_h)
                    shutil.rmtree(work_path, ignore_errors=True)
                except OSError:
                    pass
        finally:
            if work_handle is not None:
                kernel32.CloseHandle(work_handle)
            kernel32.CloseHandle(parent_handle)
        return
    with tempfile.TemporaryDirectory(prefix=prefix, dir=folder) as work:
        yield Path(work), None


def _posix_empty_dir_fd(dir_fd: int) -> None:
    try:
        entries = os.listdir(dir_fd)
    except OSError:
        return
    dir_flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_CLOEXEC", 0)
    )
    for entry in entries:
        try:
            st = os.stat(entry, dir_fd=dir_fd, follow_symlinks=False)
            if stat.S_ISDIR(st.st_mode):
                sub_fd = os.open(entry, dir_flags, dir_fd=dir_fd)
                try:
                    _posix_empty_dir_fd(sub_fd)
                finally:
                    os.close(sub_fd)
                os.rmdir(entry, dir_fd=dir_fd)
            else:
                os.unlink(entry, dir_fd=dir_fd)
        except OSError:
            pass


def _publish_posix_anchored(
    temporary: Path,
    destination: Path,
    expected_dir_identity: dict[str, int],
    expected_scratch_dir_identity: dict[str, int] | None = None,
) -> None:
    """Publish `temporary` into `destination.parent` using verified `dir_fd` handles only,
    never replacing an existing or racing entry at `destination.name`."""
    dst_dir_fd = _open_verified_posix_dir(destination.parent)
    src_dir_fd: int | None = None
    try:
        _check_posix_identity(dst_dir_fd, expected_dir_identity, "Output directory")
        src_dir_fd = _open_verified_posix_dir(temporary.parent)
        if expected_scratch_dir_identity is not None:
            _check_posix_identity(src_dir_fd, expected_scratch_dir_identity, "Scratch directory")

        src_name = temporary.name
        dst_name = destination.name
        if not src_name or not dst_name or "/" in dst_name or dst_name in (".", ".."):
            raise ValueError("Invalid output filename.")
        try:
            os.link(src_name, dst_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        except FileExistsError:
            raise OutputExistsError(destination) from None
        except OSError:
            # Fallback 1 for filesystems without hard links (e.g. exFAT): handle-relative
            # atomic no-replace rename (`renameat2` on Linux, `renameatx_np` on macOS).
            if sys.platform.startswith("linux"):
                library = ctypes.CDLL(None, use_errno=True)
                ctypes.set_errno(0)
                rc = library.renameat2(
                    src_dir_fd, os.fsencode(src_name), dst_dir_fd, os.fsencode(dst_name), 1
                )
                if rc == 0:
                    return
                code = ctypes.get_errno()
                if code == errno.EEXIST:
                    raise OutputExistsError(destination) from None
            elif sys.platform == "darwin":
                library = ctypes.CDLL(None, use_errno=True)
                ctypes.set_errno(0)
                rc = library.renameatx_np(
                    src_dir_fd, os.fsencode(src_name), dst_dir_fd, os.fsencode(dst_name), 0x4
                )
                if rc == 0:
                    return
                code = ctypes.get_errno()
                if code == errno.EEXIST:
                    raise OutputExistsError(destination) from None
            # Fallback 2: create `dst_name` exclusively (`O_CREAT|O_EXCL|O_NOFOLLOW`) inside
            # `dst_dir_fd` and stream bytes directly into the exclusive descriptor — NEVER calling
            # `os.replace`, so a racing file at `dst_name` can never be overwritten.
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
            src_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
            try:
                src_fd = os.open(src_name, src_flags, dir_fd=src_dir_fd)
                with os.fdopen(src_fd, "rb") as src_f, os.fdopen(claim_fd, "wb") as dst_f:
                    claim_fd = -1
                    shutil.copyfileobj(src_f, dst_f, length=1 << 20)
                    dst_f.flush()
                    os.fsync(dst_f.fileno())
            except BaseException:
                if claim_fd >= 0:
                    os.close(claim_fd)
                try:
                    os.unlink(dst_name, dir_fd=dst_dir_fd)
                except OSError:
                    pass
                raise
            try:
                os.unlink(src_name, dir_fd=src_dir_fd)
            except OSError:
                pass
            return
        try:
            os.unlink(src_name, dir_fd=src_dir_fd)
        except OSError:
            pass
    finally:
        if src_dir_fd is not None:
            os.close(src_dir_fd)
        os.close(dst_dir_fd)


def _publish_windows_anchored(
    temporary: Path,
    destination: Path,
    expected_dir_identity: dict[str, int],
    expected_scratch_dir_identity: dict[str, int] | None = None,
) -> None:
    """Publish `temporary` into `destination.parent` strictly through OPEN verified Windows
    directory handles via `NtSetInformationFile(FileRenameInformation, ReplaceIfExists=False)`."""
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
    DELETE = 0x0001_0000
    FILE_READ_ATTRIBUTES = 0x0080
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
            DELETE | FILE_READ_ATTRIBUTES | SYNCHRONIZE,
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

        encoded_name = dst_name.encode("utf-16-le")

        class FILE_RENAME_INFO(ctypes.Structure):
            _fields_ = [
                ("ReplaceIfExists", wintypes.BOOLEAN),
                ("RootDirectory", wintypes.HANDLE),
                ("FileNameLength", wintypes.ULONG),
                ("FileName", ctypes.c_char * len(encoded_name)),
            ]

        rename_info = FILE_RENAME_INFO()
        rename_info.ReplaceIfExists = False
        rename_info.RootDirectory = dst_dir_handle
        rename_info.FileNameLength = len(encoded_name)
        rename_info.FileName = encoded_name
        io_status = IO_STATUS_BLOCK(0, 0)
        rename_status = ntdll.NtSetInformationFile(
            src_file_handle,
            ctypes.byref(io_status),
            ctypes.byref(rename_info),
            ctypes.sizeof(rename_info),
            FILE_RENAME_INFORMATION,
        )
        if rename_status == STATUS_OBJECT_NAME_COLLISION:
            raise OutputExistsError(destination)
        if rename_status < 0:
            raise OSError(
                f"Handle-anchored Windows output publish failed (NTSTATUS 0x{rename_status & 0xFFFFFFFF:08x})."
            )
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
) -> None:
    """Give a finished temporary file its final name, failing if that name is taken.

    When ``expected_dir_identity`` is provided (plugin launch outputs), verifies the
    destination (and optional scratch) folders component-by-component without following links
    against those identities and publishes strictly through OPEN verified directory handles on
    both POSIX and Windows so an ancestor swap cannot redirect or overwrite anything.
    """
    temporary, destination = Path(temporary), Path(destination)
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled before the output was saved.")
    _give_new_file_mode(temporary)
    if expected_dir_identity is not None:
        if os.name == "posix":
            _publish_posix_anchored(
                temporary,
                destination,
                expected_dir_identity,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
            )
            return
        if sys.platform == "win32":
            _publish_windows_anchored(
                temporary,
                destination,
                expected_dir_identity,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
            )
            return
    try:
        os.link(temporary, destination)
    except FileExistsError:
        raise OutputExistsError(destination) from None
    except OSError:
        if not _rename_without_replacing(temporary, destination):
            _claim_then_replace(temporary, destination)
        return
    # The callers remove the temporary again if this fails.
    try:
        temporary.unlink()
    except OSError:
        pass


# os.umask is read by setting it; one read at a time, so two never undo each other.
_UMASK_READ = threading.Lock()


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
