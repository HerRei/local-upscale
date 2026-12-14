"""Apple Silicon tracing backend: bounded xctrace, os_signpost shim, MLComputePlan, rusage v6."""

from __future__ import annotations

import argparse
import ctypes
import functools
import json
import os
import re
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _repo = Path(__file__).resolve().parents[3]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))
    __package__ = "scripts.trace.backends"

from ..schema import TraceSummary, sanitize_model_name, write_perfetto_trace, write_summary
from ..summarize import summarize_xctrace_xml
from ..workload import (
    REPO_ROOT,
    PhaseHooks,
    check_free_disk_gb,
    install_audit_hook,
    redirect_cache_env,
    run_bounded_workload,
    validate_out_dir,
)
from . import apple_power, apple_rusage

_MPS_PROFILER_ACTIVE_MODE: str | None = None
_MAX_RAW_TRACE_MB = 300.0


class SignpostEmitter:
    """Emit os_signpost begin/end intervals via the compiled C shim."""

    def __init__(self, cache_dir: Path | None) -> None:
        self._lib: Any = None
        if sys.platform != "darwin" or cache_dir is None:
            return
        try:
            dylib = apple_power.compile_c_shim("signpost.c", cache_dir, shared=True)
            lib = ctypes.CDLL(str(dylib))
            lib.lsr_signpost_init.argtypes = []
            lib.lsr_signpost_init.restype = None
            lib.lsr_signpost_begin.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
            lib.lsr_signpost_begin.restype = ctypes.c_uint64
            lib.lsr_signpost_end.argtypes = [ctypes.c_char_p, ctypes.c_uint64, ctypes.c_char_p]
            lib.lsr_signpost_end.restype = None
            lib.lsr_signpost_init()
            self._lib = lib
        except Exception:
            self._lib = None

    def begin(self, phase: str, detail: str = "") -> int:
        if self._lib is None:
            return 0
        return int(self._lib.lsr_signpost_begin(phase.encode("utf-8"), detail.encode("utf-8")))

    def end(self, phase: str, spid: int, detail: str = "") -> None:
        if self._lib is None or not spid:
            return
        self._lib.lsr_signpost_end(
            phase.encode("utf-8"), ctypes.c_uint64(spid), detail.encode("utf-8")
        )


def install_mps_profiler_reduction_workaround() -> None:
    """Guard two-pass MPS reductions against the PyTorch 2.13 MPSProfiler encoder SIGSEGV."""
    import torch

    orig_start = torch.mps.profiler.start
    orig_stop = torch.mps.profiler.stop

    def tracked_start(mode: str = "interval", wait_until_completed: bool = False) -> None:
        global _MPS_PROFILER_ACTIVE_MODE
        _MPS_PROFILER_ACTIVE_MODE = mode
        orig_start(mode=mode, wait_until_completed=wait_until_completed)

    def tracked_stop() -> None:
        global _MPS_PROFILER_ACTIVE_MODE
        _MPS_PROFILER_ACTIVE_MODE = None
        orig_stop()

    torch.mps.profiler.start = tracked_start  # type: ignore[assignment]
    torch.mps.profiler.stop = tracked_stop  # type: ignore[assignment]

    def guard_method(cls: Any, attr: str) -> None:
        orig = getattr(cls, attr)

        @functools.wraps(orig)
        def wrapped(self: Any, *args: Any, **kwargs: Any) -> Any:
            mode = _MPS_PROFILER_ACTIVE_MODE
            if (
                mode is not None
                and isinstance(self, torch.Tensor)
                and self.is_mps
                and self.numel() > 1024
            ):
                orig_stop()
                try:
                    return orig(self, *args, **kwargs)
                finally:
                    orig_start(mode=mode, wait_until_completed=False)
            return orig(self, *args, **kwargs)

        setattr(cls, attr, wrapped)

    for name in ("all", "any", "amin", "amax", "sum", "mean"):
        guard_method(torch.Tensor, name)
        orig_fn = getattr(torch, name)

        def make_fn(ofn: Any) -> Any:
            @functools.wraps(ofn)
            def wrapped_fn(inp: Any, *args: Any, **kwargs: Any) -> Any:
                mode = _MPS_PROFILER_ACTIVE_MODE
                if (
                    mode is not None
                    and isinstance(inp, torch.Tensor)
                    and inp.is_mps
                    and inp.numel() > 1024
                ):
                    orig_stop()
                    try:
                        return ofn(inp, *args, **kwargs)
                    finally:
                        orig_start(mode=mode, wait_until_completed=False)
                return ofn(inp, *args, **kwargs)

            return wrapped_fn

        setattr(torch, name, make_fn(orig_fn))


