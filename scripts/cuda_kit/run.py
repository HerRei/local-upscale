"""Run a manifest from a source checkout or tarball on an NVIDIA GPU."""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import math
import os
import platform
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import traceback
from dataclasses import asdict, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import localsr  # noqa: E402

from .metrics import time_reduction  # noqa: E402
from .plan import Case, Manifest, Trial, _case, load_manifest  # noqa: E402
from .weights import bundle_dir, files_for, install  # noqa: E402

# Option keys whose valid changes alter pixel trajectories (batching, tiling, windows,
# compilation, precision, codec) and should be judged against real high-res ground truth
# rather than strict bit-near-identity against the current baseline.
_GROUND_TRUTH_GATE_KEYS = frozenset({"batch", "tile", "compile", "precision", "codec", "scale"})
_SYNTHETIC_OR_EDIT_ENGINES = frozenset({"gemm", "sdpa", "copy", "gguf", "i2i"})


def _json(path: Path, data) -> None:
    staging = path.with_suffix(".tmp")
    staging.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    staging.replace(path)


def _append(path: Path, data) -> None:
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(data, allow_nan=False) + "\n")


def _version(name):
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _query(command):
    if shutil.which(command[0]) is None:
        return None
    try:
        return subprocess.run(
            command,
            check=True,
            capture_output=True,
            text=True,
            timeout=10,
        ).stdout.strip()
    except (subprocess.SubprocessError, OSError):
        return None


def trial_time_limit_seconds(case: Case, trial: Trial, *, remaining_seconds: float) -> float:
    """Size per-trial wall timeout from startup, compile/TRT overhead, and run estimates."""
    base_estimate = case.estimate_seconds + (
        0.0 if trial.name == "baseline-anchor" else case.profile_seconds
    )
    startup_overhead = 35.0
    opts = trial.options
    compile_overhead = 0.0
    if (
        opts.get("compile", "eager") != "eager"
        or str(opts.get("flash_tuning", "")).startswith("compile")
        or str(opts.get("sparse", "")).startswith("flex")
    ):
        compile_overhead = (
            240.0 if (opts.get("compile_cache") == "cold" or case.engine == "rife") else 180.0
        )
    trt_overhead = 180.0 if str(opts.get("provider", "")).startswith("trt") else 0.0
    run_allowance = max(base_estimate * 2.5, base_estimate + 45.0)
    limit = startup_overhead + compile_overhead + trt_overhead + run_allowance
    return min(remaining_seconds, limit)


def _quality_gate_mode(case: Case, trial: Trial) -> str:
    """Choose 'ground_truth' for trajectory-changing knobs on real media, else 'reference'."""
    if case.engine in _SYNTHETIC_OR_EDIT_ENGINES:
        return "reference"
    baseline_opts = case.trials[0].options
    changed = {
        k
        for k in (*baseline_opts.keys(), *trial.options.keys())
        if baseline_opts.get(k) != trial.options.get(k)
    }
    if changed & _GROUND_TRUTH_GATE_KEYS:
        return "ground_truth"
    if trial.options.get("seed_tuning") == "torchao_fp8":
        return "ground_truth"
    return "reference"


def _gt_summary(record: dict) -> dict | None:
    samples = record.get("samples") or []
    psnrs = [s.get("gt_psnr_db") for s in samples if s.get("gt_psnr_db") is not None]
    ssims = [s.get("gt_ssim") for s in samples if s.get("gt_ssim") is not None]
    lpipss = [s.get("gt_lpips") for s in samples if s.get("gt_lpips") is not None]
    if not psnrs or not ssims:
        return None
    psnr_val: float | str = (
        "inf" if all(p == "inf" for p in psnrs) else min(float(p) for p in psnrs if p != "inf")
    )
    return {
        "psnr_db": psnr_val,
        "ssim": min(float(s) for s in ssims),
        "lpips": max(float(v) for v in lpipss) if lpipss else None,
    }


