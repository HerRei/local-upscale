#!/usr/bin/env python3
"""Write the Suggestions planner's table, `desktop/src-tauri/resources/autopilot.json`.

The table is docs/design/autopilot.md, 6.3: for each Quality, Size and complete plan on the menu,
and each bin of the photo's noise and JPEG levels, how much the plan beat the preset (`gain`), how
widely that varied (`spread`), the share of pictures it helped (`chance_helps`) and on how many
pictures (`count`). The host plans from it (`autopilot.rs`); this script is the only writer.

Input is a search table (`--search FILE`), the format lane AP-search writes:

    {"format": "localsr-autopilot-search-1", "measured": true,
     "data_version": "...", "localsr_tag": "v0.7.0", "localsr_train_commit": "...",
     "source": "one line on how it was made",
     "score": {"definition": "...", "tie_margin": 0.02},
     "tau": 0.6, "lambda": {"quick": 0.01, "best": 0.0},
     "baselines": [{"quality": "quick", "content": "photo", "size": 4,
                    "model_id": "...", "sha256": "..."}],
     "cells": [{"quality": "best", "content": "photo", "size": 4, "fix": "noise",
                "model_id": "...", "sha256": "...", "strength": 1.0,
                "noise": "strong", "jpeg": "none",
                "gain": 0.31, "spread": 0.12, "chance_helps": 0.83, "count": 41}],
     "left_out": [{"model_id": "...", "reason": "..."}]}

Until that search has run, `--pilot` builds the table from the catalog and a stated prior instead
(below). Such a table says `"measured": false`; the host shows that on every plan it makes from it,
and the release check refuses it (`--release-check`, called by scripts/check_release_version.py).

`--check` holds the committed table to the catalog and the presets, and a pilot table also to a
fresh pilot export.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from localsr.core.model_catalog import MODEL_CATALOG, CatalogModel  # noqa: E402
from localsr.core.presets import PresetMode, select_model_for_preset  # noqa: E402

OUTPUT = ROOT / "desktop" / "src-tauri" / "resources" / "autopilot.json"
SEARCH_FORMAT = "localsr-autopilot-search-1"
SCHEMA = 1
LEVELS = ("none", "slight", "clear", "strong")
QUALITIES = ("quick", "best")
# Same size, 2x and 4x (section 3); 3x is not measured.
SIZES = (1, 2, 4)
# The defects of the first release and the strengths a suggestion may set (Light, Medium, Full).
FIXES = ("jpeg", "noise")
STRENGTHS = (0.4, 0.7, 1.0)
# A cell measured on fewer pictures is empty (6.3).
MIN_COUNT = 30
CONTENT = "photo"

# The pilot's prior. It is not a measurement: it stands in for the search so the host, the window
# and their tests have a table to plan from, and every plan made from it says so.
# - A fix helps only where its own defect is clear or strong; there its gain is 1 at the
#   strength that suits the level (Medium for clear, Full for strong) and falls by the distance
#   to it; chance_helps equals the gain.
# - Quick's price of time is set so that, on a 12 MP photo at 4x with Quick's own upscaler, a fix
#   of gain 1 is worth at most half that upscale's cost (6.2).
PILOT_SUITED = {"clear": 0.7, "strong": 1.0}
PILOT_TAU = 0.6
PILOT_TIE_MARGIN = 0.02
PILOT_MEGAPIXELS = 12.0
PILOT_SOURCE = (
    "pilot prior, not measured: a fix helps only at a clear or strong level of its own defect, "
    "most at Medium for clear and Full for strong; Quick's price of time allows a gain-1 fix at "
    "most half the upscale's cost on a 12 MP photo at 4x"
)


def fits_fix(model: CatalogModel, fix: str) -> bool:
    """A 1x model a preset may pick for this fix (`fitsFix` and `presetMayPick` in the window)."""
    return (
        model.native_scale == 1
        and fix in model.fixes
        and model.preset_eligible
        and model.commercial_use_status == "allowed"
    )


def menu_models(catalog: tuple[CatalogModel, ...], fix: str) -> list[CatalogModel]:
    return sorted(
        (model for model in catalog if fits_fix(model, fix)), key=lambda model: model.model_id
    )


def baseline(catalog: tuple[CatalogModel, ...], quality: str, size: int) -> CatalogModel | None:
    """The preset's upscaler for a photo at this Quality and Size; None at Same size."""
    if size == 1:
        return None
    mode = PresetMode.QUICK_UPSCALE if quality == "quick" else PresetMode.BEST_UPSCALE
    return select_model_for_preset(catalog, mode, purpose="photo", output_scale=size)


