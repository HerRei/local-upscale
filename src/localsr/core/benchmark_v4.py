"""LocalSR Benchmark v4: the frozen score (docs/benchmark.md, "Benchmark v4 is frozen").

Two fixed networks with generated weights (`synthetic_weights`, manifests and golden values in
``benchmark_v4_workloads.json``) and one fixed clean-up step are timed on every device of the
computer through the same `InferenceEngine` path a job uses. Nothing is downloaded and no
catalog entry, live gate or setting decides what is timed or how: every rule comes from
`benchmark_v4_spec`. The score depends on the hardware and the runtime (PyTorch, drivers, the
OS), never on which models are installed.

Checks that make a row count (each fails closed):
- the workload files hold exactly the frozen tensors (content digest), and the CPU output of
  ``s2`` and of the clean-up matches the frozen block means (a changed forward pass or
  clean-up step makes the run "workload_check: failed", which cannot be shared);
- an accelerator's output on ``s1`` and ``s2`` matches the CPU's to the bucket's PSNR floor;
- the route really ran on the device it is listed under: a PyTorch device of that type at
  FP32, the ONNX Runtime provider of that device with verified execution, or Core ML on the
  Neural Engine (not the GPU).
"""

from __future__ import annotations

import contextlib
import logging
import math
import os
import statistics
import sys
import threading
import time
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import torch

from . import benchmark_v4_spec as spec
from .benchmark import percentile
from .benchmark_v2 import (
    PROGRESS_INTERVAL_SECONDS,
    StageUpdate,
    _PeakMemorySampler,
    _thermal_state,
)
from .benchmark_v3 import (
    NEURAL_ENGINE_DEVICE_ID,
    _render_preview,
    cpu_thread_counts,
    enumerate_benchmark_devices,
)
from .hardware import cpu_memory_format, cpu_supports_avx2
from .synthetic_weights import build_state, ensure_file

logger = logging.getLogger(__name__)

CACHE_ENV = "LOCALSR_BENCHMARK_CACHE"
TORCH_DEVICE_TYPES = {"cpu": "cpu", "mps": "mps", "cuda": "cuda", "rocm": "cuda", "xpu": "xpu"}
ONNX_DEVICE_TYPES = frozenset({"directml", "openvino", "npu"})
# Worst first. A state the platform does not report ranks with nominal.
THERMAL_RANK = {"critical": 4, "serious": 3, "wait": 3, "sleep": 3, "fair": 1}
OUT_OF_MEMORY = "ran out of memory at the frozen tile size"
# How an infinite golden difference (golden_delta) is reported: JSON has no infinity. It is the
# largest difference two 8-bit block means can have.
GOLDEN_DELTA_WORST = 255.0
# How a bit-identical accelerator output (infinite PSNR) is reported: every accelerator row
# carries a number, and real differences on s1 and s2 stay below about 118 dB.
PSNR_IDENTICAL_DB = 200.0
# Sanity ceiling on 8x8 block-mean difference from the frozen CPU golden output during an
# unscored GPU-only run (FP32 GPUs stay near 0.0002, FP16 Neural Engine near 0.08).
GPU_ONLY_GOLDEN_TOLERANCE = 2.0
# Shown in brackets after the part's name ("Quick Upscale (PULSE 64×8)"); display only.
PART_LABELS = {
    "quick": "PULSE 64×8",
    "best": "RealPLKSR 64×28",
    "cleanup": "sharpen + de-halo",
}


class BenchmarkCancelled(InterruptedError):
    pass


def cache_directory() -> Path:
    """Where the workload files are kept between runs (about 32 MB)."""
    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "LocalSR"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "LocalSR"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "LocalSR"
    return base / "benchmark" / "v4"


def workload_state(workload_id: str) -> dict[str, np.ndarray]:
    return build_state(spec.workloads()["workloads"][workload_id]["entries"])


def prepare_workload(workload_id: str, directory: Path | None = None) -> tuple[Path, bool]:
    """Write (or keep) the workload's safetensors file; True when it holds the frozen tensors."""
    entry = spec.workloads()["workloads"][workload_id]
    path = (directory or cache_directory()) / f"{workload_id}.safetensors"
    digest = ensure_file(workload_state(workload_id), path, entry["digest"])
    return path, digest == entry["digest"] and path.exists()


# ------------------------------------------------------------------ frozen clean-up step
# A copy of dehalo + natural sharpen as they were on 21 Dec 2026 (core/dehalo.py,
# core/natural_sharpen.py, core/luma_ops.py), so that improving the app's own step does not
# move a score. Radii follow the step's defaults for a 1024 x 768 picture at scale 1.

_LUMA = (np.float32(0.2126), np.float32(0.7152), np.float32(0.0722))


def _luma(rgb: np.ndarray) -> np.ndarray:
    return rgb[..., 0] * _LUMA[0] + rgb[..., 1] * _LUMA[1] + rgb[..., 2] * _LUMA[2]


def _with_luma(rgb: np.ndarray, new: np.ndarray, old: np.ndarray) -> np.ndarray:
    delta = new - old
    lowest = np.minimum(np.minimum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])
    highest = np.maximum(np.maximum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])
    delta = np.clip(delta, -lowest, 1.0 - highest)
    return rgb + delta[..., None]


def _gaussian(plane: np.ndarray, sigma: float) -> np.ndarray:
    size = 2 * ((round(sigma * 8.0 + 1.0) | 1) // 2) + 1
    return cv2.GaussianBlur(plane, (size, size), sigma, sigma, borderType=cv2.BORDER_REFLECT)


def _local_range(plane: np.ndarray, radius: int) -> tuple[np.ndarray, np.ndarray]:
    size = 2 * max(1, int(radius)) + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_RECT, (size, size))
    return (
        cv2.erode(plane, kernel, borderType=cv2.BORDER_REFLECT),
        cv2.dilate(plane, kernel, borderType=cv2.BORDER_REFLECT),
    )


def _dehalo(rgb: np.ndarray) -> np.ndarray:
    sigma = 1.5
    plane = _luma(rgb)
    window = int(math.ceil(2.5 * sigma))
    lowest, highest = _local_range(_gaussian(plane, sigma), window)
    wide_low, wide_high = _local_range(_gaussian(plane, 1.5 * sigma), window)
    ramp = np.clip((wide_high - wide_low - 0.06) / 0.1, 0.0, 1.0)
    weight = ramp * ramp * (3.0 - 2.0 * ramp)
    cap = 0.25 * (highest - lowest)
    over = np.minimum(np.maximum(plane - highest, 0.0), cap)
    under = np.minimum(np.maximum(lowest - plane, 0.0), cap)
    return _with_luma(rgb, plane - weight * over + weight * under, plane)


