"""Publish a finished output without ever replacing a file that is already there."""

from __future__ import annotations

import ctypes
import errno
import os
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


def _verify_windows_dir_identity(directory: Path, expected: dict[str, int]) -> None:
    """Verify every existing ancestor and `directory` itself is a non-reparse directory matching
    the expected `(volume_serial, file_index)` identity captured at launch start."""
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

    FILE_ATTRIBUTE_DIRECTORY = 0x10
    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
    FILE_FLAG_OPEN_REPARSE_POINT = 0x00200000
    OPEN_EXISTING = 3
    FILE_SHARE_ALL = 0x7
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    kernel32 = ctypes.windll.kernel32
    kernel32.CreateFileW.restype = ctypes.c_void_p

    parts = directory.parts
    if not parts:
        raise PermissionError("Destination folder is empty.")
    cur = Path(parts[0])
    last_info: BY_HANDLE_FILE_INFORMATION | None = None
    for idx, part in enumerate(parts):
        if idx > 0:
            if part == "..":
                raise PermissionError("Destination folder contains parent traversal.")
            cur = cur / part
        handle = kernel32.CreateFileW(
            str(cur),
            0,
            FILE_SHARE_ALL,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OPEN_REPARSE_POINT,
            None,
        )
        if handle is None or handle == INVALID_HANDLE_VALUE:
            raise PermissionError(f"Could not verify output directory {cur}.")
        try:
            info = BY_HANDLE_FILE_INFORMATION()
            if not kernel32.GetFileInformationByHandle(handle, ctypes.byref(info)):
                raise PermissionError(f"Could not inspect output directory {cur}.")
            if (info.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) != 0 or (
                info.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY
            ) == 0:
                raise PermissionError(
                    f"Output directory component {cur} is a link or not a directory."
                )
            last_info = info
        finally:
            kernel32.CloseHandle(handle)

    assert last_info is not None
    actual_vol = int(last_info.dwVolumeSerialNumber)
    actual_idx = (int(last_info.nFileIndexHigh) << 32) | int(last_info.nFileIndexLow)
    if actual_vol != int(expected["volume_serial"]) or actual_idx != int(expected["file_index"]):
        raise PermissionError("Output directory changed after the plugin launch was approved.")


def _publish_posix_anchored(
    temporary: Path,
    destination: Path,
    expected_dir_identity: dict[str, int],
) -> None:
    """Publish `temporary` into `destination.parent` using verified `dir_fd` handles only."""
    dst_dir_fd = _open_verified_posix_dir(destination.parent)
    src_dir_fd: int | None = None
    try:
        dst_stat = os.fstat(dst_dir_fd)
        if dst_stat.st_dev != int(expected_dir_identity["dev"]) or dst_stat.st_ino != int(
            expected_dir_identity["ino"]
        ):
            raise PermissionError("Output directory changed after the plugin launch was approved.")

        src_dir_fd = _open_verified_posix_dir(temporary.parent)
        src_name = temporary.name
        dst_name = destination.name
        if not src_name or not dst_name or "/" in dst_name or dst_name in (".", ".."):
            raise ValueError("Invalid output filename.")
        try:
            os.link(src_name, dst_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
        except FileExistsError:
            raise OutputExistsError(destination) from None
        except OSError:
            # Fallback for filesystems without hard links (e.g. exFAT): use renameat2 on Linux,
            # or exclusive O_CREAT|O_EXCL claim on dst_dir_fd + os.replace via dir_fd verification.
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
            # Claim exclusively inside dst_dir_fd, then re-verify live parent before replace.
            claim_flags = (
                os.O_WRONLY
                | os.O_CREAT
                | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_CLOEXEC", 0)
            )
            try:
                claim_fd = os.open(dst_name, claim_flags, 0o600, dir_fd=dst_dir_fd)
            except FileExistsError:
                raise OutputExistsError(destination) from None
            try:
                made = os.fstat(claim_fd)
            finally:
                os.close(claim_fd)
            try:
                os.replace(src_name, dst_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            except BaseException:
                try:
                    now = os.stat(dst_name, dir_fd=dst_dir_fd, follow_symlinks=False)
                    if (now.st_ino, now.st_dev) == (made.st_ino, made.st_dev) and now.st_size == 0:
                        os.unlink(dst_name, dir_fd=dst_dir_fd)
                except OSError:
                    pass
                raise
            return
        try:
            os.unlink(src_name, dir_fd=src_dir_fd)
        except OSError:
            pass
    finally:
        if src_dir_fd is not None:
            os.close(src_dir_fd)
        os.close(dst_dir_fd)


def publish_output(
    temporary: str | os.PathLike,
    destination: str | os.PathLike,
    cancel_event: threading.Event | None = None,
    *,
    expected_dir_identity: dict[str, int] | None = None,
) -> None:
    """Give a finished temporary file its final name, failing if that name is taken.

    When ``expected_dir_identity`` is provided (plugin launch outputs), verifies the
    destination folder component-by-component without following links against that identity and
    publishes through verified directory handles on POSIX so an ancestor swap cannot redirect
    the result.
    """
    temporary, destination = Path(temporary), Path(destination)
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Cancelled before the output was saved.")
    _give_new_file_mode(temporary)
    if expected_dir_identity is not None:
        if os.name == "posix":
            _publish_posix_anchored(temporary, destination, expected_dir_identity)
            return
        if sys.platform == "win32":
            _verify_windows_dir_identity(destination.parent, expected_dir_identity)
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
