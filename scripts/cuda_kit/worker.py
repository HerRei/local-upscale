"""One disposable GPU process per variant, with a clean allocator and compiler state."""

from __future__ import annotations

import importlib.util
import os
import time
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

from .metrics import ground_truth_quality, load_reference, quality, summarize_trace
from .plan import Case, Trial


def classify_unavailable_error(error: BaseException) -> str | None:
    """Classify runtime GPU/kernel-shape errors that mean unavailable rather than broken."""
    message = str(error)
    lower = message.lower()
    if isinstance(error, RuntimeError) and "no available kernel" in lower:
        return f"SDPA kernel unavailable on this GPU/shape: {message}"
    if isinstance(error, AssertionError) and "headdim" in lower:
        return f"SageAttention unsupported head dimension: {message}"
    return None


def _profile(run, device, temp):
    import torch

    from .engines import StageClock

    class ProfileClock(StageClock):
        scope = None

        def mark(self, name, *args):
            if name != self.stage:
                self.close()
                self.scope = torch.profiler.record_function(f"stage/{name}")
                self.scope.__enter__()
            super().mark(name, *args)

        def close(self):
            if self.scope is not None:
                self.scope.__exit__(None, None, None)
                self.scope = None

    clock = ProfileClock()
    try:
        with torch.profiler.profile(
            activities=[torch.profiler.ProfilerActivity.CPU, torch.profiler.ProfilerActivity.CUDA],
            record_shapes=True,
            with_flops=True,
        ) as prof:
            try:
                run(clock)
                torch.cuda.synchronize(device)
            finally:
                clock.close()
        trace = temp / "profile.json"
        prof.export_chrome_trace(str(trace))
        result = summarize_trace(trace)
        averages = prof.key_averages()
        result["estimated_operator_flops"] = sum(event.flops or 0 for event in averages)
        scopes = [
            (event.time_range.start, event.time_range.end, event.name.removeprefix("stage/"))
            for event in prof.events()
            if event.name.startswith("stage/")
        ]
        stage_flops = {}
        for event in prof.events():
            if event.flops:
                name = next(
                    (name for start, end, name in scopes if start <= event.time_range.start < end),
                    "unattributed",
                )
                stage_flops[name] = stage_flops.get(name, 0) + event.flops
        result["estimated_operator_flops_by_stage"] = stage_flops
        for stage, counts in result["stages"].items():
            kernel_us = counts["gpu_kernel_us_sum"]
            if kernel_us and stage_flops.get(stage):
                counts["estimated_flops_per_summed_kernel_second"] = stage_flops[stage] / (
                    kernel_us * 1e-6
                )
        table = averages.table(sort_by="self_device_time_total", row_limit=50)
        trace.unlink()
    except (OSError, RuntimeError, ValueError) as error:
        return {"error": str(error)}, None
    return result, table


def _seed_tuning(options, device):
    tuning = options.get("seed_tuning")
    if tuning is None or tuning == "torchao_fp8":
        return nullcontext(), False

    from scripts.bench_seedvr2_perf import _variant_context

    return (
        _variant_context(
            {
                "cached_dequant": "gguf_fast_dequant",
                "direct_dequant": "gguf_direct_dtype",
                "fused_rmsnorm": "fused_rmsnorm",
            }[tuning],
            str(device),
        ),
        True,
    )


def _log(case: Case, trial: Trial, message: str) -> None:
    print(f"[worker {case.name}/{trial.name}] {message}", flush=True)


def _count_compile_cache_files() -> int:
    total = 0
    for env_key in ("TORCHINDUCTOR_CACHE_DIR", "TRITON_CACHE_DIR"):
        raw = os.environ.get(env_key, "").strip()
        if not raw:
            continue
        root = Path(raw)
        if root.is_dir():
            total += sum(1 for item in root.rglob("*") if item.is_file())
    return total