def _passes_ground_truth(
    record: dict,
    baseline: dict,
    *,
    max_psnr_drop: float = 1.0,
    max_ssim_drop: float = 0.02,
    max_lpips_increase: float = 0.03,
) -> bool | None:
    for sample in record["samples"]:
        if not sample["finite"] or not sample["shape_matches_baseline"]:
            return False
    cand = _gt_summary(record)
    base = _gt_summary(baseline)
    if cand is None or base is None:
        return None
    if base["psnr_db"] != "inf":
        if (
            cand["psnr_db"] != "inf"
            and float(cand["psnr_db"]) < float(base["psnr_db"]) - max_psnr_drop
        ):
            return False
    if float(cand["ssim"]) < float(base["ssim"]) - max_ssim_drop:
        return False
    if (
        cand["lpips"] is not None
        and base["lpips"] is not None
        and float(cand["lpips"]) > float(base["lpips"]) + max_lpips_increase
    ):
        return False
    return True


def compile_breakeven_summary(
    case: Case,
    trial: Trial,
    baseline: dict,
    candidate: dict,
) -> dict | None:
    """Compute cold/warm compile overhead and break-even job size (tiles or frames)."""
    if trial.options.get("compile", "eager") == "eager":
        return None
    if case.engine == "imagesr":
        from localsr.image_models.kandinsky_sr.engine import plan_tiles

        w, h, _ = case.shape
        unit_name = "tiles"
        units_per_run = int(plan_tiles(h, w, 2).count)
    elif case.engine == "rife":
        unit_name = "interpolated_frames"
        units_per_run = max(1, int(case.shape[2]) - 1)
    else:
        return None

    base_samples = _seconds(baseline)
    cand_samples = _seconds(candidate)
    if not base_samples or not cand_samples:
        return None
    base_med = float(statistics.median(base_samples))
    cand_med = float(statistics.median(cand_samples))
    base_unit = base_med / units_per_run
    cand_unit = cand_med / units_per_run
    saved_per_unit = base_unit - cand_unit
    first_warmup = candidate.get("first_warmup_seconds")
    first_call_overhead = (
        max(0.0, float(first_warmup) - cand_med) if isinstance(first_warmup, (int, float)) else None
    )
    base_setup = float(baseline.get("setup_seconds") or 0.0)
    cand_setup = float(candidate.get("setup_seconds") or 0.0)
    setup_overhead = max(0.0, cand_setup - base_setup)
    total_overhead = (
        first_call_overhead + setup_overhead if first_call_overhead is not None else None
    )
    breakeven = (
        math.ceil(first_call_overhead / saved_per_unit)
        if first_call_overhead is not None and saved_per_unit > 0
        else None
    )
    breakeven_with_setup = (
        math.ceil(total_overhead / saved_per_unit)
        if total_overhead is not None and saved_per_unit > 0
        else None
    )
    details = (candidate.get("applied") or {}).get("details") or {}
    return {
        "unit_name": unit_name,
        "units_per_run": units_per_run,
        "compile_mode": trial.options.get("compile"),
        "compile_cache_state": trial.options.get("compile_cache", "shared"),
        "compile_cache_files_before": details.get("compile_cache_files_before"),
        "compile_cache_files_after": details.get("compile_cache_files_after"),
        "baseline_median_seconds": base_med,
        "variant_median_seconds": cand_med,
        "baseline_seconds_per_unit": base_unit,
        "variant_seconds_per_unit": cand_unit,
        "saved_seconds_per_unit": saved_per_unit,
        "first_warmup_seconds": first_warmup,
        "first_call_overhead_seconds": first_call_overhead,
        "setup_overhead_seconds": setup_overhead,
        "total_first_job_overhead_seconds": total_overhead,
        "breakeven_units": breakeven,
        "breakeven_units_including_setup": breakeven_with_setup,
    }


