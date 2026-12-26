#!/usr/bin/env python3
"""Fail unless a Python environment holds exactly the packages of a requirements lock.

Every locked package must be installed at its locked version, and nothing else may be
installed except the names passed with ``--allow`` (build tools that are not shipped,
and this project itself). Without ``--freeze`` it reads the running interpreter's
installed distributions; with it, the output of ``uv pip freeze`` from a file.

The lock is a per-platform requirements lock (requirements/locks/) or, for Apple silicon,
``uv export`` of uv.lock. The export covers every platform, so its lines carry PEP 508
markers; a line counts only when its marker holds for the running interpreter. Standard
library only for a lock without markers, so any Python can run it on those; markers are
evaluated with ``packaging``, which uv.lock itself locks.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

ROOT = Path(__file__).resolve().parents[1]
_REQUIREMENT = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;\\]+)")


def canonical(name: str) -> str:
    """PEP 503 name: lower case, runs of '-', '_' and '.' as one '-'."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _marker_holds(marker: str, environment: dict[str, str] | None) -> bool:
    from packaging.markers import Marker

    return Marker(marker).evaluate(environment)


def locked_versions(text: str, environment: dict[str, str] | None = None) -> dict[str, str]:
    """``name==version`` for every requirement in a (hashed) lock file whose marker, if it
    has one, holds in ``environment`` (marker variables; the running interpreter's by
    default). Two pins of one package that both hold are an error."""
    locked: dict[str, str] = {}
    for line in text.splitlines():
        if line.strip().startswith(";"):
            continue
        match = _REQUIREMENT.match(line)
        if not match:
            continue
        rest = line[match.end() :].split("\\", 1)[0].strip()
        if rest.startswith(";") and not _marker_holds(rest[1:].strip(), environment):
            continue
        name, version = canonical(match.group(1)), match.group(2)
        if locked.get(name, version) != version:
            raise ValueError(f"the lock pins {name} to both {locked[name]} and {version} here")
        locked[name] = version
    if not locked:
        raise ValueError("the lock file names no package")
    return locked


def _editable_path(spec: str) -> Path | None:
    parsed = urlparse(spec)
    if parsed.scheme != "file":
        return None
    # url2pathname unquotes and turns Windows' /C:/... into C:\...
    return Path(url2pathname(parsed.path))


# packaging/ffmpeg/install_media_runtime.py builds the licensing-clean PyAV and OpenCV
# wheels here and installs them; `uv pip freeze` then lists them as file URLs.
MEDIA_WHEELS = Path("build/lgpl-media")


def _media_wheel_version(name: str, path: Path, root: Path) -> str | None:
    """The version of a media runtime wheel of this checkout, from its file name."""
    if path.suffix != ".whl" or not path.resolve().is_relative_to(root / MEDIA_WHEELS):
        return None
    parts = path.name.split("-")
    if len(parts) < 5 or canonical(parts[0]) != canonical(name):
        return None
    return parts[1]


def frozen_versions(text: str, project_root: Path = ROOT) -> tuple[dict[str, str], list[str]]:
    """Versions from ``uv pip freeze``, and the lines that are not a plain pinned release.

    An install of ``project_root`` (editable or not) is the project itself and is left out.
    A wheel from the checkout's ``build/lgpl-media`` (the licensing-clean media runtime)
    counts at the version its file name gives, which the lock then has to match."""
    installed: dict[str, str] = {}
    refused: list[str] = []
    root = project_root.resolve()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("-e "):
            path = _editable_path(line[3:].strip())
            if path is not None and path.resolve() == root:
                continue
            refused.append(f"{line} (an editable install that is not this project)")
            continue
        name, at, url = line.partition(" @ ")
        if at:
            path = _editable_path(url.strip())
            if path is not None and path.resolve() == root:
                continue
            media = None if path is None else _media_wheel_version(name.strip(), path, root)
            if media is not None:
                installed[canonical(name.strip())] = media
                continue
        match = _REQUIREMENT.match(line)
        if match is None:
            refused.append(f"{line} (not installed from a pinned release)")
            continue
        installed[canonical(match.group(1))] = match.group(2)
    return installed, refused


def running_versions() -> dict[str, str]:
    """Installed distributions of the interpreter running this script."""
    from importlib.metadata import distributions

    installed: dict[str, str] = {}
    for distribution in distributions():
        name = distribution.metadata["Name"]
        if name:
            installed.setdefault(canonical(name), distribution.version)
    return installed


def problems(locked: dict[str, str], installed: dict[str, str], allowed: set[str]) -> list[str]:
    """What differs between the lock and the environment; empty when they match."""
    allowed = {canonical(name) for name in allowed}
    found: list[str] = []
    for name, expected in sorted(locked.items()):
        actual = installed.get(name)
        if actual is None:
            found.append(f"{name}=={expected} is locked but not installed")
        elif actual != expected:
            found.append(f"{name} {actual} is installed, the lock requires {expected}")
    for name, actual in sorted(installed.items()):
        if name not in locked and name not in allowed:
            found.append(f"{name}=={actual} is installed but not in the lock")
    return found


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lock", required=True, type=Path, help="requirements lock file")
    parser.add_argument("--freeze", type=Path, help="`uv pip freeze` output to check instead")
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="NAME",
        help="a package that may be installed without being locked (repeatable)",
    )
    parser.add_argument("--project-root", type=Path, default=ROOT)
    args = parser.parse_args(argv)

    locked = locked_versions(args.lock.read_text(encoding="utf-8"))
    refused: list[str] = []
    if args.freeze is not None:
        installed, refused = frozen_versions(
            args.freeze.read_text(encoding="utf-8"), args.project_root
        )
        where = str(args.freeze)
    else:
        installed = running_versions()
        where = sys.prefix
    found = refused + problems(locked, installed, set(args.allow))
    if found:
        print(f"The environment at {where} does not match {args.lock}:", file=sys.stderr)
        for line in found:
            print(f"  - {line}", file=sys.stderr)
        print(
            "Rebuild it from the lock with hashes, for example:\n"
            f"  uv pip sync --python <venv python> --require-hashes {args.lock}\n"
            "then add only the allowed build tools and `uv pip install --no-deps -e .`.\n"
            "The Apple silicon release venv follows uv.lock instead: docs/releasing.md, "
            "Release venv.",
            file=sys.stderr,
        )
        return 1
    print(f"{len(locked)} locked packages match {args.lock} exactly ({where}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
