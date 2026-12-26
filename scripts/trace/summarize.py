"""Offline parser and normalizer for Kineto, xctrace XML, ORT JSON, nsys SQLite, and rocprofv3."""

from __future__ import annotations

import argparse
import collections
import csv
import gzip
import json
import re
import sqlite3
import statistics
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _repo = Path(__file__).resolve().parents[2]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))
    __package__ = "scripts.trace"

from .schema import TraceSummary, sanitize_model_name, write_perfetto_trace, write_summary

_LOCALSR_FRAME_RE = re.compile(r"(localsr/[\w/]+\.py)\((\d+)\): (\w+)")


def merge_intervals(intervals: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Return sorted, merged half-open/closed numeric intervals."""
    if not intervals:
        return []
    ordered = sorted((a, b) for a, b in intervals if b >= a)
    if not ordered:
        return []
    merged: list[tuple[float, float]] = [ordered[0]]
    for start, end in ordered[1:]:
        prev_s, prev_e = merged[-1]
        if start <= prev_e:
            merged[-1] = (prev_s, max(prev_e, end))
        else:
            merged.append((start, end))
    return merged


def _select_tile_gaps(gaps_ms: list[float]) -> list[float]:
    major = [g for g in gaps_ms if g >= 10.0]
    if major:
        return major
    return [g for g in gaps_ms if g >= 1.0]


def _wall_stats(durations_ms: list[float]) -> dict[str, float]:
    if not durations_ms:
        return {}
    ordered = sorted(durations_ms)
    idx_90 = min(len(ordered) - 1, max(0, int(0.9 * (len(ordered) - 1))))
    return {
        "median": round(statistics.median(ordered), 2),
        "p90": round(ordered[idx_90], 2),
        "min": round(ordered[0], 2),
        "max": round(ordered[-1], 2),
        "mean": round(statistics.fmean(ordered), 2),
    }


def _load_json_or_gz(path: Path) -> Any:
    if path.suffix == ".gz":
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            return json.load(handle)
    return json.loads(path.read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# 1. PyTorch Kineto JSON / .json.gz (ROCm, CUDA, CPU)
# ---------------------------------------------------------------------------
def _reconstruct_python_frames(
    py_funcs: list[dict[str, Any]], query_times: list[float]
) -> dict[float, tuple[str | None, str | None]]:
    res: dict[float, tuple[str | None, str | None]] = {}
    stack: list[dict[str, Any]] = []
    idx = 0
    for q in sorted(set(query_times)):
        while idx < len(py_funcs) and py_funcs[idx]["ts"] <= q:
            ev = py_funcs[idx]
            while stack and stack[-1]["ts"] + stack[-1]["dur"] < ev["ts"]:
                stack.pop()
            stack.append(ev)
            idx += 1
        while stack and stack[-1]["ts"] + stack[-1]["dur"] < q:
            stack.pop()
        inner_any = stack[-1]["name"] if stack else None
        inner_loc = None
        for ev in reversed(stack):
            m = _LOCALSR_FRAME_RE.search(str(ev.get("name", "")))
            if m:
                inner_loc = f"{m.group(1)}:{m.group(2)} {m.group(3)}"
                break
        res[q] = (inner_loc, inner_any)
    return res


def summarize_kineto(
    trace_path: Path,
    *,
    platform: str = "linux-rocm",
    backend: str = "pytorch-rocm-fp32",
    model: str = "unknown",
    placement: str | None = None,
    memory_peak_mb: float | None = None,
    memory_peak: dict[str, Any] | None = None,
    tile_wall_ms: dict[str, float] | None = None,
) -> tuple[TraceSummary, list[dict[str, Any]]]:
    """Summarize a PyTorch Kineto Chrome trace (.json or .json.gz)."""
    doc = _load_json_or_gz(trace_path)
    raw_events = doc.get("traceEvents", []) if isinstance(doc, dict) else doc
    ev = [e for e in raw_events if isinstance(e, dict) and e.get("ph") == "X" and "dur" in e]

    steps = sorted(
        [
            e
            for e in ev
            if e.get("cat") == "user_annotation"
            and str(e.get("name", "")).startswith("ProfilerStep#")
        ],
        key=lambda e: e["ts"],
    )
    kern = [e for e in ev if e.get("cat") == "kernel"]
    mcpy = [e for e in ev if e.get("cat") in ("gpu_memcpy", "gpu_memset")]
    cpu_ops = [e for e in ev if e.get("cat") == "cpu_op"]
    pyf = [e for e in ev if e.get("cat") == "python_function"]

    if steps:
        w0 = float(steps[0]["ts"])
        w1 = float(max(s["ts"] + s["dur"] for s in steps))
    else:
        pool = kern + mcpy or cpu_ops
        if not pool:
            raise ValueError(
                f"Kineto trace contains no ProfilerStep, kernel, or cpu_op events: {trace_path}"
            )
        w0 = float(min(e["ts"] for e in pool))
        w1 = float(max(e["ts"] + e["dur"] for e in pool))

    def in_win(item: dict[str, Any]) -> bool:
        return w0 <= float(item["ts"]) <= w1

    kern = [e for e in kern if in_win(e)]
    mcpy = [e for e in mcpy if in_win(e)]
    cpu_ops_win = [e for e in cpu_ops if in_win(e)]
    span_us = max(1.0, w1 - w0)

    is_gpu = bool(kern or mcpy)
    active_events = (kern + mcpy) if is_gpu else cpu_ops_win
    merged = merge_intervals(
        [(float(e["ts"]), float(e["ts"]) + float(e["dur"])) for e in active_events]
    )
    busy_us = sum(b - a for a, b in merged)

    gaps_us: list[tuple[float, float]] = []
    prev = w0
    for a, b in merged:
        if a > prev:
            gaps_us.append((prev, a))
        prev = max(prev, b)
    if w1 > prev:
        gaps_us.append((prev, w1))

    inter_gap_ms = [(merged[i][0] - merged[i - 1][1]) / 1e3 for i in range(1, len(merged))]
    tile_gaps_ms = _select_tile_gaps(inter_gap_ms)

    main_tid = (
        steps[0]["tid"]
        if steps
        else (
            collections.Counter(e["tid"] for e in cpu_ops).most_common(1)[0][0] if cpu_ops else None
        )
    )
    pyf_main = sorted(
        [e for e in pyf if main_tid is None or e.get("tid") == main_tid],
        key=lambda e: (e["ts"], -e["dur"]),
    )
    gap_mids = [(a + b) / 2.0 for a, b in gaps_us if (b - a) >= 1000.0]
    frames = _reconstruct_python_frames(pyf_main, gap_mids) if pyf_main and gap_mids else {}
    gap_buckets: dict[str, list[Any]] = collections.defaultdict(
        lambda: [0, 0.0, collections.Counter()]
    )
    for a, b in gaps_us:
        if (b - a) < 1000.0:
            continue
        loc, anyf = frames.get((a + b) / 2.0, (None, None))
        label = loc or (str(anyf)[:80] if anyf else "(unattributed)")
        bucket = gap_buckets[label]
        bucket[0] += 1
        bucket[1] += (b - a) / 1e3
        bucket[2][str(anyf or "?")[:80]] += 1

    gap_attribution = [
        {
            "source": src,
            "gaps": cnt,
            "ms": round(ms, 2),
            "pct_window": round(100.0 * ms / (span_us / 1e3), 2),
            "innermost": inner.most_common(2),
        }
        for src, (cnt, ms, inner) in sorted(gap_buckets.items(), key=lambda item: -item[1][1])[:10]
    ]

    n_tiles = len(steps) if steps else 1
    h2d_mb = 0.0
    d2h_mb = 0.0
    for e in mcpy:
        args = e.get("args", {})
        b_val = args.get("bytes") or args.get("Bytes") or 0
        try:
            nbytes = int(b_val)
        except (TypeError, ValueError):
            nbytes = 0
        name = str(e.get("name", ""))
        if "HtoD" in name or "H2D" in name:
            h2d_mb += nbytes / 1e6
        elif "DtoH" in name or "D2H" in name:
            d2h_mb += nbytes / 1e6

    if is_gpu:
        copies_str = f"{len(mcpy) / n_tiles:.1f} ({h2d_mb / n_tiles:.2f} H2D + {d2h_mb / n_tiles:.2f} D2H MB)"
        kernels_per_tile: float | str = round(len(kern) / n_tiles, 1)
        default_placement = "GPU 100% (HIP/ROCm)" if "rocm" in backend else "GPU 100% (CUDA)"
    else:
        copies_str = "0 (CPU host memory)"
        kernels_per_tile = round(len(cpu_ops_win) / n_tiles, 1)
        default_placement = "CPU 100% (PyTorch)"

    computed_wall = tile_wall_ms or _wall_stats([float(s["dur"]) / 1e3 for s in steps])
    mem_peak_dict = dict(memory_peak or {})
    if memory_peak_mb is not None and "peak_mb" not in mem_peak_dict:
        mem_peak_dict["peak_mb"] = memory_peak_mb

    summary = TraceSummary(
        platform=platform,
        backend=backend,
        model=sanitize_model_name(model),
        tiles=n_tiles,
        window_ms=round(span_us / 1e3, 1),
        accel_busy_pct=round(100.0 * busy_us / span_us, 1),
        tile_gap_median_ms=round(statistics.median(tile_gaps_ms), 2) if tile_gaps_ms else 0.0,
        tile_gap_total_ms=round(sum(tile_gaps_ms), 1),
        kernels_or_encoders_per_tile=kernels_per_tile,
        copies_per_tile=copies_str,
        placement=placement or default_placement,
        memory_peak_mb=memory_peak_mb,
        gap_attribution=gap_attribution,
        memory_peak=mem_peak_dict,
        tile_wall_ms=computed_wall,
        extra={
            "kernels_total": len(kern),
            "memcpys_total": len(mcpy),
            "cpu_ops_total": len(cpu_ops_win),
        },
    )
    return summary, raw_events


# ---------------------------------------------------------------------------
# 2. Apple xctrace XML export -> Summary + Perfetto JSON
# ---------------------------------------------------------------------------
def parse_xctrace_xml_rows(
    xml_path: Path, node_index: int = 0
) -> list[dict[str, tuple[str | None, str] | None]]:
    """Parse an xctrace XML table export resolving id/ref attributes."""
    tree = ET.parse(xml_path)
    nodes = tree.getroot().findall("node")
    if not nodes or node_index >= len(nodes):
        return []
    node = nodes[node_index]
    schema = node.find("schema")
    if schema is None:
        return []
    cols = [c.findtext("mnemonic") or "" for c in schema.findall("col")]
    ids: dict[str, ET.Element] = {}

    def index_elem(el: ET.Element) -> None:
        eid = el.get("id")
        if eid is not None:
            ids[eid] = el
        for child in el:
            index_elem(child)

    out: list[dict[str, tuple[str | None, str] | None]] = []
    for row in node.findall("row"):
        index_elem(row)
        values: dict[str, tuple[str | None, str] | None] = {}
        for col, el in zip(cols, list(row), strict=False):
            ref = el.get("ref")
            if ref is not None:
                el = ids.get(ref, el)
            if el.tag == "sentinel":
                values[col] = None
            else:
                values[col] = (el.get("fmt"), (el.text or "").strip())
        out.append(values)
    return out


def _find_xml_table(xml_dir: Path, schema_name: str) -> Path | None:
    candidates = [
        xml_dir / f"r1_{schema_name}_1.xml",
        xml_dir / f"{schema_name}.xml",
        *sorted(xml_dir.glob(f"*{schema_name}*.xml")),
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def _row_txt(row: dict[str, tuple[str | None, str] | None], key: str) -> str:
    val = row.get(key)
    return (val[0] or val[1]) if val else ""


def _row_raw(row: dict[str, tuple[str | None, str] | None], key: str) -> str:
    val = row.get(key)
    return val[1] if val else ""


def _parse_signpost_intervals(
    xml_path: Path, *, target_pid: int | None = None
) -> list[dict[str, Any]]:
    rows = parse_xctrace_xml_rows(xml_path)
    open_stacks: dict[tuple[str, str, str], list[tuple[float, str, str]]] = collections.defaultdict(
        list
    )
    intervals: list[dict[str, Any]] = []
    pid_tag = f"({target_pid})" if target_pid is not None else None
    for row in rows:
        proc = _row_txt(row, "process")
        if pid_tag is not None:
            if pid_tag not in proc:
                continue
        elif "python" not in proc.lower():
            continue
        subsys = _row_txt(row, "subsystem")
        cat = _row_txt(row, "category")
        if subsys and "localsr" not in subsys and "pytorch" not in subsys.lower():
            continue
        ev_type = _row_txt(row, "event-type")
        name = _row_txt(row, "name")
        ident = _row_raw(row, "identifier") or _row_txt(row, "identifier")
        t_raw = _row_raw(row, "time")
        if not t_raw:
            continue
        t_ms = int(t_raw) / 1e6
        msg = _row_txt(row, "message")
        key = (subsys, ident, name)
        if ev_type == "Begin":
            open_stacks[key].append((t_ms, msg, cat))
        elif ev_type == "End":
            stack = open_stacks.get(key)
            if stack:
                s_ms, s_msg, s_cat = stack.pop()
                if t_ms >= s_ms:
                    intervals.append(
                        {
                            "start_ms": s_ms,
                            "end_ms": t_ms,
                            "name": name,
                            "subsystem": subsys,
                            "category": s_cat or cat,
                            "message": s_msg or msg,
                        }
                    )
    return sorted(intervals, key=lambda item: item["start_ms"])


def _attribute_apple_gaps(
    gaps_ms: list[tuple[float, float]],
    signposts: list[dict[str, Any]],
    window_ms: float,
) -> list[dict[str, Any]]:
    if not gaps_ms:
        return []
    phase_sp = [sp for sp in signposts if sp["name"] not in ("job", "tile")]
    if not phase_sp:
        phase_sp = signposts
    buckets: dict[str, list[Any]] = collections.defaultdict(lambda: [0, 0.0])
    for g0, g1 in gaps_ms:
        if g1 - g0 < 1.0:
            continue
        mid = (g0 + g1) / 2.0
        matched = [sp for sp in phase_sp if sp["start_ms"] <= mid <= sp["end_ms"]]
        if matched:
            innermost = min(matched, key=lambda sp: sp["end_ms"] - sp["start_ms"])
            label = f"signpost:{innermost['name']}"
            if innermost["message"]:
                label = f"{label} ({innermost['message'][:40]})"
        else:
            label = "(no signpost phase)"
        buckets[label][0] += 1
        buckets[label][1] += g1 - g0
    return [
        {
            "source": src,
            "gaps": cnt,
            "ms": round(ms, 2),
            "pct_window": round(100.0 * ms / max(window_ms, 1e-3), 2),
        }
        for src, (cnt, ms) in sorted(buckets.items(), key=lambda item: -item[1][1])[:10]
    ]


def summarize_xctrace_xml(
    xml_dir: Path,
    *,
    model: str = "unknown",
    backend: str = "pytorch-mps-fp16",
    tiles: int | None = None,
    target_pid: int | None = None,
    placement: str | None = None,
    copies_per_tile: str | None = None,
    memory_peak_mb: float | None = None,
    memory_peak: dict[str, Any] | None = None,
    tile_wall_ms: dict[str, float] | None = None,
    compute_plan: dict[str, Any] | None = None,
) -> tuple[TraceSummary, list[dict[str, Any]]]:
    """Summarize exported xctrace XML tables and build Chrome/Perfetto events."""
    signposts: list[dict[str, Any]] = []
    for sp_xml in sorted(xml_dir.glob("*os-signpost*.xml")):
        signposts.extend(_parse_signpost_intervals(sp_xml, target_pid=target_pid))
    signposts.sort(key=lambda item: item["start_ms"])
    tile_sps = [sp for sp in signposts if sp["name"] == "tile" and "localsr" in sp["subsystem"]]

    ane_xml = _find_xml_table(xml_dir, "ane-hw-intervals")
    gpu_xml = _find_xml_table(xml_dir, "metal-gpu-intervals")
    sub_xml = _find_xml_table(xml_dir, "metal-application-command-buffer-submissions")

    ane_preds: list[tuple[float, float, str]] = []
    if ane_xml is not None:
        for row in parse_xctrace_xml_rows(ane_xml):
            label = _row_txt(row, "event-label")
            if "Prediction" in label:
                s_raw, d_raw = _row_raw(row, "start"), _row_raw(row, "duration")
                if s_raw and d_raw:
                    s_ms = int(s_raw) / 1e6
                    ane_preds.append((s_ms, s_ms + int(d_raw) / 1e6, label))
        ane_preds.sort()

    gpu_iv: list[tuple[float, float, str, str]] = []
    if gpu_xml is not None:
        pid_tag = f"({target_pid})" if target_pid is not None else None
        for row in parse_xctrace_xml_rows(gpu_xml):
            proc = _row_txt(row, "process")
            if pid_tag is not None:
                if pid_tag not in proc:
                    continue
            elif "python" not in proc.lower():
                continue
            s_raw, d_raw = _row_raw(row, "start"), _row_raw(row, "duration")
            if s_raw and d_raw:
                s_ms = int(s_raw) / 1e6
                gpu_iv.append(
                    (
                        s_ms,
                        s_ms + int(d_raw) / 1e6,
                        _row_txt(row, "channel-name"),
                        _row_txt(row, "event-label"),
                    )
                )
        gpu_iv.sort()

    is_ane = ("ane" in backend or "coreml" in backend) and bool(ane_preds)
    pf_events: list[dict[str, Any]] = []

    if is_ane:
        if tile_sps:
            lo, hi = tile_sps[0]["start_ms"], tile_sps[-1]["end_ms"]
            steady_ane = [p for p in ane_preds if lo <= p[0] <= hi] or ane_preds
        else:
            take = tiles or 12
            steady_ane = ane_preds[-take:] if len(ane_preds) >= take else ane_preds
        w0 = steady_ane[0][0]
        w1 = steady_ane[-1][1]
        if tile_sps:
            w0 = min(w0, tile_sps[0]["start_ms"])
            w1 = max(w1, tile_sps[-1]["end_ms"])
        merged = merge_intervals([(s, e) for s, e, _ in steady_ane])
        busy_ms = sum(e - s for s, e in merged)
        gap_pairs = [
            (merged[i - 1][1], merged[i][0])
            for i in range(1, len(merged))
            if merged[i][0] > merged[i - 1][1]
        ]
        gaps_ms = [b - a for a, b in gap_pairs]
        n_tiles = tiles or len(tile_sps) or len(steady_ane)
        kernels_per_tile: float | str = round(len(steady_ane) / max(1, n_tiles), 1)
        default_placement = _format_compute_plan_placement(compute_plan) or "ANE (Core ML)"
        default_copies = copies_per_tile or "2 host (fp32 in + fp16->fp32 out)"
        for s, e, label in steady_ane:
            pf_events.append(
                {
                    "ph": "X",
                    "cat": "ane_hw",
                    "name": label,
                    "pid": 1,
                    "tid": "ANE:exec",
                    "ts": round((s - w0) * 1000.0, 2),
                    "dur": round((e - s) * 1000.0, 2),
                }
            )
    elif gpu_iv:
        if tile_sps:
            lo, hi = tile_sps[0]["start_ms"], tile_sps[-1]["end_ms"]
            steady_gpu = [item for item in gpu_iv if lo <= item[0] <= hi] or gpu_iv
        else:
            passes: list[list[tuple[float, float, str, str]]] = [[]]
            for item in gpu_iv:
                if passes[-1] and item[0] - passes[-1][-1][1] > 150.0:
                    passes.append([])
                passes[-1].append(item)
            steady_gpu = passes[-1]
        w0 = steady_gpu[0][0]
        w1 = max(x[1] for x in steady_gpu)
        if tile_sps:
            w0 = min(w0, tile_sps[0]["start_ms"])
            w1 = max(w1, tile_sps[-1]["end_ms"])
        merged = merge_intervals([(s, e) for s, e, _, _ in steady_gpu])
        busy_ms = sum(e - s for s, e in merged)
        gap_pairs = [
            (merged[i - 1][1], merged[i][0])
            for i in range(1, len(merged))
            if merged[i][0] > merged[i - 1][1]
        ]
        tile_gaps = _select_tile_gaps([b - a for a, b in gap_pairs])
        gaps_ms = tile_gaps
        n_tiles = tiles or len(tile_sps) or 12
        encoders = 0
        if sub_xml is not None:
            pid_tag = f"({target_pid})" if target_pid is not None else None
            for row in parse_xctrace_xml_rows(sub_xml):
                proc = _row_txt(row, "process")
                if pid_tag is not None:
                    if pid_tag not in proc:
                        continue
                elif "python" not in proc.lower():
                    continue
                s_raw = _row_raw(row, "start")
                if s_raw and w0 <= int(s_raw) / 1e6 <= w1:
                    enc_str = _row_txt(row, "num-encoders") or "0"
                    try:
                        encoders += int(enc_str)
                    except ValueError:
                        pass
        if encoders == 0:
            encoders = len(steady_gpu)
        kernels_per_tile = round(encoders / max(1, n_tiles), 1)
        default_placement = (
            _format_compute_plan_placement(compute_plan)
            if "coreml" in backend
            else "GPU 100% (PyTorch MPS)"
        )
        default_copies = copies_per_tile or "unmeasured (Python wrapper)"
        for s, e, chan, label in steady_gpu:
            pf_events.append(
                {
                    "ph": "X",
                    "cat": "metal_gpu",
                    "name": label or chan,
                    "pid": 1,
                    "tid": f"GPU:{chan or 'Compute'}",
                    "ts": round((s - w0) * 1000.0, 2),
                    "dur": round((e - s) * 1000.0, 2),
                }
            )
    else:
        if not signposts:
            raise ValueError(f"No ANE, Metal GPU, or signpost intervals found in {xml_dir}")
        w0 = signposts[0]["start_ms"]
        w1 = max(sp["end_ms"] for sp in signposts)
        merged = merge_intervals(
            [(sp["start_ms"], sp["end_ms"]) for sp in signposts if sp["name"] == "forward"]
        )
        busy_ms = sum(e - s for s, e in merged)
        gap_pairs = [
            (merged[i - 1][1], merged[i][0])
            for i in range(1, len(merged))
            if merged[i][0] > merged[i - 1][1]
        ]
        gaps_ms = _select_tile_gaps([b - a for a, b in gap_pairs])
        n_tiles = tiles or len(tile_sps) or 1
        kernels_per_tile = 0.0
        default_placement = placement or "CPU / unknown (no GPU/ANE intervals exported)"
        default_copies = copies_per_tile or "unmeasured"

    for sp in signposts:
        if w0 <= sp["end_ms"] and sp["start_ms"] <= w1:
            pf_events.append(
                {
                    "ph": "X",
                    "cat": "os_signpost",
                    "name": f"{sp['name']} {sp['message']}".strip(),
                    "pid": 1,
                    "tid": "CPU:phase",
                    "ts": round((sp["start_ms"] - w0) * 1000.0, 2),
                    "dur": round((sp["end_ms"] - sp["start_ms"]) * 1000.0, 2),
                }
            )

    window_ms = max(0.1, w1 - w0)
    gap_attribution = _attribute_apple_gaps(gap_pairs, signposts, window_ms)
    mem_peak_dict = dict(memory_peak or {})
    if memory_peak_mb is not None and "peak_mb" not in mem_peak_dict:
        mem_peak_dict["peak_mb"] = memory_peak_mb

    summary = TraceSummary(
        platform="macos-arm64",
        backend=backend,
        model=sanitize_model_name(model),
        tiles=n_tiles,
        window_ms=round(window_ms, 1),
        accel_busy_pct=round(100.0 * busy_ms / window_ms, 1),
        tile_gap_median_ms=round(statistics.median(gaps_ms), 2) if gaps_ms else 0.0,
        tile_gap_total_ms=round(sum(gaps_ms), 1),
        kernels_or_encoders_per_tile=kernels_per_tile,
        copies_per_tile=default_copies,
        placement=placement or default_placement,
        memory_peak_mb=memory_peak_mb,
        gap_attribution=gap_attribution,
        memory_peak=mem_peak_dict,
        tile_wall_ms=tile_wall_ms or {},
    )
    return summary, pf_events


def _format_compute_plan_placement(compute_plan: dict[str, Any] | None) -> str | None:
    if not compute_plan:
        return None
    units = compute_plan.get("units", {})
    for unit_key in ("CPU_AND_NE", "CPU_AND_GPU", "ALL"):
        if unit_key in units:
            info = units[unit_key]
            by_dev = info.get("ops_by_device", {})
            total = info.get("ops_with_device") or sum(by_dev.values())
            if not total:
                continue
            parts = [f"{dev} {cnt}/{total}" for dev, cnt in sorted(by_dev.items())]
            return f"{', '.join(parts)} (MLComputePlan {unit_key})"
    return None


# ---------------------------------------------------------------------------
# 3. ONNX Runtime JSON + Placement + QNN CSV + OpenVINO Perfetto
# ---------------------------------------------------------------------------
def _parse_qnn_csv(csv_path: Path) -> dict[str, Any]:
    if not csv_path.is_file():
        return {}
    rows: list[dict[str, str]] = []
    with csv_path.open("r", encoding="utf-8", errors="replace") as handle:
        reader = csv.DictReader(handle)
        for row in reader:
            rows.append(row)
    op_rows = 0
    htp_us = 0.0
    for row in rows:
        unit = str(row.get("Unit", row.get("Msg", ""))).lower()
        val_str = row.get("Time (us)") or row.get("Time") or row.get("Duration") or ""
        try:
            dur = float(val_str)
        except ValueError:
            dur = 0.0
        if "htp" in unit or "op" in unit or dur > 0:
            op_rows += 1
            htp_us += dur
    return {"qnn_csv_rows": len(rows), "qnn_op_rows": op_rows, "qnn_htp_us": round(htp_us, 1)}


def summarize_onnx(
    ort_json_paths: list[Path],
    *,
    platform: str = "linux-x86_64",
    backend: str = "onnx-openvino",
    model: str = "unknown",
    placement_info: dict[str, Any] | None = None,
    tiles: int | None = None,
    npu_perfetto_path: Path | None = None,
    qnn_csv_path: Path | None = None,
    npu_busy_us: int | None = None,
    fdinfo_compute_ns: int | None = None,
    window_ms_override: float | None = None,
    memory_peak_mb: float | None = None,
    memory_peak: dict[str, Any] | None = None,
    tile_wall_ms: dict[str, float] | None = None,
) -> tuple[TraceSummary, list[dict[str, Any]]]:
    """Summarize one or more ONNX Runtime Chrome trace JSON files."""
    all_events: list[dict[str, Any]] = []
    for path in ort_json_paths:
        if not path.is_file():
            continue
        doc = _load_json_or_gz(path)
        evs = doc.get("traceEvents", []) if isinstance(doc, dict) else doc
        if isinstance(evs, list):
            all_events.extend(e for e in evs if isinstance(e, dict))

    node_evs = [
        e
        for e in all_events
        if e.get("ph") == "X" and e.get("cat") in ("Node", "Kernel") and "dur" in e
    ]
    run_evs = sorted(
        [
            e
            for e in all_events
            if e.get("ph") == "X"
            and e.get("cat") == "Session"
            and "model_run" in str(e.get("name", ""))
        ],
        key=lambda e: float(e["ts"]),
    )

    if run_evs:
        w0 = float(run_evs[0]["ts"])
        w1 = float(max(float(e["ts"]) + float(e["dur"]) for e in run_evs))
    elif node_evs:
        w0 = float(min(float(e["ts"]) for e in node_evs))
        w1 = float(max(float(e["ts"]) + float(e["dur"]) for e in node_evs))
    else:
        w0, w1 = 0.0, (window_ms_override or 1.0) * 1000.0

    span_ms = (
        window_ms_override if window_ms_override and not run_evs else max(0.1, (w1 - w0) / 1e3)
    )

    ep_nodes = [
        e
        for e in node_evs
        if e.get("args", {}).get("provider") not in (None, "CPUExecutionProvider")
    ]
    active_nodes = ep_nodes if ep_nodes else node_evs
    merged_us = merge_intervals(
        [(float(e["ts"]), float(e["ts"]) + float(e["dur"])) for e in active_nodes]
    )
    node_busy_ms = sum(b - a for a, b in merged_us) / 1e3

    if npu_busy_us is not None and span_ms > 0:
        accel_busy_pct = round(min(100.0, 100.0 * (npu_busy_us / 1e3) / span_ms), 1)
    elif fdinfo_compute_ns is not None and span_ms > 0:
        accel_busy_pct = round(min(100.0, 100.0 * (fdinfo_compute_ns / 1e6) / span_ms), 1)
    else:
        accel_busy_pct = round(min(100.0, 100.0 * node_busy_ms / span_ms), 1)

    if len(run_evs) >= 2:
        gaps_ms = [
            max(
                0.0,
                (
                    float(run_evs[i]["ts"])
                    - (float(run_evs[i - 1]["ts"]) + float(run_evs[i - 1]["dur"]))
                )
                / 1e3,
            )
            for i in range(1, len(run_evs))
        ]
    else:
        gaps_ms = [
            (merged_us[i][0] - merged_us[i - 1][1]) / 1e3
            for i in range(1, len(merged_us))
            if (merged_us[i][0] - merged_us[i - 1][1]) >= 1000.0
        ]

    n_tiles = tiles or len(run_evs) or 1
    if placement_info:
        total_nodes = int(placement_info.get("nodes", 0))
        cpu_nodes = int(placement_info.get("cpu_nodes", 0))
        ep_count = max(0, total_nodes - cpu_nodes)
        heavy = placement_info.get("cpu_heavy", [])
        heavy_str = f", heavy CPU: {','.join(heavy)}" if heavy else ""
        placement_str = (
            f"{backend} {ep_count}/{total_nodes} ops ({cpu_nodes} CPU fallback{heavy_str})"
        )
    else:
        providers = sorted(
            {
                str(e.get("args", {}).get("provider"))
                for e in node_evs
                if e.get("args", {}).get("provider")
            }
        )
        placement_str = ", ".join(providers) if providers else backend

    extra: dict[str, Any] = {}
    if qnn_csv_path is not None:
        extra["qnn"] = _parse_qnn_csv(qnn_csv_path)
    if npu_busy_us is not None:
        extra["npu_busy_us"] = npu_busy_us
    if fdinfo_compute_ns is not None:
        extra["fdinfo_compute_ns"] = fdinfo_compute_ns

    pf_events: list[dict[str, Any]] = []
    for e in all_events:
        if "ts" in e and e.get("ph") in ("X", "B", "E", "i"):
            copied = dict(e)
            copied["ts"] = round(float(e["ts"]) - w0, 2)
            pf_events.append(copied)

    if npu_perfetto_path is not None and npu_perfetto_path.is_file():
        npu_doc = _load_json_or_gz(npu_perfetto_path)
        npu_evs = npu_doc.get("traceEvents", []) if isinstance(npu_doc, dict) else npu_doc
        if isinstance(npu_evs, list):
            for e in npu_evs:
                if isinstance(e, dict) and e.get("ph") in ("X", "B", "E", "i"):
                    copied = dict(e)
                    copied["tid"] = f"NPU:{copied.get('tid', 'hw')}"
                    pf_events.append(copied)

    mem_peak_dict = dict(memory_peak or {})
    if memory_peak_mb is not None and "peak_mb" not in mem_peak_dict:
        mem_peak_dict["peak_mb"] = memory_peak_mb

    summary = TraceSummary(
        platform=platform,
        backend=backend,
        model=sanitize_model_name(model),
        tiles=n_tiles,
        window_ms=round(span_ms, 1),
        accel_busy_pct=accel_busy_pct,
        tile_gap_median_ms=round(statistics.median(gaps_ms), 2) if gaps_ms else 0.0,
        tile_gap_total_ms=round(sum(gaps_ms), 1),
        kernels_or_encoders_per_tile=round(len(node_evs) / max(1, n_tiles), 1),
        copies_per_tile="2 host (tensor->numpy / numpy->tensor)",
        placement=placement_str,
        memory_peak_mb=memory_peak_mb,
        memory_peak=mem_peak_dict,
        tile_wall_ms=tile_wall_ms or _wall_stats([float(e["dur"]) / 1e3 for e in run_evs]),
        extra=extra,
    )
    return summary, pf_events


# ---------------------------------------------------------------------------
# 4. NVIDIA Nsight Systems SQLite export -> Summary + Perfetto JSON
# ---------------------------------------------------------------------------
def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def summarize_nsys_sqlite(
    sqlite_path: Path,
    *,
    platform: str = "windows-cuda",
    backend: str = "nvidia-nsys-cuda",
    model: str = "unknown",
    tiles: int | None = None,
    memory_peak_mb: float | None = None,
    memory_peak: dict[str, Any] | None = None,
) -> tuple[TraceSummary, list[dict[str, Any]]]:
    """Summarize an ``nsys export --type sqlite`` database and emit Perfetto events."""
    conn = sqlite3.connect(str(sqlite_path))
    try:
        string_map: dict[int, str] = {}
        if _table_exists(conn, "StringIds"):
            for sid, val in conn.execute("SELECT id, value FROM StringIds"):
                string_map[int(sid)] = str(val)

        kernels: list[tuple[int, int, str, int]] = []
        if _table_exists(conn, "CUPTI_ACTIVITY_KIND_KERNEL"):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(CUPTI_ACTIVITY_KIND_KERNEL)")}
            name_col = (
                "shortName"
                if "shortName" in cols
                else ("demangledName" if "demangledName" in cols else "name")
            )
            stream_col = "streamId" if "streamId" in cols else "0"
            for start, end, name_id, stream_id in conn.execute(
                f"SELECT start, end, {name_col}, {stream_col} FROM CUPTI_ACTIVITY_KIND_KERNEL"
            ):
                kname = (
                    string_map.get(int(name_id), str(name_id))
                    if isinstance(name_id, int)
                    else str(name_id)
                )
                kernels.append((int(start), int(end), kname, int(stream_id or 0)))

        memcpys: list[tuple[int, int, int, int, int]] = []
        if _table_exists(conn, "CUPTI_ACTIVITY_KIND_MEMCPY"):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(CUPTI_ACTIVITY_KIND_MEMCPY)")}
            kind_col = "copyKind" if "copyKind" in cols else "0"
            bytes_col = "bytes" if "bytes" in cols else "0"
            stream_col = "streamId" if "streamId" in cols else "0"
            for start, end, kind, nbytes, stream_id in conn.execute(
                f"SELECT start, end, {kind_col}, {bytes_col}, {stream_col} FROM CUPTI_ACTIVITY_KIND_MEMCPY"
            ):
                memcpys.append(
                    (int(start), int(end), int(kind or 0), int(nbytes or 0), int(stream_id or 0))
                )

        nvtx_ranges: list[tuple[int, int, str]] = []
        if _table_exists(conn, "NVTX_EVENTS"):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(NVTX_EVENTS)")}
            text_col = "text" if "text" in cols else ("textId" if "textId" in cols else "NULL")
            end_col = "end" if "end" in cols else "start"
            for start, end, text_val in conn.execute(
                f"SELECT start, {end_col}, {text_col} FROM NVTX_EVENTS WHERE {end_col} IS NOT NULL AND {end_col} >= start"
            ):
                if isinstance(text_val, int):
                    label = string_map.get(text_val, str(text_val))
                else:
                    label = str(text_val or "")
                if label:
                    nvtx_ranges.append((int(start), int(end), label))
    finally:
        conn.close()

    tile_ranges = [r for r in nvtx_ranges if r[2].startswith("tile")]
    if tile_ranges:
        w0 = min(r[0] for r in tile_ranges)
        w1 = max(r[1] for r in tile_ranges)
    else:
        all_pts = [(s, e) for s, e, _, _ in kernels] + [(s, e) for s, e, _, _, _ in memcpys]
        if not all_pts:
            raise ValueError(f"No CUDA kernel or memcpy rows found in {sqlite_path}")
        w0 = min(s for s, _ in all_pts)
        w1 = max(e for _, e in all_pts)

    kernels_w = [k for k in kernels if w0 <= k[0] <= w1]
    memcpys_w = [m for m in memcpys if w0 <= m[0] <= w1]
    merged_ns = merge_intervals(
        [(s, e) for s, e, _, _ in kernels_w] + [(s, e) for s, e, _, _, _ in memcpys_w]
    )
    busy_ns = sum(b - a for a, b in merged_ns)
    span_ns = max(1, w1 - w0)
    gap_pairs_ms = [
        ((merged_ns[i - 1][1] - w0) / 1e6, (merged_ns[i][0] - w0) / 1e6)
        for i in range(1, len(merged_ns))
        if merged_ns[i][0] > merged_ns[i - 1][1]
    ]
    tile_gaps_ms = _select_tile_gaps([b - a for a, b in gap_pairs_ms])

    # NVTX gap attribution (ms coordinates relative to w0)
    nvtx_rel = [
        {"start_ms": (s - w0) / 1e6, "end_ms": (e - w0) / 1e6, "name": lbl, "message": ""}
        for s, e, lbl in nvtx_ranges
        if e > w0 and s < w1
    ]
    gap_attribution = _attribute_apple_gaps(gap_pairs_ms, nvtx_rel, span_ns / 1e6)

    n_tiles = tiles or len(tile_ranges) or 1
    h2d_mb = sum(b for _, _, kind, b, _ in memcpys_w if kind == 1) / 1e6
    d2h_mb = sum(b for _, _, kind, b, _ in memcpys_w if kind == 2) / 1e6

    pf_events: list[dict[str, Any]] = []
    for s, e, name, stream in kernels_w:
        pf_events.append(
            {
                "ph": "X",
                "cat": "cuda_kernel",
                "name": name,
                "pid": 1,
                "tid": f"GPU:compute stream={stream}",
                "ts": round((s - w0) / 1e3, 2),
                "dur": round((e - s) / 1e3, 2),
            }
        )
    for s, e, kind, nbytes, stream in memcpys_w:
        kind_lbl = {1: "HtoD", 2: "DtoH", 8: "DtoD"}.get(kind, f"kind={kind}")
        pf_events.append(
            {
                "ph": "X",
                "cat": "gpu_memcpy",
                "name": f"Memcpy {kind_lbl}",
                "pid": 1,
                "tid": f"GPU:copy stream={stream}",
                "ts": round((s - w0) / 1e3, 2),
                "dur": round((e - s) / 1e3, 2),
                "args": {"bytes": nbytes},
            }
        )
    for s, e, lbl in nvtx_ranges:
        if e > w0 and s < w1:
            pf_events.append(
                {
                    "ph": "X",
                    "cat": "nvtx",
                    "name": lbl,
                    "pid": 1,
                    "tid": "CPU:phase",
                    "ts": round((s - w0) / 1e3, 2),
                    "dur": round((e - s) / 1e3, 2),
                }
            )

    mem_peak_dict = dict(memory_peak or {})
    if memory_peak_mb is not None and "peak_mb" not in mem_peak_dict:
        mem_peak_dict["peak_mb"] = memory_peak_mb

    summary = TraceSummary(
        platform=platform,
        backend=backend,
        model=sanitize_model_name(model),
        tiles=n_tiles,
        window_ms=round(span_ns / 1e6, 1),
        accel_busy_pct=round(100.0 * busy_ns / span_ns, 1),
        tile_gap_median_ms=round(statistics.median(tile_gaps_ms), 2) if tile_gaps_ms else 0.0,
        tile_gap_total_ms=round(sum(tile_gaps_ms), 1),
        kernels_or_encoders_per_tile=round(len(kernels_w) / max(1, n_tiles), 1),
        copies_per_tile=f"{len(memcpys_w) / n_tiles:.1f} ({h2d_mb / n_tiles:.2f} H2D + {d2h_mb / n_tiles:.2f} D2H MB)",
        placement="GPU 100% (CUDA)",
        memory_peak_mb=memory_peak_mb,
        gap_attribution=gap_attribution,
        memory_peak=mem_peak_dict,
    )
    return summary, pf_events


# ---------------------------------------------------------------------------
# 5. AMD rocprofv3 CSV / sysfs telemetry summarizer
# ---------------------------------------------------------------------------
def _parse_telemetry_csv(csv_path: Path) -> dict[str, Any]:
    if not csv_path.is_file():
        return {}
    busy_vals: list[float] = []
    vram_vals: list[float] = []
    power_vals: list[float] = []
    with csv_path.open("r", encoding="utf-8", errors="replace") as handle:
        for row in csv.DictReader(handle):
            for key, target in (
                ("busy", busy_vals),
                ("vram_used_mb", vram_vals),
                ("power_avg_w", power_vals),
            ):
                val = row.get(key, "")
                try:
                    if val != "":
                        target.append(float(val))
                except ValueError:
                    pass
    return {
        "samples": max(len(busy_vals), len(vram_vals)),
        "busy_mean_pct": round(statistics.fmean(busy_vals), 1) if busy_vals else None,
        "vram_peak_mb": round(max(vram_vals), 1) if vram_vals else None,
        "power_mean_w": round(statistics.fmean(power_vals), 1) if power_vals else None,
    }


def summarize_rocprofv3(
    input_dir: Path,
    *,
    platform: str = "linux-rocm",
    backend: str = "rocprofv3-rocm",
    model: str = "unknown",
    tiles: int | None = None,
    telemetry_csv: Path | None = None,
    memory_peak_mb: float | None = None,
    memory_peak: dict[str, Any] | None = None,
) -> tuple[TraceSummary, list[dict[str, Any]]]:
    """Summarize rocprofv3 CSV outputs and optional 10 Hz sysfs telemetry CSV."""
    kernel_csvs = sorted(input_dir.glob("*kernel_trace*.csv"))
    memcpy_csvs = sorted(input_dir.glob("*memory_copy_trace*.csv"))
    marker_csvs = sorted(input_dir.glob("*marker*trace*.csv"))

    kernels: list[tuple[int, int, str]] = []
    for path in kernel_csvs:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for row in csv.DictReader(handle):
                s_str = (
                    row.get("Start_Timestamp")
                    or row.get("Start_Timestamp_ns")
                    or row.get("start")
                    or ""
                )
                e_str = (
                    row.get("End_Timestamp") or row.get("End_Timestamp_ns") or row.get("end") or ""
                )
                name = row.get("Kernel_Name") or row.get("Name") or row.get("name") or "kernel"
                if s_str and e_str:
                    kernels.append((int(float(s_str)), int(float(e_str)), name))

    memcpys: list[tuple[int, int, str, int]] = []
    for path in memcpy_csvs:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for row in csv.DictReader(handle):
                s_str = (
                    row.get("Start_Timestamp")
                    or row.get("Start_Timestamp_ns")
                    or row.get("start")
                    or ""
                )
                e_str = (
                    row.get("End_Timestamp") or row.get("End_Timestamp_ns") or row.get("end") or ""
                )
                name = row.get("Direction") or row.get("Name") or "memcpy"
                b_str = row.get("Size") or row.get("Bytes") or row.get("bytes") or "0"
                if s_str and e_str:
                    memcpys.append(
                        (int(float(s_str)), int(float(e_str)), name, int(float(b_str or 0)))
                    )

    markers: list[tuple[int, int, str]] = []
    for path in marker_csvs:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for row in csv.DictReader(handle):
                s_str = row.get("Start_Timestamp") or row.get("start") or ""
                e_str = row.get("End_Timestamp") or row.get("end") or ""
                name = row.get("Name") or row.get("Message") or ""
                if s_str and e_str and name:
                    markers.append((int(float(s_str)), int(float(e_str)), name))

    tel = _parse_telemetry_csv(telemetry_csv) if telemetry_csv else {}
    peak_mb = memory_peak_mb if memory_peak_mb is not None else tel.get("vram_peak_mb")

    all_pts = [(s, e) for s, e, _ in kernels] + [(s, e) for s, e, _, _ in memcpys]
    if not all_pts:
        raise ValueError(f"No rocprofv3 kernel/memcpy CSV rows found in {input_dir}")
    w0 = min(s for s, _ in all_pts)
    w1 = max(e for _, e in all_pts)
    merged_ns = merge_intervals(all_pts)
    busy_ns = sum(b - a for a, b in merged_ns)
    span_ns = max(1, w1 - w0)
    tile_gaps_ms = _select_tile_gaps(
        [(merged_ns[i][0] - merged_ns[i - 1][1]) / 1e6 for i in range(1, len(merged_ns))]
    )

    n_tiles = tiles or sum(1 for _, _, name in markers if name.startswith("tile")) or 1
    h2d_mb = sum(b for _, _, name, b in memcpys if "HtoD" in name or "HostToDevice" in name) / 1e6
    d2h_mb = sum(b for _, _, name, b in memcpys if "DtoH" in name or "DeviceToHost" in name) / 1e6

    pf_events: list[dict[str, Any]] = [
        {
            "ph": "X",
            "cat": "rocm_kernel",
            "name": name,
            "pid": 1,
            "tid": "GPU:compute",
            "ts": round((s - w0) / 1e3, 2),
            "dur": round((e - s) / 1e3, 2),
        }
        for s, e, name in kernels
    ]
    for s, e, name, nbytes in memcpys:
        pf_events.append(
            {
                "ph": "X",
                "cat": "gpu_memcpy",
                "name": name,
                "pid": 1,
                "tid": "GPU:copy",
                "ts": round((s - w0) / 1e3, 2),
                "dur": round((e - s) / 1e3, 2),
                "args": {"bytes": nbytes},
            }
        )
    for s, e, name in markers:
        pf_events.append(
            {
                "ph": "X",
                "cat": "roctx",
                "name": name,
                "pid": 1,
                "tid": "CPU:phase",
                "ts": round((s - w0) / 1e3, 2),
                "dur": round((e - s) / 1e3, 2),
            }
        )

    mem_peak_dict = dict(memory_peak or {})
    if peak_mb is not None and "vram_mb" not in mem_peak_dict:
        mem_peak_dict["vram_mb"] = peak_mb

    summary = TraceSummary(
        platform=platform,
        backend=backend,
        model=sanitize_model_name(model),
        tiles=n_tiles,
        window_ms=round(span_ns / 1e6, 1),
        accel_busy_pct=round(100.0 * busy_ns / span_ns, 1),
        tile_gap_median_ms=round(statistics.median(tile_gaps_ms), 2) if tile_gaps_ms else 0.0,
        tile_gap_total_ms=round(sum(tile_gaps_ms), 1),
        kernels_or_encoders_per_tile=round(len(kernels) / max(1, n_tiles), 1),
        copies_per_tile=f"{len(memcpys) / n_tiles:.1f} ({h2d_mb / n_tiles:.2f} H2D + {d2h_mb / n_tiles:.2f} D2H MB)",
        placement="GPU 100% (HIP/ROCm)",
        memory_peak_mb=peak_mb,
        memory_peak=mem_peak_dict,
        extra={"telemetry": tel} if tel else {},
    )
    return summary, pf_events


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize a captured LocalSR trace offline.")
    parser.add_argument("kind", choices=("kineto", "xctrace", "onnx", "nsys", "rocprofv3"))
    parser.add_argument("input_path", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--model", default="unknown")
    parser.add_argument("--platform", default="")
    parser.add_argument("--backend", default="")
    parser.add_argument("--tiles", type=int, default=None)
    parser.add_argument("--peak-mem-mb", type=float, default=None)
    args = parser.parse_args(argv)

    events: list[dict[str, Any]] | None = None
    if args.kind == "kineto":
        summary, events = summarize_kineto(
            args.input_path,
            platform=args.platform or "linux-rocm",
            backend=args.backend or "pytorch-rocm-fp32",
            model=args.model,
            memory_peak_mb=args.peak_mem_mb,
        )
    elif args.kind == "xctrace":
        summary, events = summarize_xctrace_xml(
            args.input_path,
            backend=args.backend or "pytorch-mps-fp16",
            model=args.model,
            tiles=args.tiles,
            memory_peak_mb=args.peak_mem_mb,
        )
    elif args.kind == "onnx":
        paths = (
            sorted(args.input_path.glob("*.json"))
            if args.input_path.is_dir()
            else [args.input_path]
        )
        summary, events = summarize_onnx(
            paths,
            platform=args.platform or "linux-x86_64",
            backend=args.backend or "onnx-openvino",
            model=args.model,
            tiles=args.tiles,
            memory_peak_mb=args.peak_mem_mb,
        )
    elif args.kind == "nsys":
        summary, events = summarize_nsys_sqlite(
            args.input_path,
            platform=args.platform or "windows-cuda",
            backend=args.backend or "nvidia-nsys-cuda",
            model=args.model,
            tiles=args.tiles,
            memory_peak_mb=args.peak_mem_mb,
        )
    else:
        summary, events = summarize_rocprofv3(
            args.input_path,
            platform=args.platform or "linux-rocm",
            backend=args.backend or "rocprofv3-rocm",
            model=args.model,
            tiles=args.tiles,
            memory_peak_mb=args.peak_mem_mb,
        )

    args.out.mkdir(parents=True, exist_ok=True)
    if events is not None:
        sz = write_perfetto_trace(args.out / "trace.json.gz", events)
        summary.artifact_sizes_mb["trace_json_gz"] = sz
    write_summary(args.out, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