def _sharpen(rgb: np.ndarray) -> np.ndarray:
    sigma = 1.0
    plane = _luma(rgb)
    detail = plane - _gaussian(plane, sigma)
    mask = np.array([[1, -2, 1], [-2, 4, -2], [1, -2, 1]], dtype=np.float32)
    response = cv2.filter2D(plane, cv2.CV_32F, mask, borderType=cv2.BORDER_REFLECT)
    noise = float(1.4826 * np.median(np.abs(response)) / 6.0)
    core = np.float32(2.0 * noise)
    cored = np.sign(detail) * np.maximum(np.abs(detail) - core, 0.0)
    sharpened = plane + np.float32(2.0) * cored
    lowest, highest = _local_range(plane, 2)
    room = np.float32(0.05) * (highest - lowest)
    return _with_luma(rgb, np.clip(sharpened, lowest - room, highest + room), plane)


def _hwc(tensor: torch.Tensor) -> np.ndarray:
    return np.ascontiguousarray(tensor.detach().cpu().float().numpy()[:3].transpose(1, 2, 0))


def _chw(array: np.ndarray) -> torch.Tensor:
    return torch.from_numpy(np.ascontiguousarray(array.transpose(2, 0, 1), dtype=np.float32))


def cleanup_pass(tensor: torch.Tensor) -> torch.Tensor:
    """De-halo, then sharpen, a (3, H, W) picture in [0, 1], as a job's two steps do."""
    return _chw(_sharpen(_hwc(_chw(_dehalo(_hwc(tensor))))))


# ------------------------------------------------------------------ timing rules


def synchronize(device: torch.device) -> None:
    if device.type == "cuda":
        torch.cuda.synchronize(device)
    elif device.type == "xpu":
        torch.xpu.synchronize(device)
    elif device.type == "mps":
        torch.mps.synchronize()


def coefficient_of_variation(seconds: list[float]) -> float:
    """Return v4's run-to-run spread as a ratio, or infinity if it cannot be measured.

    From four passes on it is the robust CV, IQR_SCALE x IQR / median with inclusive
    quartiles: isolated stalls do not count, and unlike the median absolute deviation the
    IQR still catches a slower group of 40 % of the passes. A slow scene may time only
    MEASURE_SLOW_MIN_PASSES passes; with two or three it is the population CV, so a slow
    machine can still show a stable run.
    """
    if len(seconds) < 2:
        return math.inf
    if len(seconds) < 4:
        mean = statistics.fmean(seconds)
        return math.inf if mean <= 0 else statistics.pstdev(seconds) / mean
    q1, median, q3 = statistics.quantiles(seconds, n=4, method="inclusive")
    if median <= 0:
        return math.inf
    return spec.IQR_SCALE * (q3 - q1) / median


def geometric_mean(values: Iterable[float]) -> float:
    items = [float(v) for v in values]
    return math.exp(sum(math.log(v) for v in items) / len(items))


def _check(cancel_event: threading.Event) -> None:
    if cancel_event.is_set():
        raise BenchmarkCancelled("benchmark cancelled")


def warm_up(
    run_pass: Callable[[], float],
    *,
    clock: Callable[[], float],
    cancel_event: threading.Event,
    on_pass: Callable[[int, float], None] | None = None,
) -> int:
    """At least WARMUP_MIN_PASSES passes; then stop at WARMUP_MAX_SECONDS or once the last
    WARMUP_STABLE_WINDOWS windows of WARMUP_WINDOW passes each had a robust CV under TARGET_CV."""
    minimum = spec.WARMUP_MIN_PASSES
    timings: list[float] = []
    window_cvs: list[float] = []
    started = clock()
    while True:
        _check(cancel_event)
        if len(timings) >= minimum:
            if clock() - started >= spec.WARMUP_MAX_SECONDS:
                break
            if len(window_cvs) >= spec.WARMUP_STABLE_WINDOWS and all(
                cv < spec.TARGET_CV for cv in window_cvs[-spec.WARMUP_STABLE_WINDOWS :]
            ):
                break
        timings.append(run_pass())
        if len(timings) >= spec.WARMUP_WINDOW:
            window_cvs.append(coefficient_of_variation(timings[-spec.WARMUP_WINDOW :]))
        if on_pass is not None:
            elapsed = max(0.0, clock() - started)
            target_passes = max(minimum, spec.WARMUP_WINDOW + spec.WARMUP_STABLE_WINDOWS - 1)
            frac = (
                1.0
                if spec.WARMUP_MAX_SECONDS <= 0
                else max(elapsed / spec.WARMUP_MAX_SECONDS, len(timings) / target_passes)
            )
            on_pass(len(timings), min(1.0, frac))
    return len(timings)


def measure(
    run_pass: Callable[[], float],
    *,
    clock: Callable[[], float],
    cancel_event: threading.Event,
    target_seconds: float | None = None,
    minimum: int | None = None,
    slow_seconds: float | None = None,
    slow_minimum: int | None = None,
    on_pass: Callable[[int, float], None] | None = None,
) -> list[float]:
    """Passes until both ``target_seconds`` and ``minimum`` passes are reached; after
    ``slow_seconds``, ``slow_minimum`` passes are enough. The defaults are the score's rules
    (MEASURE_*)."""
    target_seconds = spec.MEASURE_TARGET_SECONDS if target_seconds is None else target_seconds
    minimum = spec.MEASURE_MIN_PASSES if minimum is None else minimum
    slow_seconds = spec.MEASURE_SLOW_SECONDS if slow_seconds is None else slow_seconds
    slow_minimum = spec.MEASURE_SLOW_MIN_PASSES if slow_minimum is None else slow_minimum
    timings: list[float] = []
    started = clock()
    while True:
        _check(cancel_event)
        timings.append(run_pass())
        elapsed = clock() - started
        needed = slow_minimum if elapsed >= slow_seconds else minimum
        if on_pass is not None:
            frac = (
                len(timings) / max(1, needed)
                if target_seconds <= 0
                else min(elapsed / target_seconds, len(timings) / max(1, needed))
            )
            on_pass(len(timings), frac)
        if elapsed >= target_seconds and len(timings) >= needed:
            return timings


# ------------------------------------------------------------------ checks


def compute_psnr(first: np.ndarray, second: np.ndarray) -> float:
    """PSNR in dB of two uint8 (or 0-255) arrays, clipped to [0, 255]."""
    a = np.clip(np.asarray(first, dtype=np.float64), 0, 255) / 255.0
    b = np.clip(np.asarray(second, dtype=np.float64), 0, 255) / 255.0
    error = float(np.mean((a - b) ** 2))
    return math.inf if error == 0 else 10.0 * math.log10(1.0 / error)


def golden_delta(
    output: np.ndarray, golden: list[float], expected_shape: tuple[int, int, int]
) -> float:
    """Largest difference of the 8 x 8 block means per channel from the frozen ones; infinite
    for an output of another shape or with a value that is not a number."""
    if output.shape != expected_shape:
        return math.inf
    means = spec.block_means(output)
    if len(means) != len(golden):
        return math.inf
    deltas = [abs(a - b) for a, b in zip(means, golden, strict=True)]
    return max(deltas) if all(math.isfinite(d) for d in deltas) else math.inf


