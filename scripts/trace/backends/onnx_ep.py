"""Unified ONNX Runtime EP tracer (OpenVINO, DirectML, QNN, CPU) via external wrappers."""

from __future__ import annotations

import functools
import glob
import json
import os
import resource
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from ..schema import TraceSummary, write_perfetto_trace, write_summary
from ..summarize import summarize_onnx
from ..workload import (
    REPO_ROOT,
    PhaseHooks,
    install_audit_hook,
    redirect_cache_env,
    run_bounded_workload,
)


def _read_linux_npu_busy_us() -> int | None:
    for path in sorted(glob.glob("/sys/class/accel/accel*/device/npu_busy_time_us")):
        try:
            return int(Path(path).read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
    return None


def _read_linux_fdinfo_compute_ns(pid: int) -> int | None:
    if sys.platform != "linux":
        return None
    total = 0
    found = False
    for path in glob.glob(f"/proc/{pid}/fdinfo/*"):
        try:
            text = Path(path).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if line.startswith("drm-engine-compute:"):
                parts = line.split()
                if len(parts) >= 2:
                    try:
                        total += int(parts[1])
                        found = True
                    except ValueError:
                        pass
    return total if found else None


def _host_rss_mb() -> float:
    try:
        import psutil

        return round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
    except Exception:
        ru = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
        return round(ru / divisor, 1)


@contextmanager
def wrap_onnx_profiling(
    out_dir: Path,
    *,
    qnn_level: str | None = None,
    npu_task_trace: bool = False,
    allow_cpu_route: bool = False,
):
    """Externally wrap _OnnxImage without altering src/localsr/core/onnx_runtime.py.

    Retains ORT Chrome trace JSONs across tiles (which _close_profile normally deletes
    after tile 0) and captures session _placement() metadata.
    """
    src_path = str(REPO_ROOT / "src")
    if src_path not in sys.path:
        sys.path.insert(0, src_path)

    from localsr.core import inference, onnx_runtime

    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    captured: dict[str, Any] = {
        "ort_jsons": [],
        "placements": [],
        "deferred_states": [],
        "qnn_csv": None,
        "npu_perfetto": None,
    }

    prev_npu_prof = os.environ.get("NPU_PRINT_PROFILING")
    if npu_task_trace:
        os.environ["NPU_PRINT_PROFILING"] = "JSON"

    orig_provider_options = onnx_runtime._provider_options
    orig_create = onnx_runtime._OnnxImage._create
    orig_close_profile = onnx_runtime._OnnxImage._close_profile
    orig_release_session = onnx_runtime._OnnxImage._release_session
    orig_onnx_route = inference._onnx_route

    @functools.wraps(orig_provider_options)
    def wrapped_provider_options(route, options, keep=frozenset()):
        opts = orig_provider_options(route, options, keep=keep)
        if route.provider == "QNNExecutionProvider" and qnn_level:
            csv_path = raw_dir / "qnn_profile.csv"
            opts["profiling_level"] = qnn_level
            opts["profiling_file_path"] = str(csv_path)
            captured["qnn_csv"] = csv_path
        return opts

    @functools.wraps(orig_create)
    def wrapped_create(self, graph, config, graph_hash=""):
        if qnn_level == "optrace" and self.provider == "QNNExecutionProvider":
            resolved_hash = graph_hash or ""
            if resolved_hash:
                ctx = onnx_runtime._qnn_context_path(self.route, resolved_hash, config[0])
                ctx.unlink(missing_ok=True)
        session, trace = orig_create(self, graph, config, graph_hash=graph_hash)
        placement = onnx_runtime._placement(session, self.provider)
        if placement is not None:
            captured["placements"].append(placement)
        return session, trace

    def _save_ort_profile_file(profile_path_str: str | None) -> None:
        if not profile_path_str:
            return
        src = Path(profile_path_str)
        if src.is_file():
            dst = raw_dir / f"ort_profile_{len(captured['ort_jsons'])}.json"
            shutil.copy2(src, dst)
            captured["ort_jsons"].append(dst)

    @functools.wraps(orig_close_profile)
    def wrapped_close_profile(self, state):
        placement = state.get("placement")
        session = state.get("session")
        trace = state.get("trace")
        if (
            trace is not None
            and session is not None
            and placement is not None
            and placement.get("nodes", 0) > placement.get("cpu_nodes", 0)
        ):
            # Keep ORT profiling open across all active tiles; flush in finally.
            state["_deferred_trace"] = state.pop("trace")
            captured["deferred_states"].append(state)
            return {self.provider}

        if trace is not None and session is not None:
            state.pop("trace", None)
            try:
                prof_path = session.end_profiling()
                _save_ort_profile_file(prof_path)
                events = json.loads(Path(prof_path).read_text(encoding="utf-8"))
                return {
                    ev.get("args", {}).get("provider")
                    for ev in events
                    if ev.get("args", {}).get("provider")
                }
            except Exception:
                return None
            finally:
                trace.cleanup()
        return orig_close_profile(self, state)

    @staticmethod
    @functools.wraps(orig_release_session)
    def wrapped_release_session(state):
        deferred = state.pop("_deferred_trace", None)
        session = state.get("session")
        if deferred is not None and session is not None:
            try:
                prof_path = session.end_profiling()
                _save_ort_profile_file(prof_path)
            except Exception:
                pass
            finally:
                deferred.cleanup()
        return orig_release_session(state)

    def wrapped_onnx_route(device_str: str):
        if allow_cpu_route and device_str in ("onnx-cpu", "cpu:onnx"):
            return onnx_runtime.OnnxRoute(
                "CPUExecutionProvider",
                0,
                identity="cpu:0",
                label="CPU (ONNX)",
                persist=False,
                device=device_str,
                kind="CPU",
            )
        return orig_onnx_route(device_str)

    onnx_runtime._provider_options = wrapped_provider_options
    onnx_runtime._OnnxImage._create = wrapped_create  # type: ignore[method-assign]
    onnx_runtime._OnnxImage._close_profile = wrapped_close_profile  # type: ignore[method-assign]
    onnx_runtime._OnnxImage._release_session = wrapped_release_session  # type: ignore[method-assign]
    if allow_cpu_route:
        inference._onnx_route = wrapped_onnx_route

    try:
        yield captured
    finally:
        for state in captured["deferred_states"]:
            deferred = state.pop("_deferred_trace", None)
            session = state.get("session")
            if session is not None:
                try:
                    prof_path = session.end_profiling()
                    _save_ort_profile_file(prof_path)
                except Exception:
                    pass
            if deferred is not None:
                deferred.cleanup()

        onnx_runtime._provider_options = orig_provider_options
        onnx_runtime._OnnxImage._create = orig_create  # type: ignore[method-assign]
        onnx_runtime._OnnxImage._close_profile = orig_close_profile  # type: ignore[method-assign]
        onnx_runtime._OnnxImage._release_session = staticmethod(orig_release_session)  # type: ignore[method-assign]
        inference._onnx_route = orig_onnx_route

        if prev_npu_prof is None:
            os.environ.pop("NPU_PRINT_PROFILING", None)
        else:
            os.environ["NPU_PRINT_PROFILING"] = prev_npu_prof


def _maybe_convert_qnn_optrace(raw_dir: Path, csv_path: Path | None) -> Path | None:
    if csv_path is None:
        return None
    qnn_log = csv_path.with_name(f"{csv_path.stem}_qnn.log")
    if not qnn_log.is_file():
        return None
    sdk_root = os.environ.get("QNN_SDK_ROOT", "")
    viewer = shutil.which("qnn-profile-viewer.exe") or (
        str(Path(sdk_root) / "bin" / "aarch64-windows-msvc" / "qnn-profile-viewer.exe")
        if sdk_root
        else ""
    )
    if viewer and Path(viewer).is_file() and sdk_root:
        reader = (
            Path(sdk_root) / "lib" / "aarch64-windows-msvc" / "QnnHtpOptraceProfilingReader.dll"
        )
        out_json = raw_dir / "qnn_optrace.json"
        if reader.is_file():
            subprocess.run(
                [
                    viewer,
                    "--reader",
                    str(reader),
                    "--input_log",
                    str(qnn_log),
                    "--output",
                    str(out_json),
                ],
                capture_output=True,
                check=False,
            )
            if out_json.is_file():
                return out_json
    return None


def run_onnx_backend(
    *,
    out_dir: Path,
    backend: str,
    device_str: str,
    model_arg: str,
    tile_size: int = 256,
    halo: int = 16,
    wait_tiles: int = 2,
    active_tiles: int = 8,
    image_path: Path | None = None,
    qnn_level: str = "detailed",
    npu_task_trace: bool = False,
    keep_raw: bool = False,
) -> TraceSummary:
    """Run an ONNX Runtime EP trace (OpenVINO, DirectML, QNN, or CPU) and summarize."""
    redirect_cache_env(out_dir)
    install_audit_hook()

    effective_device = device_str
    allow_cpu = False
    if backend == "onnx-cpu" or effective_device in ("cpu", "onnx-cpu"):
        effective_device = "onnx-cpu"
        allow_cpu = True

    npu_busy_0: int | None = None
    npu_busy_1: int | None = None
    fdinfo_0: int | None = None
    fdinfo_1: int | None = None
    win_t0 = 0.0
    win_t1 = 0.0

    def on_warmup_complete() -> None:
        nonlocal npu_busy_0, fdinfo_0, win_t0
        npu_busy_0 = _read_linux_npu_busy_us()
        fdinfo_0 = _read_linux_fdinfo_compute_ns(os.getpid())
        win_t0 = time.perf_counter()

    def on_job_end() -> None:
        nonlocal npu_busy_1, fdinfo_1, win_t1
        win_t1 = time.perf_counter()
        npu_busy_1 = _read_linux_npu_busy_us()
        fdinfo_1 = _read_linux_fdinfo_compute_ns(os.getpid())

    hooks = PhaseHooks(on_warmup_complete=on_warmup_complete, on_job_end=on_job_end)

    with wrap_onnx_profiling(
        out_dir,
        qnn_level=qnn_level if backend == "qnn" else None,
        npu_task_trace=npu_task_trace,
        allow_cpu_route=allow_cpu,
    ) as cap:
        res = run_bounded_workload(
            out_dir=out_dir,
            model_arg=model_arg,
            device_str=effective_device,
            precision_str="fp32",
            tile_size=tile_size,
            halo=halo,
            wait_tiles=wait_tiles,
            warmup_tiles=0,
            active_tiles=active_tiles,
            image_path=image_path,
            hooks=hooks,
            count_transfers=False,
        )

    placement = cap["placements"][-1] if cap["placements"] else None
    if placement is not None:
        (out_dir / "placement.json").write_text(json.dumps(placement, indent=2), encoding="utf-8")

    npu_busy_delta = (
        max(0, npu_busy_1 - npu_busy_0)
        if npu_busy_0 is not None and npu_busy_1 is not None
        else None
    )
    fdinfo_delta = (
        max(0, fdinfo_1 - fdinfo_0) if fdinfo_0 is not None and fdinfo_1 is not None else None
    )

    npu_perfetto = _maybe_convert_qnn_optrace(out_dir / "raw", cap.get("qnn_csv"))
    if npu_task_trace:
        # OpenVINO NPU_PRINT_PROFILING=JSON drops profiling_report*.json in CWD/cache.
        for cand in sorted(Path.cwd().glob("profiling_report*.json")):
            dst = out_dir / "raw" / cand.name
            shutil.move(str(cand), str(dst))
            npu_perfetto = dst

    backend_label = {
        "openvino": "onnx-openvino",
        "directml": "onnx-directml",
        "qnn": f"onnx-qnn-{qnn_level}",
        "onnx-cpu": "onnx-cpu",
    }.get(backend, f"onnx-{backend}")

    plat = f"{sys.platform}-{os.uname().machine}" if hasattr(os, "uname") else sys.platform
    host_rss = _host_rss_mb()
    summary, pf_events = summarize_onnx(
        cap["ort_jsons"],
        platform=plat,
        backend=backend_label,
        model=res.model_name,
        placement_info=placement,
        tiles=res.active_tiles,
        npu_perfetto_path=npu_perfetto,
        qnn_csv_path=cap.get("qnn_csv"),
        npu_busy_us=npu_busy_delta,
        fdinfo_compute_ns=fdinfo_delta,
        window_ms_override=(win_t1 - win_t0) * 1000.0 if win_t1 > win_t0 else None,
        memory_peak_mb=host_rss,
        memory_peak={"host_rss_mb": host_rss},
        tile_wall_ms=res.tile_wall_ms,
    )

    trace_gz = out_dir / "trace.json.gz"
    trace_gz_mb = write_perfetto_trace(trace_gz, pf_events)
    raw_bytes = sum(p.stat().st_size for p in cap["ort_jsons"] if p.is_file())
    if not keep_raw:
        for p in cap["ort_jsons"]:
            p.unlink(missing_ok=True)
    summary.artifact_sizes_mb = {
        "raw_ort_mb": round(raw_bytes / (1024 * 1024), 2),
        "trace_json_gz_mb": trace_gz_mb,
    }
    write_summary(out_dir, summary)
    return summary