def environment(device_name: str, manifest: Manifest) -> dict:
    import torch

    from localsr.core.cuda_policy import cuda_policy
    from localsr.core.triton_runtime import (
        find_c_compiler,
        probe_triton_for_device,
        run_triton_smoke_test,
    )

    device = torch.device(device_name)
    if device.type != "cuda" or not torch.cuda.is_available() or torch.version.hip:
        raise RuntimeError("The measurement runner requires an NVIDIA CUDA device")
    torch.cuda.set_device(device)
    cc = torch.cuda.get_device_capability(device)
    if cc != manifest.capability:
        raise RuntimeError(f"The manifest requires {manifest.capability} but this GPU reports {cc}")
    props = torch.cuda.get_device_properties(device)
    try:
        torch.empty(1, device=device).fill_(1)
        torch.cuda.synchronize(device)
    except RuntimeError as error:
        hint = " Use a PyTorch CUDA 12.6 wheel for Pascal/Volta." if cc < (7, 5) else ""
        raise RuntimeError(
            f"The installed PyTorch wheel could not execute CUDA.{hint} {error}"
        ) from error
    triton_importable = importlib.util.find_spec("triton") is not None
    triton_cap = probe_triton_for_device(device)
    if triton_importable:
        smoke_ok, smoke_sec, smoke_err = run_triton_smoke_test(device)
    else:
        smoke_ok, smoke_sec, smoke_err = False, 0.0, "triton not importable"
    return {
        "gpu": props.name,
        "capability": cc,
        "torch_arch_list": torch.cuda.get_arch_list(),
        "total_vram_bytes": props.total_memory,
        "multiprocessors": props.multi_processor_count,
        "cuda_visible_devices": os.environ.get("CUDA_VISIBLE_DEVICES"),
        "nvidia_smi": _query(
            [
                "nvidia-smi",
                "--query-gpu=index,name,driver_version,pci.bus_id,memory.total,pstate",
                "--format=csv",
            ]
        ),
        "torch": str(torch.__version__),
        "cuda": torch.version.cuda,
        "cudnn": torch.backends.cudnn.version(),
        "triton_importable": triton_importable,
        "triton": _version("triton") or _version("triton-windows"),
        "c_compiler": find_c_compiler(),
        "triton_capability": asdict(triton_cap),
        "triton_compile_smoke": {
            "ok": smoke_ok,
            "seconds": smoke_sec,
            "error": smoke_err,
        },
        "onnxruntime": _version("onnxruntime-gpu") or _version("onnxruntime"),
        "tensorrt": _version("tensorrt") or _version("tensorrt-cu13") or _version("tensorrt-cu12"),
        "optional_packages": {
            "sageattention": _version("sageattention"),
            "sageattn3": _version("sageattn3"),
            "torchao": _version("torchao"),
            "torchcodec": _version("torchcodec"),
            "PyNvVideoCodec": _version("PyNvVideoCodec"),
            "lpips": _version("lpips"),
            "ml_dtypes": _version("ml-dtypes"),
        },
        "ffmpeg": _query(["ffmpeg", "-version"]),
        "platform": platform.platform(),
        "python": sys.version,
        "localsr": str(localsr.__file__),
        "dispatch_candidates": asdict(cuda_policy(cc)),
        "reference_peak_tflops": manifest.peak_tflops,
        "reference_peak_dram_gb_s": manifest.peak_dram_gb_s,
        "allocator_environment": {
            k: v
            for k, v in os.environ.items()
            if k
            in {
                "PYTORCH_ALLOC_CONF",
                "PYTORCH_CUDA_ALLOC_CONF",
                "PYTORCH_NO_CUDA_MEMORY_CACHING",
            }
        },
    }


def dry_run(manifest: Manifest, budget: float) -> None:
    from localsr.core.cuda_policy import cuda_policy

    seen = {}
    policy = cuda_policy(manifest.capability)
    print(
        f"FP16 arithmetic class: {policy.fp16_arithmetic} | "
        f"CUDA wheel floor: {policy.wheel_cuda_min} | "
        f"Triton 3.7 eligible: {policy.triton_supported}"
    )
    print(f"Candidate tile buckets: {policy.tile_buckets}")
    print(f"sm_{manifest.capability[0]}{manifest.capability[1]} | LocalSR {localsr.__file__}")
    for case in manifest.cases:
        print(
            f"{case.name} · {case.engine} · {case.model or 'probe'} · "
            f"{'×'.join(map(str, case.shape))} · {case.estimate / 60:.1f} min"
        )
        for trial in case.trials:
            gate = _quality_gate_mode(case, trial)
            print(f"  {trial.name} [{gate}] {json.dumps(trial.options, sort_keys=True)}")
        for file in files_for(case.engine, case.model):
            seen.setdefault(file.sha256, file)
    for file in seen.values():
        print(f"  {file.size_bytes:>12,d} B  {file.sha256}  {file.download_url}")
    print(
        f"Weights: {len(seen)} distinct artifacts, {sum(f.size_bytes for f in seen.values()) / 1e9:.2f} GB"
    )
    print(
        f"Estimated total: {manifest.minutes:.1f} min including {manifest.weight_minutes:g} min for weights"
    )
    if manifest.minutes > budget:
        print(f"Budget: {budget:g} min. Lower-priority work can remain deferred/skipped.")