def verify_route(engine, device_entry: dict, torch_device: torch.device, precision) -> str | None:
    """None when the loaded model runs on the device the row is listed under, else why not."""
    kind = str(device_entry["type"])
    model = getattr(engine, "active_model", None)
    if kind == "coreml":
        from .coreml_runtime import NEURAL_ENGINE

        unit = getattr(getattr(model, "model", None), "active_unit", None)
        if unit == NEURAL_ENGINE:
            return None
        return "Core ML ran on the GPU, not the Neural Engine" if unit else "Core ML was not used"
    if kind in ONNX_DEVICE_TYPES:
        if kind == "directml":
            expected = "DmlExecutionProvider"
        elif str(device_entry.get("id", "")).startswith("qnn:"):
            expected = "QNNExecutionProvider"
        else:
            expected = "OpenVINOExecutionProvider"
        if getattr(model, "execution_provider", None) != expected:
            return "did not run through the device's ONNX Runtime provider"
        if not getattr(model, "execution_verified", False) or getattr(model, "cpu_tiles", 0) > 0:
            return "did not verify GPU/NPU execution"
        return None
    expected_type = TORCH_DEVICE_TYPES.get(kind)
    if expected_type is None or torch.device(torch_device).type != expected_type:
        return "ran on another device"
    if precision != torch.float32:
        return "did not run at FP32"
    if getattr(model, "execution_provider", None) is not None:
        return "ran through ONNX Runtime"
    if getattr(getattr(model, "model", None), "active_unit", None) is not None:
        return "ran through Core ML"
    return None


def ran_out_of_memory(engine) -> bool:
    """True when process_frame fell back to a smaller tile since the last call (it halves the
    tile after an out-of-memory error and only leaves a note). Clears the engine's notes."""
    from .inference import TILE_FALLBACK_NOTE

    take = getattr(engine, "take_notes", None)
    notes = take() if callable(take) else []
    return any(str(note).startswith(TILE_FALLBACK_NOTE) for note in notes)


def worst_thermal_state(states: Iterable[str]) -> str:
    seen = [s for s in states if s]
    if not seen:
        return "unknown"
    worst = max(seen, key=lambda s: THERMAL_RANK.get(s, 0))
    if THERMAL_RANK.get(worst, 0) > 0:
        return worst
    return "nominal" if "nominal" in seen else seen[0]


def _precision_flags() -> list[tuple[object, str]]:
    """The per-backend FP32 precision switches of PyTorch 2.9 and later, outermost first."""
    backends = torch.backends
    names = [
        (backends, ""),
        (backends.cuda.matmul, ""),
        (backends.cudnn, ""),
        (backends.cudnn, "conv"),
        (backends.cudnn, "rnn"),
        (backends.mkldnn, ""),
        (backends.mkldnn, "matmul"),
        (backends.mkldnn, "conv"),
        (backends.mkldnn, "rnn"),
    ]
    flags = []
    for owner, child in names:
        target = getattr(owner, child, None) if child else owner
        if target is not None and hasattr(target, "fp32_precision"):
            flags.append((target, "fp32_precision"))
    return flags


@contextlib.contextmanager
def pinned_float32() -> Iterator[None]:
    """IEEE FP32 on every vendor while scoring: no TF32 (Ampere and later), no reduced-precision
    CPU matmul, no autotuned cuDNN algorithm choice. Restored exactly afterwards for the jobs.

    PyTorch 2.9+ keeps these as per-backend strings; the old switches (allow_tf32,
    set_float32_matmul_precision) are views of them that raise once two backends disagree, as
    they do after SeedVR2's set-up turns TF32 on for CUDA only. So only the strings are read and
    written there."""
    cudnn_benchmark = torch.backends.cudnn.benchmark
    flags = _precision_flags()
    if flags:
        saved = [getattr(target, name) for target, name in flags]
        try:
            for target, name in flags[1:]:
                if target is not torch.backends.cudnn and target is not torch.backends.mkldnn:
                    setattr(target, name, "ieee")
            torch.backends.cudnn.benchmark = False
            yield
        finally:
            for (target, name), value in zip(flags, saved, strict=True):
                setattr(target, name, value)
            torch.backends.cudnn.benchmark = cudnn_benchmark
        return
    cuda_matmul = torch.backends.cuda.matmul
    legacy = {
        "matmul": torch.get_float32_matmul_precision(),
        "cuda_tf32": cuda_matmul.allow_tf32,
        "cudnn_tf32": torch.backends.cudnn.allow_tf32,
    }
    try:
        torch.set_float32_matmul_precision("highest")
        cuda_matmul.allow_tf32 = False
        torch.backends.cudnn.allow_tf32 = False
        torch.backends.cudnn.benchmark = False
        yield
    finally:
        torch.set_float32_matmul_precision(legacy["matmul"])
        cuda_matmul.allow_tf32 = legacy["cuda_tf32"]
        torch.backends.cudnn.allow_tf32 = legacy["cudnn_tf32"]
        torch.backends.cudnn.benchmark = cudnn_benchmark


def pinned_precision_state() -> list[str]:
    """The per-backend precision strings in _precision_flags order (empty before PyTorch 2.9)."""
    return [str(getattr(target, name)) for target, name in _precision_flags()]


def device_slots(devices: list[dict]) -> dict[str, int]:
    """Each device's index among the devices of its type (two CUDA cards are slots 0 and 1)."""
    counts: dict[str, int] = {}
    slots: dict[str, int] = {}
    for device in devices:
        kind = str(device["type"])
        slots[str(device["id"])] = counts.get(kind, 0)
        counts[kind] = counts.get(kind, 0) + 1
    return slots


def scores_for(rows: Iterable[dict]) -> dict[str, int | None]:
    """overall, cpu, gpu, npu from verified rows (preset, device_type, device_slot, part_score).

    overall: the best row of each part, all three parts required. A bucket: the best single
    device that ran every part frozen for that bucket; rows of two devices are never mixed."""
    usable = [
        r
        for r in rows
        if isinstance(r.get("part_score"), (int, float))
        and not isinstance(r.get("part_score"), bool)
        and r["part_score"] > 0
    ]
    best: dict[str, int] = {}
    for row in usable:
        best[row["preset"]] = max(best.get(row["preset"], 0), int(row["part_score"]))
    out: dict[str, int | None] = {
        "overall": spec.weighted_geomean(best) if set(best) == set(spec.PARTS) else None
    }
    for bucket, parts in spec.BUCKET_PARTS.items():
        devices: dict[tuple[str, int], dict[str, int]] = {}
        for row in usable:
            if spec.bucket_of(str(row["device_type"])) == bucket:
                key = (str(row["device_type"]), int(row.get("device_slot", 0)))
                devices.setdefault(key, {})[row["preset"]] = int(row["part_score"])
        values = [
            spec.weighted_geomean({p: d[p] for p in parts})
            for d in devices.values()
            if all(p in d for p in parts)
        ]
        out[bucket] = max((v for v in values if v is not None), default=None)
    return out


