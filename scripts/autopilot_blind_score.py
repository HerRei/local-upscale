#!/usr/bin/env python3
"""Check the autopilot score or table gains against the owner's blind 2AFC picks (6.4, 7.3-7.4).

Reads a 2AFC picks file (JSON with ``{"pairs": [...]}`` or JSONL, one pair per line) where each
pair names ``pick`` (``a``, ``b``, or ``tie``/``no_difference``) and either:
- ``a_judges`` and ``b_judges`` (plus optional ``baseline_judges``) to evaluate the score
  function against the PSNR-Y baseline;
- or ``quality``, ``size``, ``noise``, ``jpeg`` (or ``picture`` with ``--pictures``), ``a_plan``,
  ``b_plan`` to look up table gains in ``--table`` (and optional raw judges in ``--runs``);
- or ``a_score`` / ``b_score`` directly.

Reports overall agreement with a 95% Wilson confidence interval, per-category breakdown, paired
difference against PSNR-Y alone with its 95% confidence interval, and harm counts when present.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
from pathlib import Path
from typing import Any

SCRIPTS = Path(__file__).resolve().parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(SCRIPTS))

import diagnosis_eval as evaluation  # noqa: E402

BASELINE = "baseline"
DEFAULT_MIN_AGREEMENT = 0.70

# Kept in sync with autopilot_search.JUDGES so blind_score works standalone or imported.
JUDGES: dict[str, dict[str, Any]] = {
    "psnr_y": {"higher_better": True, "scale": 2.0, "vote": "fidelity"},
    "lpips_alex": {"higher_better": False, "scale": 0.05, "vote": "perceptual"},
    "dists": {"higher_better": False, "scale": 0.05, "vote": "perceptual"},
    "ssim_y": {"higher_better": True, "scale": 0.05, "vote": "perceptual"},
}


def score_of(plan: dict[str, float], baseline: dict[str, float]) -> float:
    """The score of a plan against a baseline (6.4)."""
    votes: dict[str, list[float]] = {}
    for name, value in plan.items():
        spec = JUDGES[name]
        difference = value - baseline[name]
        if not spec["higher_better"]:
            difference = -difference
        votes.setdefault(spec["vote"], []).append(max(-1.0, min(1.0, difference / spec["scale"])))
    if set(votes) != {"fidelity", "perceptual"}:
        raise ValueError("The score needs a fidelity judge and a perceptual judge.")
    return sum(sum(v) / len(v) for v in votes.values()) / 2


def read_picks(path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Read a 2AFC picks file as JSON (list or ``{"pairs": [...]}``) or JSONL."""
    text = path.read_text(encoding="utf-8").strip()
    if not text:
        return {}, []
    if text.startswith("{") or text.startswith("["):
        try:
            loaded = json.loads(text)
            if isinstance(loaded, list):
                return {}, loaded
            if isinstance(loaded, dict) and "pairs" in loaded:
                meta = {k: v for k, v in loaded.items() if k != "pairs"}
                return meta, list(loaded["pairs"])
        except ValueError:
            pass
    pairs = [json.loads(line) for line in text.splitlines() if line.strip()]
    return {}, pairs


def _table_gains(table: dict[str, Any]) -> dict[tuple[str, int, str, str, str], float]:
    """Map (quality, size, plan_id, noise, jpeg) -> gain from a search or host table."""
    gains: dict[tuple[str, int, str, str, str], float] = {}
    for cell in table.get("cells", []):
        plan = cell.get("plan")
        if not plan:
            plan = f"{cell['fix']}/{cell['model_id']}/{cell['strength']:g}"
        key = (cell["quality"], int(cell["size"]), plan, cell["noise"], cell["jpeg"])
        gains[key] = float(cell["gain"])
    for cell in table.get("two_fix_cells", []):
        key = (cell["quality"], int(cell["size"]), cell["plan"], cell["noise"], cell["jpeg"])
        gains[key] = float(cell["gain"])
    return gains