def inspect_mlcomputeplan(
    compiled_dir: Path, units: tuple[str, ...] = ("CPU_AND_NE", "CPU_AND_GPU", "ALL")
) -> dict[str, Any]:
    """Run coremltools MLComputePlan on a compiled .mlmodelc directory without executing it."""
    import coremltools as ct
    from coremltools.models.compute_plan import MLComputePlan

    device_map = {
        "MLNeuralEngineComputeDevice": "ANE",
        "MLGPUComputeDevice": "GPU",
        "MLCPUComputeDevice": "CPU",
    }

    def dev_name(dev: Any) -> str:
        tname = type(dev).__name__
        return device_map.get(tname, tname)

    shapes: dict[str, str] = {}
    mil_file = compiled_dir / "model.mil"
    if mil_file.is_file():
        text = mil_file.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r"(tensor<[^>]*>)\s+([A-Za-z0-9_]+)\s*=", text):
            shapes[match.group(2)] = match.group(1)

    result: dict[str, Any] = {
        "program": compiled_dir.name,
        "coremltools": ct.__version__,
        "units": {},
    }
    for unit in units:
        t0 = time.perf_counter()
        plan = MLComputePlan.load_from_path(str(compiled_dir), getattr(ct.ComputeUnit, unit))
        load_s = time.perf_counter() - t0
        ops = plan.model_structure.program.functions["main"].block.operations
        rows: list[dict[str, Any]] = []
        for op in ops:
            usage = plan.get_compute_device_usage_for_mlprogram_operation(op)
            cost = plan.get_estimated_cost_for_mlprogram_operation(op)
            out_name = op.outputs[0].name if op.outputs else ""
            rows.append(
                {
                    "op": op.operator_name,
                    "output": out_name,
                    "shape": shapes.get(out_name, ""),
                    "preferred": dev_name(usage.preferred_compute_device) if usage else None,
                    "supported": (
                        sorted({dev_name(d) for d in usage.supported_compute_devices})
                        if usage
                        else []
                    ),
                    "cost": round(cost.weight, 6) if cost else None,
                }
            )
        counted = [r for r in rows if r["preferred"] is not None]
        by_dev = Counter(r["preferred"] for r in counted)
        cost_by_dev: dict[str, float] = defaultdict(float)
        for r in counted:
            cost_by_dev[str(r["preferred"])] += float(r["cost"] or 0.0)
        off_ane = [r for r in counted if r["preferred"] != "ANE"]
        result["units"][unit] = {
            "plan_load_s": round(load_s, 3),
            "ops_total": len(rows),
            "ops_with_device": len(counted),
            "ops_by_device": dict(by_dev),
            "cost_by_device": {k: round(v, 4) for k, v in cost_by_dev.items()},
            "op_types_off_ane": dict(Counter(r["op"] for r in off_ane)),
            "ane_unsupported_count": sum(1 for r in counted if "ANE" not in r["supported"]),
        }
    return result


def _dir_size_mb(path: Path) -> float:
    if not path.exists():
        return 0.0
    if path.is_file():
        return path.stat().st_size / (1024 * 1024)
    total = sum(p.stat().st_size for p in path.rglob("*") if p.is_file())
    return total / (1024 * 1024)


def cleanup_xctrace_temps(
    trace_path: Path | None,
    mark_mtime: float,
    *,
    keep_raw: bool = False,
    xml_dir: Path | None = None,
) -> dict[str, Any]:
    """Delete .trace / XML intermediates (unless keep_raw) and new Instruments temp files."""
    removed: list[str] = []
    if not keep_raw:
        if trace_path is not None and trace_path.exists():
            shutil.rmtree(trace_path, ignore_errors=True)
            removed.append(trace_path.name)
        if xml_dir is not None and xml_dir.exists():
            shutil.rmtree(xml_dir, ignore_errors=True)
            removed.append(xml_dir.name)

    if sys.platform != "darwin":
        return {"removed": removed}

    try:
        ut = Path(subprocess.check_output(["getconf", "DARWIN_USER_TEMP_DIR"], text=True).strip())
    except Exception:
        ut = Path("/tmp")
    try:
        uc = (
            Path(subprocess.check_output(["getconf", "DARWIN_USER_CACHE_DIR"], text=True).strip())
            / "com.apple.dt.InstrumentsCLI"
            / "path_manager"
        )
    except Exception:
        uc = Path("/tmp/nonexistent")

    for folder, pattern in ((ut, "instruments*.ktrace"), (uc, "xrtmp__*")):
        if not folder.is_dir():
            continue
        for item in folder.glob(pattern):
            try:
                if item.stat().st_mtime < mark_mtime - 2.0:
                    continue
                if item.is_file():
                    lsof_rc = subprocess.run(
                        ["lsof", str(item)], capture_output=True, check=False
                    ).returncode
                    if lsof_rc == 0:
                        continue
                    item.unlink(missing_ok=True)
                    removed.append(item.name)
                elif item.is_dir():
                    shutil.rmtree(item, ignore_errors=True)
                    removed.append(item.name)
            except OSError:
                pass
    return {"removed": removed}


