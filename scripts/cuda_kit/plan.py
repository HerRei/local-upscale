"""Manifest schema and deterministic one-factor sweeps."""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

ENGINES = frozenset(
    {
        "seedvr2",
        "flashvsr",
        "imagesr",
        "kvsr",
        "i2i",
        "vosr",
        "rife",
        "photo",
        "ort",
        "faces",
        "restoration",
        "video-io",
        "gemm",
        "sdpa",
        "copy",
        "gguf",
    }
)
TEXT_OPTIONS = {
    "precision": {"auto", "fp32", "fp16", "bf16", "tf32", "fp8", "nvfp4"},
    "attention": {"auto", "flash", "efficient", "cudnn", "math", "sage", "sage3"},
    "compile": {"eager", "default", "regional", "reduce-overhead", "max-autotune-no-cudagraphs"},
    "compile_cache": {"shared", "cold", "warm"},
    "provider": {"torch", "cuda", "cuda-binding", "trt", "trt-fp16"},
    "codec": {
        "software",
        "nvenc",
        "nvdec",
        "nvdec-nvenc",
        "torchcodec",
        "pynvvideocodec",
    },
    "allocator": {"default", "expandable_segments", "uncached"},
    "sparse": {"gather", "gather_bucket", "flex", "flex_dynamic"},
    "flash_tuning": {
        "dit_ops",
        "fused_qkv",
        "lq_batched",
        "lq_conv2d",
        "tcd_chunk2",
        "channels_last",
        "compile_dit",
        "compile_tcd",
    },
    "seed_tuning": {"cached_dequant", "direct_dequant", "fused_rmsnorm", "torchao_fp8"},
}
INT_OPTIONS = {"tile", "batch", "streams", "block", "memory_mib", "steps", "scale"}
BOOL_OPTIONS = {
    "benchmark",
    "channels_last",
    "graph",
    "resident",
    "pin",
    "stream_weights",
    "queue_tiles",
    "pipeline",
    "vectorized",
}
ENGINE_OPTIONS = {
    "seedvr2": {"tile", "batch", "resident", "compile", "attention", "precision", "seed_tuning"},
    "flashvsr": {"tile", "attention", "precision", "sparse", "flash_tuning", "compile"},
    "imagesr": {"tile", "memory_mib", "attention", "precision", "compile", "compile_cache"},
    "kvsr": {"block", "batch", "attention", "precision", "resident", "scale", "compile"},
    "i2i": {"attention", "stream_weights", "steps"},
    "vosr": {"tile", "attention"},
    "rife": {"precision", "channels_last", "compile", "compile_cache", "benchmark", "vectorized"},
    "photo": {"precision", "channels_last", "compile", "tile", "benchmark", "graph", "queue_tiles"},
    "ort": {"provider"},
    "faces": {"precision", "batch", "channels_last", "benchmark"},
    "restoration": {"precision", "channels_last", "compile", "tile", "benchmark", "queue_tiles"},
    "video-io": {"codec", "tile", "queue_tiles", "pipeline"},
    "gemm": {"precision", "graph"},
    "sdpa": {"attention", "compile", "precision"},
    "copy": {"pin", "streams"},
    "gguf": {"compile", "precision", "block"},
}
_LABEL = re.compile(r"[a-zA-Z0-9_-]+\Z")


@dataclass(frozen=True)
class Trial:
    name: str
    options: dict[str, Any]


@dataclass(frozen=True)
class Case:
    name: str
    engine: str
    model: str | None
    shape: tuple[int, int, int]
    estimate_seconds: float
    warmup: int
    repeats: int
    min_psnr: float | None
    max_error: float | None
    trials: tuple[Trial, ...]
    profile_seconds: float

    @property
    def estimate(self) -> float:
        anchor = self.estimate_seconds if len(self.trials) > 1 else 0
        return (self.estimate_seconds + self.profile_seconds) * len(self.trials) + anchor


@dataclass(frozen=True)
class Manifest:
    capability: tuple[int, int]
    cases: tuple[Case, ...]
    weight_minutes: float
    peak_tflops: dict[str, float]
    peak_dram_gb_s: float | None

    @property
    def minutes(self) -> float:
        return sum(case.estimate for case in self.cases) / 60 + self.weight_minutes


