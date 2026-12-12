"""PyTorch Kineto (torch.profiler) backend for CPU, CUDA, and ROCm."""

from __future__ import annotations

import gzip
import json
import os
import resource
import sys
from contextlib import nullcontext
from pathlib import Path
from typing import Any

from ..schema import TraceSummary, write_perfetto_trace, write_summary
from ..summarize import summarize_kineto
from ..workload import (
    PhaseHooks,
    install_audit_hook,
    redirect_cache_env,
    run_bounded_workload,
)


def _host_rss_mb() -> float:
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
    except Exception:
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
        return round(ru / divisor, 1)


def run_kineto_backend(
    *,
    out_dir: Path,
    backend: str,
    device_str: str,
    model_arg: str,
    precision: str = "auto",
    tile_size: int = 256,
    halo: int = 16,
    wait_tiles: int = 2,
    warmup_tiles: int = 1,
    active_tiles: int = 8,
    image_path: Path | None = None,
    profile_memory: bool = False,
    with_stack: bool = True,
    keep_raw: bool = False,
    platform_label: str = "",
) -> TraceSummary:
    """Capture a bounded torch.profiler Kineto trace and summarize into summary.{json,md}."""
    import torch

    redirect_cache_env(out_dir)
    install_audit_hook()

    is_gpu = backend in ("cuda", "rocm") and torch.cuda.is_available()
    activities = [torch.profiler.ProfilerActivity.CPU]
    if is_gpu:
        activities.append(torch.profiler.ProfilerActivity.CUDA)
        torch.cuda.reset_peak_memory_stats()

    raw_json = out_dir / "raw" / "kineto_trace.json"
    if raw_json.exists():
        raw_json.unlink()

    exported_paths: list[Path] = []

    def on_trace_ready(prof: torch.profiler.profile) -> None:
        prof.export_chrome_trace(str(raw_json))
        exported_paths.append(raw_json)

    # Ensure at least 1 warmup step when active_tiles > 0 so Kineto records cleanly.
    effective_warmup = max(1, warmup_tiles)
    sched = torch.profiler.schedule(
        wait=wait_tiles,
        warmup=effective_warmup,
        active=active_tiles,
        repeat=1,
    )

    nvtx_enabled = is_gpu and hasattr(torch.cuda, "nvtx")
    active_phase_ctxs: dict[str, Any] = {}

    def on_tile_begin(idx: int, detail: str) -> None:
        if nvtx_enabled:
            torch.cuda.nvtx.range_push(detail)

    def on_tile_end(_idx: int) -> None:
        if nvtx_enabled:
            torch.cuda.nvtx.range_pop()

    def on_phase_begin(phase: str, detail: str) -> None:
        if nvtx_enabled:
            torch.cuda.nvtx.range_push(f"{phase}|{detail}")
        ctx = torch.profiler.record_function(f"localsr:{phase}")
        ctx.__enter__()
        active_phase_ctxs[phase] = ctx

    def on_phase_end(phase: str) -> None:
        ctx = active_phase_ctxs.pop(phase, None)
        if ctx is not None:
            ctx.__exit__(None, None, None)
        if nvtx_enabled:
            torch.cuda.nvtx.range_pop()

    prof_ctx = torch.profiler.profile(
        activities=activities,
        schedule=sched,
        on_trace_ready=on_trace_ready,
        record_shapes=True,
        profile_memory=profile_memory,
        with_stack=with_stack,
    )

    with prof_ctx as prof:
        hooks = PhaseHooks(
            on_tile_begin=on_tile_begin,
            on_tile_end=on_tile_end,
            on_phase_begin=on_phase_begin,
            on_phase_end=on_phase_end,
            on_step=prof.step,
        )
        res = run_bounded_workload(
            out_dir=out_dir,
            model_arg=model_arg,
            device_str=device_str,
            precision_str=precision,
            tile_size=tile_size,
            halo=halo,
            wait_tiles=wait_tiles,
            warmup_tiles=effective_warmup,
            active_tiles=active_tiles,
            image_path=image_path,
            hooks=hooks,
            count_transfers=False,
        )

    if not exported_paths or not raw_json.is_file():
        raise RuntimeError(
            "torch.profiler did not emit a trace; verify wait + warmup + active steps completed."
        )

    host_rss = _host_rss_mb()
    memory_peak: dict[str, Any] = {"host_rss_mb": host_rss}
    peak_mem_mb = host_rss
    if is_gpu:
        vram_alloc = round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
        vram_res = round(torch.cuda.max_memory_reserved() / (1024 * 1024), 1)
        memory_peak["device_allocated_mb"] = vram_alloc
        memory_peak["device_reserved_mb"] = vram_res
        peak_mem_mb = vram_alloc

    plat = platform_label or (
        f"{sys.platform}-{os.uname().machine}" if hasattr(os, "uname") else sys.platform
    )
    if backend == "rocm":
        plat = platform_label or "linux-rocm"
    elif backend == "cuda":
        plat = platform_label or ("windows-cuda" if sys.platform == "win32" else "linux-cuda")

    prec_short = res.precision_used.replace("torch.", "")
    backend_label = {
        "rocm": f"pytorch-rocm-{prec_short}",
        "cuda": f"pytorch-cuda-{prec_short}",
        "cpu": f"pytorch-cpu-{prec_short}",
    }.get(backend, f"pytorch-{backend}-{prec_short}")

    summary, raw_events = summarize_kineto(
        raw_json,
        platform=plat,
        backend=backend_label,
        model=res.model_name,
        memory_peak_mb=peak_mem_mb,
        memory_peak=memory_peak,
        tile_wall_ms=res.tile_wall_ms,
    )

    # Preserve Kineto metadata (deviceProperties, etc.) when compressing to trace.json.gz.
    raw_doc = json.loads(raw_json.read_text(encoding="utf-8"))
    meta = (
        {k: v for k, v in raw_doc.items() if k != "traceEvents"}
        if isinstance(raw_doc, dict)
        else {}
    )
    trace_gz = out_dir / "trace.json.gz"
    if isinstance(raw_doc, dict):
        trace_gz_mb = write_perfetto_trace(trace_gz, raw_events, metadata=meta)
    else:
        with gzip.open(trace_gz, "wt", encoding="utf-8") as handle:
            json.dump({"traceEvents": raw_events}, handle)
        trace_gz_mb = round(trace_gz.stat().st_size / (1024 * 1024), 3)

    raw_mb = round(raw_json.stat().st_size / (1024 * 1024), 2)
    if not keep_raw:
        raw_json.unlink(missing_ok=True)
    summary.artifact_sizes_mb = {"raw_kineto_mb": raw_mb, "trace_json_gz_mb": trace_gz_mb}

    write_summary(out_dir, summary)
    return summary


# Keep nullcontext referenced cleanly if callers inspect module context helpers.
_UNUSED_CTX = nullcontext
