"""The memory checks before a job read a Linux cgroup cap (lane 457, R1-08 / R1-00)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from localsr.core import disk_space, system_memory

GIB = 1024**3


def _group(tmp_path, own: str, limits: dict[str, str]):
    root = tmp_path / "cgroup"
    for relative, value in limits.items():
        folder = root / relative if relative else root
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "memory.max").write_text(value + "\n", encoding="utf-8")
    proc = tmp_path / "proc-self-cgroup"
    proc.write_text(f"0::{own}\n", encoding="utf-8")
    return root, proc


def test_the_tightest_cap_on_the_own_group_or_a_parent_counts(tmp_path):
    root, proc = _group(
        tmp_path,
        "/user.slice/app.scope",
        {"": "max", "user.slice": str(6 * GIB), "user.slice/app.scope": "max"},
    )
    assert system_memory.cgroup_memory_limit(root, proc) == 6 * GIB


def test_a_container_root_cap_counts_and_max_means_none(tmp_path):
    root, proc = _group(tmp_path, "/", {"": str(6 * GIB)})
    assert system_memory.cgroup_memory_limit(root, proc) == 6 * GIB
    root, proc = _group(tmp_path / "b", "/", {"": "max"})
    assert system_memory.cgroup_memory_limit(root, proc) is None


def test_cgroup_v1_limit_and_its_no_limit_value(tmp_path):
    root = tmp_path / "cgroup"
    (root / "memory").mkdir(parents=True)
    proc = tmp_path / "proc"
    proc.write_text("4:memory:/\n", encoding="utf-8")
    (root / "memory" / "memory.limit_in_bytes").write_text(str(6 * GIB), encoding="utf-8")
    assert system_memory.cgroup_memory_limit(root, proc) == 6 * GIB
    (root / "memory" / "memory.limit_in_bytes").write_text("9223372036854771712", encoding="utf-8")
    assert system_memory.cgroup_memory_limit(root, proc) is None


def test_unreadable_files_count_as_no_cap(tmp_path):
    assert system_memory.cgroup_memory_limit(tmp_path / "none", tmp_path / "none") is None


def test_a_huge_save_is_refused_up_front_under_a_6_gib_cap(monkeypatch):
    """R1-08: 12000 x 8400 at 4x is a 48000 x 33600 PNG (about 8 GB to save). A 64 GB computer
    holds it; a 6 GiB container does not, so the job must stop before the model runs instead of
    being killed while it saves."""
    import psutil

    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=64 * GIB))
    native = 48_000 * 33_600
    disk_space.require_save_memory("png", native, 48_000, 33_600)
    monkeypatch.setattr(system_memory, "cgroup_memory_limit", lambda: 6 * GIB)
    with pytest.raises(ValueError, match=r"48000 × 33600 px.*needs about 8 GB.*has 6 GB"):
        disk_space.require_save_memory("png", native, 48_000, 33_600)
    # A usual photo still fits the same cap.
    disk_space.require_save_memory("png", 4_000 * 3_000 * 16, 16_000, 12_000)


def test_a_cgroup_cap_below_the_computers_memory_is_the_memory_used(monkeypatch, tmp_path):
    """The engine's own cgroup (read through the default paths, as on Linux) caps what the
    memory checks see; a cap above the computer's memory changes nothing."""
    import psutil

    from localsr.worker import image_batch

    root, proc = _group(tmp_path, "/app.scope", {"": "max", "app.scope": str(6 * GIB)})
    monkeypatch.setattr(system_memory, "_LINUX", True)
    monkeypatch.setattr(system_memory, "CGROUP_ROOT", root)
    monkeypatch.setattr(system_memory, "PROC_SELF_CGROUP", proc)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=64 * GIB))

    assert system_memory.cgroup_memory_limit() == 6 * GIB
    assert system_memory.total_memory_bytes() == 6 * GIB
    assert image_batch.default_memory_budget() == 6 * GIB // 4
    native = 48_000 * 33_600
    with pytest.raises(ValueError, match=r"needs about 8 GB.*has 6 GB"):
        disk_space.require_save_memory("png", native, 48_000, 33_600)

    (root / "app.scope" / "memory.max").write_text(str(128 * GIB), encoding="utf-8")
    assert system_memory.total_memory_bytes() == 64 * GIB
    assert image_batch.default_memory_budget() == 16 * GIB


def test_only_linux_reads_its_own_cgroup(monkeypatch, tmp_path):
    root, proc = _group(tmp_path, "/", {"": str(6 * GIB)})
    monkeypatch.setattr(system_memory, "_LINUX", False)
    monkeypatch.setattr(system_memory, "CGROUP_ROOT", root)
    monkeypatch.setattr(system_memory, "PROC_SELF_CGROUP", proc)
    assert system_memory.cgroup_memory_limit() is None
    # Given paths are read on every platform.
    assert system_memory.cgroup_memory_limit(root, proc) == 6 * GIB
