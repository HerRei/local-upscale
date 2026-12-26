#!/usr/bin/env python3
"""Run RC2 native edit commands against random bundles or explicit local weights."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tempfile
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np
from PIL import Image

import localsr
from localsr.core import dereflect, image_edit
from localsr.core.edit_memory import GIB, plan_edit, read_edit_memory, runs_on_cpu, with_addon
from localsr.worker.edit_guard import process_memory

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = (
    "baseline",
    "flash_auto",
    "flash_diffusion",
    "tile_128",
    "tile_384",
    "ov_05",
    "ov_025",
    "ov_0125",
    "vae_untiled",
    "vae_gpu",
    "te_vae_gpu",
    "vae_direct",
    "prefetch",
    "lora_merge",
    "cache_easycache",
    "cache_dbcache",
    "cache_taylorseer",
    "cache_spectrum",
    "threads_6",
    "threads_8",
    "threads_10",
)
STAGE_MARKERS = {
    "load": "loading tensors completed",
    "text_conditioning": "computing condition graph completed",
    "vae_encode": "computing vae encode graph completed",
    "sampling": "sampling completed",
    "vae_decode": "computing vae decode graph completed",
}


def substitute(args, option, value):
    index = args.index(option)
    args[index + 1] = value


def substitute_or_add(args, option, value):
    if option in args:
        substitute(args, option, value)
    else:
        args.extend((option, value))


def variant_command(baseline, variant):
    args = baseline.copy()
    if variant in ("flash_auto", "flash_diffusion"):
        args.remove("--fa")
        args.extend(("--flash-attn", "auto" if variant == "flash_auto" else "off,diffusion=on"))
    elif variant.startswith("tile_"):
        substitute(args, "--vae-tile-size", variant.removeprefix("tile_"))
    elif variant in ("ov_05", "ov_025", "ov_0125"):
        overlap = {"ov_05": "0.5", "ov_025": "0.25", "ov_0125": "0.125"}[variant]
        substitute_or_add(args, "--vae-tile-overlap", overlap)
    elif variant == "vae_untiled":
        if "--vae-tiling" in args:
            args.remove("--vae-tiling")
        for flag in ("--vae-tile-size", "--vae-tile-overlap"):
            if flag in args:
                idx = args.index(flag)
                del args[idx : idx + 2]
    elif variant == "vae_direct":
        args.extend(("--conv-direct", "auto,vae=on"))
    elif variant == "prefetch":
        args.remove("--disable-prefetch")
    elif variant == "lora_merge":
        substitute(args, "--lora-apply-mode", "immediately")
    elif variant.startswith("cache_"):
        args.extend(("--cache-mode", variant.removeprefix("cache_")))
    elif variant.startswith("threads_"):
        args.extend(("--threads", variant.removeprefix("threads_")))
    return args


def native_run(args, command, plan, memory, tmp, log):
    import psutil

    raw = tmp / "runtime.log"
    count = 0
    stages = {}
    started = time.perf_counter()
    mac = sys.platform == "darwin"
    if mac:
        command = ["/usr/bin/time", "-l", *command]
    peak_process = 0
    runtime_process = None
    exceeded = threading.Event()
    done = threading.Event()
    peak_vram_used = 0

    def observe_vram():
        nonlocal peak_vram_used
        if memory.gpu_total and not memory.unified and args.device.startswith("cuda"):
            current = read_edit_memory(args.device)
            peak_vram_used = max(peak_vram_used, current.gpu_total - current.gpu_free)

    parent = psutil.Process()

    def watch():
        nonlocal peak_process, runtime_process
        while not done.wait(0.1):
            for child in parent.children(recursive=True):
                try:
                    if Path(child.exe()).name == args.runtime.name:
                        runtime_process = child
                        peak_process = max(peak_process, process_memory(child))
                        # On macOS time is the guard's direct child, so enforce
                        # the same process ceiling on the timed sd-cli itself.
                        if mac and peak_process >= plan.process_limit:
                            exceeded.set()
                            child.terminate()
                            return
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue

    monitor = threading.Thread(target=watch, daemon=True)
    monitor.start()

    with raw.open("w") as raw_log:

        def on_line(line):
            nonlocal count
            raw_log.write(line + "\n")
            count += 1
            for stage, marker in STAGE_MARKERS.items():
                if marker in line:
                    match = re.search(r"taking ([0-9.]+)\s*(ms|s)", line)
                    if match:
                        seconds = float(match[1]) / (1000 if match[2] == "ms" else 1)
                        stages[stage] = stages.get(stage, 0.0) + seconds

        try:
            image_edit.run_guarded(
                command,
                plan,
                memory,
                tmp,
                exceeded,
                on_line=on_line,
                on_wait=observe_vram,
                deadline_seconds=args.timeout,
            )
        finally:
            done.set()
            monitor.join()
            if mac and runtime_process is not None and runtime_process.is_running():
                # If the guard stopped time before it reaped sd-cli, clean up
                # the actual model process before releasing the benchmark lock.
                try:
                    runtime_process.terminate()
                    runtime_process.wait(timeout=2)
                except psutil.NoSuchProcess:
                    pass
                except psutil.TimeoutExpired:
                    runtime_process.kill()
                    runtime_process.wait(timeout=2)
            if log:
                raw_log.flush()
                log.write_text(raw.read_text())
    lines = raw.read_text()
    physical = re.search(r"(\d+)\s+peak memory footprint", lines)
    if physical:
        peak_process = max(peak_process, int(physical[1]))
    if mac and peak_process > args.cap_gib * GIB:
        raise MemoryError(f"Native edit exceeded the Mac footprint cap: {peak_process} bytes")
    backend_peaks = [float(n) for n in re.findall(r"([0-9.]+) MB\(VRAM\)", lines)]
    stages["total"] = time.perf_counter() - started
    return {
        "seconds_by_stage": stages,
        "physical_footprint_bytes": peak_process if mac else None,
        "peak_sampled_process_rss_bytes": peak_process if not mac else None,
        "largest_reported_vram_buffer_mb": max(backend_peaks, default=None),
        "peak_sampled_total_vram_used_bytes": peak_vram_used or None,
        "runtime_log_lines": count,
    }


def prepare(args, model):
    random = args.weights == "random"
    path = args.random_dir if random else Path(args.weights)
    storage = None
    if random:
        if path is None:
            raise ValueError("--weights random requires --random-dir")
        mark = json.loads((path / "random-edit-weights.json").read_text())
        if mark["model"] != args.model or mark["lightning"] != args.lightning:
            raise ValueError("The random fixture does not match the requested model and speed")
        storage = mark.get("storage", "dense")
    files = {item["role"]: path / item["filename"] for item in model["files"]}
    if args.lightning:
        addon = image_edit.speed_addon(model["family"], "lightning")
        if addon is None:
            raise ValueError("Lightning requires a Qwen Image Edit 2511 base")
        files["lora"] = args.lora or path / addon["files"][0]["filename"]
    else:
        addon = None
    for file in files.values():
        if not file.is_file():
            raise FileNotFoundError(file)
    return files, addon, storage


def create_input(args, path, side):
    if args.input:
        with Image.open(args.input) as source:
            source.convert("RGB").resize((side, side), Image.Resampling.LANCZOS).save(path)
    else:
        rng = np.random.default_rng(42)
        Image.fromarray(rng.integers(0, 256, (side, side, 3), dtype=np.uint8)).save(path)


def make_command(args, model, files, addon, plan, reference, output, backend):
    gpu = (
        "cpu"
        if runs_on_cpu(model)
        else image_edit.resolve_edit_gpu(args.runtime, args.device, backend)
    )
    if model["family"] == "windowseat-reflection":
        return dereflect.build_tile_command(args.runtime, files, reference, output, plan, gpu)
    command = image_edit.build_edit_command(
        args.runtime,
        model,
        files,
        reference,
        output,
        args.prompt,
        plan,
        args.device,
        args.steps or (addon or model)["default_steps"],
        args.seed,
        (plan.max_dimension, plan.max_dimension),
        backend=backend,
        rocm=backend == "ROCM",
        gpu_override=gpu,
        cfg_scale=addon["cfg_scale"] if addon else None,
    )
    return command


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--variant", choices=(*VARIANTS, "all"), default="baseline")
    parser.add_argument(
        "--paired-baseline", action="store_true", help="Interleave one candidate with RC2"
    )
    parser.add_argument(
        "--weights", default="random", help="random or explicit local bundle directory"
    )
    parser.add_argument("--random-dir", type=Path)
    parser.add_argument("--device", default="mps")
    parser.add_argument("--size", type=int, default=512)
    parser.add_argument("--steps", type=int)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--runs", type=int, default=3)
    parser.add_argument("--lightning", action="store_true")
    parser.add_argument("--lora", type=Path)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--against", type=Path, help="Read a previously saved baseline RGB output")
    parser.add_argument(
        "--save-image", type=Path, help="Save the first result when benchmarking one variant"
    )
    parser.add_argument("--prompt", default="Make it a snowy winter evening.")
    parser.add_argument("--log-dir", type=Path)
    parser.add_argument("--cap-gib", type=float, default=6.5)
    parser.add_argument("--timeout", type=float, default=450)
    parser.add_argument("--allow-over-minimum", action="store_true")
    args = parser.parse_args()
    if not Path(localsr.__file__).resolve().is_relative_to(ROOT / "src"):
        parser.error(f"Set PYTHONPATH={ROOT / 'src'} to use this worktree")
    print(f"localsr.__file__ = {localsr.__file__}", file=sys.stderr, flush=True)
    if args.runs < 1 or args.size < 64 or args.size % 16:
        parser.error("--runs must be positive and --size a multiple of 16 at least 64")
    if args.steps is not None and args.steps < 1:
        parser.error("--steps must be positive")
    if sys.platform == "darwin" and not 0 < args.cap_gib <= 6.5:
        parser.error("Keep the Mac physical footprint under 7 GB")
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    args.runtime = image_edit.check_runtime(str(args.runtime.resolve()))
    meta = json.loads((args.runtime.parent / "runtime.json").read_text())
    backend = meta["backend"]
    models = {
        m["model_id"]: m for m in [*image_edit.edit_catalog(), *image_edit.step_models("dereflect")]
    }
    model = models.get(args.model)
    if model is None or model["family"] == "kandinsky-5-i2i-lite":
        parser.error("Choose a native edit or WindowSeat catalog ID")
    files, addon, storage = prepare(args, model)
    planned = with_addon(model, addon) if addon else model
    windowseat = model["family"] == "windowseat-reflection"
    effective_steps = args.steps or (addon or model)["default_steps"]
    candidates = [
        "baseline",
        "flash_auto",
        "flash_diffusion",
        "tile_128",
        "tile_384",
        "ov_05",
        "ov_025",
        "ov_0125",
        "vae_untiled",
        "vae_direct",
    ]
    if not runs_on_cpu(model):
        candidates.append("prefetch")
        if not windowseat:
            candidates.extend(("vae_gpu", "te_vae_gpu"))
    else:
        candidates.extend(("threads_6", "threads_8", "threads_10"))
    if addon:
        candidates.append("lora_merge")
    if effective_steps >= 8:
        candidates.extend(
            ("cache_easycache", "cache_dbcache", "cache_taylorseer", "cache_spectrum")
        )
    variants = candidates if args.variant == "all" else [args.variant]
    if args.paired_baseline and args.variant not in ("baseline", "all"):
        variants.insert(0, "baseline")
    if any(variant not in candidates for variant in variants):
        parser.error(f"Variants for this model: {', '.join(candidates)}")
    if args.save_image and len(variants) != 1:
        parser.error("--save-image requires one variant")
    if args.log_dir:
        args.log_dir.mkdir(parents=True, exist_ok=True)
    if runs_on_cpu(model) and args.device == "cpu" and sys.platform == "darwin":
        # The product's CPU-only path still uses the unified Mac admission plan.
        args.device = "mps"
    started = time.perf_counter()
    reference = None
    if args.against:
        with Image.open(args.against) as image:
            reference = np.asarray(image.convert("RGB")).copy()
    with tempfile.TemporaryDirectory(prefix="localsr-edit-bench-") as directory:
        tmp = Path(directory)
        input_path, output = tmp / "input.png", tmp / "output.png"
        for run in range(1, args.runs + 1):
            order = variants if run % 2 else variants[::-1]
            for variant in order:
                if sys.platform == "darwin" and time.perf_counter() - started + args.timeout > 570:
                    parser.exit(
                        2, "Split Mac runs into smaller lock allocations or lower --timeout.\n"
                    )
                memory = read_edit_memory(args.device)
                if windowseat:
                    plan = dereflect.plan_dereflect(model, memory)
                else:
                    plan = plan_edit(
                        planned,
                        memory,
                        args.size,
                        text_encoder="gpu" if variant == "te_vae_gpu" else "auto",
                        vae="gpu" if variant in ("vae_gpu", "te_vae_gpu") else "auto",
                        allow_over_minimum=args.allow_over_minimum,
                    )
                if memory.unified and sys.platform == "darwin":
                    if plan.required_ram > args.cap_gib * GIB:
                        raise MemoryError(
                            "The RC2 admission estimate exceeds the benchmark footprint cap"
                        )
                    plan = replace(
                        plan, process_limit=min(plan.process_limit, int(args.cap_gib * GIB))
                    )
                side = dereflect.PROCESSING_RESOLUTION if windowseat else plan.max_dimension
                create_input(args, input_path, side)
                output.unlink(missing_ok=True)
                command = make_command(args, model, files, addon, plan, input_path, output, backend)
                if not windowseat:
                    command.append("--disable-image-metadata")
                command.extend(("--log-level", "verbose"))
                log = args.log_dir / f"{args.model}-{variant}-{run}.log" if args.log_dir else None
                result = native_run(args, variant_command(command, variant), plan, memory, tmp, log)
                with Image.open(output) as edited:
                    pixels = np.asarray(edited.convert("RGB")).copy()
                if args.save_image and run == 1:
                    Image.fromarray(pixels).save(args.save_image)
                if variant == "baseline" and reference is None:
                    reference = pixels.copy()
                error = (
                    float(np.square(pixels.astype(np.float64) - reference).mean())
                    if reference is not None
                    else None
                )
                print(
                    json.dumps(
                        {
                            **result,
                            "model": args.model,
                            "variant": variant,
                            "run": run,
                            "runtime": meta,
                            "localsr": localsr.__file__,
                            "device": "cpu" if runs_on_cpu(model) else args.device,
                            "weights": "random" if args.weights == "random" else "local",
                            "random_weight_storage": storage,
                            "size": side,
                            "plan": asdict(plan),
                            "output_hash": hashlib.sha256(pixels.tobytes()).hexdigest(),
                            "psnr_vs_baseline": float(10 * np.log10(255**2 / error))
                            if error
                            else None,
                            "max_abs_vs_baseline": int(
                                np.abs(pixels.astype(np.int16) - reference).max()
                            )
                            if reference is not None
                            else None,
                        }
                    ),
                    flush=True,
                )


if __name__ == "__main__":
    main()