def _spawn(
    args,
    case,
    trial,
    scratch,
    time_limit,
    *,
    triton_smoke_ok: bool = True,
    compile_cache_env: dict[str, str] | None = None,
):
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(SRC), env.get("PYTHONPATH"))))
    if compile_cache_env:
        env.update(compile_cache_env)
    else:
        env["TORCHINDUCTOR_FX_GRAPH_CACHE"] = "1"
        env["TORCHINDUCTOR_CACHE_DIR"] = str(args.cache / "inductor")
        env["TRITON_CACHE_DIR"] = str(args.cache / "triton")
    cache_mode = trial.options.get("compile_cache")
    if cache_mode in {"cold", "warm"}:
        mode_tag = str(trial.options.get("compile", "default"))
        slot = scratch.parent / "compile-cache" / mode_tag
        if cache_mode == "cold":
            shutil.rmtree(slot, ignore_errors=True)
        inductor_dir = slot / "inductor"
        triton_dir = slot / "triton"
        inductor_dir.mkdir(parents=True, exist_ok=True)
        triton_dir.mkdir(parents=True, exist_ok=True)
        env["TORCHINDUCTOR_CACHE_DIR"] = str(inductor_dir)
        env["TRITON_CACHE_DIR"] = str(triton_dir)
        env["TORCHINDUCTOR_FX_GRAPH_CACHE"] = "1"
        env["TORCHINDUCTOR_AUTOGRAD_CACHE"] = "1"
    env["CUDA_CACHE_PATH"] = str(args.cache / "cuda-driver")
    env["LOCALSR_CUDA_KIT_TRITON_SMOKE"] = "1" if triton_smoke_ok else "0"
    allocator = trial.options.get("allocator", "default")
    if allocator != "default":
        for key in (
            "PYTORCH_ALLOC_CONF",
            "PYTORCH_CUDA_ALLOC_CONF",
            "PYTORCH_NO_CUDA_MEMORY_CACHING",
        ):
            env.pop(key, None)
        if allocator == "expandable_segments":
            env["PYTORCH_CUDA_ALLOC_CONF"] = "expandable_segments:True"
        else:
            env["PYTORCH_NO_CUDA_MEMORY_CACHING"] = "1"
    command = [
        sys.executable,
        "-m",
        "scripts.cuda_kit.run",
        "--manifest",
        str(args.manifest),
        "--out",
        str(args.out),
        "--cache",
        str(args.cache),
        "--device",
        args.device,
        "--worker",
        case.name,
        trial.name,
        str(scratch),
        str(time_limit),
    ]
    if args.confirm_from:
        command.extend(
            ("--confirm-from", str(args.confirm_from), "--budget-min", str(args.budget_min))
        )
    if args.gt_image:
        command.extend(("--gt-image", str(args.gt_image)))
    if args.gt_video:
        command.extend(("--gt-video", str(args.gt_video)))
    logs = args.out / "logs" / f"{case.name}.{trial.name}.log"
    with logs.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=os.name == "posix",
        )
        try:
            process.wait(timeout=time_limit)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            if os.name == "posix":
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            else:
                process.kill()
            process.wait()
            if isinstance(error, KeyboardInterrupt):
                raise
            measured = scratch / "result.json"
            if measured.is_file():
                result = json.loads(measured.read_text(encoding="utf-8"))
                result["profile"] = {"error": "Profiling exceeded the allocated time"}
                return result
            return {
                "status": "budget_timeout",
                "reason": f"Exceeded {time_limit:.0f}s limit",
                "log": str(logs),
            }
    path = scratch / "result.json"
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    return {"status": "error", "reason": f"Worker exit {process.returncode}", "log": str(logs)}