def _runs_lookup(
    runs: list[dict[str, Any]],
) -> dict[tuple[str, int, int, str, int, str], dict[str, float]]:
    return {
        (
            row["picture"],
            int(row["crop"]["x"]),
            int(row["crop"]["y"]),
            row["quality"],
            int(row["size"]),
            row["plan"],
        ): row["judges"]
        for row in runs
    }


def _runs_picture_means(
    runs: list[dict[str, Any]],
) -> dict[tuple[str, str, int, str], dict[str, float]]:
    grouped: dict[tuple[str, str, int, str], list[dict[str, float]]] = {}
    for row in runs:
        grouped.setdefault(
            (row["picture"], row["quality"], int(row["size"]), row["plan"]), []
        ).append(row["judges"])
    means: dict[tuple[str, str, int, str], dict[str, float]] = {}
    for key, entries in grouped.items():
        names = entries[0].keys()
        means[key] = {name: sum(e[name] for e in entries) / len(entries) for name in names}
    return means


def _normalise_pick(raw: Any) -> str:
    value = str(raw or "").strip().lower()
    if value in ("a", "b"):
        return value
    if value in ("tie", "no_difference", "same", "equal"):
        return "tie"
    raise ValueError(f"Unsupported 2AFC pick value: {raw!r}")


def _paired_ci95(a_hits: list[bool], b_hits: list[bool]) -> tuple[float, list[float]]:
    """Difference in paired agreement proportions (a - b) and its 95% Wald interval."""
    n = len(a_hits)
    if n == 0:
        return 0.0, [float("nan"), float("nan")]
    diffs = [int(a) - int(b) for a, b in zip(a_hits, b_hits, strict=True)]
    mean_d = sum(diffs) / n
    var_d = sum((d - mean_d) ** 2 for d in diffs) / n
    se = math.sqrt(var_d / n)
    return mean_d, [mean_d - 1.96 * se, mean_d + 1.96 * se]


def _winner_from_delta(delta: float, tie_margin: float) -> str:
    if delta > tie_margin:
        return "b"
    if delta < -tie_margin:
        return "a"
    return "tie"


