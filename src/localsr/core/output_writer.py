from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import warnings
from pathlib import Path, PurePath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

    import numpy as np


def default_work_directory() -> Path:
    override = os.environ.get("LOCALSR_WORK_DIR")
    if override:
        return Path(override).expanduser()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "LocalSR" / "work"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "LocalSR" / "work"
    base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache"))
    return base / "LocalSR" / "work"


# The host's scratch folder for one job, directly in the output's folder (cancellation.rs).
HOST_SCRATCH_PREFIX = ".localsr-job-"


def is_unsafe_work_directory(resolved: PurePath) -> bool:
    """Whether ``resolved`` is too close to a root to clean: the root itself, or a folder
    directly in it. The host's own scratch folder is the one exception, so a photo saved to
    ``E:\\`` (scratch ``E:\\.localsr-job-<id>``) can run."""
    if resolved == type(resolved)(resolved.anchor):
        return True
    return len(resolved.parts) < 3 and not resolved.name.startswith(HOST_SCRATCH_PREFIX)


def cleanup_stale_work_files(
    directory: str | os.PathLike | None = None, max_age_hours: int = 48
) -> int:
    """Remove only expired LocalSR-owned memmaps, Reflections tile folders
    (dereflect.run_tiles), and benchmark sweep folders a crashed engine left,
    from the exact work directory."""
    root = Path(directory) if directory is not None else default_work_directory()
    try:
        root.mkdir(parents=True, exist_ok=True)
        resolved = root.resolve(strict=True)
    except OSError:
        return 0
    if is_unsafe_work_directory(resolved):
        raise ValueError("refusing to clean an unsafe LocalSR work directory")
    cutoff = time.time() - max(1, max_age_hours) * 3600
    removed = 0
    for candidate in resolved.glob("localsr-output-*.dat"):
        try:
            if candidate.is_file() and candidate.stat().st_mtime < cutoff:
                candidate.unlink()
                removed += 1
        except OSError:
            continue
    for pattern in ("localsr-dereflect-*", "localsr-sweep-*"):
        for candidate in resolved.glob(pattern):
            try:
                # A link is never followed: only a real folder LocalSR made is removed.
                if (
                    candidate.is_symlink()
                    or not candidate.is_dir()
                    or candidate.lstat().st_mtime >= cutoff
                ):
                    continue
                shutil.rmtree(candidate)
                removed += 1
            except OSError:
                continue
    return removed


class OutputWriter:
    def __init__(
        self,
        shape: tuple[int, int, int],
        dtype=None,
        temporary_directory: str | os.PathLike | None = None,
        *,
        expected_dir_identity: dict[str, int] | None = None,
    ):
        """
        shape is (C, H, W).
        Creates a temporary memmap. When ``expected_dir_identity`` is provided, verifies the
        scratch directory handle before creating the backing file exclusively relative to that
        handle and maps the already-open file descriptor directly without reopening by pathname.
        """
        import numpy as np

        self.shape = shape
        self.dtype = np.uint8 if dtype is None else dtype
        self.mmap = None
        self._dir: Path | None = None
        self._dir_identity = expected_dir_identity
        self._file_identity: dict[str, int] | None = None
        self._handle = None
        self.strip_precompressor: Any = None

        work_directory = (
            Path(temporary_directory)
            if temporary_directory is not None
            else default_work_directory()
        )
        if expected_dir_identity is not None and temporary_directory is not None:
            from localsr.core.output_publish import (
                delete_open_verified_file,
                file_identity_of_open_file,
                open_owned_temporary_verified,
            )

            tmp_path, handle = open_owned_temporary_verified(
                work_directory,
                "output",
                expected_dir_identity=expected_dir_identity,
                mode="w+b",
            )
            self._dir = work_directory
            self._handle = handle
            self._file_identity = file_identity_of_open_file(handle)
            self.temp_path = str(tmp_path)
            try:
                self.mmap = np.memmap(
                    handle,
                    dtype=self.dtype,
                    mode="w+",
                    shape=self.shape,
                )
                self._file_identity = file_identity_of_open_file(handle) or self._file_identity
            except BaseException:
                self._handle = None
                try:
                    delete_open_verified_file(
                        work_directory,
                        tmp_path.name,
                        handle,
                        expected_dir_identity=expected_dir_identity,
                        expected_file_identity=self._file_identity,
                    )
                except OSError:
                    pass
                raise
            return

        work_directory.mkdir(parents=True, exist_ok=True)
        fd, self.temp_path = tempfile.mkstemp(
            prefix="localsr-output-", suffix=".dat", dir=work_directory
        )
        os.close(fd)
        try:
            self.mmap = np.memmap(
                self.temp_path,
                dtype=self.dtype,
                mode="w+",
                shape=self.shape,
            )
        except BaseException:
            # mkstemp has already created the file. If memmap construction fails,
            # no OutputWriter instance is returned to the caller, so __exit__ or
            # cleanup cannot run later.
            try:
                os.unlink(self.temp_path)
            except FileNotFoundError:
                pass
            raise

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.cleanup()

    def write_tile(self, data: np.ndarray, x: int, y: int):
        """
        data should be (C, H, W).
        """
        _, h, w = data.shape
        # No flush here: tiles are read back through get_array() in this process,
        # and close() flushes once. A flush per tile was an msync of the whole file.
        self.mmap[:, y : y + h, x : x + w] = data

    def get_array(self) -> np.ndarray:
        return self.mmap

    def close(self):
        mmap_array = self.mmap
        self.mmap = None
        if mmap_array is not None:
            try:
                mmap_array.flush()
            except (OSError, ValueError):
                # A failed inference or externally closed mapping may no longer
                # be flushable. Closing the underlying mapping is still safe.
                pass

            underlying_mmap = getattr(mmap_array, "_mmap", None)
            if underlying_mmap is not None and not underlying_mmap.closed:
                underlying_mmap.close()

    def cleanup(self):
        pre = self.strip_precompressor
        self.strip_precompressor = None
        if pre is not None:
            pre.close(cancel=True)
        self.close()
        handle = self._handle
        self._handle = None
        if handle is not None and self._dir is not None and self.temp_path:
            from localsr.core.output_publish import delete_open_verified_file

            try:
                delete_open_verified_file(
                    self._dir,
                    Path(self.temp_path).name,
                    handle,
                    expected_dir_identity=self._dir_identity,
                    expected_file_identity=self._file_identity,
                )
            except OSError as error:
                warnings.warn(
                    f"Could not remove LocalSR temporary output {self.temp_path}: {error}",
                    RuntimeWarning,
                    stacklevel=2,
                )
            self.temp_path = ""
            return
        if self.temp_path:
            try:
                os.unlink(self.temp_path)
            except FileNotFoundError:
                pass
            except OSError as error:
                warnings.warn(
                    f"Could not remove LocalSR temporary output {self.temp_path}: {error}",
                    RuntimeWarning,
                    stacklevel=2,
                )