def _worker(args, manifest):
    case_name, name, scratch_name, seconds = args.worker
    case = next(case for case in manifest.cases if case.name == case_name)
    scratch = Path(scratch_name)
    trial = next((trial for trial in case.trials if trial.name == name), None)
    path = scratch / "result.json"
    try:
        if name == "weights":
            from filelock import FileLock

            args.cache.mkdir(parents=True, exist_ok=True)
            started = time.monotonic()
            with FileLock(args.cache / ".weights.lock", timeout=float(seconds)):
                install(
                    args.cache,
                    case.engine,
                    case.model,
                    float(seconds) - (time.monotonic() - started),
                )
            result = {"status": "ok"}
        else:
            from .engines import Unavailable, VariantNotAppliedError
            from .worker import run_trial

            if name == "baseline-anchor":
                trial = Trial(name, case.trials[0].options)
                case = replace(case, profile_seconds=0)
            try:
                bundle = bundle_dir(args.cache, case.engine, case.model)
                result, table = run_trial(
                    case,
                    trial,
                    bundle,
                    args.device,
                    scratch,
                    args.cache,
                    persist=lambda data: _json(path, data),
                    gt_image=args.gt_image,
                    gt_video=args.gt_video,
                )
                result["status"] = "ok"
                if table:
                    (scratch / "operators.txt").write_text(table, encoding="utf-8")
            except Unavailable as error:
                result = {"status": "unavailable", "reason": str(error)}
            except VariantNotAppliedError as error:
                result = {
                    "status": "error",
                    "reason": str(error),
                    "applied": {"effective": False, "reason": str(error)},
                }
    except Exception as error:
        traceback.print_exc()
        result = {"status": "error", "reason": f"{type(error).__name__}: {error}"}
    _json(path, result)


def _passes(case: Case, record: dict, baseline: dict) -> bool:
    reference_hash = baseline["samples"][0]["output_sha256"]
    for sample in record["samples"]:
        if not sample["finite"] or not sample["shape_matches_baseline"]:
            return False
        if sample["output_sha256"] == reference_hash:
            continue
        psnr = sample["psnr_db"]
        if (
            case.min_psnr is None
            or psnr is None
            or (psnr != "inf" and psnr < case.min_psnr)
            or sample["normalized_max_abs_error"] > case.max_error
        ):
            return False
    return True


def _seconds(record):
    return [sample["seconds"] for sample in record["samples"]]


def _record(out, case, trial, result, published_peaks=None):
    if result["status"] == "ok" and "samples" in result:
        throughput_peak = (published_peaks or {}).get(trial.options.get("precision", "auto"))
        for sample in result["samples"]:
            flops_s = sample.get("rates", {}).get("flops_per_second")
            if throughput_peak and flops_s is not None:
                sample["dense_peak_fraction"] = flops_s / (throughput_peak * 1e12)
            _append(
                out / "samples.jsonl",
                {
                    "case": case.name,
                    "engine": case.engine,
                    "model": case.model,
                    "shape": case.shape,
                    "variant": trial.name,
                    "options": trial.options,
                    **sample,
                    "profile_counts": (result.get("profile") or {}).get("totals"),
                },
            )
    _append(
        out / "trials.jsonl",
        {
            "case": case.name,
            "engine": case.engine,
            "model": case.model,
            "shape": case.shape,
            "variant": trial.name,
            "options": trial.options,
            **{key: value for key, value in result.items() if key != "samples"},
        },
    )
    print(f"{case.name}/{trial.name}: {result['status']}", result.get("reason", ""), flush=True)