def _options(engine: str, options: dict) -> dict:
    allowed = ENGINE_OPTIONS[engine] | {"memory_mib", "allocator"}
    for key, value in options.items():
        if key not in allowed:
            raise ValueError(f"{engine} does not support the {key} option")
        if key in TEXT_OPTIONS:
            valid = isinstance(value, str) and value in TEXT_OPTIONS[key]
        elif key in BOOL_OPTIONS:
            valid = type(value) is bool
        else:
            valid = key in INT_OPTIONS and type(value) is int and value > 0
        if not valid:
            raise ValueError(f"Invalid {engine} option {key}={value!r}")
    return options


def _label(value: str) -> str:
    if not isinstance(value, str) or not _LABEL.fullmatch(value):
        raise ValueError(f"Invalid manifest label {value!r}")
    return value


def _case(raw: dict) -> Case:
    engine = raw["engine"]
    if engine not in ENGINES:
        raise ValueError(f"Unknown engine {engine!r}")
    shape = tuple(raw["shape"])
    if len(shape) != 3 or any(type(x) is not int or x < 1 for x in shape):
        raise ValueError(f"Invalid shape for {engine}: {shape}")
    baseline = _options(engine, raw.get("baseline", {}))
    trials = [Trial("baseline", baseline)]
    for name, changes in raw.get("variants", {}).items():
        if name in {"baseline", "baseline-anchor", "weights"}:
            raise ValueError(f"{name} is reserved")
        trials.append(Trial(_label(name), _options(engine, baseline | changes)))
    # One factor at a time gives an attributable result. A later round can
    # combine winning options in a named variant under the same baseline.
    for key, values in raw.get("sweep", {}).items():
        for value in values:
            options = _options(engine, baseline | {key: value})
            if any(options == trial.options for trial in trials):
                continue
            name = _label(f"{key}-{str(value).lower()}")
            trials.append(Trial(name, options))
    if len({trial.name for trial in trials}) != len(trials):
        raise ValueError(f"Duplicate variant for {engine}")
    repeats, warmup = raw.get("repeats", 12), raw.get("warmup", 2)
    estimate, profile = raw["estimate_seconds"], raw.get("profile_seconds", 0)
    if type(repeats) is not int or repeats < 3 or type(warmup) is not int or warmup < 1:
        raise ValueError("A case needs at least three repeats and one warm-up")
    if not math.isfinite(estimate) or estimate <= 0 or not math.isfinite(profile) or profile < 0:
        raise ValueError("Invalid estimate or profile duration")
    model = _label(raw["model"]) if "model" in raw else None
    if (model is None) != (engine in {"gemm", "sdpa", "copy", "gguf"}):
        raise ValueError(f"Model presence does not match engine {engine}")
    min_psnr, max_error = raw.get("min_psnr"), raw.get("max_error")
    if (min_psnr is None) != (max_error is None):
        raise ValueError("Specify both quality thresholds or require identical output")
    if min_psnr is not None and (
        not math.isfinite(min_psnr) or min_psnr <= 0 or not 0 <= max_error <= 1
    ):
        raise ValueError("Invalid output quality thresholds")
    return Case(
        _label(raw["name"]),
        engine,
        model,
        shape,
        estimate,
        warmup,
        repeats,
        min_psnr,
        max_error,
        tuple(trials),
        profile,
    )


def load_manifest(path: Path) -> Manifest:
    # JSON is a YAML 1.2 subset and avoids a notebook-specific YAML dependency.
    raw = json.loads(path.read_text(encoding="utf-8"))
    cc = tuple(raw["capability"])
    if len(cc) != 2 or any(type(n) is not int or n < 0 for n in cc):
        raise ValueError("Compute capability must contain two non-negative integers")
    cases = tuple(map(_case, raw["cases"]))
    if not cases or len({case.name for case in cases}) != len(cases):
        raise ValueError("A manifest needs unique case names")
    minutes = raw.get("weight_minutes", 0)
    if not math.isfinite(minutes) or minutes < 0:
        raise ValueError("Invalid weight download estimate")
    peak = raw.get("peak_tflops", {})
    bandwidth = raw.get("peak_dram_gb_s")
    if any(
        key not in TEXT_OPTIONS["precision"] or not math.isfinite(value) or value <= 0
        for key, value in peak.items()
    ):
        raise ValueError("Invalid published compute peak")
    if bandwidth is not None and (not math.isfinite(bandwidth) or bandwidth <= 0):
        raise ValueError("Invalid published DRAM peak")
    return Manifest(cc, cases, minutes, peak, bandwidth)