def _export_xctrace_tables(trace_path: Path, xml_dir: Path) -> list[str]:
    xml_dir.mkdir(parents=True, exist_ok=True)
    toc_xml = subprocess.check_output(
        ["xcrun", "xctrace", "export", "--input", str(trace_path), "--toc"],
        text=True,
    )
    (xml_dir / "toc.xml").write_text(toc_xml, encoding="utf-8")
    root = ET.fromstring(toc_xml)
    wanted = {
        "metal-gpu-intervals",
        "metal-application-command-buffer-submissions",
        "ane-hw-intervals",
        "os-signpost",
        "coreml-os-signpost",
    }
    exported: list[str] = []
    seen_counts: dict[str, int] = defaultdict(int)
    for run_el in root.findall("run"):
        if run_el.get("number") != "1":
            continue
        for tbl in run_el.findall("data/table"):
            schema = tbl.get("schema") or ""
            if schema not in wanted:
                continue
            seen_counts[schema] += 1
            idx = seen_counts[schema]
            xpath = f'/trace-toc/run[@number="1"]/data/table[@schema="{schema}"][{idx}]'
            out_xml = xml_dir / f"r1_{schema}_{idx}.xml"
            with out_xml.open("w", encoding="utf-8") as handle:
                subprocess.run(
                    ["xcrun", "xctrace", "export", "--input", str(trace_path), "--xpath", xpath],
                    stdout=handle,
                    check=True,
                )
            exported.append(schema)
    return exported