# ------------------------------------------------------------------ one part on one device


@dataclass
class PartRow:
    device: str
    device_type: str
    device_name: str
    device_slot: int
    preset: str
    model_id: str
    model_name: str
    thermal_state: str = "unknown"
    warmup_iterations: int = 0
    peak_memory_bytes: int | None = None
    peak_device_memory_bytes: int | None = None
    stable: bool = False
    cv_percent: float | None = None
    score: float = 0.0  # output megapixels per second (display)
    part_score: int | None = None
    seconds_per_input_mp: float | None = None
    matched_cpu: bool | None = None
    psnr_db: float | None = None
    status: str = "ok"
    status_note: str | None = None
    recommended: bool = False
    scenes: list[dict] = field(default_factory=list)

    def failed(self, status: str, note: str, **changes) -> PartRow:
        values = {**asdict(self), "status": status, "status_note": note, **changes}
        values.update(stable=False, cv_percent=None, score=0.0, part_score=None)
        values.update(seconds_per_input_mp=None, scenes=[])
        return PartRow(**values)


def _scene_record(scene: spec.Scene, scale: int, timings: list[float], preview) -> dict:
    median = statistics.median(timings)
    cv = coefficient_of_variation(timings)
    input_mp = scene.width * scene.height / 1_000_000.0
    output_mp = input_mp * scale * scale
    return {
        "scene_id": scene.scene_id,
        "purpose": "upscale",
        "input_width": scene.width,
        "input_height": scene.height,
        "output_width": scene.width * scale,
        "output_height": scene.height * scale,
        "iterations": len(timings),
        "median_ms": round(median * 1000.0, 3),
        "p05_ms": round(percentile(timings, 5) * 1000.0, 3),
        "p95_ms": round(percentile(timings, 95) * 1000.0, 3),
        "cv_percent": round(cv * 100.0, 2) if math.isfinite(cv) else None,
        "megapixels_per_second": round(output_mp / median, 4),
        "encode_ms": None,
        "preview": preview,
        "seconds_per_input_mp": spec.round_significant(median / input_mp),
        "_seconds_per_input_mp": median / input_mp,
        "_cv": cv,
    }


@dataclass
class RunContext:
    engine: object
    model_adapter: object
    cancel_event: threading.Event
    clock: Callable[[], float]
    progress_callback: Callable[[StageUpdate], None] | None
    preview_callback: Callable[[dict], None] | None
    tile_callback: Callable[..., None] | None
    stage_count: int
    stage_index: int = 0
    started_at: float = 0.0
    _high_water: float = 0.0

    def emit(self, event, stage, *, completed=0, total=0, fraction=0.0) -> None:
        limit = 1.0 if event == "completed" else 0.99
        clamped = max(0.0, min(limit, fraction))
        units = max(self._high_water, self.stage_index + clamped)
        self._high_water = units
        effective = max(0.0, min(limit, units - self.stage_index))
        if self.progress_callback is not None:
            self.progress_callback(
                StageUpdate(
                    event=event,
                    stage=stage,
                    stage_index=self.stage_index,
                    stage_count=self.stage_count,
                    completed_units=completed,
                    total_units=total,
                    fraction=effective,
                )
            )


def score_frame(
    engine, tensor, model_info, scene: spec.Scene, device, cancel_event, **extra
) -> np.ndarray:
    """One scene as the score runs it: at the scene's frozen tile, which the CPU's
    memory-sized video tile must not change (it moves the output and the time)."""
    progress_callback = extra.pop("progress_callback", None) or (lambda *_args: None)
    return engine.process_frame(
        img_tensor=tensor,
        model_info=model_info,
        tile_size=scene.tile_size,
        halo=spec.HALO,
        cancel_event=cancel_event,
        progress_callback=progress_callback,
        safe_memory=False,
        device=device,
        pinned_tile=True,
        **extra,
    )