def _compare(args, case, records, workspace):
    baseline = records.get("baseline")
    if not baseline or baseline["status"] != "ok" or not _passes(case, baseline, baseline):
        return
    initial = _seconds(baseline)
    anchor = records.get("baseline-anchor", {})
    anchor_ok = anchor.get("status") == "ok" and _passes(case, anchor, baseline)
    final = _seconds(anchor) if anchor_ok else None
    drift = time_reduction(initial, final) if final else None
    base_gt = _gt_summary(baseline)
    best = None
    for trial in case.trials[1:]:
        candidate = records.get(trial.name, {})
        if candidate.get("status") != "ok":
            continue
        reference_pass = _passes(case, candidate, baseline)
        gt_pass = _passes_ground_truth(candidate, baseline)
        gate_mode = _quality_gate_mode(case, trial)
        quality_pass = (
            gt_pass if (gate_mode == "ground_truth" and gt_pass is not None) else reference_pass
        )
        candidate_times = _seconds(candidate)
        speed = time_reduction(initial, candidate_times)
        confirmation = time_reduction(final, candidate_times) if final else None
        win = bool(
            quality_pass
            and confirmation
            and all(
                estimate["ci95_pct"]
                and estimate["ci95_pct"][0] > 0
                and estimate["estimate_pct"] >= 0.1
                for estimate in (speed, confirmation)
            )
        )
        candidate_peak = max(
            candidate["setup_peak_bytes"]["reserved"],
            *(x["peak_reserved_bytes"] for x in candidate["samples"]),
        )
        baseline_peak = max(
            baseline["setup_peak_bytes"]["reserved"],
            *(x["peak_reserved_bytes"] for x in baseline["samples"]),
        )
        cand_gt = _gt_summary(candidate)
        vs_gt = None
        if base_gt is not None and cand_gt is not None:
            delta_psnr = (
                None
                if (base_gt["psnr_db"] == "inf" or cand_gt["psnr_db"] == "inf")
                else float(cand_gt["psnr_db"]) - float(base_gt["psnr_db"])
            )
            vs_gt = {
                "baseline_psnr_db": base_gt["psnr_db"],
                "variant_psnr_db": cand_gt["psnr_db"],
                "delta_psnr_db": delta_psnr,
                "baseline_ssim": base_gt["ssim"],
                "variant_ssim": cand_gt["ssim"],
                "delta_ssim": float(cand_gt["ssim"]) - float(base_gt["ssim"]),
                "baseline_lpips": base_gt["lpips"],
                "variant_lpips": cand_gt["lpips"],
            }
        first_sample = candidate["samples"][0]
        vs_baseline = {
            "psnr_db": first_sample.get("psnr_db"),
            "normalized_max_abs_error": first_sample.get("normalized_max_abs_error"),
        }
        breakeven = compile_breakeven_summary(case, trial, baseline, candidate)
        row = {
            "case": case.name,
            "variant": trial.name,
            "initial_baseline": speed,
            "anchor_baseline": confirmation,
            "baseline_drift": drift,
            "quality_gate_mode": gate_mode,
            "reference_quality_pass": reference_pass,
            "ground_truth_quality_pass": gt_pass,
            "quality_pass": bool(quality_pass),
            "vs_baseline": vs_baseline,
            "vs_ground_truth": vs_gt,
            "win_against_both_baselines": win,
            "peak_reserved_delta_bytes": candidate_peak - baseline_peak,
        }
        if breakeven is not None:
            row["compile_breakeven"] = breakeven
        _append(args.out / "comparisons.jsonl", row)
        own_vram = case.engine == "ort" or "nv" in trial.options.get("codec", "")
        if win and not own_vram and candidate_peak <= baseline_peak and case.model is not None:
            _append(
                args.out / "confirmable.jsonl",
                {
                    "gain_pct": min(speed["estimate_pct"], confirmation["estimate_pct"]),
                    "case": {
                        "name": case.name,
                        "engine": case.engine,
                        "model": case.model,
                        "shape": case.shape,
                        "estimate_seconds": case.estimate_seconds,
                        "warmup": case.warmup,
                        "repeats": case.repeats,
                        "profile_seconds": case.profile_seconds,
                        "min_psnr": case.min_psnr,
                        "max_error": case.max_error,
                        "baseline": case.trials[0].options,
                        "variants": {trial.name: trial.options},
                    },
                },
            )
        if quality_pass and (best is None or speed["estimate_pct"] > best[0]):
            best = speed["estimate_pct"], trial.name
    profiles = [("baseline", "baseline")]
    if best:
        profiles.append(("best", best[1]))
    for label, name in profiles:
        table = workspace / name / "operators.txt"
        if table.is_file():
            shutil.copyfile(table, args.out / "profiles" / f"{case.name}.{label}.{name}.txt")


