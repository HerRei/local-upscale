"""The frozen definition of localsr-benchmark-v4 (docs/benchmark.md, "Benchmark v4 is frozen").

Everything in this module decides a v4 score, so nothing here may change without a new
benchmark version: workloads (their tensors come from ``benchmark_v4_workloads.json`` and
``synthetic_weights``), scenes, tile and halo, precision, timing rules, accuracy thresholds,
which device kind may run which part, weights, references and rounding.
tests/test_benchmark_v4_frozen.py pins every value with digests and golden numbers.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .synthetic_weights import _splitmix64_array

VERSION = "localsr-benchmark-v4"
SCHEMA_VERSION = 3
HALO = 16
SCORE_PRECISION = "fp32"

PARTS = ("quick", "best", "cleanup")
WORKLOAD_IDS = {
    "quick": "bench_v4_pulse_64x8",
    "best": "bench_v4_realplksr_64x28",
    "cleanup": "bench_v4_cleanup",
}
WEIGHTS = {"quick": 0.42, "best": 0.43, "cleanup": 0.15}
# Seconds per input megapixel that score 1000. Measured on the reference Apple M1 Pro
# (10-core CPU, 16-core GPU, 16 GB) by the v3.1 calibration on a quiet machine
# (Notes/080-work/queue/21-bench-cal): quick = Neural Engine, best = PyTorch MPS FP32,
# cleanup = CPU. They are scale constants; the reference Mac's v4 results are logged in the
# drift table of docs/benchmark.md.
REFERENCES = {"quick": 0.3591, "best": 7.706, "cleanup": 0.047743}

# Which kind of device may run which part, and the parts each score bucket needs.
BUCKET_PARTS = {
    "cpu": ("quick", "best", "cleanup"),
    "gpu": ("quick", "best"),
    "npu": ("quick",),
}
GPU_DEVICE_TYPES = frozenset({"mps", "cuda", "rocm", "xpu", "directml", "openvino"})
NPU_DEVICE_TYPES = frozenset({"coreml", "npu"})
DEVICE_TYPES = frozenset({"cpu"}) | GPU_DEVICE_TYPES | NPU_DEVICE_TYPES

# PSNR of a device's 8-bit output against the CPU's, on s1 and on s2. Measured on the M1 Pro
# with these workloads: MPS FP32 93-102 dB, Neural Engine (FP16) 61 dB. The floors are those
# of the engine's own gates on 21 Dec 2026 (ONNX GPU 50 dB, NPUs and Core ML 45 dB), now one
# rule per bucket and no longer read from the live gates.
PSNR_FLOOR_DB = {"gpu": 50.0, "npu": 45.0}

# Timing rules.
WARMUP_MIN_PASSES = 2
WARMUP_MAX_SECONDS = 8.0
WARMUP_WINDOW = 4
WARMUP_STABLE_WINDOWS = 3
TARGET_CV = 0.05
MEASURE_TARGET_SECONDS = 5.0
MEASURE_MIN_PASSES = 4
MEASURE_SLOW_SECONDS = 14.0
MEASURE_SLOW_MIN_PASSES = 2
CLEANUP_MIN_SECONDS = 3.0
CLEANUP_MIN_PASSES = 4
CLEANUP_WARMUP_PASSES = 2
# The CPU's thread count: the faster of its physical and its logical core count, timed on the
# quick part's s1 for this long each (at least this many passes).
THREAD_PROBE_SECONDS = 3.0
THREAD_PROBE_MIN_PASSES = 3
SIGNIFICANT_DIGITS = 4

# Golden CPU output: 8 x 8 block means per channel (0-255 scale) of the s2 output (quick,
# best) and of the clean-up output must stay within this of the frozen values. Measured on the
# M1 Pro (DESIGN.md 6.3): an FP32 GPU differs from the CPU by at most 0.0002, FP16 by 0.08;
# zeroing one of RealPLKSR's 28 blocks moves a block mean by 1.28, one of PULSE's 8 by 2.06.
GOLDEN_GRID = 8
GOLDEN_TOLERANCE = 0.25

SCENE_SEED = 20240904


@dataclass(frozen=True)
class Scene:
    scene_id: str
    width: int
    height: int
    tile_size: int


SCENES = (
    Scene("s1", 256, 256, 256),
    Scene("s2", 512, 384, 256),
)
CHECK_SCENE = SCENES[0]
CLEANUP_SCENE = Scene("s3", 1024, 768, 256)


def bucket_of(device_type: str) -> str | None:
    kind = device_type.lower()
    if kind == "cpu":
        return "cpu"
    if kind in GPU_DEVICE_TYPES:
        return "gpu"
    if kind in NPU_DEVICE_TYPES:
        return "npu"
    return None


def part_allowed(part: str, device_type: str) -> bool:
    bucket = bucket_of(device_type)
    return bucket is not None and part in BUCKET_PARTS[bucket]


def psnr_floor(device_type: str) -> float | None:
    bucket = bucket_of(device_type)
    return None if bucket in (None, "cpu") else PSNR_FLOOR_DB[bucket]


def round_significant(value: float, digits: int = SIGNIFICANT_DIGITS) -> float:
    if value == 0 or not math.isfinite(value):
        return value
    return round(value, digits - 1 - math.floor(math.log10(abs(value))))


def round_half_up(value: float) -> int:
    """JavaScript's Math.round (the app and the board compute the same scores; Python's
    round() would send halves to the even neighbour)."""
    return math.floor(value + 0.5)


def part_score(part: str, seconds_per_input_mp: float) -> int:
    """max(1, round(1000 * reference / seconds)), from the seconds as reported (4 digits)."""
    return max(1, round_half_up(1000.0 * REFERENCES[part] / seconds_per_input_mp))


def weighted_geomean(scores: dict[str, int]) -> int | None:
    """Weighted geometric mean of part scores, weights renormalised over the parts given."""
    pairs = [(scores[p], WEIGHTS[p]) for p in PARTS if scores.get(p, 0) > 0]
    if not pairs:
        return None
    total = sum(w for _, w in pairs)
    return round_half_up(math.exp(sum(w / total * math.log(s) for s, w in pairs)))


def scene_pixels(width: int, height: int) -> np.ndarray:
    """The (height, width, 3) uint8 scene: gradient, checkerboard, then noise under a
    vignette, each a third of the width. Integer arithmetic only. Values stay within
    32..223, so a network's output keeps headroom below 0 and above 1."""
    x = np.arange(width, dtype=np.int64)[None, :]
    y = np.arange(height, dtype=np.int64)[:, None]
    gradient = 32 + (x * 3 + y * 5) % 192
    checker = ((x // 4 + y // 4) % 2) * 160 + 48
    index = (y * width + x).astype(np.uint64)
    with np.errstate(over="ignore"):
        noise = (_splitmix64_array(index + np.uint64(SCENE_SEED)) >> np.uint64(56)).astype(np.int64)
    cx, cy = width // 2, height // 2
    r2 = (x - cx) ** 2 + (y - cy) ** 2
    r2_max = max(cx * cx + cy * cy, 1)
    vignette = 255 - (153 * r2) // r2_max
    third = width // 3
    rgb = np.empty((height, width, 3), dtype=np.uint8)
    for channel in range(3):
        plane = np.empty((height, width), dtype=np.int64)
        plane[:, :third] = np.broadcast_to(gradient[:, :third], (height, third))
        plane[:, third : 2 * third] = np.broadcast_to(
            checker[:, third : 2 * third], (height, third)
        )
        noisy = 112 + ((noise + 37 * channel) % 256) // 8
        plane[:, 2 * third :] = (noisy * vignette)[:, 2 * third :] // 255
        rgb[:, :, channel] = plane.astype(np.uint8)
    return rgb


def scene_tensor(scene: Scene):
    """The scene as a (3, H, W) float32 tensor in [0, 1]."""
    import torch

    rgb = scene_pixels(scene.width, scene.height)
    return torch.from_numpy(rgb.astype(np.float32) / np.float32(255.0)).permute(2, 0, 1)


def block_means(output_chw: np.ndarray, grid: int = GOLDEN_GRID) -> list[float]:
    """Mean of each of grid x grid blocks per channel of a (C, H, W) uint8 picture."""
    array = np.asarray(output_chw, dtype=np.float64)
    channels, height, width = array.shape
    means: list[float] = []
    for c in range(channels):
        for by in range(grid):
            for bx in range(grid):
                block = array[
                    c,
                    by * height // grid : (by + 1) * height // grid,
                    bx * width // grid : (bx + 1) * width // grid,
                ]
                means.append(float(block.mean()))
    return means


WORKLOADS_FILE = Path(__file__).with_name("benchmark_v4_workloads.json")


@lru_cache(maxsize=1)
def workloads() -> dict:
    """The two synthetic score networks: manifests, frozen digests and golden values."""
    return json.loads(WORKLOADS_FILE.read_text(encoding="utf-8"))


def spec_digest() -> str:
    """sha256 over the frozen constants of this module and the workloads file."""
    payload = {
        "version": VERSION,
        "halo": HALO,
        "precision": SCORE_PRECISION,
        "parts": PARTS,
        "ids": WORKLOAD_IDS,
        "weights": WEIGHTS,
        "references": REFERENCES,
        "buckets": BUCKET_PARTS,
        "gpu": sorted(GPU_DEVICE_TYPES),
        "npu": sorted(NPU_DEVICE_TYPES),
        "psnr": PSNR_FLOOR_DB,
        "timing": [
            WARMUP_MIN_PASSES,
            WARMUP_MAX_SECONDS,
            WARMUP_WINDOW,
            WARMUP_STABLE_WINDOWS,
            TARGET_CV,
            MEASURE_TARGET_SECONDS,
            MEASURE_MIN_PASSES,
            MEASURE_SLOW_SECONDS,
            MEASURE_SLOW_MIN_PASSES,
            CLEANUP_MIN_SECONDS,
            CLEANUP_MIN_PASSES,
            CLEANUP_WARMUP_PASSES,
            THREAD_PROBE_SECONDS,
            THREAD_PROBE_MIN_PASSES,
            SIGNIFICANT_DIGITS,
        ],
        "golden": [GOLDEN_GRID, GOLDEN_TOLERANCE],
        "scenes": [(s.scene_id, s.width, s.height, s.tile_size) for s in (*SCENES, CLEANUP_SCENE)],
        "scene_seed": SCENE_SEED,
        "workloads": workloads(),
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()
