#!/usr/bin/env python3
"""A/B real jobs through a frozen CUDA worker with isolated tuning and compile caches.

The input/checkpoint paths must already exist. Outputs are discarded after export
comparison, and warm jobs reuse one worker. No source-worker fallback is allowed.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import statistics
import tempfile
import time
from itertools import zip_longest
from pathlib import Path

import av
import numpy as np
from acceptance_worker import Worker
from PIL import Image

from localsr.protocol.messages import JobRequest, VideoJobRequest

VARIANTS = {
    "flashvsr": {
        "gather_bucket": {"FLASHVSR_ATTENTION": "gather_bucket"},
        "gather": {"FLASHVSR_ATTENTION": "gather"},
        "clean": {},
        "auto": {"FLASHVSR_ATTENTION": "auto"},
        "triton": {"FLASHVSR_ATTENTION": "triton"},
        "flex": {"FLASHVSR_ATTENTION": "flex"},
        "aot": {"FLASHVSR_ATTENTION": "aot"},
    },
    "imagesr": {
        "eager": {"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "eager"},
        "clean": {},
        "auto": {"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "auto"},
        "regional": {"LOCALSR_KANDINSKY_IMAGESR_COMPILE": "regional"},
    },
    "fixed": {
        "eager": {"LOCALSR_CUDA_FIXED_TILE_COMPILE": "eager"},
        "clean": {},
        "default": {"LOCALSR_CUDA_FIXED_TILE_COMPILE": "default"},
        "reduce-overhead": {"LOCALSR_CUDA_FIXED_TILE_COMPILE": "reduce-overhead"},
    },
    "rife": {
        "eager": {"LOCALSR_RIFE_COMPILE": "eager"},
        "clean": {},
        "default": {"LOCALSR_RIFE_COMPILE": "default"},
        "reduce-overhead": {"LOCALSR_RIFE_COMPILE": "reduce-overhead"},
    },
    "span": {
        "eager": {"LOCALSR_CUDA_SPAN_ORT": "0"},
        "clean": {},
        "ort": {"LOCALSR_CUDA_SPAN_ORT": "1"},
    },
}
QUALITY = {
    "flashvsr": (45, 24 / 255),
    "imagesr": (38, 24 / 255),
    "fixed": (50, 16 / 255),
    "rife": (50, 16 / 255),
    "span": (50, 1 / 255),
}


def clean_environment(root: Path, switches: dict[str, str], no_compiler: bool):
    prefixes = ("LOCALSR_", "FLASHVSR_", "TRITON_", "TORCHINDUCTOR_", "PYTORCH_", "TORCH_")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.upper().startswith(prefixes)
        and key.upper()
        not in {
            "PYTHONPATH",
            "PYTHONHOME",
            "CC",
            "CXX",
            "CUDA_HOME",
            "CUDA_PATH",
            "CUDA_LAUNCH_BLOCKING",
            "NVIDIA_TF32_OVERRIDE",
            "LD_LIBRARY_PATH",
            "LD_PRELOAD",
            "DYLD_LIBRARY_PATH",
        }
    }
    if no_compiler:
        empty = root / "empty-path"
        empty.mkdir()
        env["PATH"] = str(empty)
    env.update(
        {
            "LOCALSR_TRITON_CACHE_ROOT": str(root / "triton"),
            "LOCALSR_ONNX_GATE_CACHE": str(root / "onnx"),
            "CUDA_CACHE_PATH": str(root / "driver"),
            **switches,
        }
    )
    return env


def request(args, output: Path, job_id: str) -> tuple[str, dict, str]:
    common = dict(
        job_id=job_id,
        model_path=str(args.model.resolve()),
        device=args.device,
        tile_size=args.tile,
        halo=16,
        precision="auto" if args.case in {"imagesr", "flashvsr"} else "fp32",
        safe_memory=True,
        output_scale=args.scale,
        preview_enabled=False,
    )
    if args.case in {"imagesr", "fixed", "span"}:
        stages = None
        if args.case == "imagesr":
            stages = [
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": args.model_id,
                    "model_path": common["model_path"],
                    "params": {"creativity": 4},
                }
            ]
        job = JobRequest(
            **common,
            image_path=str(args.input.resolve()),
            output_path=str(output),
            output_format="png",
            jpeg_quality=95,
            preserve_metadata=False,
            stages=stages,
        )
        return "job_request", json.loads(job.to_json())["data"], "job_completed"
    is_flash = args.case == "flashvsr"
    job = VideoJobRequest(
        **common,
        video_path=str(args.input.resolve()),
        output_video_path=str(output),
        container="mkv",
        video_codec="ffv1",
        crf=0,
        fps=None,
        end_frame=args.frames - 1,
        model_kind="flashvsr" if is_flash else "spandrel_image",
        video_model_id="flashvsr_v11" if is_flash else None,
        bundle_dir=common["model_path"] if is_flash else None,
        temporal_window=37 if is_flash else 0,
        temporal_overlap=8 if is_flash else 0,
        target_resolution=args.target_resolution if is_flash else 0,
        interpolation="off" if is_flash else "x2",
        interpolation_order="before_upscale",
        interpolation_model_id=None if is_flash else "rife_4_26",
        interpolation_bundle_dir=None if is_flash else str(args.rife_bundle.resolve()),
    )
    return "video_job_request", json.loads(job.to_json())["data"], "video_job_completed"


def pixels(path: Path):
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}:
        with Image.open(path) as picture:
            yield np.asarray(picture.convert("RGB"))
    else:
        with av.open(str(path)) as container:
            for frame in container.decode(video=0):
                yield frame.to_ndarray(format="rgb24")


def compare(reference: Path, output: Path) -> dict:
    sse = count = max_error = frames = 0
    for lhs, rhs in zip_longest(pixels(reference), pixels(output)):
        if lhs is None or rhs is None or lhs.shape != rhs.shape:
            raise ValueError("Export frame count or shape differs from reference")
        difference = lhs.astype(np.float32) - rhs.astype(np.float32)
        sse += float(np.sum(difference * difference, dtype=np.float64))
        count += difference.size
        max_error = max(max_error, float(np.abs(difference).max()))
        frames += 1
    if not count:
        raise ValueError("No decoded export pixels")
    return {
        "psnr_db": 10 * math.log10(255**2 * count / sse) if sse else "inf",
        "max_error": max_error / 255,
        "frames": frames,
    }


def measure(args, root: Path, variant: str, reference: Path, label: str) -> dict:
    root.mkdir()
    switches = dict(VARIANTS[args.case][variant])
    if args.case == "imagesr" and args.resident:
        switches["LOCALSR_CUDA_IMAGESR_STREAM_Q8"] = "0"
    if args.triton_runtime:
        switches["LOCALSR_TRITON_RUNTIME_DIR"] = str(args.triton_runtime.resolve())
        if args.cc:
            switches["CC"] = str(args.cc.resolve())
    environment = clean_environment(root, switches, args.no_host_compiler)
    record = {"variant": variant, "label": label, "switches": switches, "jobs": []}

    def execute_jobs(worker_root: Path, jobs: int, run_label: str) -> tuple[list, str, float, dict]:
        worker_root.mkdir()
        started = time.perf_counter()
        worker = Worker(args.worker, worker_root, environment=environment)
        measured = []
        try:
            worker.until("worker_ready", timeout=120)
            startup = time.perf_counter() - started
            worker.send(
                "handshake_request",
                {
                    "client_name": "LocalSR CUDA benchmark",
                    "client_version": "0.8.0",
                    "protocol_version": 1,
                },
            )
            engine_info = worker.until("engine_info", timeout=120)
            for index in range(jobs):
                output = worker_root / f"job-{index}{reference.suffix}"
                kind, data, completion = request(args, output, f"{run_label}-{index}")
                started = time.perf_counter()
                worker.send(kind, data)
                result = worker.until(completion, timeout=args.timeout)
                elapsed = time.perf_counter() - started
                if not reference.exists():
                    output.replace(reference)
                    output = reference
                quality = compare(reference, output)
                if args.ground_truth:
                    quality["gt_psnr_db"] = compare(args.ground_truth, output)["psnr_db"]
                measured.append(
                    {
                        "seconds": elapsed,
                        "quality": quality,
                        "completion": result,
                        "statuses": [
                            event["data"]
                            for event in worker.seen
                            if event["type"] == "engine_status"
                        ],
                    }
                )
                if output != reference:
                    output.unlink()
        finally:
            worker.close()
            log = (worker_root / "worker.log").read_text(encoding="utf-8", errors="replace")
            record["worker_log" if run_label == label else "restart_worker_log"] = log
        return measured, log, startup, engine_info

    try:
        jobs, log, startup, info = execute_jobs(root / "cold", args.repeats + 1, label)
        record.update(jobs=jobs, startup_seconds=startup, engine_info=info, worker_log=log)
        record["warm_median_seconds"] = statistics.median(job["seconds"] for job in jobs[1:])
        if args.restart_warm:
            # Same on-disk compiler/driver caches, new model and worker process.
            warm_jobs, warm_log, warm_startup, _ = execute_jobs(
                root / "restart", 1, f"{label}-restart"
            )
            record.update(
                restart_job=warm_jobs[0],
                restart_worker_log=warm_log,
                restart_startup_seconds=warm_startup,
            )
    except Exception as exc:
        record["error"] = repr(exc)
    return record


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", required=True, type=Path)
    parser.add_argument("--case", required=True, choices=VARIANTS)
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--model", required=True, type=Path)
    parser.add_argument("--model-id", default="kandinsky_imagesr_2_q8")
    parser.add_argument("--rife-bundle", type=Path)
    parser.add_argument("--ground-truth", type=Path)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--scale", type=int, default=4)
    parser.add_argument("--tile", type=int, default=128)
    parser.add_argument("--frames", type=int, default=33)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=3600)
    parser.add_argument("--variants", nargs="+")
    parser.add_argument("--resident", action="store_true")
    parser.add_argument(
        "--restart-warm", action="store_true", help="Measure a new worker with the same disk caches"
    )
    parser.add_argument("--no-host-compiler", action="store_true")
    parser.add_argument("--triton-runtime", type=Path)
    parser.add_argument("--cc", type=Path)
    parser.add_argument("--report", required=True, type=Path)
    args = parser.parse_args()
    variants = args.variants or list(VARIANTS[args.case])
    if any(name not in VARIANTS[args.case] for name in variants) or args.repeats < 1:
        parser.error("Invalid variants or repeat count")
    if len(variants) < 2:
        parser.error("Supply at least a baseline and one candidate")
    if args.case == "rife" and not args.rife_bundle:
        parser.error("--rife-bundle is required for RIFE")
    if not args.input.is_file() or not args.model.exists() or not args.worker.is_file():
        parser.error("Worker, input and real weights must already exist")
    if args.no_host_compiler and args.triton_runtime:
        parser.error("Run the clean no-compiler and external runtime checks separately")
    if args.case == "flashvsr":
        with av.open(str(args.input)) as source:
            stream = source.streams.video[0]
            args.target_resolution = min(stream.width, stream.height) * args.scale
    worker_root = args.worker.resolve().parent
    report = {
        "case": args.case,
        "device": args.device,
        "baseline": variants[0],
        "worker_package_bytes": sum(
            path.stat().st_size
            for path in worker_root.rglob("*")
            if path.is_file() and not path.is_symlink()
        ),
        "runtime_metadata": sorted(
            path.name
            for path in (worker_root / "_internal").glob("*.dist-info")
            if path.name.startswith(("torch-", "onnxruntime", "triton"))
        ),
        "runs": [],
    }
    args.report.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="localsr-cuda-ab-") as temp:
        root = Path(temp)
        suffix = ".mkv" if args.case in {"flashvsr", "rife"} else ".png"
        reference = root / f"reference{suffix}"
        try:
            for index, variant in enumerate([*variants, variants[0]]):
                label = f"{index}-{variant}"
                result = measure(args, root / label, variant, reference, label)
                report["runs"].append(result)
                if "error" in result:
                    raise RuntimeError(f"{label}: {result['error']}")
                print(label, result["warm_median_seconds"], flush=True)
            base, anchor = report["runs"][0], report["runs"][-1]
            min_psnr, max_error = QUALITY[args.case]
            for run in report["runs"][1:-1]:
                quality_jobs = [*run["jobs"]]
                if args.restart_warm:
                    quality_jobs.append(run["restart_job"])
                    run["restart_win"] = run["restart_job"]["seconds"] < 0.95 * min(
                        base["restart_job"]["seconds"], anchor["restart_job"]["seconds"]
                    )
                run["quality_pass"] = all(
                    float(job["quality"]["psnr_db"]) >= min_psnr
                    and job["quality"]["max_error"] <= max_error
                    for job in quality_jobs
                )
                if args.ground_truth:
                    gt_reference = min(float(job["quality"]["gt_psnr_db"]) for job in base["jobs"])
                    run["quality_pass"] = run["quality_pass"] and all(
                        float(job["quality"]["gt_psnr_db"]) >= gt_reference - 0.1
                        for job in quality_jobs
                    )
                run["warm_win"] = run["warm_median_seconds"] < 0.95 * min(
                    base["warm_median_seconds"], anchor["warm_median_seconds"]
                )
                run["cold_win"] = run["jobs"][0]["seconds"] < 0.95 * min(
                    base["jobs"][0]["seconds"], anchor["jobs"][0]["seconds"]
                )
        except Exception as exc:
            report["error"] = repr(exc)
            raise
        finally:
            args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