def _run(args, manifest):
    total_budget = args.budget_min * 60
    deadline = time.monotonic() + total_budget
    args.out.mkdir(parents=True, exist_ok=True)
    environment_path = args.out / "environment.json"
    if environment_path.exists():
        raise ValueError("Choose a fresh output directory for each round")
    info = environment(args.device, manifest)
    _json(environment_path, info)
    print(
        f"{info['gpu']} · sm_{''.join(map(str, info['capability']))} · {info['localsr']}",
        flush=True,
    )
    from localsr.core.triton_runtime import configure_triton_cache

    for folder in ("inductor", "triton", "cuda-driver"):
        (args.cache / folder).mkdir(parents=True, exist_ok=True)
    for folder in ("profiles", "logs"):
        (args.out / folder).mkdir(exist_ok=True)
    compile_cache_env = configure_triton_cache(
        env={},
        torch_version=str(info.get("torch", "unknown")),
        triton_version=info.get("triton"),
        arch=f"sm_{''.join(map(str, info['capability']))}",
        cache_root=args.cache / "compile",
        mkdir=True,
    )
    download_allowance = manifest.weight_minutes * 60
    pending = 0
    errors = 0
    installed = set()

    triton_smoke_ok = bool((info.get("triton_compile_smoke") or {}).get("ok", False))

    def launch(case, trial, workspace, estimate):
        scratch = workspace / trial.name
        scratch.mkdir()
        left = deadline - time.monotonic()
        if estimate > total_budget:
            result = {
                "status": "skipped",
                "reason": f"budget: entry estimates {estimate:.0f}s > {total_budget:.0f}s session budget",
            }
        elif left < estimate:
            result = {
                "status": "skipped",
                "reason": f"budget: {left:.0f}s remain; entry estimates {estimate:.0f}s",
            }
        else:
            limit = (
                min(left, max(estimate * 2, estimate + 30))
                if trial.name == "weights"
                else trial_time_limit_seconds(case, trial, remaining_seconds=left)
            )
            result = _spawn(
                args,
                case,
                trial,
                scratch,
                limit,
                triton_smoke_ok=triton_smoke_ok,
                compile_cache_env=compile_cache_env,
            )
        _record(args.out, case, trial, result, manifest.peak_tflops)
        return result

    with tempfile.TemporaryDirectory(prefix=".work-", dir=args.out) as path:
        for case in manifest.cases:
            workspace = Path(path) / case.name
            workspace.mkdir()
            min_trial_est = case.estimate_seconds + case.profile_seconds
            if min_trial_est > total_budget or (deadline - time.monotonic()) < min_trial_est:
                reason = (
                    f"budget: trial estimates {min_trial_est:.0f}s > {total_budget:.0f}s session budget"
                    if min_trial_est > total_budget
                    else f"budget: {max(0.0, deadline - time.monotonic()):.0f}s remain; trial estimates {min_trial_est:.0f}s"
                )
                for trial in case.trials:
                    _record(args.out, case, trial, {"status": "skipped", "reason": reason})
                    pending += 1
                shutil.rmtree(workspace)
                continue
            files = files_for(case.engine, case.model)
            model_key = (case.engine, case.model)
            if not files or model_key in installed:
                weights = {"status": "ok"}
            elif deadline - time.monotonic() >= case.estimate_seconds:
                start = time.monotonic()
                estimate = min(download_allowance, max(10, sum(f.size_bytes for f in files) / 30e6))
                weights = launch(case, Trial("weights", {}), workspace, max(10, estimate))
                download_allowance = max(0.0, download_allowance - (time.monotonic() - start))
                if weights["status"] == "ok":
                    installed.add(model_key)
            else:
                weights = {"status": "skipped", "reason": "budget: insufficient time for weights"}
            records = {}
            for trial in case.trials:
                estimate = case.estimate_seconds + case.profile_seconds
                if weights["status"] == "ok":
                    records[trial.name] = launch(case, trial, workspace, estimate)
                else:
                    records[trial.name] = {
                        "status": "skipped",
                        "reason": "budget: weights were not installed",
                    }
                    _record(args.out, case, trial, records[trial.name])
            if records["baseline"]["status"] == "ok" and any(
                records[t.name]["status"] == "ok" for t in case.trials[1:]
            ):
                trial = Trial("baseline-anchor", case.trials[0].options)
                records[trial.name] = launch(case, trial, workspace, case.estimate_seconds)
            _compare(args, case, records, workspace)
            shutil.rmtree(workspace)
            statuses = [entry["status"] for entry in (*records.values(), weights)]
            errors += statuses.count("error")
            pending += (
                statuses.count("deferred")
                + statuses.count("skipped")
                + statuses.count("budget_timeout")
            )
    _json(args.out / "summary.json", {"errors": errors, "deferred_or_timed_out": pending})
    return 1 if errors else 0


