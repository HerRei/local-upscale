import os
import time

import numpy as np
import pytest

from localsr.core.output_writer import OutputWriter, cleanup_stale_work_files


def test_output_writer_context_manager():
    path = ""
    with OutputWriter((3, 100, 100)) as writer:
        path = writer.temp_path
        assert os.path.exists(path)

        arr = np.zeros((3, 50, 50), dtype=np.uint8)
        writer.write_tile(arr, 0, 0)

    # After context manager, should be deleted
    assert not os.path.exists(path)


def test_write_tile_does_not_flush_and_close_keeps_the_data(monkeypatch):
    writer = OutputWriter((3, 4, 4))
    flushes = []
    real_flush = writer.mmap.flush
    monkeypatch.setattr(writer.mmap, "flush", lambda: flushes.append(1) or real_flush())
    writer.write_tile(np.full((3, 2, 2), 7, dtype=np.uint8), 2, 2)
    assert flushes == []
    assert writer.get_array()[:, 2:4, 2:4].tolist() == np.full((3, 2, 2), 7).tolist()
    writer.close()
    assert flushes == [1]
    with open(writer.temp_path, "rb") as handle:
        data = np.frombuffer(handle.read(), dtype=np.uint8).reshape(3, 4, 4)
    assert data[:, 2:4, 2:4].tolist() == np.full((3, 2, 2), 7).tolist()
    writer.cleanup()


def test_output_writer_manual_cleanup():
    writer = OutputWriter((3, 10, 10))
    path = writer.temp_path
    assert os.path.exists(path)
    writer.cleanup()
    assert not os.path.exists(path)


def test_stale_cleanup_is_bounded_by_name_age_and_exact_directory(tmp_path):
    work = tmp_path / "LocalSR" / "work"
    work.mkdir(parents=True)
    expired = work / "localsr-output-expired.dat"
    fresh = work / "localsr-output-fresh.dat"
    unrelated = work / "keep-me.dat"
    for path in (expired, fresh, unrelated):
        path.write_bytes(b"fixture")
    old = time.time() - 72 * 3600
    os.utime(expired, (old, old))

    assert cleanup_stale_work_files(work, max_age_hours=48) == 1
    assert not expired.exists()
    assert fresh.exists()
    assert unrelated.exists()


def test_stale_cleanup_rejects_broad_root_target(tmp_path):
    with pytest.raises(ValueError, match="unsafe"):
        cleanup_stale_work_files(tmp_path.anchor)


def test_stale_cleanup_sweeps_reflections_tile_folders_an_engine_crash_left(tmp_path):
    """A patch's Reflections tiles live in a localsr-dereflect-* folder of the work directory
    (dereflect.run_tiles); an engine that crashed mid-tile never removed it."""
    work = tmp_path / "LocalSR" / "work"
    expired = work / "localsr-dereflect-abc123"
    fresh = work / "localsr-dereflect-def456"
    unrelated = work / "keep-me-folder"
    for folder in (expired, fresh, unrelated):
        folder.mkdir(parents=True)
        (folder / "tile-0.png").write_bytes(b"fixture")
    old = time.time() - 72 * 3600
    os.utime(expired, (old, old))

    assert cleanup_stale_work_files(work, max_age_hours=48) == 1
    assert not expired.exists()
    assert fresh.exists()
    assert unrelated.exists()


def test_stale_cleanup_never_follows_a_linked_reflections_folder(tmp_path):
    work = tmp_path / "LocalSR" / "work"
    work.mkdir(parents=True)
    elsewhere = tmp_path / "photos"
    elsewhere.mkdir()
    (elsewhere / "keep.png").write_bytes(b"fixture")
    link = work / "localsr-dereflect-link"
    link.symlink_to(elsewhere, target_is_directory=True)
    if os.utime not in os.supports_follow_symlinks:
        pytest.skip("this platform cannot date a link itself (Windows)")
    old = time.time() - 72 * 3600
    os.utime(link, (old, old), follow_symlinks=False)

    cleanup_stale_work_files(work, max_age_hours=48)
    assert (elsewhere / "keep.png").exists()


def test_stale_cleanup_sweeps_killed_benchmark_sweep_folders(tmp_path):
    work = tmp_path / "LocalSR" / "work"
    expired = work / "localsr-sweep-old123"
    fresh = work / "localsr-sweep-new456"
    for folder in (expired, fresh):
        folder.mkdir(parents=True)
        (folder / "model.safetensors").write_bytes(b"weights")
    old = time.time() - 72 * 3600
    os.utime(expired, (old, old))

    assert cleanup_stale_work_files(work, max_age_hours=48) == 1
    assert not expired.exists()
    assert fresh.exists()


def test_a_drive_root_is_unsafe_but_the_hosts_scratch_folder_in_it_is_not():
    """An output folder at E:\\ makes the host's scratch E:\\.localsr-job-<id>, two path parts:
    every photo job there failed with "refusing to clean an unsafe LocalSR work directory"."""
    from pathlib import PurePosixPath, PureWindowsPath

    from localsr.core.output_writer import is_unsafe_work_directory

    job = ".localsr-job-0b8b2b39-6c1f-4d54-8f0e-5a5f2e2b8c11"
    assert not is_unsafe_work_directory(PureWindowsPath("E:\\") / job)
    assert not is_unsafe_work_directory(PureWindowsPath("E:\\Photos") / job)
    assert not is_unsafe_work_directory(
        PureWindowsPath("\\\\?\\E:\\") / job
    )  # as resolve() spells it
    assert not is_unsafe_work_directory(PurePosixPath("/") / job)
    # The root itself and any other folder directly in it stay refused.
    assert is_unsafe_work_directory(PureWindowsPath("E:\\"))
    assert is_unsafe_work_directory(PureWindowsPath("\\\\?\\E:\\"))
    assert is_unsafe_work_directory(PureWindowsPath("E:\\Photos"))
    assert is_unsafe_work_directory(PureWindowsPath("E:\\") / "localsr-job-x")
    assert is_unsafe_work_directory(PurePosixPath("/"))
    assert is_unsafe_work_directory(PurePosixPath("/tmp"))
    assert not is_unsafe_work_directory(PureWindowsPath("C:\\Users\\a\\AppData\\Local\\work"))


def test_verified_output_writer_captures_post_memmap_fat_file_identity_and_cleans_up(
    tmp_path, monkeypatch
):
    from tests.test_output_publish import _number_files_like_fat, _platform_dir_identity

    scratch = tmp_path / ".localsr-job-fat-writer"
    scratch.mkdir()
    dir_id = _platform_dir_identity(scratch)
    if os.name == "posix":
        _number_files_like_fat(monkeypatch)

    writer = OutputWriter(
        (3, 16, 16),
        temporary_directory=scratch,
        expected_dir_identity=dir_id,
    )
    temp_file = os.fspath(writer.temp_path)
    assert os.path.isfile(temp_file)
    if os.name == "posix":
        post_memmap_ino = int(os.stat(temp_file).st_ino)
        assert writer._file_identity is not None
        assert writer._file_identity["ino"] == post_memmap_ino
    writer.write_tile(np.full((3, 16, 16), 42, dtype=np.uint8), 0, 0)
    writer.cleanup()
    assert not list(scratch.iterdir())