def _execute_child_workload(args: argparse.Namespace) -> int:
    out_dir = validate_out_dir(args.out)
    redirect_cache_env(out_dir)
    install_audit_hook()

    if args.mps_op_signposts:
        install_mps_profiler_reduction_workaround()

    signposts = SignpostEmitter(out_dir / "cache")
    ior = apple_power.IOReportResidencySampler() if sys.platform == "darwin" else None
    rusage_before: dict[str, int] = {}
    rusage_after: dict[str, int] = {}
    ior_res: dict[str, Any] = {}
    ane_cpu_before = apple_rusage.ane_compiler_cpu_seconds()

    active_ids: dict[str, int] = {}
    mps_started = False

    def on_warmup_complete() -> None:
        nonlocal rusage_before, mps_started
        rusage_before = apple_rusage.snapshot()
        if ior is not None:
            ior.start()
        if args.mps_op_signposts:
            import torch

            torch.mps.profiler.start(mode="interval", wait_until_completed=False)
            mps_started = True
        active_ids["job"] = signposts.begin("job", args.backend)

    def on_tile_begin(idx: int, detail: str) -> None:
        active_ids[f"tile:{idx}"] = signposts.begin("tile", detail)
        if args.metal_capture_tile is not None and idx == args.metal_capture_tile:
            import torch

            cap_path = out_dir / "raw" / f"tile_{idx}.gputrace"
            torch.mps.profiler.metal_capture(str(cap_path))  # type: ignore[attr-defined]

    def on_tile_end(idx: int) -> None:
        if args.backend == "apple-mps":
            import torch

            torch.mps.synchronize()
        spid = active_ids.pop(f"tile:{idx}", 0)
        signposts.end("tile", spid, f"tile={idx}")

    def on_phase_begin(phase: str, detail: str) -> None:
        if rusage_before:
            active_ids[f"phase:{phase}"] = signposts.begin(phase, detail)

    def on_phase_end(phase: str) -> None:
        spid = active_ids.pop(f"phase:{phase}", 0)
        if spid:
            signposts.end(phase, spid, phase)

    def on_job_end() -> None:
        nonlocal rusage_after, ior_res
        if mps_started:
            import torch

            torch.mps.profiler.stop()
        if "job" in active_ids:
            signposts.end("job", active_ids.pop("job"), args.backend)
        if ior is not None:
            ior_res = ior.stop()
        rusage_after = apple_rusage.snapshot()

    hooks = PhaseHooks(
        on_warmup_complete=on_warmup_complete,
        on_tile_begin=on_tile_begin,
        on_tile_end=on_tile_end,
        on_phase_begin=on_phase_begin,
        on_phase_end=on_phase_end,
        on_job_end=on_job_end,
    )

    is_coreml = args.backend == "apple-coreml"
    res = run_bounded_workload(
        out_dir=out_dir,
        model_arg=args.model,
        device_str="mps",
        precision_str=args.precision,
        tile_size=args.tile,
        halo=args.halo,
        wait_tiles=args.wait_tiles,
        warmup_tiles=0,
        active_tiles=args.active_tiles,
        image_path=args.image,
        neural_engine_enabled=is_coreml,
        coreml_unit=args.coreml_unit if is_coreml else None,
        hooks=hooks,
        count_transfers=not is_coreml,
    )

    ane_cpu_after = apple_rusage.ane_compiler_cpu_seconds()
    ru_delta = apple_rusage.delta(rusage_before, rusage_after)
    metrics = {
        "pid": os.getpid(),
        "model_name": res.model_name,
        "architecture": res.architecture,
        "device_used": res.device_used,
        "precision_used": res.precision_used,
        "total_tiles_run": res.total_tiles_run,
        "active_tiles": res.active_tiles,
        "active_window_ms": res.active_window_ms,
        "tile_wall_ms": res.tile_wall_ms,
        "copies_per_tile": res.transfers.summary_str(res.active_tiles),
        "rusage": ru_delta,
        "ioreport": ior_res,
        "ane_compiler_cpu_delta_s": round(max(0.0, ane_cpu_after - ane_cpu_before), 2),
    }
    (out_dir / "raw" / "child_metrics.json").write_text(
        json.dumps(metrics, indent=2), encoding="utf-8"
    )
    return 0


def _find_compiled_mlmodelc(coreml_cache: Path) -> Path | None:
    if not coreml_cache.is_dir():
        return None
    candidates = sorted(coreml_cache.glob("*/*.mlmodelc")) + sorted(coreml_cache.glob("*.mlmodelc"))
    return candidates[-1] if candidates else None


