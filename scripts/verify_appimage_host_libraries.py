#!/usr/bin/env python3
"""Fail when an extracted AppImage bundles a library that must come from the host.

Mesa, loaded by WebKit's web process, resolves libLLVM, libedit and ncurses through the AppImage's
library path. A bundled ncurses older than the host's makes Mesa fail to start and WebKit abort
(#203), and bundled Wayland libraries do the same (see build_tauri_preview.py).

The engine (usr/lib/<product>/engine) is not checked: it is a separate program that loads its
libraries from its own folders, and nothing of the app's process looks there. torch's ROCm
build keeps its own libtinfo next to the libraries that need it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from build_tauri_preview import HOST_PROVIDED_LIBRARIES  # noqa: E402


def in_engine(relative: Path) -> bool:
    parts = relative.parts
    return len(parts) > 3 and parts[:2] == ("usr", "lib") and parts[3] == "engine"


def bundled_host_libraries(tree: Path) -> list[str]:
    """The paths outside the engine (files and symlinks) that carry a host-provided library's name."""
    names = set(HOST_PROVIDED_LIBRARIES)
    return sorted(
        path.relative_to(tree).as_posix()
        for path in tree.rglob("*")
        if path.name in names
        and (path.is_file() or path.is_symlink())
        and not in_engine(path.relative_to(tree))
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tree", type=Path, help="the extracted AppImage (squashfs-root)")
    args = parser.parse_args()
    if not (args.tree / "usr").is_dir():
        print(f"{args.tree} is not an extracted AppImage (no usr/)", file=sys.stderr)
        return 2
    found = bundled_host_libraries(args.tree)
    if found:
        print("the AppImage bundles libraries that must come from the host:", file=sys.stderr)
        for path in found:
            print(f"  {path}", file=sys.stderr)
        return 1
    print("no host-provided library is bundled")
    return 0


if __name__ == "__main__":
    sys.exit(main())
