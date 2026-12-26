#!/usr/bin/env python3
"""Summarize Chromium window traces against the fake host, optionally comparing two runs."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from statistics import median, quantiles

from common import summarize_series


def read_runs(path: Path) -> dict[str, list[dict]]:
    runs: dict[str, list[dict]] = defaultdict(list)
    for file in sorted(path.rglob("measurement.json")):
        run = json.loads(file.read_text())
        runs[run["workload"]].append(run)
    if not runs:
        raise ValueError(f"No window perf measurements in {path}")
    for name, group in runs.items():
        if len({run["repeat"] for run in group}) != len(group):
            raise ValueError(f"Duplicate repeats for {name} in {path}")
    return runs


def p95(values: list[float]) -> float:
    return quantiles(values, n=100, method="inclusive")[94] if len(values) > 1 else values[0]


def summarize(runs: list[dict]) -> dict:
    latency = [median([event["ms"] for event in run["latency"]]) for run in runs if run["latency"]]
    names = set().union(*(run["selfTimeMs"].keys() for run in runs))
    # Idle and native renderer work still count toward CPU. The function column ranks
    # only named JavaScript frames with source locations.
    functions = sorted(
        (
            (median([run["selfTimeMs"].get(name, 0) for run in runs]), name)
            for name in names
            if " · " in name
        ),
        key=lambda item: (-item[0], item[1]),
    )
    renderer = [
        100 * run["rendererCpuMs"] / run["traceMs"] for run in runs if "rendererCpuMs" in run
    ]
    return {
        "runs": len(runs),
        "median": summarize_series(latency).get("median"),
        "p95": p95(latency) if latency else None,
        "traced_inputs": sum(event["traced"] for run in runs for event in run["latency"]),
        "inputs": sum(len(run["latency"]) for run in runs),
        "task": summarize_series([run["busyMs"] for run in runs])["median"],
        "cpu": summarize_series([100 * run["busyMs"] / run["traceMs"] for run in runs])["median"],
        "cpu_p95": p95([100 * run["busyMs"] / run["traceMs"] for run in runs]),
        "renderer_cpu": median(renderer) if renderer else None,
        "long_tasks": median([len(run["longTasksMs"]) for run in runs]),
        "longest": max((ms for run in runs for ms in run["longTasksMs"]), default=0),
        "heap_before": median([run["heapBefore"] for run in runs]) / 2**20,
        "heap_after": median([run["heapAfter"] for run in runs]) / 2**20,
        "functions": [(ms, name) for ms, name in functions if ms > 0][:3],
    }


def ranking(summaries: dict[str, dict]) -> None:
    print(
        "| Interaction | Runs | Median / p95 | Trace paints / inputs | Long tasks (median count / max ms) | Heap pre → post (MiB) | Main task ms | Top JS self-time (ms, median) |"
    )
    print("|---|---:|---:|---:|---:|---:|---:|---|")
    for name, values in sorted(summaries.items(), key=lambda item: -(item[1]["median"] or 0)):
        lat = values["median"]
        latency = (
            f"{lat:.2f} / {values['p95']:.2f} ms"
            if lat is not None
            else f"{values['cpu']:.2f}% / {values['cpu_p95']:.2f}% busy"
        )
        if values["renderer_cpu"] is not None:
            latency += f"<br>{values['renderer_cpu']:.2f}% renderer CPU"
        top = "<br>".join(f"`{frame}` ({ms:.2f})" for ms, frame in values["functions"]) or "—"
        print(
            f"| {name} | {values['runs']} | {latency} | {values['traced_inputs']}/{values['inputs']} "
            f"| {values['long_tasks']:g} / {values['longest']:.1f} "
            f"| {values['heap_before']:.2f} → {values['heap_after']:.2f} "
            f"| {values['task']:.2f} | {top} |"
        )


def compare(before: dict[str, list[dict]], after: dict[str, list[dict]]) -> None:
    if before.keys() != after.keys():
        raise ValueError("A/B workloads differ")
    print("| Workload | Runs A/B | Before | After | Delta | Parity (PNG SHA-256) |")
    print("|---|---:|---:|---:|---:|---|")
    for name, left in before.items():
        right = after[name]
        if any(
            len({json.dumps(run[key], sort_keys=True) for run in left + right}) != 1
            for key in (
                "browser",
                "machine",
                "viewport",
                "fixtureSha256",
            )
        ):
            raise ValueError(f"A/B machine, browser, viewport or fixture differed for {name}")
        a, b = summarize(left), summarize(right)
        unit = "%" if a["median"] is None else " ms"
        x, y = (a["cpu"], b["cpu"]) if a["median"] is None else (a["median"], b["median"])
        old = {run["pngSha256"] for run in left}
        new = {run["pngSha256"] for run in right}
        parity = (
            f"identical `{next(iter(old))}`"
            if len(old | new) == 1
            else f"{len(old & new)} matching hashes, {len(old | new)} unique"
        )
        print(
            f"| {name} | {len(left)}/{len(right)} | {x:.2f}{unit} | {y:.2f}{unit} "
            f"| {y - x:+.2f}{unit} | {parity} |"
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path, nargs="?")
    args = parser.parse_args()
    before = read_runs(args.before)
    ranking({name: summarize(runs) for name, runs in before.items()})
    if args.after:
        after = read_runs(args.after)
        print()
        ranking({name: summarize(runs) for name, runs in after.items()})
        print()
        compare(before, after)


if __name__ == "__main__":
    main()