def run_part_on_device(
    ctx: RunContext,
    *,
    part: str,
    path: Path,
    model_info,
    device_entry: dict,
    slot: int,
    references: dict[str, np.ndarray] | None,
    gpu_only: bool = False,
) -> tuple[PartRow, dict[str, np.ndarray] | None]:
    """Load, check, warm up and time one part on one device.

    Returns the row and, for the CPU, its outputs of s1 and s2 (the references the other
    devices are compared with)."""
    device_id = str(device_entry["id"])
    device_type = str(device_entry["type"])
    base_device = str(device_entry["base_device_id"])
    engine = ctx.engine
    row = PartRow(
        device=device_id,
        device_type=device_type,
        device_name=str(device_entry["name"]),
        device_slot=slot,
        preset=part,
        model_id=spec.WORKLOAD_IDS[part],
        model_name=PART_LABELS[part],
    )
    stage = f"{part}:{device_id}"
    if not spec.part_allowed(part, device_type):
        return row.failed("unsupported", "This part does not run on this kind of device."), None
    if device_type != "cpu" and references is None and not gpu_only:
        return row.failed("unavailable", "The CPU reference did not run."), None
    _check(ctx.cancel_event)
    scale = int(getattr(model_info, "scale", 4))
    thermal_before = _thermal_state(base_device)
    engine.neural_engine_enabled = bool(device_entry.get("neural_engine"))
    gate = contextlib.nullcontext()
    if device_type == "coreml":
        from .coreml_runtime import benchmark_gate

        gate = benchmark_gate(spec.PSNR_FLOOR_DB["npu"])
    tensors = {s.scene_id: spec.scene_tensor(s).contiguous() for s in spec.SCENES}

    def frame(scene: spec.Scene, torch_device, **extra) -> np.ndarray:
        return score_frame(
            engine,
            tensors[scene.scene_id],
            model_info,
            scene,
            torch_device,
            ctx.cancel_event,
            **extra,
        )

    with gate:
        try:
            torch_device, precision = engine.load_model(
                str(path), base_device, spec.SCORE_PRECISION, model_info
            )
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001 - a device that cannot load is reported
            return row.failed("unavailable", str(error), thermal_state=thermal_before), None
        reset = getattr(engine.active_model, "reset_execution_evidence", None)
        if device_type in ONNX_DEVICE_TYPES and callable(reset):
            reset()

        # Accuracy first, on both scenes (this also compiles every tile shape untimed).
        ctx.emit("started", f"{stage}:warmup")
        warm_last = [time.monotonic()]
        ran_out_of_memory(engine)  # notes of earlier work
        outputs: dict[str, np.ndarray] = {}
        acc_ranges = ((0.15, 0.25), (0.25, 0.55))
        try:
            for scene_idx, scene in enumerate(spec.SCENES):
                _check(ctx.cancel_event)
                lo, hi = acc_ranges[min(scene_idx, len(acc_ranges) - 1)]

                def on_acc_tile(
                    done_tiles: int, total_tiles: int, *_rest: object, lo=lo, hi=hi
                ) -> None:
                    now = time.monotonic()
                    if now - warm_last[0] < PROGRESS_INTERVAL_SECONDS:
                        return
                    warm_last[0] = now
                    ctx.emit(
                        "progress",
                        f"{stage}:warmup",
                        fraction=lo + (hi - lo) * (done_tiles / max(1, total_tiles)),
                    )

                outputs[scene.scene_id] = frame(scene, torch_device, progress_callback=on_acc_tile)
                synchronize(torch_device)
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            note = str(error)
            if ran_out_of_memory(engine):
                return row.failed("memory", OUT_OF_MEMORY, thermal_state=thermal_before), None
            if "GpuRouteRejected" in type(error).__name__ or "different results" in note.lower():
                return row.failed("mismatch", "did not match the CPU", matched_cpu=False), None
            return row.failed("error", note, thermal_state=thermal_before), None
        if ran_out_of_memory(engine):
            return row.failed("memory", OUT_OF_MEMORY, thermal_state=thermal_before), None
        problem = verify_route(engine, device_entry, torch_device, precision)
        if problem is not None:
            return row.failed("unavailable", problem, thermal_state=thermal_before), None
        if device_type == "cpu":
            # A reference must have the frozen workload's geometry on both scenes.
            expected_scale = spec.workloads()["workloads"][row.model_id]["scale"]
            for scene in spec.SCENES:
                expected_shape = (3, scene.height * expected_scale, scene.width * expected_scale)
                if outputs[scene.scene_id].shape != expected_shape:
                    logger.warning(
                        "Benchmark: %s %s CPU output shape %s, expected %s",
                        part,
                        scene.scene_id,
                        outputs[scene.scene_id].shape,
                        expected_shape,
                    )
                    return row.failed("mismatch", "", matched_cpu=False), None
            references = outputs
            row.matched_cpu = True
        elif references is None:
            workload = spec.workloads()["workloads"][row.model_id]
            expected_scale = workload["scale"]
            for scene in spec.SCENES:
                expected_shape = (3, scene.height * expected_scale, scene.width * expected_scale)
                got = outputs[scene.scene_id]
                if got.shape != expected_shape or not np.isfinite(got).all():
                    return row.failed("mismatch", "did not match the CPU", matched_cpu=False), None
            s2 = spec.SCENES[1]
            delta = golden_delta(
                outputs[s2.scene_id],
                workload["golden_s2"],
                (3, s2.height * expected_scale, s2.width * expected_scale),
            )
            if not math.isfinite(delta) or delta > GPU_ONLY_GOLDEN_TOLERANCE:
                return row.failed("mismatch", "did not match the CPU", matched_cpu=False), None
            row.matched_cpu, row.psnr_db = None, None
        else:
            values = []
            for scene in spec.SCENES:
                got, want = outputs[scene.scene_id], references[scene.scene_id]
                if got.shape != want.shape or not np.isfinite(got).all():
                    return row.failed("mismatch", "did not match the CPU", matched_cpu=False), None
                values.append(compute_psnr(got, want))
            psnr = min(values)
            floor = spec.psnr_floor(device_type) or 0.0
            shown = round(min(psnr, PSNR_IDENTICAL_DB), 2)
            if psnr < floor:
                return (
                    row.failed(
                        "mismatch", "did not match the CPU", matched_cpu=False, psnr_db=shown
                    ),
                    None,
                )
            row.matched_cpu, row.psnr_db = True, shown

        def timed(
            scene: spec.Scene,
            on_tile: Callable[[int, int, int], None] | None = None,
        ) -> Callable[[], float]:
            def run() -> float:
                synchronize(torch_device)
                started = ctx.clock()
                frame(
                    scene,
                    torch_device,
                    **({"progress_callback": on_tile} if on_tile is not None else {}),
                )
                synchronize(torch_device)
                return max(1e-9, ctx.clock() - started)

            return run

        # A device error after the accuracy pass (DirectML "device removed", an MPS
        # command-buffer error, out of memory at the smallest tile) fails this row only.
        try:
            warm_started = ctx.clock()
            warm_passes = [0]

            def on_warm_tile(done_tiles: int, total_tiles: int, *_rest: object) -> None:
                now = time.monotonic()
                if now - warm_last[0] < PROGRESS_INTERVAL_SECONDS:
                    return
                warm_last[0] = now
                elapsed = max(0.0, ctx.clock() - warm_started)
                target_passes = max(
                    spec.WARMUP_MIN_PASSES,
                    spec.WARMUP_WINDOW + spec.WARMUP_STABLE_WINDOWS - 1,
                )
                tile_frac = done_tiles / max(1, total_tiles)
                frac = (
                    1.0
                    if spec.WARMUP_MAX_SECONDS <= 0
                    else max(
                        elapsed / spec.WARMUP_MAX_SECONDS,
                        (warm_passes[0] + tile_frac) / target_passes,
                    )
                )
                ctx.emit(
                    "progress",
                    f"{stage}:warmup",
                    completed=warm_passes[0],
                    fraction=0.55 + 0.44 * min(1.0, frac),
                )

            def on_warm_pass(count: int, frac: float) -> None:
                warm_passes[0] = count
                now = time.monotonic()
                if now - warm_last[0] >= PROGRESS_INTERVAL_SECONDS:
                    warm_last[0] = now
                    ctx.emit(
                        "progress",
                        f"{stage}:warmup",
                        completed=count,
                        fraction=0.55 + 0.44 * min(1.0, frac),
                    )

            row.warmup_iterations = warm_up(
                timed(spec.CHECK_SCENE, on_warm_tile),
                clock=ctx.clock,
                cancel_event=ctx.cancel_event,
                on_pass=on_warm_pass,
            )
            ctx.emit("completed", f"{stage}:warmup", completed=row.warmup_iterations, fraction=1.0)
            ctx.stage_index += 1
            if device_type in ONNX_DEVICE_TYPES and callable(reset):
                reset()
            scenes: list[dict] = []
            with _PeakMemorySampler(torch_device) as memory:
                for scene in spec.SCENES:
                    ctx.emit("started", f"{stage}:{scene.scene_id}")
                    last = [time.monotonic()]
                    extra: dict[str, object] = {}
                    if ctx.tile_callback is not None:
                        extra["tile_callback"] = lambda *args, scene=scene: ctx.tile_callback(
                            row.model_name, device_entry, scene, scale, *args
                        )

                    def on_preview_tile(
                        done_tiles: int, total_tiles: int, *_rest: object, scene=scene, last=last
                    ) -> None:
                        now = time.monotonic()
                        if now - last[0] < PROGRESS_INTERVAL_SECONDS:
                            return
                        last[0] = now
                        ctx.emit(
                            "progress",
                            f"{stage}:{scene.scene_id}",
                            completed=0,
                            total=spec.MEASURE_MIN_PASSES,
                            fraction=0.15 * (done_tiles / max(1, total_tiles)),
                        )

                    extra["progress_callback"] = on_preview_tile
                    # One untimed pass right before the scene is timed (it draws the preview).
                    rendered = frame(scene, torch_device, **extra)
                    synchronize(torch_device)
                    preview = None
                    if ctx.preview_callback is not None:
                        preview = _render_preview(
                            SimpleNamespace(
                                scene_id=scene.scene_id, width=scene.width, height=scene.height
                            ),
                            tensors[scene.scene_id],
                            rendered,
                            device_id,
                            row.model_name,
                        )
                        ctx.preview_callback(preview)
                    last[0] = time.monotonic()
                    measured_started = [ctx.clock()]
                    passes_done = [0]

                    def on_measure_tile(
                        done_tiles: int,
                        total_tiles: int,
                        *_rest: object,
                        scene=scene,
                        last=last,
                        measured_started=measured_started,
                        passes_done=passes_done,
                    ) -> None:
                        now = time.monotonic()
                        if now - last[0] < PROGRESS_INTERVAL_SECONDS:
                            return
                        last[0] = now
                        elapsed = max(0.0, ctx.clock() - measured_started[0])
                        needed = (
                            spec.MEASURE_SLOW_MIN_PASSES
                            if elapsed >= spec.MEASURE_SLOW_SECONDS
                            else spec.MEASURE_MIN_PASSES
                        )
                        tile_frac = done_tiles / max(1, total_tiles)
                        frac = (
                            (passes_done[0] + tile_frac) / max(1, needed)
                            if spec.MEASURE_TARGET_SECONDS <= 0
                            else min(
                                elapsed / spec.MEASURE_TARGET_SECONDS,
                                (passes_done[0] + tile_frac) / max(1, needed),
                            )
                        )
                        ctx.emit(
                            "progress",
                            f"{stage}:{scene.scene_id}",
                            completed=passes_done[0],
                            total=needed,
                            fraction=0.15 + 0.84 * min(1.0, frac),
                        )

                    def progress(
                        count: int,
                        fraction: float,
                        scene=scene,
                        last=last,
                        measured_started=measured_started,
                        passes_done=passes_done,
                    ) -> None:
                        passes_done[0] = count
                        now = time.monotonic()
                        if now - last[0] >= PROGRESS_INTERVAL_SECONDS:
                            last[0] = now
                            elapsed = max(0.0, ctx.clock() - measured_started[0])
                            needed = (
                                spec.MEASURE_SLOW_MIN_PASSES
                                if elapsed >= spec.MEASURE_SLOW_SECONDS
                                else spec.MEASURE_MIN_PASSES
                            )
                            ctx.emit(
                                "progress",
                                f"{stage}:{scene.scene_id}",
                                completed=count,
                                total=needed,
                                fraction=0.15 + 0.84 * min(1.0, fraction),
                            )

                    timings = measure(
                        timed(scene, on_measure_tile),
                        clock=ctx.clock,
                        cancel_event=ctx.cancel_event,
                        on_pass=progress,
                    )
                    scenes.append(_scene_record(scene, scale, timings, preview))
                    ctx.emit(
                        "completed",
                        f"{stage}:{scene.scene_id}",
                        completed=len(timings),
                        fraction=1.0,
                    )
                    ctx.stage_index += 1
        except InterruptedError:
            raise
        except Exception as error:  # noqa: BLE001
            status = "memory" if ran_out_of_memory(engine) else "error"
            return row.failed(status, str(error), thermal_state=thermal_before), None
        if ran_out_of_memory(engine):
            return row.failed("memory", OUT_OF_MEMORY, thermal_state=thermal_before), None
        problem = verify_route(engine, device_entry, torch_device, precision)
        if problem is not None:
            return row.failed("unavailable", problem, thermal_state=thermal_before), None
    worst_cv = max(s.pop("_cv") for s in scenes)
    seconds = spec.round_significant(geometric_mean(s.pop("_seconds_per_input_mp") for s in scenes))
    row.thermal_state = worst_thermal_state([thermal_before, _thermal_state(base_device)])
    row.peak_memory_bytes = memory.peak
    row.peak_device_memory_bytes = memory.peak_device
    row.stable = worst_cv <= spec.TARGET_CV
    row.cv_percent = round(worst_cv * 100.0, 2) if math.isfinite(worst_cv) else None
    row.seconds_per_input_mp = seconds
    row.part_score = spec.part_score(part, seconds)
    row.score = round(geometric_mean(s["megapixels_per_second"] for s in scenes), 4)
    row.scenes = scenes
    return row, references if device_type == "cpu" else None


