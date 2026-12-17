from __future__ import annotations

import re
from pathlib import Path

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
LOCKS_DIR = ROOT / "requirements" / "locks"

# Minimum safe package versions across shipped backend locks (Dependabot/GHSA floors).
SECURITY_MINIMUMS: dict[str, Version] = {
    "filelock": Version("4.3.0"),
}

_OPTION_RE = re.compile(r"\s+--\S+")


def _parse_locked_versions(lock_path: Path) -> dict[str, list[Version]]:
    raw_lines = lock_path.read_text(encoding="utf-8").splitlines()
    joined: list[str] = []
    buf = ""
    for line in raw_lines:
        stripped = line.strip()
        if not buf and (not stripped or stripped.startswith("#") or stripped.startswith("-")):
            continue
        if stripped.endswith("\\"):
            buf += " " + stripped[:-1]
            continue
        buf += " " + stripped
        joined.append(buf.strip())
        buf = ""
    if buf.strip():
        joined.append(buf.strip())

    versions: dict[str, list[Version]] = {}
    for entry in joined:
        cleaned = _OPTION_RE.sub("", entry).strip()
        if not cleaned or cleaned.startswith("-"):
            continue
        req = Requirement(cleaned)
        pinned = [spec.version for spec in req.specifier if spec.operator == "=="]
        assert len(pinned) == 1, f"{lock_path.name}: expected exact == pin for {entry!r}"
        versions.setdefault(canonicalize_name(req.name), []).append(Version(pinned[0]))
    return versions


def test_backend_locks_meet_security_minimums() -> None:
    lock_files = sorted(LOCKS_DIR.glob("*.txt"))
    assert lock_files, f"no lock files found under {LOCKS_DIR}"
    for lock_path in lock_files:
        locked = _parse_locked_versions(lock_path)
        for package, minimum in SECURITY_MINIMUMS.items():
            name = canonicalize_name(package)
            assert name in locked, f"{lock_path.name}: missing required package {package}"
            for ver in locked[name]:
                assert ver >= minimum, (
                    f"{lock_path.name}: {package}=={ver} is below security minimum {minimum}"
                )