def pilot_search(catalog: tuple[CatalogModel, ...] = MODEL_CATALOG) -> dict[str, Any]:
    by_id = {model.model_id: model for model in catalog}
    baselines = []
    for quality in QUALITIES:
        for size in SIZES:
            model = baseline(catalog, quality, size)
            baselines.append(
                {
                    "quality": quality,
                    "content": CONTENT,
                    "size": size,
                    "model_id": model.model_id if model else "",
                    "sha256": model.sha256 if model else "",
                }
            )
    quick_upscaler = baseline(catalog, "quick", 4)
    assert quick_upscaler is not None
    upscale_cost = quick_upscaler.relative_time * PILOT_MEGAPIXELS * 16
    cells = []
    left_out = []
    for fix in FIXES:
        for model in menu_models(catalog, fix):
            if model.relative_time <= 0:
                left_out.append({"model_id": model.model_id, "reason": "no relative_time yet"})
                continue
            for quality in QUALITIES:
                for size in SIZES:
                    for strength in STRENGTHS:
                        for noise in LEVELS:
                            for jpeg in LEVELS:
                                level = noise if fix == "noise" else jpeg
                                if level not in PILOT_SUITED:
                                    continue
                                gain = round(1.0 - abs(strength - PILOT_SUITED[level]), 4)
                                cells.append(
                                    {
                                        "quality": quality,
                                        "content": CONTENT,
                                        "size": size,
                                        "fix": fix,
                                        "model_id": model.model_id,
                                        "sha256": by_id[model.model_id].sha256,
                                        "strength": strength,
                                        "noise": noise,
                                        "jpeg": jpeg,
                                        "gain": gain,
                                        "spread": 0.0,
                                        "chance_helps": gain,
                                        "count": MIN_COUNT,
                                    }
                                )
    return {
        "format": SEARCH_FORMAT,
        "measured": False,
        "data_version": "pilot-1",
        "localsr_tag": "",
        "localsr_train_commit": "",
        "source": PILOT_SOURCE,
        "score": {"definition": "pilot prior (no judges)", "tie_margin": PILOT_TIE_MARGIN},
        "tau": PILOT_TAU,
        "lambda": {"quick": round(1.0 / (0.5 * upscale_cost), 6), "best": 0.0},
        "baselines": baselines,
        "cells": cells,
        "left_out": left_out,
    }


def plan_id(fix: str, model_id: str, strength: float) -> str:
    return f"{fix}/{model_id}/{strength:g}"


class TableError(ValueError):
    pass