def run_cleanup(ctx: RunContext, device_entry: dict | None) -> tuple[PartRow, float]:
    """The frozen clean-up step on the CPU; returns the row and its golden delta."""
    row = PartRow(
        device="cpu",
        device_type="cpu",
        device_name=str((device_entry or {}).get("name") or "CPU"),
        device_slot=0,
        preset="cleanup",
        model_id=spec.WORKLOAD_IDS["cleanup"],
        model_name=PART_LABELS["cleanup"],
        matched_cpu=True,
    )
    scene = spec.CLEANUP_SCENE
    tensor = spec.scene_tensor(scene)
    thermal_before = _thermal_state("cpu")
    ctx.emit("started", "cleanup:cpu:s3")
    output = cleanup_pass(tensor)
    expected_shape = (3, scene.height, scene.width)
    if output.shape != expected_shape:
        logger.warning(
            "Benchmark: cleanup output shape %s, expected %s", output.shape, expected_shape
        )
        return row.failed("mismatch", "", matched_cpu=False), math.inf
    delta = golden_delta(
        np.clip(np.rint(output.numpy() * 255.0), 0, 255).astype(np.uint8),
        spec.workloads()["cleanup"]["golden"],
        expected_shape,
    )
    for _ in range(spec.CLEANUP_WARMUP_PASSES):
        _check(ctx.cancel_event)
        cleanup_pass(tensor)

    def run() -> float:
        started = ctx.clock()
        float(cleanup_pass(tensor).mean())
        return max(1e-9, ctx.clock() - started)

    last = [time.monotonic()]

    def cleanup_progress(count: int, fraction: float) -> None:
        now = time.monotonic()
        if now - last[0] >= PROGRESS_INTERVAL_SECONDS:
            last[0] = now
            ctx.emit(
                "progress",
                "cleanup:cpu:s3",
                completed=count,
                total=spec.CLEANUP_MIN_PASSES,
                fraction=min(0.99, fraction),
            )

    timings = measure(
        run,
        clock=ctx.clock,
        cancel_event=ctx.cancel_event,
        target_seconds=spec.CLEANUP_MIN_SECONDS,
        minimum=spec.CLEANUP_MIN_PASSES,
        slow_seconds=math.inf,
        slow_minimum=spec.CLEANUP_MIN_PASSES,
        on_pass=cleanup_progress,
    )
    record = _scene_record(scene, 1, timings, None)
    record["purpose"] = "cleanup"
    cv = record.pop("_cv")
    seconds = spec.round_significant(record.pop("_seconds_per_input_mp"))
    row.warmup_iterations = spec.CLEANUP_WARMUP_PASSES
    row.thermal_state = worst_thermal_state([thermal_before, _thermal_state("cpu")])
    row.stable = cv <= spec.TARGET_CV
    row.cv_percent = round(cv * 100.0, 2) if math.isfinite(cv) else None
    row.seconds_per_input_mp = seconds
    row.part_score = spec.part_score("cleanup", seconds)
    row.score = record["megapixels_per_second"]
    row.scenes = [record]
    ctx.emit("completed", "cleanup:cpu:s3", completed=len(timings), fraction=1.0)
    ctx.stage_index += 1
    return row, delta


