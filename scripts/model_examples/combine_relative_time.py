#!/usr/bin/env python3
"""Combine the Mac and AMD speed measurements into the catalog's ``relative_time``.

``relative_time`` is a model's seconds per megapixel relative to Real-ESRGAN x4 (1.0). The value
is the geometric mean of two PyTorch-GPU ratios, rounded to two significant figures:

* the Mac on MPS with the Neural Engine off (``relative_time_mac.json``, key ``mps``: the
  ``mps+coreml`` key is the app's Core ML default and is never used, because Core ML is
  Mac-specific and changes the reference too);
* the AMD GPU on ROCm (a ``make_model_examples.py --measure --json-out`` file, one JSON line per
  run): the median seconds per megapixel of the model's runs divided by the median of
  ``realesrgan_x4plus``'s runs in the same file.

A model whose two ratios differ by more than 2x keeps 0 (the design's rule: ratios that far
apart do not carry across backends). A model measured on only one device keeps 0. Every 0 is
written with its reason; the pytest holds each catalog model that has a megapixel speed to a
value above 0 unless it is listed here with a reason.

Usage: combine_relative_time.py AMD_MEASURE.jsonl [--mac FILE] [--out FILE]
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections.abc import Iterable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REFERENCE = "realesrgan_x4plus"
MAX_SPREAD = 2.0
# A run on one of these backends is a GPU run of PyTorch on the AMD card.
ROCM_BACKENDS = ("cuda", "rocm", "hip")
# The stages the measurement runs through the tiled engine (``make_model_examples.py --measure``).
MEGAPIXEL_STAGES = ("upscale", "restore", "deblock")
NO_SPEED_ARCHITECTURES = ("DDColor",)


def has_megapixel_speed(model: Any) -> bool:
    """Whether a catalog entry runs tiled, so it has a speed in seconds per megapixel."""
    return (
        getattr(model, "stage", "") in MEGAPIXEL_STAGES
        and getattr(model, "architecture", "") not in NO_SPEED_ARCHITECTURES
    )


def significant(value: float, digits: int = 2) -> float:
    """``value`` rounded to ``digits`` significant figures."""
    return float(f"{value:.{digits}g}")


def mac_ratios(mac: dict[str, Any]) -> dict[str, tuple[float, int]]:
    """Per model the Neural-Engine-off ratio and its run count, from the Mac file.

    The ratio is recomputed from the stored medians (the file's own ``ratio`` is rounded).
    A model with no ``mps`` entry (only ``mps+coreml``, or none) has no Mac value."""
    reference = mac["reference_median_s_per_mp"]["mps"]
    found: dict[str, tuple[float, int]] = {}
    for model_id, backends in mac["models"].items():
        entry = backends.get("mps")
        if entry:
            found[model_id] = (entry["median_s_per_mp"] / reference, len(entry["runs"]))
    return found


def read_runs(lines: Iterable[str]) -> dict[str, list[float]]:
    """Seconds per megapixel of every GPU run per model; other backends are listed by
    ``stray_backends`` and left out."""
    runs: dict[str, list[float]] = {}
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        backend = str(row.get("backend", "")).lower()
        if not backend.startswith(ROCM_BACKENDS):
            continue
        runs.setdefault(row["model_id"], []).append(float(row["seconds_per_mp"]))
    return runs


def stray_backends(lines: Iterable[str]) -> dict[str, set[str]]:
    """Models with runs on a backend that is not a GPU run of PyTorch (a CPU fallback)."""
    stray: dict[str, set[str]] = {}
    for line in lines:
        if not line.strip():
            continue
        row = json.loads(line)
        backend = str(row.get("backend", "")).lower()
        if not backend.startswith(ROCM_BACKENDS):
            stray.setdefault(row["model_id"], set()).add(backend or "?")
    return stray


def rocm_ratios(runs: dict[str, list[float]]) -> dict[str, tuple[float, int]]:
    """Per model the median of its runs over the median of the reference's runs."""
    if not runs.get(REFERENCE):
        raise SystemExit(f"the AMD file has no runs of {REFERENCE}: no ratio can be made")
    reference = statistics.median(runs[REFERENCE])
    return {
        model_id: (statistics.median(values) / reference, len(values))
        for model_id, values in runs.items()
    }


def combine_one(mps: float | None, rocm: float | None) -> tuple[float, str]:
    """The ``relative_time`` of one model and, when it is 0, the reason."""
    if mps is None and rocm is None:
        return 0.0, "not measured on either device"
    if mps is None:
        return 0.0, "measured on the AMD GPU only (no Mac value)"
    if rocm is None:
        return 0.0, "measured on the Mac only (no AMD value)"
    spread = max(mps, rocm) / min(mps, rocm)
    if spread > MAX_SPREAD:
        return 0.0, (
            f"the two ratios differ by {spread:.1f}x (more than {MAX_SPREAD:g}x): "
            "no estimate across backends"
        )
    return significant(math.sqrt(mps * rocm)), ""


def combine(
    mac: dict[str, Any],
    amd_lines: list[str],
    expected: Iterable[str] = (),
) -> dict[str, Any]:
    """The whole result. ``expected`` lists catalog models that should have a value; one with
    no measurement on either device is written with its reason too."""
    mps = mac_ratios(mac)
    runs = read_runs(amd_lines)
    rocm = rocm_ratios(runs)
    stray = stray_backends(amd_lines)
    models: dict[str, Any] = {}
    for model_id in sorted(set(mps) | set(rocm) | set(expected) | set(stray)):
        mps_ratio, mps_runs = mps.get(model_id, (None, 0))
        rocm_ratio, rocm_runs = rocm.get(model_id, (None, 0))
        if model_id == REFERENCE:
            value, reason = 1.0, ""
        else:
            value, reason = combine_one(mps_ratio, rocm_ratio)
            if value == 0.0 and rocm_ratio is None and model_id in stray:
                reason += f" (its AMD runs were on {', '.join(sorted(stray[model_id]))})"
        models[model_id] = {
            "mps": None if mps_ratio is None else significant(mps_ratio, 3),
            "mps_runs": mps_runs,
            "rocm": None if rocm_ratio is None else significant(rocm_ratio, 3),
            "rocm_runs": rocm_runs,
            "relative_time": value,
            "reason": reason,
        }
    return {
        "schema": 1,
        "reference": REFERENCE,
        "rule": (
            "relative_time = geometric mean of the Mac ratio (PyTorch on MPS, Neural Engine "
            "off) and the AMD ratio (PyTorch on ROCm) to Real-ESRGAN x4, to two significant "
            "figures; 0 where the two differ by more than 2x or only one device measured it."
        ),
        "mac_device": mac.get("device", ""),
        "models": models,
    }


def expected_models() -> list[str]:
    """Catalog models that have a megapixel speed (needs ``src`` on the path)."""
    sys.path.insert(0, str(ROOT / "src"))
    from localsr.core.model_catalog import MODEL_CATALOG

    return [model.model_id for model in MODEL_CATALOG if has_megapixel_speed(model)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("amd", type=Path, help="AMD measure JSONL (--measure --json-out)")
    parser.add_argument("--mac", type=Path, default=HERE / "relative_time_mac.json")
    parser.add_argument("--out", type=Path, default=HERE / "relative_time.json")
    args = parser.parse_args(argv)
    mac = json.loads(args.mac.read_text(encoding="utf-8"))
    lines = args.amd.read_text(encoding="utf-8").splitlines()
    result = combine(mac, lines, expected_models())
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"{'model':30} {'MPS':>8} {'ROCm':>8} {'result':>7}  reason")
    for model_id, row in result["models"].items():
        mps = "-" if row["mps"] is None else f"{row['mps']:g}"
        rocm = "-" if row["rocm"] is None else f"{row['rocm']:g}"
        print(f"{model_id:30} {mps:>8} {rocm:>8} {row['relative_time']:7g}  {row['reason']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