def build_table(
    search: dict[str, Any], catalog: tuple[CatalogModel, ...] = MODEL_CATALOG
) -> dict[str, Any]:
    """The host's table from a search table, checked against the catalog. A cell of fewer than
    MIN_COUNT pictures is left out (empty); a cell naming a model whose file differs from the
    catalog's is an error, since its numbers belong to another file."""
    if search.get("format") != SEARCH_FORMAT:
        raise TableError(f"not a search table of format {SEARCH_FORMAT}")
    if search.get("stand_in") and search.get("measured"):
        raise TableError("A run with stand-in models proves the pipeline; it is never measured.")
    by_id = {model.model_id: model for model in catalog}
    problems: list[str] = []
    baselines = []
    for entry in search["baselines"]:
        if entry["content"] != CONTENT or entry["size"] not in SIZES:
            problems.append(f"baseline outside the first release: {entry}")
            continue
        model_id = entry["model_id"]
        if model_id and (model_id not in by_id or by_id[model_id].sha256 != entry["sha256"]):
            problems.append(f"baseline {model_id!r} is not the catalog's file")
        baselines.append(
            {
                "quality": entry["quality"],
                "size": entry["size"],
                "model_id": model_id,
                "sha256": entry["sha256"],
            }
        )
    plans: dict[str, dict[str, Any]] = {}
    cells = []
    for cell in search["cells"]:
        if cell["quality"] not in QUALITIES or cell["size"] not in SIZES:
            problems.append(f"cell outside the first release: {cell}")
            continue
        if cell["content"] != CONTENT or cell["fix"] not in FIXES:
            problems.append(f"cell outside the first release: {cell}")
            continue
        if cell["noise"] not in LEVELS or cell["jpeg"] not in LEVELS:
            problems.append(f"cell with an unknown level: {cell}")
            continue
        if cell["strength"] not in STRENGTHS:
            problems.append(f"cell with a strength off the menu: {cell}")
            continue
        model = by_id.get(cell["model_id"])
        if model is None or model.sha256 != cell["sha256"]:
            problems.append(f"cell model {cell['model_id']!r} is not the catalog's file")
            continue
        if not fits_fix(model, cell["fix"]):
            problems.append(f"{model.model_id} is not a preset's {cell['fix']} model")
            continue
        if model.relative_time <= 0:
            problems.append(f"{model.model_id} has no relative_time: it cannot be on a menu")
            continue
        if not 0.0 <= cell["chance_helps"] <= 1.0 or cell["spread"] < 0:
            problems.append(f"cell with impossible values: {cell}")
            continue
        if cell["count"] < MIN_COUNT:
            continue
        key = plan_id(cell["fix"], model.model_id, cell["strength"])
        plans[key] = {
            "id": key,
            "fix": cell["fix"],
            "model_id": model.model_id,
            "sha256": model.sha256,
            "strength": cell["strength"],
            # Catalog units per megapixel of the photo: the fix runs at the photo's own size.
            "cost": model.relative_time,
        }
        cells.append(
            {
                "quality": cell["quality"],
                "size": cell["size"],
                "plan": key,
                "noise": cell["noise"],
                "jpeg": cell["jpeg"],
                "gain": cell["gain"],
                "spread": cell["spread"],
                "chance_helps": cell["chance_helps"],
                "count": cell["count"],
            }
        )
    if problems:
        raise TableError("The search table does not fit the catalog:\n- " + "\n- ".join(problems))
    order = {quality: index for index, quality in enumerate(QUALITIES)}
    cells.sort(
        key=lambda c: (
            order[c["quality"]],
            c["size"],
            c["plan"],
            LEVELS.index(c["noise"]),
            LEVELS.index(c["jpeg"]),
        )
    )
    baselines.sort(key=lambda b: (order[b["quality"]], b["size"]))
    return {
        "schema": SCHEMA,
        "measured": bool(search["measured"]),
        "data_version": search["data_version"],
        "localsr_tag": search["localsr_tag"],
        "localsr_train_commit": search["localsr_train_commit"],
        "source": search["source"],
        "content": CONTENT,
        "levels": list(LEVELS),
        "sizes": list(SIZES),
        "min_count": MIN_COUNT,
        "score": search["score"],
        "tau": search["tau"],
        "lambda": search["lambda"],
        "baselines": baselines,
        "plans": sorted(plans.values(), key=lambda p: (p["fix"], p["cost"], p["id"])),
        "cells": cells,
        "left_out": sorted(search.get("left_out", []), key=lambda entry: entry["model_id"]),
    }


