"""One disposable GPU process per variant, with a clean allocator and compiler state."""

from __future__ import annotations

import importlib.util
import os
import time
from contextlib import nullcontext
from dataclasses import asdict
from pathlib import Path

from .metrics import load_reference, quality, summarize_trace
from .plan import Case, Trial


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
        return nullcontext()

    from scripts.bench_seedvr2_perf import _variant_context

    return _variant_context(
        {
            "cached_dequant": "gguf_fast_dequant",
            "direct_dequant": "gguf_direct_dtype",
            "fused_rmsnorm": "fused_rmsnorm",
        }[tuning],
        str(device),
    )


def run_trial(
    case: Case, trial: Trial, bundle: Path, device_name: str, temp: Path, cache: Path, persist
):
    import numpy as np
    import torch

    from localsr.core.cuda_policy import cuda_policy

    from .engines import StageClock, Unavailable, apply_memory_cap, build
    from .probes import attention_context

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
    if precision in {"fp32", "tf32"}:
        torch.backends.cuda.matmul.allow_tf32 = precision == "tf32"
        torch.backends.cudnn.allow_tf32 = precision == "tf32"
    if options.get("graph") and not policy.cuda_graphs:
        raise Unavailable("CUDA graph capture is outside the architecture's candidate set")
    needs_triton = options.get("sparse", "").startswith("flex") or options.get(
        "flash_tuning", ""
    ).startswith("compile")
    if needs_triton and (smoke_env == "0" or not policy.compilation(triton=triton_live)[1:]):
        raise Unavailable("This FlashVSR variant needs an eligible Triton/Inductor runtime")
    apply_memory_cap(device, options)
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
    # I2I's own attention context controls both its selected route and its
    # OOM/math fallback. Its knob is set by the adapter.
    attention = options.get("attention", "auto") if case.engine != "i2i" else "auto"
    with (
        _seed_tuning(options, device),
        attention_context(attention, policy, cc),
        torch.inference_mode(),
    ):
        started = time.perf_counter()
        run = build(case, trial, bundle, device, temp, cache)
        torch.cuda.synchronize(device)
        setup = time.perf_counter() - started
        warmups = []
        for _ in range(case.warmup):
            started = time.perf_counter()
            run(StageClock())
            torch.cuda.synchronize(device)
            warmups.append(time.perf_counter() - started)

        results = []
        baseline_values = None
        work = getattr(run, "work", {})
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
            }
            if device_seconds > 0:
                sample["rates"] = {
                    f"{unit}_per_second": value / device_seconds for unit, value in work.items()
                }
            results.append(sample)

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
            "observed": math_mode | getattr(run, "observed", lambda: {})(),
        }
        # A profiler timeout can still leave a complete warm measurement block.
        persist(measurement)
        peak = max(sample["peak_reserved_bytes"] for sample in results)
        reserved = torch.cuda.memory_reserved(device)
        free, _ = torch.cuda.mem_get_info(device)
        if case.profile_seconds and max(0, peak - reserved) <= free:
            profile, table = _profile(run, device, temp)
        else:
            profile, table = None, None
    measurement["profile"] = profile
    return measurement, table