def probe_threads(ctx: RunContext, path: Path, model_info, cpu_entry: dict) -> dict[str, object]:
    """Time the quick part's s1 on the CPU with the physical and the logical core count and
    keep the faster (the only choice the score leaves to the computer)."""
    physical, logical = cpu_thread_counts()
    info: dict[str, object] = {
        "physical_cores": physical,
        "logical_cores": logical,
        "recommended_threads": logical,
        "tested": False,
        "physical_seconds_per_input_mp": None,
        "logical_seconds_per_input_mp": None,
        "model_id": spec.WORKLOAD_IDS["quick"],
        "model_name": PART_LABELS["quick"],
    }
    if physical >= logical:
        return info
    engine = ctx.engine
    engine.neural_engine_enabled = False
    torch_device, _ = engine.load_model(str(path), "cpu", spec.SCORE_PRECISION, model_info)
    scene = spec.CHECK_SCENE
    tensor = spec.scene_tensor(scene).contiguous()
    input_mp = scene.width * scene.height / 1_000_000.0
    results: dict[int, float] = {}
    last = [time.monotonic()]
    for phase_idx, count in enumerate((physical, logical)):
        torch.set_num_threads(count)
        lo = 0.075 * phase_idx

        def run() -> float:
            started = ctx.clock()
            score_frame(engine, tensor, model_info, scene, torch_device, ctx.cancel_event)
            return max(1e-9, ctx.clock() - started)

        def on_probe_pass(done: int, frac: float, lo=lo) -> None:
            now = time.monotonic()
            if now - last[0] >= PROGRESS_INTERVAL_SECONDS:
                last[0] = now
                ctx.emit(
                    "progress",
                    "quick:cpu:warmup",
                    completed=done,
                    total=spec.THREAD_PROBE_MIN_PASSES,
                    fraction=lo + 0.075 * min(1.0, frac),
                )

        run()
        timings = measure(
            run,
            clock=ctx.clock,
            cancel_event=ctx.cancel_event,
            target_seconds=spec.THREAD_PROBE_SECONDS,
            minimum=spec.THREAD_PROBE_MIN_PASSES,
            slow_seconds=math.inf,
            slow_minimum=spec.THREAD_PROBE_MIN_PASSES,
            on_pass=on_probe_pass,
        )
        results[count] = statistics.median(timings) / input_mp
    info.update(
        recommended_threads=physical if results[physical] <= results[logical] else logical,
        tested=True,
        physical_seconds_per_input_mp=spec.round_significant(results[physical]),
        logical_seconds_per_input_mp=spec.round_significant(results[logical]),
    )
    del cpu_entry
    return info


# ------------------------------------------------------------------ the whole run


def stage_total(devices: list[dict], *, gpu_only: bool = False) -> int:
    per_device = 1 + len(spec.SCENES)
    rows = sum(
        1
        for part in ("quick", "best")
        for d in devices
        if (not gpu_only or str(d["type"]) != "cpu") and spec.part_allowed(part, str(d["type"]))
    )
    return rows * per_device + (0 if gpu_only else 1)