def run_apple_backend(
    *,
    out_dir: Path,
    backend: str,
    model_arg: str,
    precision: str = "auto",
    tile_size: int = 512,
    halo: int = 16,
    wait_tiles: int = 2,
    active_tiles: int = 8,
    image_path: Path | None = None,
    coreml_unit: str = "CPU_AND_NE",
    use_xctrace: bool = True,
    mps_op_signposts: bool = False,
    metal_capture_tile: int | None = None,
    with_energy: bool = False,
    with_amc: bool = False,
    keep_raw: bool = False,
    window_s: int = 8,
    time_limit_s: int = 25,
) -> TraceSummary:
    """Run an Apple MPS or Core ML trace, export/summarize, and clean up raw traces."""
    if sys.platform != "darwin":
        raise RuntimeError(f"{backend} requires macOS")

    env_map = redirect_cache_env(out_dir)
    install_audit_hook()

    if use_xctrace:
        check_free_disk_gb(out_dir, min_gb=6.0)

    is_coreml = backend == "apple-coreml"
    # Pre-warm Core ML conversion/compile outside xctrace so recording stays short and bounded.
    if is_coreml and _find_compiled_mlmodelc(env_map["LOCALSR_COREML_CACHE"]) is None:
        run_bounded_workload(
            out_dir=out_dir,
            model_arg=model_arg,
            device_str="mps",
            precision_str=precision,
            tile_size=tile_size,
            halo=halo,
            wait_tiles=1,
            warmup_tiles=0,
            active_tiles=1,
            image_path=image_path,
            neural_engine_enabled=True,
            coreml_unit=coreml_unit,
        )

    compute_plan: dict[str, Any] | None = None
    if is_coreml:
        mlmodelc = _find_compiled_mlmodelc(env_map["LOCALSR_COREML_CACHE"])
        if mlmodelc is not None:
            compute_plan = inspect_mlcomputeplan(
                mlmodelc, units=(coreml_unit, "CPU_AND_GPU", "ALL")
            )
            (out_dir / "compute_plan.json").write_text(
                json.dumps(compute_plan, indent=2), encoding="utf-8"
            )

    smc_sampler: apple_power.SMCSampler | None = None
    idle_before_w = 0.0
    if with_energy:
        idle_before_w = apple_power.measure_smc_idle_watts(out_dir / "cache", duration_s=1.0)
        smc_sampler = apple_power.SMCSampler(out_dir / "cache", out_dir / "raw" / "smc.csv")
        smc_sampler.start()

    child_cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--child",
        "--out",
        str(out_dir),
        "--backend",
        backend,
        "--model",
        model_arg,
        "--precision",
        precision,
        "--tile",
        str(tile_size),
        "--halo",
        str(halo),
        "--wait-tiles",
        str(wait_tiles),
        "--active-tiles",
        str(active_tiles),
        "--coreml-unit",
        coreml_unit,
    ]
    if image_path is not None:
        child_cmd.extend(["--image", str(image_path)])
    if mps_op_signposts:
        child_cmd.append("--mps-op-signposts")
    if metal_capture_tile is not None:
        child_cmd.extend(["--metal-capture-tile", str(metal_capture_tile)])

    t_mark = time.time()
    trace_path = out_dir / "raw" / "capture.trace"
    xml_dir = out_dir / "raw" / "xml"
    if trace_path.exists():
        shutil.rmtree(trace_path, ignore_errors=True)

    run_t0 = time.time()
    try:
        if use_xctrace:
            instruments = (
                ["Neural Engine", "Core ML", "GPU", "os_signpost"]
                if is_coreml
                else ["GPU", "Metal Application", "os_signpost"]
            )
            xc_cmd = [
                "xcrun",
                "xctrace",
                "record",
                "--no-prompt",
                "--output",
                str(trace_path),
                "--window",
                f"{window_s}s",
                "--time-limit",
                f"{time_limit_s}s",
            ]
            for inst in instruments:
                xc_cmd.extend(["--instrument", inst])
            tmp_child = out_dir / "cache" / "tmp"
            tmp_child.mkdir(parents=True, exist_ok=True)
            env_pairs = {
                **{k: str(v) for k, v in env_map.items()},
                "PYTHONPATH": f"{REPO_ROOT}:{REPO_ROOT / 'src'}",
                "TMPDIR": str(tmp_child),
                "PYTHONUTF8": "1",
            }
            if metal_capture_tile is not None:
                env_pairs["MTL_CAPTURE_ENABLED"] = "1"
            for k, v in env_pairs.items():
                xc_cmd.extend(["--env", f"{k}={v}"])
            xc_cmd.extend(["--target-stdout", str(out_dir / "raw" / "child.out"), "--launch", "--"])
            xc_cmd.extend(child_cmd)

            proc = subprocess.run(xc_cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                raise RuntimeError(f"xctrace exited with {proc.returncode}: {proc.stderr[-600:]}")
            raw_mb = _dir_size_mb(trace_path)
            if raw_mb > _MAX_RAW_TRACE_MB:
                cleanup_xctrace_temps(trace_path, t_mark, keep_raw=False, xml_dir=xml_dir)
                raise RuntimeError(
                    f"Raw xctrace bundle was {raw_mb:.1f} MB (exceeds {_MAX_RAW_TRACE_MB:.0f} MB budget)"
                )
            _export_xctrace_tables(trace_path, xml_dir)
        else:
            raw_mb = 0.0
            child_env = os.environ.copy()
            child_env["PYTHONPATH"] = f"{REPO_ROOT}:{REPO_ROOT / 'src'}"
            if metal_capture_tile is not None:
                child_env["MTL_CAPTURE_ENABLED"] = "1"
            proc = subprocess.run(
                child_cmd, env=child_env, capture_output=True, text=True, check=False
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"Apple child exited with {proc.returncode}: {proc.stderr[-600:]}"
                )
    finally:
        if smc_sampler is not None:
            smc_sampler.stop()
    run_t1 = time.time()

    metrics = json.loads((out_dir / "raw" / "child_metrics.json").read_text(encoding="utf-8"))
    rusage_data = metrics.get("rusage", {})
    (out_dir / "rusage.json").write_text(json.dumps(rusage_data, indent=2), encoding="utf-8")

    peak_phys = rusage_data.get("max_phys_footprint_mb")
    peak_neural = rusage_data.get("neural_footprint_mb")
    memory_peak: dict[str, Any] = {}
    if peak_phys is not None:
        memory_peak["host_phys_mb"] = peak_phys
    if peak_neural is not None and peak_neural > 0:
        memory_peak["neural_mb"] = peak_neural

    backend_label = (
        ("coreml-ane" if coreml_unit == "CPU_AND_NE" else f"coreml-{coreml_unit.lower()}")
        if is_coreml
        else f"pytorch-mps-{metrics.get('precision_used', precision).replace('torch.', '')}"
    )

    if use_xctrace and xml_dir.is_dir():
        summary, pf_events = summarize_xctrace_xml(
            xml_dir,
            model=metrics.get("model_name", model_arg),
            backend=backend_label,
            tiles=int(metrics.get("active_tiles", active_tiles)),
            target_pid=int(metrics["pid"]) if "pid" in metrics else None,
            copies_per_tile=None if is_coreml else metrics.get("copies_per_tile"),
            memory_peak_mb=peak_phys,
            memory_peak=memory_peak,
            tile_wall_ms=metrics.get("tile_wall_ms"),
            compute_plan=compute_plan,
        )
    else:
        ior_data = metrics.get("ioreport", {})
        busy_key = "ANE0" if (is_coreml and coreml_unit == "CPU_AND_NE") else "GPUPH"
        busy_pct = ior_data.get(busy_key, {}).get("active_pct")
        summary = TraceSummary(
            platform="macos-arm64",
            backend=backend_label,
            model=sanitize_model_name(metrics.get("model_name", model_arg)),
            tiles=int(metrics.get("active_tiles", active_tiles)),
            window_ms=round(float(metrics.get("active_window_ms", 0.0)), 1),
            accel_busy_pct=busy_pct,
            tile_gap_median_ms=0.0,
            tile_gap_total_ms=0.0,
            kernels_or_encoders_per_tile=1.0 if is_coreml else "n/a (no xctrace)",
            copies_per_tile=(
                "2 host (fp32 in + fp16->fp32 out)"
                if is_coreml
                else str(metrics.get("copies_per_tile", "unmeasured"))
            ),
            placement="Core ML (MLComputePlan)" if is_coreml else "GPU 100% (PyTorch MPS)",
            memory_peak_mb=peak_phys,
            memory_peak=memory_peak,
            tile_wall_ms=metrics.get("tile_wall_ms", {}),
        )
        pf_events = []

    summary.extra["ioreport"] = metrics.get("ioreport", {})
    summary.extra["rusage"] = rusage_data
    summary.extra["ane_compiler_cpu_delta_s"] = metrics.get("ane_compiler_cpu_delta_s", 0.0)
    if compute_plan is not None:
        summary.extra["compute_plan_units"] = {
            k: v.get("ops_by_device", {}) for k, v in compute_plan.get("units", {}).items()
        }
    if smc_sampler is not None:
        idle_after_w = apple_power.measure_smc_idle_watts(out_dir / "cache", duration_s=1.0)
        summary.extra["smc_power"] = smc_sampler.summarize(
            run_t0, run_t1, idle_before_w, idle_after_w
        )
    if with_amc:
        summary.extra["amc"] = apple_power.sample_amc_and_energy(out_dir / "cache", window_ms=500)

    trace_gz_mb = write_perfetto_trace(out_dir / "trace.json.gz", pf_events)
    summary.artifact_sizes_mb = {
        "raw_trace_mb": round(raw_mb, 2),
        "trace_json_gz_mb": trace_gz_mb,
    }
    cleanup_xctrace_temps(trace_path, t_mark, keep_raw=keep_raw, xml_dir=xml_dir)
    write_summary(out_dir, summary)
    return summary


def _child_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--backend", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--precision", default="auto")
    parser.add_argument("--tile", type=int, default=512)
    parser.add_argument("--halo", type=int, default=16)
    parser.add_argument("--wait-tiles", type=int, default=2)
    parser.add_argument("--active-tiles", type=int, default=8)
    parser.add_argument("--coreml-unit", default="CPU_AND_NE")
    parser.add_argument("--image", type=Path, default=None)
    parser.add_argument("--mps-op-signposts", action="store_true")
    parser.add_argument("--metal-capture-tile", type=int, default=None)
    args = parser.parse_args(argv)
    return _execute_child_workload(args)


if __name__ == "__main__":
    raise SystemExit(_child_main())
