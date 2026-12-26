#!/usr/bin/env python3
"""Confirmation benchmark runner for AMD ROCm tuning gates (tile size, queue, MIOpen find-mode).

Runs paired A/B measurements with real catalog checkpoints on an AMD ROCm GPU and emits
one JSONL record per condition plus a pass/fail summary against the promotion criteria:

- ``queue``: ``LOCALSR_GPU_QUEUE_CUDA=0`` vs ``1`` (normal and safe-memory), verifying
  bit-identical output (``inf`` dB, ``max_abs == 0``) and net speedup.
- ``tiles``: tile sizes (default ``256,384,512``) under ``MIOPEN_FIND_MODE=FAST``,
  recording cold first-run time, warm median, peak reserved VRAM, and PSNR/max_abs vs 256.
- ``miopen``: ``MIOPEN_FIND_MODE=FAST`` vs ``HYBRID`` in fresh isolated subprocesses with
  empty ``MIOPEN_USER_DB_PATH`` and ``MIOPEN_CUSTOM_CACHE_DIR`` per model, recording
  first-job wall time, warm median, peak VRAM, and PSNR/finite status.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
from PIL import Image

from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import ModelAdapter
from localsr.core.rocm_env import rocm_gfx_arch

ROCM_FP16_MIN_PSNR_DB = 50.0
ROCM_TILE_MIN_PSNR_DB = 50.0
ROCM_TILE_MAX_ABS_ERROR = 16
ROCM_TILE_MIN_SPEEDUP = 1.05
ROCM_QUEUE_MIN_SPEEDUP = 1.03
ROCM_MIOPEN_MIN_SPEEDUP = 1.03
ROCM_MIOPEN_MAX_COLD_REGRESSION = 1.15


def _psnr_and_max_abs(ref: np.ndarray, cand: np.ndarray) -> tuple[float, int]:
    diff = np.abs(ref.astype(np.int32) - cand.astype(np.int32))
    max_abs = int(diff.max()) if diff.size else 0
    mse = float(np.mean(diff.astype(np.float64) ** 2))
    psnr = math.inf if mse == 0.0 else 10.0 * math.log10((255.0**2) / mse)
    return psnr, max_abs


def _array_hash(arr: np.ndarray) -> str:
    return hashlib.sha256(np.ascontiguousarray(arr).tobytes()).hexdigest()[:16]


def _load_or_build_image(image_path: Path | None, width: int, height: int) -> torch.Tensor:
    if image_path is not None:
        with Image.open(image_path) as img:
            rgb = img.convert("RGB")
            arr = np.asarray(rgb, dtype=np.float32).transpose(2, 0, 1) / 255.0
            return torch.from_numpy(arr.copy())
    x = np.linspace(0.0, 1.0, width, dtype=np.float32)[None, :]
    y = np.linspace(0.0, 1.0, height, dtype=np.float32)[:, None]
    rng = np.random.default_rng(362)
    base = np.stack(
        np.broadcast_arrays(
            0.22 + 0.52 * x + 0.12 * np.sin(14.0 * y),
            0.25 + 0.45 * y + 0.08 * np.cos(10.0 * x),
            0.18 + 0.35 * x + 0.25 * y,
        ),
        axis=0,
    )
    arr = np.clip(base + rng.normal(0.0, 0.035, (3, height, width)).astype(np.float32), 0.0, 1.0)
    return torch.from_numpy(arr.copy())


def evaluate_queue_gate(
    baseline_s: float,
    queued_s: float,
    psnr_db: float,
    max_abs: int,
    *,
    min_speedup: float = ROCM_QUEUE_MIN_SPEEDUP,
) -> dict[str, Any]:
    speedup = baseline_s / queued_s if queued_s > 0 else 0.0
    bit_identical = math.isinf(psnr_db) and max_abs == 0
    return {
        "speedup": round(speedup, 4),
        "bit_identical": bit_identical,
        "passed": bit_identical and speedup >= min_speedup,
    }


def evaluate_tile_gate(
    base_warm_s: float,
    cand_warm_s: float,
    base_cold_s: float,
    cand_cold_s: float,
    psnr_db: float,
    max_abs: int,
    *,
    min_speedup: float = ROCM_TILE_MIN_SPEEDUP,
    min_psnr_db: float = ROCM_TILE_MIN_PSNR_DB,
    max_abs_limit: int = ROCM_TILE_MAX_ABS_ERROR,
    max_cold_ratio: float = ROCM_MIOPEN_MAX_COLD_REGRESSION,
) -> dict[str, Any]:
    warm_speedup = base_warm_s / cand_warm_s if cand_warm_s > 0 else 0.0
    cold_ratio = cand_cold_s / base_cold_s if base_cold_s > 0 else math.inf
    quality_ok = (math.isinf(psnr_db) or psnr_db >= min_psnr_db) and max_abs <= max_abs_limit
    passed = quality_ok and warm_speedup >= min_speedup and cold_ratio <= max_cold_ratio
    return {
        "warm_speedup": round(warm_speedup, 4),
        "cold_ratio": round(cold_ratio, 4),
        "quality_ok": quality_ok,
        "passed": passed,
    }


def evaluate_miopen_gate(
    fast_warm_s: float,
    hybrid_warm_s: float,
    fast_cold_s: float,
    hybrid_cold_s: float,
    psnr_db: float,
    finite: bool,
    *,
    min_speedup: float = ROCM_MIOPEN_MIN_SPEEDUP,
    min_psnr_db: float = ROCM_FP16_MIN_PSNR_DB,
    max_cold_ratio: float = ROCM_MIOPEN_MAX_COLD_REGRESSION,
) -> dict[str, Any]:
    warm_speedup = fast_warm_s / hybrid_warm_s if hybrid_warm_s > 0 else 0.0
    cold_ratio = hybrid_cold_s / fast_cold_s if fast_cold_s > 0 else math.inf
    quality_ok = finite and (math.isinf(psnr_db) or psnr_db >= min_psnr_db)
    passed = quality_ok and warm_speedup >= min_speedup and cold_ratio <= max_cold_ratio
    return {
        "warm_speedup": round(warm_speedup, 4),
        "cold_ratio": round(cold_ratio, 4),
        "quality_ok": quality_ok,
        "passed": passed,
    }


def _sync(device: str) -> None:
    if device.startswith("cuda") and torch.cuda.is_available():
        torch.cuda.synchronize()


def _run_photo_once(
    engine: InferenceEngine,
    model_path: Path,
    model_info: Any,
    tensor: torch.Tensor,
    device: str,
    precision: str,
    tile_size: int,
    halo: int,
    *,
    safe_memory: bool,
) -> tuple[float, np.ndarray, int]:
    if device.startswith("cuda") and torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats()
    _sync(device)
    t0 = time.perf_counter()
    writer = engine.process_image(
        {"tensor": tensor},
        model_info,
        str(model_path),
        device,
        precision,
        tile_size,
        halo,
        threading.Event(),
        lambda *_args: None,
        safe_memory=safe_memory,
    )
    _sync(device)
    elapsed = time.perf_counter() - t0
    peak_reserved = (
        int(torch.cuda.max_memory_reserved())
        if device.startswith("cuda") and torch.cuda.is_available()
        else 0
    )
    try:
        out = np.array(writer.get_array(), copy=True)
    finally:
        writer.cleanup()
    return elapsed, out, peak_reserved


def _run_queue_suite(args: argparse.Namespace) -> list[dict[str, Any]]:
    tensor = _load_or_build_image(args.image, args.width, args.height)
    records: list[dict[str, Any]] = []
    arch = rocm_gfx_arch(torch_module=torch) if args.device.startswith("cuda") else None
    for model_path in args.models:
        adapter = ModelAdapter(allow_unverified_checkpoints=True)
        info = adapter.inspect(str(model_path))
        for safe_memory in (False, True):
            results_by_flag: dict[str, dict[str, Any]] = {}
            outputs_by_flag: dict[str, np.ndarray] = {}
            for flag in ("0", "1"):
                os.environ["LOCALSR_GPU_QUEUE_CUDA"] = flag
                os.environ["LOCALSR_ROCM_TILE_SIZE"] = "0"
                engine = InferenceEngine(adapter)
                engine.neural_engine_enabled = False
                # Warmup pass
                _, _, _ = _run_photo_once(
                    engine,
                    model_path,
                    info,
                    tensor,
                    args.device,
                    args.precision,
                    args.tile_size,
                    args.halo,
                    safe_memory=safe_memory,
                )
                times: list[float] = []
                peak_res = 0
                out_arr: np.ndarray | None = None
                for _ in range(args.repeats):
                    dt_s, arr, peak = _run_photo_once(
                        engine,
                        model_path,
                        info,
                        tensor,
                        args.device,
                        args.precision,
                        args.tile_size,
                        args.halo,
                        safe_memory=safe_memory,
                    )
                    times.append(dt_s)
                    peak_res = max(peak_res, peak)
                    out_arr = arr
                engine.release_all()
                assert out_arr is not None
                outputs_by_flag[flag] = out_arr
                results_by_flag[flag] = {
                    "median_s": round(statistics.median(times), 4),
                    "peak_reserved_mib": round(peak_res / (1024**2), 1),
                    "hash": _array_hash(out_arr),
                }
            psnr, max_abs = _psnr_and_max_abs(outputs_by_flag["0"], outputs_by_flag["1"])
            gate = evaluate_queue_gate(
                results_by_flag["0"]["median_s"],
                results_by_flag["1"]["median_s"],
                psnr,
                max_abs,
            )
            records.append(
                {
                    "suite": "queue",
                    "arch": arch,
                    "model": model_path.name,
                    "architecture": info.architecture,
                    "safe_memory": safe_memory,
                    "tile_size": args.tile_size,
                    "precision": args.precision,
                    "queue_off": results_by_flag["0"],
                    "queue_on": results_by_flag["1"],
                    "psnr_db": "inf" if math.isinf(psnr) else round(psnr, 2),
                    "max_abs": max_abs,
                    **gate,
                }
            )
    return records


def _run_tiles_suite(args: argparse.Namespace) -> list[dict[str, Any]]:
    tensor = _load_or_build_image(args.image, args.width, args.height)
    tile_sizes = [int(tok.strip()) for tok in args.tile_sizes.split(",") if tok.strip()]
    records: list[dict[str, Any]] = []
    arch = rocm_gfx_arch(torch_module=torch) if args.device.startswith("cuda") else None
    for model_path in args.models:
        adapter = ModelAdapter(allow_unverified_checkpoints=True)
        info = adapter.inspect(str(model_path))
        ref_out: np.ndarray | None = None
        ref_warm = 0.0
        ref_cold = 0.0
        for tile in tile_sizes:
            os.environ["LOCALSR_ROCM_TILE_SIZE"] = "0"
            engine = InferenceEngine(adapter)
            engine.neural_engine_enabled = False
            cold_s, out_arr, peak_res = _run_photo_once(
                engine,
                model_path,
                info,
                tensor,
                args.device,
                args.precision,
                tile,
                args.halo,
                safe_memory=False,
            )
            warm_times: list[float] = []
            for _ in range(args.repeats):
                dt_s, out_arr, peak = _run_photo_once(
                    engine,
                    model_path,
                    info,
                    tensor,
                    args.device,
                    args.precision,
                    tile,
                    args.halo,
                    safe_memory=False,
                )
                warm_times.append(dt_s)
                peak_res = max(peak_res, peak)
            engine.release_all()
            warm_med = statistics.median(warm_times)
            if ref_out is None:
                ref_out = out_arr
                ref_warm = warm_med
                ref_cold = cold_s
                psnr, max_abs = math.inf, 0
                gate = {
                    "warm_speedup": 1.0,
                    "cold_ratio": 1.0,
                    "quality_ok": True,
                    "passed": True,
                }
            else:
                psnr, max_abs = _psnr_and_max_abs(ref_out, out_arr)
                gate = evaluate_tile_gate(ref_warm, warm_med, ref_cold, cold_s, psnr, max_abs)
            records.append(
                {
                    "suite": "tiles",
                    "arch": arch,
                    "model": model_path.name,
                    "architecture": info.architecture,
                    "tile_size": tile,
                    "precision": args.precision,
                    "cold_s": round(cold_s, 4),
                    "warm_median_s": round(warm_med, 4),
                    "peak_reserved_mib": round(peak_res / (1024**2), 1),
                    "psnr_db": "inf" if math.isinf(psnr) else round(psnr, 2),
                    "max_abs": max_abs,
                    **gate,
                }
            )
    return records


def _run_miopen_child(args: argparse.Namespace) -> int:
    tensor = _load_or_build_image(args.image, args.width, args.height)
    model_path = args.models[0]
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    info = adapter.inspect(str(model_path))
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    cold_s, out_arr, peak_res = _run_photo_once(
        engine,
        model_path,
        info,
        tensor,
        args.device,
        args.precision,
        args.tile_size,
        args.halo,
        safe_memory=False,
    )
    warm_times: list[float] = []
    for _ in range(args.repeats):
        dt_s, out_arr, peak = _run_photo_once(
            engine,
            model_path,
            info,
            tensor,
            args.device,
            args.precision,
            args.tile_size,
            args.halo,
            safe_memory=False,
        )
        warm_times.append(dt_s)
        peak_res = max(peak_res, peak)
    engine.release_all()
    if args.save_npz is not None:
        np.save(args.save_npz, out_arr)
    payload = {
        "architecture": info.architecture,
        "arch": rocm_gfx_arch(torch_module=torch) if args.device.startswith("cuda") else None,
        "cold_s": round(cold_s, 4),
        "warm_median_s": round(statistics.median(warm_times), 4),
        "peak_reserved_mib": round(peak_res / (1024**2), 1),
        "finite": bool(np.isfinite(out_arr).all()),
        "hash": _array_hash(out_arr),
    }
    print(json.dumps(payload))
    return 0


def _run_miopen_suite(args: argparse.Namespace) -> list[dict[str, Any]]:
    modes = [m.strip().upper() for m in args.find_modes.split(",") if m.strip()]
    records: list[dict[str, Any]] = []
    script_path = Path(__file__).resolve()
    for model_path in args.models:
        mode_results: dict[str, dict[str, Any]] = {}
        mode_arrays: dict[str, np.ndarray] = {}
        with tempfile.TemporaryDirectory(prefix="localsr-miopen-bench-") as tmp:
            tmp_root = Path(tmp)
            for mode in modes:
                db_dir = tmp_root / f"db-{mode}"
                cache_dir = tmp_root / f"cache-{mode}"
                db_dir.mkdir()
                cache_dir.mkdir()
                out_npy = tmp_root / f"out-{mode}.npy"
                env = dict(os.environ)
                env["MIOPEN_FIND_MODE"] = mode
                env["MIOPEN_USER_DB_PATH"] = str(db_dir)
                env["MIOPEN_CUSTOM_CACHE_DIR"] = str(cache_dir)
                cmd = [
                    sys.executable,
                    str(script_path),
                    "--suite",
                    "miopen-child",
                    "--device",
                    args.device,
                    "--models",
                    str(model_path),
                    "--width",
                    str(args.width),
                    "--height",
                    str(args.height),
                    "--tile-size",
                    str(args.tile_size),
                    "--halo",
                    str(args.halo),
                    "--precision",
                    args.precision,
                    "--repeats",
                    str(args.repeats),
                    "--save-npz",
                    str(out_npy),
                ]
                if args.image is not None:
                    cmd.extend(["--image", str(args.image)])
                proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=True)
                mode_results[mode] = json.loads(proc.stdout.strip().splitlines()[-1])
                mode_arrays[mode] = np.load(out_npy)
        ref_mode = modes[0]
        ref_data = mode_results[ref_mode]
        ref_arr = mode_arrays[ref_mode]
        for mode in modes[1:]:
            cand = mode_results[mode]
            psnr, max_abs = _psnr_and_max_abs(ref_arr, mode_arrays[mode])
            gate = evaluate_miopen_gate(
                ref_data["warm_median_s"],
                cand["warm_median_s"],
                ref_data["cold_s"],
                cand["cold_s"],
                psnr,
                bool(cand["finite"]),
            )
            records.append(
                {
                    "suite": "miopen",
                    "arch": cand["arch"],
                    "model": model_path.name,
                    "architecture": cand["architecture"],
                    "ref_mode": ref_mode,
                    "cand_mode": mode,
                    "ref": ref_data,
                    "cand": cand,
                    "psnr_db": "inf" if math.isinf(psnr) else round(psnr, 2),
                    "max_abs": max_abs,
                    **gate,
                }
            )
    return records


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--suite",
        choices=("queue", "tiles", "miopen", "miopen-child"),
        required=True,
    )
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--models", nargs="+", type=Path, required=True)
    parser.add_argument("--image", type=Path, default=None)
    parser.add_argument("--width", type=int, default=1152)
    parser.add_argument("--height", type=int, default=864)
    parser.add_argument("--tile-size", type=int, default=256)
    parser.add_argument("--tile-sizes", type=str, default="256,384,512")
    parser.add_argument("--halo", type=int, default=32)
    parser.add_argument("--precision", default="auto")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--find-modes", type=str, default="FAST,HYBRID")
    parser.add_argument("--out-jsonl", type=Path, default=None)
    parser.add_argument("--save-npz", type=Path, default=None)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.suite == "miopen-child":
        return _run_miopen_child(args)
    if args.suite == "queue":
        records = _run_queue_suite(args)
    elif args.suite == "tiles":
        records = _run_tiles_suite(args)
    else:
        records = _run_miopen_suite(args)
    lines = [json.dumps(rec) for rec in records]
    for line in lines:
        print(line)
    if args.out_jsonl is not None:
        args.out_jsonl.parent.mkdir(parents=True, exist_ok=True)
        args.out_jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