def run_benchmark_v4(
    *,
    engine,
    model_adapter,
    cancel_event: threading.Event,
    capabilities: dict | None = None,
    progress_callback: Callable[[StageUpdate], None] | None = None,
    preview_callback: Callable[[dict], None] | None = None,
    tile_callback: Callable[..., None] | None = None,
    clock: Callable[[], float] = time.perf_counter,
    directory: Path | None = None,
    extra_stages: int = 0,
    after_score: Callable[[RunContext, list[dict]], dict] | None = None,
    gpu_only: bool = False,
) -> dict:
    """Run the frozen score on every device, then ``after_score`` (the unscored architecture
    sweep, which can never change a score row: it gets copies and runs last)."""
    started_at = clock()
    devices = enumerate_benchmark_devices(capabilities)
    if not devices or devices[0]["type"] != "cpu":
        raise RuntimeError("The benchmark needs the CPU as its reference device.")
    if gpu_only and not any(str(d["type"]) != "cpu" for d in devices):
        raise ValueError("GPU-only benchmark requires a supported GPU or NPU.")
    slots = device_slots(devices)
    ctx = RunContext(
        engine=engine,
        model_adapter=model_adapter,
        cancel_event=cancel_event,
        clock=clock,
        progress_callback=progress_callback,
        preview_callback=preview_callback,
        tile_callback=tile_callback,
        stage_count=stage_total(devices, gpu_only=gpu_only) + extra_stages,
        started_at=started_at,
    )
    workload_ok = True
    paths: dict[str, Path] = {}
    for part in ("quick", "best"):
        path, ok = prepare_workload(spec.WORKLOAD_IDS[part], directory)
        paths[part] = path
        workload_ok = workload_ok and ok
    previous_threads = torch.get_num_threads()
    previous_cv_threads = cv2.getNumThreads()
    previous_neural_engine = getattr(engine, "neural_engine_enabled", True)
    previous_governor = getattr(engine, "_cpu_threads", None)
    rows: list[PartRow] = []
    golden: dict[str, float] = {}
    try:
        with pinned_float32():
            # The thread count is frozen for every scored pass. On Linux a job's governor
            # (cpu_threads) lowers it between CPU tiles while other work runs; not here.
            engine._cpu_threads = None
            infos = {part: model_adapter.inspect(str(paths[part])) for part in paths}
            if gpu_only:
                physical, logical = cpu_thread_counts()
                threads_info: dict[str, object] = {
                    "physical_cores": physical,
                    "logical_cores": logical,
                    "recommended_threads": logical,
                    "tested": False,
                    "physical_seconds_per_input_mp": None,
                    "logical_seconds_per_input_mp": None,
                    "model_id": spec.WORKLOAD_IDS["quick"],
                    "model_name": PART_LABELS["quick"],
                }
            else:
                threads_info = probe_threads(ctx, paths["quick"], infos["quick"], devices[0])
            threads = int(threads_info["recommended_threads"])  # type: ignore[arg-type]
            torch.set_num_threads(threads)
            # The clean-up part is OpenCV, which keeps its own count: the same frozen rule.
            cv2.setNumThreads(threads)
            done = 0
            for part in ("quick", "best"):
                references: dict[str, np.ndarray] | None = None
                for device_entry in devices:
                    _check(cancel_event)
                    if gpu_only and str(device_entry["type"]) == "cpu":
                        continue
                    if not spec.part_allowed(part, str(device_entry["type"])):
                        continue
                    ctx.stage_index = done * (1 + len(spec.SCENES))
                    done += 1
                    row, cpu_outputs = run_part_on_device(
                        ctx,
                        part=part,
                        path=paths[part],
                        model_info=infos[part],
                        device_entry=device_entry,
                        slot=slots[str(device_entry["id"])],
                        references=references,
                        gpu_only=gpu_only,
                    )
                    if device_entry["type"] == "cpu":
                        references = cpu_outputs
                        if cpu_outputs is not None:
                            scene = spec.SCENES[1]
                            workload = spec.workloads()["workloads"][spec.WORKLOAD_IDS[part]]
                            expected_scale = workload["scale"]
                            golden[part] = golden_delta(
                                cpu_outputs["s2"],
                                workload["golden_s2"],
                                (3, scene.height * expected_scale, scene.width * expected_scale),
                            )
                    rows.append(row)
                    engine.release_model(str(paths[part]))
            if not gpu_only:
                ctx.stage_index = done * (1 + len(spec.SCENES))
                cleanup_row, golden["cleanup"] = run_cleanup(ctx, devices[0])
                rows.append(cleanup_row)
    finally:
        torch.set_num_threads(previous_threads)
        cv2.setNumThreads(previous_cv_threads)
        engine.neural_engine_enabled = previous_neural_engine
        engine._cpu_threads = previous_governor

    if gpu_only:
        workload_check = "gpu_only" if workload_ok else "failed"
    else:
        golden_ok = all(
            math.isfinite(golden.get(part, math.inf)) and golden[part] <= spec.GOLDEN_TOLERANCE
            for part in spec.PARTS
        )
        workload_check = "ok" if workload_ok and golden_ok else "failed"
    serialized = [asdict(row) for row in rows]
    verified = [
        r
        for r in serialized
        if r["status"] == "ok" and (r["matched_cpu"] or gpu_only) and r["part_score"]
    ]
    scores = scores_for(verified)
    # The fastest device for the two upscalers (the one most parts verified on, then the
    # lowest geometric mean time), shown as this computer's recommendation.
    by_device: dict[str, list[dict]] = {}
    for r in verified:
        if r["preset"] != "cleanup":
            by_device.setdefault(r["device"], []).append(r)
    winner = min(
        by_device.items(),
        key=lambda kv: (-len(kv[1]), geometric_mean(r["seconds_per_input_mp"] for r in kv[1])),
        default=None,
    )
    for r in serialized:
        r["recommended"] = winner is not None and r["device"] == winner[0] and r in verified
    cvs = [r["cv_percent"] for r in verified]
    measured = bool(cvs) and all(cv is not None for cv in cvs)
    stable = measured and all(r["stable"] for r in verified)
    elapsed = round(clock() - started_at, 2)
    result: dict[str, object] = {
        "workload_version": spec.VERSION,
        "workload_check": workload_check,
        # What the frozen constants and workloads hash to; uploaded and pinned by the server.
        "spec_digest": spec.spec_digest(),
        "golden_delta": {
            part: round(value, 3) if math.isfinite(value) else GOLDEN_DELTA_WORST
            for part, value in golden.items()
        },
        "scores": scores,
        "device_results": serialized,
        "benchmarked_models": [],
        "missing_presets": [],
        "recommended_device": winner[0] if winner else None,
        "recommended_device_name": winner[1][0]["device_name"] if winner else None,
        "recommended_device_seconds_per_input_mp": (
            spec.round_significant(geometric_mean(r["seconds_per_input_mp"] for r in winner[1]))
            if winner
            else None
        ),
        "recommended_cpu_threads": threads,
        "cpu_threads": threads_info,
        "cpu_avx2": cpu_supports_avx2(),
        "cpu_memory_format": "channels_last"
        if cpu_memory_format() == torch.channels_last
        else "nchw",
        "system_score": None,
        "cpu_score": None,
        "stable": stable,
        "cv_percent": max(cvs) if measured else None,
        "elapsed_seconds": elapsed,
        "thermal_state": worst_thermal_state(r["thermal_state"] for r in verified),
        "model_id": spec.WORKLOAD_IDS["quick"],
        "model_name": PART_LABELS["quick"],
        "scale": 4,
    }
    if gpu_only:
        result["gpu_only"] = True
    if after_score is not None and not cancel_event.is_set():
        # The score is finished: a cancel or an error in the unscored work after it ends that
        # work only. Its rows already went out one by one (model_speed_callback).
        try:
            result.update(after_score(ctx, [dict(r) for r in verified]))
        except InterruptedError:
            logger.info("Benchmark: model sweep cancelled; the score is kept")
        except Exception:  # noqa: BLE001 - the verified score outlives the sweep
            logger.warning("Benchmark: model sweep failed; the score is kept", exc_info=True)
    # A cancel that comes after the score was finished is used up here, so the worker sends
    # this result and its next job does not start cancelled.
    cancel_event.clear()
    result["elapsed_seconds"] = round(clock() - started_at, 2)
    return with_v1_fields(result)


def with_v1_fields(result: dict) -> dict:
    """The fields every saved benchmark result carries (the host's BenchmarkResult)."""
    rows = [r for r in result["device_results"] if r.get("recommended")]  # type: ignore[union-attr]
    head = rows[0] if rows else None
    scene = head["scenes"][0] if head and head.get("scenes") else {}
    median_ms = float(scene.get("median_ms", 0.0))
    return {
        **result,
        "backend": str(head["device_type"]) if head else "cpu",
        "device": str(head["device"]) if head else "cpu",
        "input_width": int(scene.get("input_width", spec.SCENES[0].width)),
        "input_height": int(scene.get("input_height", spec.SCENES[0].height)),
        "warmup_count": int(head["warmup_iterations"]) if head else 0,
        "measured_frame_count": sum(
            int(s.get("iterations", 0))
            for r in result["device_results"]  # type: ignore[union-attr]
            for s in r.get("scenes", [])
        ),
        "median_inference_ms": median_ms,
        "p95_inference_ms": float(scene.get("p95_ms", 0.0)),
        "end_to_end_fps": round(1000.0 / median_ms, 4) if median_ms > 0 else 0.0,
        "processed_megapixels_per_second": float(scene.get("megapixels_per_second", 0.0)),
        "total_elapsed_seconds": result["elapsed_seconds"],
        "result_elapsed_seconds": result["elapsed_seconds"],
        "peak_memory_bytes": head.get("peak_memory_bytes") if head else None,
        "score": float(result["scores"]["overall"] or 0),  # type: ignore[index]
    }


__all__ = [
    "NEURAL_ENGINE_DEVICE_ID",
    "cache_directory",
    "cleanup_pass",
    "prepare_workload",
    "run_benchmark_v4",
    "scores_for",
    "verify_route",
]
