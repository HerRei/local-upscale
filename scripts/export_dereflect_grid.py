#!/usr/bin/env python3
"""Write the tiles of Reflections for a set of photo sizes from the engine's own rule.

The host mirrors the rule (desktop/src-tauri/src/dereflect.rs) for its time estimates and
checks itself against this file; run with --check to verify the file is current.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from localsr.core.dereflect import SHORT_EDGE_TILES, tile_grid  # noqa: E402

DEFAULT_OUTPUT = ROOT / "tests" / "fixtures" / "dereflect_grid.json"
# Phone and camera photos, the authors' example sizes, small and odd sizes, a square, a
# portrait, and panoramas the authors' four tiles per axis cannot cover.
SIZES = (
    (1024, 768),
    (768, 1024),
    (768, 768),
    (1032, 1032),
    (682, 1024),
    (500, 300),
    (64, 48),
    (1835, 1444),
    (2880, 2880),
    (4000, 3000),
    (4032, 3024),
    (3024, 4032),
    (4725, 3543),
    (6000, 4000),
    (8192, 5464),
    (4000, 1000),
    (4000, 500),
    (12000, 1000),
)


def build_fixture() -> dict:
    cases = []
    for short_edge in (True, False):
        for width, height in SIZES:
            grid = tile_grid(width, height, short_edge=short_edge)
            cases.append(
                {
                    "width": width,
                    "height": height,
                    "short_edge": short_edge,
                    "work_width": grid.width,
                    "work_height": grid.height,
                    "side": grid.side,
                    "tiles": [list(tile) for tile in grid.tiles],
                }
            )
    return {"schema_version": 1, "short_edge": SHORT_EDGE_TILES, "cases": cases}


def encoded() -> str:
    return json.dumps(build_fixture(), indent=1) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    content = encoded()
    if args.check:
        if not args.output.is_file() or args.output.read_text(encoding="utf-8") != content:
            print(
                "tests/fixtures/dereflect_grid.json is stale; run "
                "python scripts/export_dereflect_grid.py",
                file=sys.stderr,
            )
            return 1
        return 0
    args.output.write_text(content, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