def evaluate_blind_picks(
    pairs: list[dict[str, Any]],
    *,
    table: dict[str, Any] | None = None,
    runs: list[dict[str, Any]] | None = None,
    pictures: dict[str, dict[str, Any]] | None = None,
    tie_margin: float = 0.0,
    min_agreement: float = DEFAULT_MIN_AGREEMENT,
    use_table_gains: bool = False,
    require_beats_psnr: bool = True,
) -> dict[str, Any]:
    """Compare owner 2AFC picks against score predictions and the PSNR-Y baseline."""
    gains = _table_gains(table) if table is not None else {}
    by_crop = _runs_lookup(runs) if runs else {}
    by_picture = _runs_picture_means(runs) if runs else {}
    pics = pictures or {}

    decisive_score_hits: list[bool] = []
    decisive_psnr_hits: list[bool] = []
    by_category: dict[str, dict[str, Any]] = {}
    ties_by_owner = 0
    harm_count = 0
    harm_checked = 0
    missing: list[str] = []
    rows_out: list[dict[str, Any]] = []

    def lookup_table_gain(pair: dict[str, Any], plan_name: str) -> float | None:
        if plan_name == BASELINE:
            return 0.0
        noise = pair.get("noise")
        jpeg = pair.get("jpeg")
        if (noise is None or jpeg is None) and pair.get("picture") in pics:
            defects = pics[pair["picture"]]["defects"]
            noise = defects["noise"]["level"]
            jpeg = defects["jpeg"]["level"]
        if noise is None or jpeg is None:
            return None
        key = (pair["quality"], int(pair["size"]), plan_name, noise, jpeg)
        return gains.get(key)

    def lookup_judges(pair: dict[str, Any], side: str) -> dict[str, float] | None:
        direct = pair.get(f"{side}_judges")
        if direct is not None:
            return direct
        plan_name = pair.get(f"{side}_plan")
        pic = pair.get("picture")
        if not (plan_name and pic and "quality" in pair and "size" in pair):
            return None
        if "crop" in pair:
            key = (
                pic,
                int(pair["crop"]["x"]),
                int(pair["crop"]["y"]),
                pair["quality"],
                int(pair["size"]),
                plan_name,
            )
            if key in by_crop:
                return by_crop[key]
        return by_picture.get((pic, pair["quality"], int(pair["size"]), plan_name))

    for index, pair in enumerate(pairs):
        pair_id = str(pair.get("id", f"pair-{index + 1}"))
        pick = _normalise_pick(pair.get("pick"))
        category = str(pair.get("category") or "uncategorised")
        if pair.get("clearly_worse"):
            harm_count += 1
        if "clearly_worse" in pair:
            harm_checked += 1
        if pick == "tie":
            ties_by_owner += 1
            continue

        a_judges = lookup_judges(pair, "a")
        b_judges = lookup_judges(pair, "b")
        base_judges = pair.get("baseline_judges")
        if base_judges is None and pair.get("picture") and "quality" in pair and "size" in pair:
            base_judges = lookup_judges({**pair, "a_plan": BASELINE}, "a")

        score_delta: float | None = None
        if use_table_gains or (a_judges is None and b_judges is None and table is not None):
            if "a_plan" in pair and "b_plan" in pair:
                ga = lookup_table_gain(pair, pair["a_plan"])
                gb = lookup_table_gain(pair, pair["b_plan"])
                if ga is not None and gb is not None:
                    score_delta = gb - ga
        if score_delta is None:
            if a_judges is not None and b_judges is not None:
                if base_judges is not None:
                    score_delta = score_of(b_judges, base_judges) - score_of(a_judges, base_judges)
                else:
                    score_delta = score_of(b_judges, a_judges)
            elif "a_score" in pair and "b_score" in pair:
                score_delta = float(pair["b_score"]) - float(pair["a_score"])

        if score_delta is None:
            missing.append(pair_id)
            continue

        psnr_delta: float | None = None
        if (
            a_judges is not None
            and b_judges is not None
            and "psnr_y" in a_judges
            and "psnr_y" in b_judges
        ):
            psnr_delta = float(b_judges["psnr_y"]) - float(a_judges["psnr_y"])
        elif "a_psnr_y" in pair and "b_psnr_y" in pair:
            psnr_delta = float(pair["b_psnr_y"]) - float(pair["a_psnr_y"])

        predicted = _winner_from_delta(score_delta, tie_margin)
        score_hit = predicted == pick
        decisive_score_hits.append(score_hit)

        psnr_hit: bool | None = None
        if psnr_delta is not None:
            psnr_pred = _winner_from_delta(psnr_delta, 0.0)
            psnr_hit = psnr_pred == pick
            decisive_psnr_hits.append(psnr_hit)

        cat = by_category.setdefault(
            category, {"decisive": 0, "score_agrees": 0, "psnr_agrees": 0, "psnr_total": 0}
        )
        cat["decisive"] += 1
        cat["score_agrees"] += int(score_hit)
        if psnr_hit is not None:
            cat["psnr_total"] += 1
            cat["psnr_agrees"] += int(psnr_hit)

        rows_out.append(
            {
                "id": pair_id,
                "category": category,
                "pick": pick,
                "score_delta": round(score_delta, 6),
                "predicted": predicted,
                "agrees": score_hit,
                "psnr_agrees": psnr_hit,
            }
        )

    n = len(decisive_score_hits)
    agrees = sum(decisive_score_hits)
    agreement = agrees / n if n else 0.0
    ci_low, ci_high = evaluation.wilson(agrees, n)

    has_psnr = len(decisive_psnr_hits) == n and n > 0
    psnr_agrees = sum(decisive_psnr_hits) if has_psnr else None
    psnr_agreement = (psnr_agrees / n) if (has_psnr and psnr_agrees is not None) else None
    psnr_ci = (
        list(evaluation.wilson(psnr_agrees, n)) if (has_psnr and psnr_agrees is not None) else None
    )
    diff, diff_ci = (
        _paired_ci95(decisive_score_hits, decisive_psnr_hits) if has_psnr else (None, None)
    )

    passed = n > 0 and not missing and agreement >= min_agreement
    if has_psnr and require_beats_psnr and diff_ci is not None:
        passed = passed and diff_ci[0] > 0.0

    cat_summary = {}
    for name, stats in sorted(by_category.items()):
        c_n = stats["decisive"]
        c_low, c_high = evaluation.wilson(stats["score_agrees"], c_n)
        entry: dict[str, Any] = {
            "decisive": c_n,
            "score_agrees": stats["score_agrees"],
            "score_agreement": round(stats["score_agrees"] / c_n, 4) if c_n else None,
            "score_ci95": [round(c_low, 4), round(c_high, 4)] if c_n else None,
        }
        if stats["psnr_total"]:
            entry["psnr_agreement"] = round(stats["psnr_agrees"] / stats["psnr_total"], 4)
        cat_summary[name] = entry

    result: dict[str, Any] = {
        "pass": bool(passed),
        "total_pairs": len(pairs),
        "decisive_pairs": n,
        "ties_by_owner": ties_by_owner,
        "missing_scores": missing,
        "tie_margin": tie_margin,
        "min_agreement": min_agreement,
        "score_agrees": agrees,
        "score_agreement": round(agreement, 4) if n else None,
        "score_ci95": [round(ci_low, 4), round(ci_high, 4)] if n else None,
        "psnr_agrees": psnr_agrees,
        "psnr_agreement": round(psnr_agreement, 4) if psnr_agreement is not None else None,
        "psnr_ci95": [round(x, 4) for x in psnr_ci] if psnr_ci is not None else None,
        "diff_vs_psnr": round(diff, 4) if diff is not None else None,
        "diff_ci95": [round(x, 4) for x in diff_ci] if diff_ci is not None else None,
        "beats_psnr": bool(diff_ci[0] > 0.0) if diff_ci is not None else None,
        "by_category": cat_summary,
    }
    if harm_checked:
        h_low, h_high = evaluation.wilson(harm_count, harm_checked)
        result["harm"] = {
            "clearly_worse": harm_count,
            "checked": harm_checked,
            "rate": round(harm_count / harm_checked, 4),
            "ci95": [round(h_low, 4), round(h_high, 4)],
        }
    return result


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--picks", type=Path, required=True, help="owner 2AFC picks JSON/JSONL")
    parser.add_argument("--table", type=Path, help="search-table.json or autopilot.json")
    parser.add_argument("--runs", type=Path, help="optional runs.jsonl from autopilot_search")
    parser.add_argument(
        "--pictures", type=Path, help="optional pictures.jsonl for noise/jpeg level lookup"
    )
    parser.add_argument("--tie-margin", type=float, default=0.0)
    parser.add_argument("--min-agreement", type=float, default=DEFAULT_MIN_AGREEMENT)
    parser.add_argument(
        "--use-table-gains",
        action="store_true",
        help="score pairs from the table's cell gains instead of inline judge values",
    )
    parser.add_argument(
        "--no-require-beats-psnr",
        action="store_true",
        help="do not require beating the PSNR-Y baseline when judging table-only gains",
    )
    parser.add_argument("--report", type=Path, help="write the JSON report to this path")


def run_from_args(args: argparse.Namespace) -> int:
    _, pairs = read_picks(args.picks)
    table = json.loads(args.table.read_text(encoding="utf-8")) if args.table else None
    runs = None
    if args.runs:
        runs = [
            json.loads(line)
            for line in args.runs.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
    pictures = None
    if args.pictures:
        pictures = {
            row["picture"]: row
            for row in (
                json.loads(line)
                for line in args.pictures.read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        }
    result = evaluate_blind_picks(
        pairs,
        table=table,
        runs=runs,
        pictures=pictures,
        tie_margin=args.tie_margin,
        min_agreement=args.min_agreement,
        use_table_gains=args.use_table_gains,
        require_beats_psnr=not args.no_require_beats_psnr,
    )
    text = json.dumps(result, indent=1) + "\n"
    print(text, end="")
    if args.report:
        args.report.write_text(text, encoding="utf-8")
    return 0 if result["pass"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    add_arguments(parser)
    args = parser.parse_args(argv)
    return run_from_args(args)


if __name__ == "__main__":
    raise SystemExit(main())
