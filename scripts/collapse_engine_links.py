#!/usr/bin/env python3
"""Keep one real file for each library PyInstaller links to the top of the frozen engine.

On macOS PyInstaller collects a package's libraries where the package keeps them
(``torch/lib/libtorch_cpu.dylib``) and puts a symbolic link to each at the top of
``_internal`` (``libtorch_cpu.dylib``): it rewrites every dependency to ``@rpath`` and gives
every file an rpath that reaches the top. The folder is small on disk, but everything that
copies it by file, which all of our tools do, writes each library twice:

* the Tauri bundler copies each resource with ``fs::copy``, which follows a link, so the app,
  the disk image, the portable zip and the update archive hold both copies;
* ``prepare_engine_payload.py`` archives a link as the file it points to, because every
  updater since 0.4.0 refuses an archive entry that is not a regular file.

A tar cannot carry a link to those updaters, and gzip cannot find a 400 MB repeat, so the
engine itself must hold each library once, as a real file, and no link. The loader only
ever looks for the library at the top, so the file goes there and the package's copy is
not kept. A moved library's own rpath (``@loader_path/../..``, which reached the top from
the package folder) becomes ``@loader_path`` and the file is signed ad hoc again, exactly
what PyInstaller does for a library it collects at the top.

PyInstaller has no option for this: ``bindepend_symlink_suppression`` omits the top-level
link, and on macOS the rewritten rpaths then find nothing
(``Library not loaded: @rpath/libtiff.6.dylib``).

Libraries under ``KEEP_IN_PLACE`` stay where they are: the codec policy
(``packaging/ffmpeg/codec-policy.json``) and the licence inventory judge those by their
package path (``cv2/.dylibs/libav*`` must not exist).

    collapse_engine_links.py ENGINE_INTERNAL_DIR
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

KEEP_IN_PLACE = ("av/", "cv2/")
LIBRARY_MARKERS = (".dylib", ".so")
MACHO_MAGIC = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe")


def _is_library(name: str) -> bool:
    return any(marker in name for marker in LIBRARY_MARKERS)


def collapse(
    internal: Path,
    *,
    keep: tuple[str, ...] = KEEP_IN_PLACE,
    relink: Callable[[Path, int], None] | None = None,
) -> dict:
    """Replace each top-level link to a library in a package folder with that library.

    ``relink(path, depth)`` is called for each moved file, ``depth`` folders below the top
    before. Raises ValueError for a link that is absolute, broken or leaves ``internal``,
    so a link the build did not make is never moved along. Returns what it moved.
    """
    root = internal.resolve(strict=True)
    # Every link in the folder, to re-point the ones that name a library that moves.
    links = [p for p in sorted(root.rglob("*")) if p.is_symlink()]
    moves: dict[Path, Path] = {}
    for link in links:
        if link.parent != root or not _is_library(link.name):
            continue
        if os.path.isabs(os.readlink(link)):
            raise ValueError(f"absolute link in the engine: {link.name}")
        try:
            target = link.resolve(strict=True)
        except (OSError, RuntimeError) as error:
            raise ValueError(f"broken link in the engine: {link.name}") from error
        if not target.is_relative_to(root):
            raise ValueError(f"link leaving the engine: {link.name}")
        if not target.is_file():
            raise ValueError(f"link to something that is not a file: {link.name}")
        relative = target.relative_to(root)
        if target.parent == root or relative.as_posix().startswith(keep):
            continue
        # The link that names the file itself gets it; any other name for it (a link to
        # that link) follows it below.
        if not (link.parent / os.readlink(link)).is_symlink():
            moves.setdefault(target, link)
    moved_bytes = 0
    for target, link in moves.items():
        moved_bytes += target.stat().st_size
        depth = len(target.relative_to(root).parent.parts)
        link.unlink()
        os.replace(target, link)
        if relink is not None:
            relink(link, depth)
    for link in links:
        if not link.is_symlink() or link.exists():
            continue
        # Dangling now: it pointed at a file that moved to the top. Point it at the new place.
        old = (link.parent / os.readlink(link)).resolve(strict=False)
        new = moves.get(old)
        if new is None:
            raise ValueError(f"link broken by the move: {link.relative_to(root)}")
        link.unlink()
        link.symlink_to(os.path.relpath(new, link.parent))
    return {
        "moved": len(moves),
        "bytes": moved_bytes,
        "files": sorted(p.name for p in moves.values()),
    }


def _otool(flag: str, path: Path) -> str:
    return subprocess.run(
        ["otool", flag, str(path)], capture_output=True, text=True, check=True
    ).stdout


def parse_otool(
    rpath_listing: str, dependency_listing: str, id_listing: str = ""
) -> tuple[list[str], list[str]]:
    """The rpaths (``otool -l``) and the dependencies (``otool -L``) of one Mach-O file.

    A library's own install name (``otool -D``) is no dependency.
    """
    rpaths, lines = [], rpath_listing.splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "cmd LC_RPATH":
            for follow in lines[index + 1 : index + 4]:
                if follow.strip().startswith("path "):
                    rpaths.append(follow.strip()[5:].rsplit(" (offset", 1)[0])
                    break
    own = {line.strip() for line in id_listing.splitlines()[1:]}
    dependencies = [
        name
        for line in dependency_listing.splitlines()[1:]
        if line.startswith("\t") and " (" in line
        if (name := line.strip().rsplit(" (", 1)[0]) not in own
    ]
    return rpaths, dependencies


def macho_relink(path: Path, depth: int, *, otool=_otool, run=subprocess.run) -> None:
    """Make a library that moved ``depth`` folders up find the top the way PyInstaller does
    for a library it collects there, and sign it ad hoc again (the edit voids the signature;
    the release signs every file again)."""
    with path.open("rb") as stream:
        if stream.read(4) not in MACHO_MAGIC:
            return
    old = "@loader_path/" + "/".join([".."] * depth)
    rpaths = parse_otool(otool("-l", path), "")[0]
    if old not in rpaths:
        return
    run(["install_name_tool", "-delete_rpath", old, str(path)], check=True, capture_output=True)
    if "@loader_path" not in rpaths:
        run(
            ["install_name_tool", "-add_rpath", "@loader_path", str(path)],
            check=True,
            capture_output=True,
        )
    run(["codesign", "--force", "--sign", "-", str(path)], check=True, capture_output=True)


def unresolved_dependencies(
    internal: Path, otool: Callable[[str, Path], str] = _otool
) -> set[tuple[str, str]]:
    """The ``@rpath`` and ``@loader_path`` dependencies of the Mach-O files in ``internal``
    that the file's own rpaths do not reach.

    PyInstaller gives every file an rpath to the top, so a frozen engine has none; a library
    that moved without its rpath would be found only by luck of who loads it. A pair is
    (file relative to ``internal``, dependency).
    """
    root = internal.resolve(strict=True)
    missing: set[tuple[str, str]] = set()
    for path in sorted(root.rglob("*")):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(4) not in MACHO_MAGIC:
                continue
        rpaths, dependencies = parse_otool(otool("-l", path), otool("-L", path), otool("-D", path))
        for dependency in dependencies:
            if dependency.startswith("@loader_path/"):
                found = (path.parent / dependency[len("@loader_path/") :]).exists()
            elif dependency.startswith("@rpath/"):
                name = dependency[len("@rpath/") :]
                found = any(
                    (Path(rpath.replace("@loader_path", str(path.parent))) / name).exists()
                    for rpath in rpaths
                    if rpath.startswith(("@loader_path", "/"))
                )
            else:
                continue
            if not found:
                missing.add((path.relative_to(root).as_posix(), dependency))
    return missing


def collapse_and_check(internal: Path) -> dict:
    """The build step: collapse the links, then fail if a dependency that resolved before
    does not any more."""
    before = unresolved_dependencies(internal)
    report = collapse(internal, relink=macho_relink)
    broken = unresolved_dependencies(internal) - before
    if broken:
        raise RuntimeError(f"libraries the loader no longer finds: {sorted(broken)[:10]}")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("internal", type=Path, help="the engine's _internal folder")
    args = parser.parse_args()
    report = collapse_and_check(args.internal)
    print(
        f"Kept one file for {report['moved']} libraries "
        f"({report['bytes'] / 1e6:.1f} MB not duplicated)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