def render(table: dict[str, Any]) -> str:
    """Readable as a diff: the header indented, one plan and one cell per line."""
    lines = ["{"]
    keys = list(table)
    for index, key in enumerate(keys):
        comma = "," if index < len(keys) - 1 else ""
        value = table[key]
        if key in ("baselines", "plans", "cells", "left_out"):
            if not value:
                lines.append(f'  "{key}": []{comma}')
                continue
            lines.append(f'  "{key}": [')
            for row, item in enumerate(value):
                tail = "," if row < len(value) - 1 else ""
                lines.append(f"    {json.dumps(item, sort_keys=False)}{tail}")
            lines.append(f"  ]{comma}")
        else:
            lines.append(f'  "{key}": {json.dumps(value)}{comma}')
    lines.append("}")
    return "\n".join(lines) + "\n"


def table_problems(
    table: dict[str, Any], catalog: tuple[CatalogModel, ...] = MODEL_CATALOG
) -> list[str]:
    """Where a table no longer fits the catalog and the presets it was made for."""
    problems = []
    by_id = {model.model_id: model for model in catalog}
    for entry in table["baselines"]:
        preset = baseline(catalog, entry["quality"], entry["size"])
        expected = (preset.model_id, preset.sha256) if preset else ("", "")
        if (entry["model_id"], entry["sha256"]) != expected:
            problems.append(
                f"the {entry['quality']} preset at {entry['size']}x is now {expected[0] or 'none'}"
                f", the table was made against {entry['model_id'] or 'none'}"
            )
    for plan in table["plans"]:
        model = by_id.get(plan["model_id"])
        if model is None or model.sha256 != plan["sha256"]:
            problems.append(f"{plan['id']}: the catalog's file is another one")
        elif plan["cost"] != model.relative_time:
            problems.append(f"{plan['id']}: the catalog's relative_time is {model.relative_time}")
    listed = {plan["model_id"] for plan in table["plans"]} | {
        entry["model_id"] for entry in table["left_out"]
    }
    for fix in FIXES:
        for model in menu_models(catalog, fix):
            if model.model_id not in listed:
                problems.append(f"{model.model_id} ({fix}) is neither on the menu nor left out")
    return problems


def release_problems(path: Path = OUTPUT) -> list[str]:
    """Why a release may not ship this table: it was not measured. A tree without the table
    (a copy of release files only) has nothing to refuse; the desktop build needs the file."""
    if not path.is_file():
        return []
    table = json.loads(path.read_text(encoding="utf-8"))
    if table.get("measured") is not True:
        return [
            f"{path.relative_to(ROOT) if path.is_relative_to(ROOT) else path} is not measured yet "
            '("measured": false): run the search and export its table before a release'
        ]
    return []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--search", type=Path, help="the search table to export")
    source.add_argument("--pilot", action="store_true", help="export the unmeasured pilot")
    source.add_argument("--check", action="store_true", help="check the committed table")
    source.add_argument("--release-check", action="store_true", help="refuse an unmeasured table")
    parser.add_argument("--output", type=Path, default=OUTPUT)
    args = parser.parse_args(argv)
    if args.release_check:
        problems = release_problems(args.output)
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    if args.check:
        committed_text = args.output.read_text(encoding="utf-8")
        committed = json.loads(committed_text)
        problems = table_problems(committed)
        if committed.get("measured") is not True and committed_text != render(
            build_table(pilot_search())
        ):
            problems.append("the pilot table differs from a fresh export: run --pilot")
        for problem in problems:
            print(problem, file=sys.stderr)
        return 1 if problems else 0
    if args.search:
        search = json.loads(args.search.read_text(encoding="utf-8"))
    elif args.pilot:
        search = pilot_search()
    else:
        parser.error("name --search FILE, --pilot, --check or --release-check")
    table = build_table(search)
    problems = table_problems(table)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    args.output.write_text(render(table), encoding="utf-8")
    print(f"Wrote {len(table['cells'])} cells of {len(table['plans'])} plans to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
