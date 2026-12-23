"""The memory this engine may use: the computer's, or less under a Linux cgroup cap.

A container, a Flatpak sandbox or a `systemd-run -p MemoryMax=` unit caps the engine below the
computer's memory, and psutil still reports the computer's. A save that fits the computer but not
the cap is killed by the kernel after the whole model run, so the memory checks before a job read
the smaller of the two.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Read at call time, so the test suite can point them away from the machine it runs on.
CGROUP_ROOT = Path("/sys/fs/cgroup")
PROC_SELF_CGROUP = Path("/proc/self/cgroup")
_LINUX = sys.platform.startswith("linux")
# A limit at or above this means none (cgroup v1 writes a huge page-aligned number).
_NO_LIMIT = 1 << 60


def _read_limit(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw or raw == "max":
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if 0 < value < _NO_LIMIT else None


def _own_cgroup_v2(root: Path, proc_cgroup: Path) -> Path | None:
    try:
        lines = proc_cgroup.read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("0::"):
            relative = line[3:].strip().lstrip("/")
            return root / relative if relative else root
    return None


def cgroup_memory_limit(root: Path | None = None, proc_cgroup: Path | None = None) -> int | None:
    """The tightest memory cap on this process's cgroup and its parents, or None when uncapped.

    Reads cgroup v2 (`memory.max` from the process's own group up to the root, which is the
    container's own root inside a cgroup namespace) and else cgroup v1
    (`memory/memory.limit_in_bytes`). Without paths it reads this process's own, on Linux only.
    Never raises: an unreadable file counts as no cap."""
    if root is None:
        if not _LINUX:
            return None
        root = CGROUP_ROOT
    if proc_cgroup is None:
        proc_cgroup = PROC_SELF_CGROUP
    limits: list[int] = []
    group = _own_cgroup_v2(root, proc_cgroup)
    if group is not None:
        current = group
        while True:
            limit = _read_limit(current / "memory.max")
            if limit is not None:
                limits.append(limit)
            if current == root or root not in current.parents:
                break
            current = current.parent
    if not limits:
        limit = _read_limit(root / "memory" / "memory.limit_in_bytes")
        if limit is not None:
            limits.append(limit)
    return min(limits) if limits else None


def total_memory_bytes() -> int:
    """The computer's memory, or the cgroup cap when that is lower."""
    import psutil

    total = int(psutil.virtual_memory().total)
    cap = cgroup_memory_limit()
    return min(total, cap) if cap is not None else total
