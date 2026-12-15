"""Timing comparisons, output quality, and CUPTI trace aggregation."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from pathlib import Path

# Two-sided Student t critical values at 95%. For larger degrees of freedom
# take the next smaller tabulated value, which widens the interval.
_T95 = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
    11: 2.201,
    12: 2.179,
    13: 2.160,
    14: 2.145,
    15: 2.131,
    16: 2.120,
    17: 2.110,
    18: 2.101,
    19: 2.093,
    20: 2.086,
    25: 2.060,
    30: 2.042,
    40: 2.021,
    60: 2.000,
    120: 1.980,
}


def time_reduction(baseline: list[float], variant: list[float]) -> dict:
    """Approximate Welch interval on log times, reported as relative reduction.

    Each fixed-count repeat block uses its own process. The comparison assumes
    stable operating conditions and independent repeats. An anchor block
    rechecks the baseline after the sweep so clock drift is visible.
    """
    a, b = [math.log(x) for x in baseline], [math.log(x) for x in variant]
    delta = statistics.mean(b) - statistics.mean(a)
    va, vb = statistics.variance(a) / len(a), statistics.variance(b) / len(b)
    variance = va + vb
    if variance == 0:
        return {"estimate_pct": -100 * math.expm1(delta), "ci95_pct": None}
    degrees = variance**2 / (va**2 / (len(a) - 1) + vb**2 / (len(b) - 1))
    critical = _T95[max(d for d in _T95 if d <= max(1, degrees))]
    width = critical * math.sqrt(variance)
    return {
        "estimate_pct": -100 * math.expm1(delta),
        "ci95_pct": [-100 * math.expm1(delta + width), -100 * math.expm1(delta - width)],
    }


def quality(output, reference=None):
    import numpy as np

    values = [output] if isinstance(output, np.ndarray) else list(output)
    if not values or any(array.size == 0 for array in values):
        raise ValueError("An engine returned no pixels or probe values")
    digest = hashlib.sha256()
    sse = peak = 0.0
    count, finite = 0, True
    same_shapes = reference is None or (
        len(reference) == len(values)
        and all(
            output.shape == original.shape
            for output, original in zip(values, reference, strict=True)
        )
    )
    for index, item in enumerate(values):
        array = np.ascontiguousarray(item)
        digest.update(f"{array.dtype}:{array.shape}:".encode())
        digest.update(memoryview(array).cast("B"))
        finite &= bool(np.isfinite(array).all())
        if reference is not None and same_shapes and finite:
            original = reference[index]
            data_range = (
                float(np.iinfo(original.dtype).max)
                if original.dtype.kind == "u"
                else max(1.0, float(np.max(np.abs(original))))
            )
            difference = (array.astype(np.float64) - original) / data_range
            sse += float(np.vdot(difference.ravel(), difference.ravel()))
            peak = max(peak, float(np.abs(difference).max()))
            count += array.size
    return {
        "output_sha256": digest.hexdigest(),
        "finite": finite,
        "shape_matches_baseline": same_shapes,
        "psnr_db": ("inf" if not sse else -10.0 * math.log10(sse / count))
        if count and finite
        else None,
        "normalized_max_abs_error": peak if count and finite else None,
    }, values


def load_reference(path: Path):
    import numpy as np

    with np.load(path, allow_pickle=False) as result:
        return [result[name] for name in result.files]


def summarize_trace(path: Path) -> dict:
    events = json.loads(path.read_text(encoding="utf-8"))["traceEvents"]
    stages = sorted(
        (event["ts"], event["ts"] + event["dur"], event["name"].removeprefix("stage/"))
        for event in events
        if event.get("cat") == "user_annotation" and event["name"].startswith("stage/")
    )
    totals = _counters()
    per_stage: dict[str, dict] = {}
    runtime = {
        event.get("args", {}).get("correlation"): event["ts"]
        for event in events
        if event.get("cat") in {"cuda_runtime", "cuda_driver"}
        and "correlation" in event.get("args", {})
    }
    for event in events:
        cat, name = event.get("cat"), event.get("name", "")
        if cat not in {"kernel", "gpu_memcpy", "gpu_memset", "cuda_runtime", "cuda_driver"}:
            continue
        args = event.get("args", {})
        ts = runtime.get(args.get("correlation"), event.get("ts", -1))
        stage = next((name for start, end, name in stages if start <= ts < end), "unattributed")
        counts = per_stage.setdefault(stage, _counters())
        for result in (totals, counts):
            if cat == "kernel":
                result["gpu_kernels"] += 1
                result["gpu_kernel_us_sum"] += event.get("dur", 0)
            elif cat == "gpu_memcpy":
                result["gpu_memcpy_bytes"] += args.get("bytes", args.get("Bytes", 0))
            elif name.startswith(("cudaLaunch", "cuLaunch", "cudaGraphLaunch", "cuGraphLaunch")):
                result["host_launch_calls"] += 1
            elif "Synchronize" in name or (
                "Memcpy" in name and "Async" not in name and "Get" not in name
            ):
                result["host_sync_calls"] += 1
            elif name in {"cudaFree", "cuMemFree", "cuMemFree_v2"}:
                result["driver_free_calls"] += 1
    return {"totals": totals, "stages": per_stage}


def _counters() -> dict:
    return {
        "gpu_kernels": 0,
        "gpu_kernel_us_sum": 0.0,
        "gpu_memcpy_bytes": 0,
        "host_launch_calls": 0,
        "host_sync_calls": 0,
        "driver_free_calls": 0,
    }