def run_trial(
    case: Case,
    trial: Trial,
    bundle: Path,
    device_name: str,
    temp: Path,
    cache: Path,
    persist,
    *,
    gt_image: Path | None = None,
    gt_video: Path | None = None,
):
    import numpy as np
    import torch

    from localsr.core.cuda_policy import cuda_policy

    from .engines import StageClock, Unavailable, apply_memory_cap, build, verify_variant_applied
    from .probes import attention_context

    _log(case, trial, f"starting on {device_name} options={trial.options}")
    device = torch.device(device_name)
    torch.cuda.set_device(device)
    options = trial.options
    cc = torch.cuda.get_device_capability(device)
    policy = cuda_policy(cc)
    triton_spec = importlib.util.find_spec("triton") is not None
    smoke_env = os.environ.get("LOCALSR_CUDA_KIT_TRITON_SMOKE")
    triton_live = triton_spec and (smoke_env != "0")
    compile_mode = options.get("compile", "eager")
    if compile_mode != "eager":
        if smoke_env == "0":
            raise Unavailable("Live torch.compile Triton smoke test failed on this GPU/runtime")
        if compile_mode not in policy.compilation(triton=triton_live):
            raise Unavailable(
                f"{compile_mode} is unavailable for this architecture/runtime; compare eager"
            )
    if options.get("allocator", "default") not in policy.allocator_candidates:
        raise Unavailable("This allocator is outside the architecture's candidate set")
    if options.get("channels_last") and "channels_last" not in policy.convolution_layouts:
        raise Unavailable("Channels-last is outside the architecture's candidate set")
    if options.get("streams", 1) not in policy.transfer_stream_counts:
        raise Unavailable("This transfer stream count is outside the candidate set")
    precision = options.get("precision", "auto")
    if precision != "auto" and precision not in policy.precision:
        raise Unavailable(f"{precision} is outside the architecture's candidate set")
    torch.manual_seed(153)
    torch.backends.cudnn.benchmark = options.get("benchmark", False)
    # Explicit ORT and other product defaults are left alone. TF32 changes
    # both FP32 matmul and convolution; the named option measures both.
    if case.engine == "ort" and case.model == "span_photo_x4":
        # Match the frozen FP32 reference and ORT CUDA provider options for SPAN.
        torch.backends.cuda.matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
    elif precision in {"fp32", "tf32"}:
        torch.backends.cuda.matmul.allow_tf32 = precision == "tf32"
        torch.backends.cudnn.allow_tf32 = precision == "tf32"
    if options.get("graph") and not policy.cuda_graphs:
        raise Unavailable("CUDA graph capture is outside the architecture's candidate set")
    needs_triton = options.get("sparse", "").startswith("flex") or options.get(
        "flash_tuning", ""
    ).startswith("compile")
    if needs_triton and (smoke_env == "0" or not policy.compilation(triton=triton_live)[1:]):
        raise Unavailable("This FlashVSR variant needs an eligible Triton/Inductor runtime")
    memory_cap_applied = apply_memory_cap(device, options)
    math_mode = {
        "matmul_allow_tf32": torch.backends.cuda.matmul.allow_tf32,
        "cudnn_allow_tf32": torch.backends.cudnn.allow_tf32,
    }

    reference_path = temp.parent / "baseline.npz"
    reference = (
        load_reference(reference_path)
        if trial.name != "baseline" and reference_path.is_file()
        else None
    )
    torch.cuda.reset_peak_memory_stats(device)
    # Apply CUDA attention_context to all engines including kandinsky-i2i (whose
    # internal sdpa_attention_context is a no-op on NVIDIA CUDA).
    attention = options.get("attention", "auto")
    attention_state: dict = {}
    compile_cache_mode = options.get("compile_cache")
    compile_cache_files_before = (
        _count_compile_cache_files() if compile_cache_mode in {"cold", "warm"} else None
    )
    seed_ctx, seed_tuning_applied = _seed_tuning(options, device)
    try:
        with (
            seed_ctx,
            attention_context(attention, policy, cc, state=attention_state),
            torch.inference_mode(),
        ):
            started = time.perf_counter()
            run = build(
                case,
                trial,
                bundle,
                device,
                temp,
                cache,
                gt_image=gt_image,
                gt_video=gt_video,
            )
            torch.cuda.synchronize(device)
            setup = time.perf_counter() - started
            _log(case, trial, f"setup done in {setup:.2f}s")
            warmups = []
            for idx in range(case.warmup):
                started = time.perf_counter()
                run(StageClock())
                torch.cuda.synchronize(device)
                elapsed = time.perf_counter() - started
                warmups.append(elapsed)
                _log(case, trial, f"warmup {idx + 1}/{case.warmup}: {elapsed:.3f}s")

            results = []
            baseline_values = None
            work = getattr(run, "work", {})
            gt_frames = getattr(run, "ground_truth", None)
            setup_peak = {
                "allocated": torch.cuda.max_memory_allocated(device),
                "reserved": torch.cuda.max_memory_reserved(device),
            }
            for repeat in range(case.repeats):
                torch.cuda.reset_peak_memory_stats(device)
                # VOSR samples one fixed noise realization per compared run.
                torch.manual_seed(153)
                start_event, end_event = (
                    torch.cuda.Event(enable_timing=True),
                    torch.cuda.Event(enable_timing=True),
                )
                clock = StageClock()
                cpu_started = time.process_time()
                started = time.perf_counter()
                start_event.record()
                result = run(clock)
                end_event.record()
                torch.cuda.synchronize(device)
                seconds = time.perf_counter() - started
                host_cpu_seconds = time.process_time() - cpu_started
                clock.mark("finished")
                peak_allocated = torch.cuda.max_memory_allocated(device)
                peak_reserved = torch.cuda.max_memory_reserved(device)
                device_seconds = start_event.elapsed_time(end_event) / 1000
                if callable(result):
                    result = result()
                output, values = quality(
                    result, reference if reference is not None else baseline_values
                )
                gt_metrics = ground_truth_quality(values, gt_frames)
                if repeat == 0 and trial.name == "baseline":
                    baseline_values = values
                    np.savez(reference_path, *values)
                    output["psnr_db"] = "inf"
                    output["normalized_max_abs_error"] = 0.0
                sample = {
                    "repeat": repeat,
                    "seconds": seconds,
                    "host_cpu_seconds": host_cpu_seconds,
                    "device_timeline_seconds": device_seconds,
                    "stages_seconds": clock.stages,
                    "peak_allocated_bytes": peak_allocated,
                    "peak_reserved_bytes": peak_reserved,
                    **output,
                    **gt_metrics,
                }
                if device_seconds > 0:
                    sample["rates"] = {
                        f"{unit}_per_second": value / device_seconds for unit, value in work.items()
                    }
                results.append(sample)
                if repeat == 0 or (repeat + 1) == case.repeats or (repeat + 1) % 5 == 0:
                    _log(
                        case,
                        trial,
                        f"repeat {repeat + 1}/{case.repeats}: {seconds:.3f}s "
                        f"peak={peak_reserved / (1024**2):.0f}MiB",
                    )

            observed = math_mode | getattr(run, "observed", lambda: {})()
            compile_cache_details: dict = {}
            if compile_cache_mode in {"cold", "warm"}:
                compile_cache_details = {
                    "compile_cache_state": compile_cache_mode,
                    "compile_cache_files_before": compile_cache_files_before,
                    "compile_cache_files_after": _count_compile_cache_files(),
                }
            applied_details = (
                getattr(run, "applied", lambda: {})()
                | attention_state
                | compile_cache_details
                | ({"seed_tuning_applied": True} if seed_tuning_applied else {})
                | ({"memory_cap_applied": True} if memory_cap_applied else {})
            )
            applied_report = verify_variant_applied(
                case,
                trial,
                case.trials[0].options,
                applied_details,
                observed,
            )

            measurement = {
                "status": "ok",
                "case": case.name,
                "engine": case.engine,
                "model": case.model,
                "shape": case.shape,
                "trial": asdict(trial),
                "setup_seconds": setup,
                "warmup_seconds": warmups,
                "first_warmup_seconds": warmups[0] if warmups else None,
                "setup_peak_bytes": setup_peak,
                "samples": results,
                "work": work,
                "observed": observed,
                "applied": applied_report,
            }
            # A profiler timeout can still leave a complete warm measurement block.
            persist(measurement)
            _log(case, trial, "measurements persisted")
            peak = max(sample["peak_reserved_bytes"] for sample in results)
            reserved = torch.cuda.memory_reserved(device)
            free, _ = torch.cuda.mem_get_info(device)
            if case.profile_seconds and max(0, peak - reserved) <= free:
                _log(case, trial, "starting CUPTI profile replay")
                profile, table = _profile(run, device, temp)
                _log(case, trial, "CUPTI profile replay finished")
            else:
                profile, table = None, None
    except Exception as error:
        unavailable_reason = classify_unavailable_error(error)
        if unavailable_reason is not None:
            raise Unavailable(unavailable_reason) from error
        raise
    measurement["profile"] = profile
    return measurement, table