def _confirmation_plan(manifest, comparisons, budget):
    if manifest.capability != (12, 0):
        raise ValueError("--confirm-from is reserved for the Blackwell follow-up")
    rows = [
        json.loads(line)
        for line in comparisons.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    selected = []
    names = set()
    weight_minutes = manifest.weight_minutes
    for row in sorted(rows, key=lambda row: row["gain_pct"], reverse=True):
        raw = row["case"]
        if raw["name"] in names:
            continue
        case = _case(raw | {"name": f"confirm-{raw['name']}"})
        byte_count = sum(file.size_bytes for file in files_for(case.engine, case.model))
        extra = byte_count / 30e6 / 60
        total = manifest.minutes + sum(item.estimate for item in selected) / 60
        if total + case.estimate / 60 + (weight_minutes - manifest.weight_minutes) + extra > min(
            90, budget
        ):
            continue
        selected.append(case)
        names.add(raw["name"])
        weight_minutes += extra
        if len(selected) == 2:
            break
    return replace(manifest, cases=(*manifest.cases, *selected), weight_minutes=weight_minutes)


def _only_cases(manifest, names):
    requested = set(names)
    cases = tuple(case for case in manifest.cases if case.name in requested)
    absent = requested - {case.name for case in cases}
    if absent:
        raise ValueError(f"Unknown manifest cases: {', '.join(sorted(absent))}")

    def bytes_for(cases):
        artifacts = {
            file.sha256: file.size_bytes
            for case in cases
            for file in files_for(case.engine, case.model)
        }
        return sum(artifacts.values())

    total = bytes_for(manifest.cases)
    minutes = manifest.weight_minutes * bytes_for(cases) / total if total else 0
    return replace(manifest, cases=cases, weight_minutes=minutes)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--budget-min", type=float, default=90)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--cache", type=Path)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only", nargs="+", metavar="CASE", help="run a subset of named cases")
    parser.add_argument("--confirm-from", type=Path, help="cheap round's confirmable.jsonl")
    parser.add_argument(
        "--gt-image", type=Path, help="optional real high-res image for GT quality gate"
    )
    parser.add_argument(
        "--gt-video", type=Path, help="optional real high-res video for GT quality gate"
    )
    parser.add_argument("--worker", nargs=4, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not Path(localsr.__file__).resolve().is_relative_to(SRC):
        parser.error(f"Expected the source tarball's LocalSR, imported {localsr.__file__} instead")
    if not 0 < args.budget_min < float("inf"):
        parser.error("--budget-min must be finite and positive")
    args.manifest = args.manifest.resolve()
    if args.gt_image:
        args.gt_image = args.gt_image.resolve()
    if args.gt_video:
        args.gt_video = args.gt_video.resolve()
    manifest = load_manifest(args.manifest)
    if args.confirm_from:
        args.confirm_from = args.confirm_from.resolve()
        manifest = _confirmation_plan(manifest, args.confirm_from, args.budget_min)
    if args.only:
        manifest = _only_cases(manifest, args.only)
    if args.dry_run:
        dry_run(manifest, args.budget_min)
        return 0
    if args.out is None:
        parser.error("--out is required for a measurement")
    args.out = args.out.resolve()
    args.cache = (args.cache or args.out.parent / "cuda-kit-cache").resolve()
    if args.worker:
        _worker(args, manifest)
        return 0
    return _run(args, manifest)


if __name__ == "__main__":
    raise SystemExit(main())
