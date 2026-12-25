"""Speed modes: Faster, Balanced (the default) and Finest.

A job's ``speed_mode`` changes only what the Auto choices pick; an explicit FP16 or FP32
precision, the tile size, the halo and the model stay what the job says. Balanced is the
behaviour without a mode, and a job without the field runs as Balanced.

- Faster: Auto also picks FP16 on a GPU for a model whose committed FP16 gate entry on that
  very backend failed only the strict pass bar: finite output, at least
  ``FASTER_FP16_MIN_PSNR_DB`` against FP32 and at least ``FASTER_FP16_MIN_SPEEDUP`` faster
  (``fp16_gate.json``; spec in Notes/080-work/queue/397-fast-modes/spec.md).
- Finest: Auto keeps FP32 on every GPU, and an Apple silicon Mac runs the model on its GPU
  in PyTorch instead of through Core ML on the Neural Engine (which computes in FP16).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

FEATURE = "speed_modes"

FASTER = "faster"
BALANCED = "balanced"
FINEST = "finest"
MODES = (FASTER, BALANCED, FINEST)

# Faster's own FP16 floor. The strict Auto bar (inference.FP16_PASS_*) also limits the
# largest single-pixel error to 16 levels; Faster accepts a larger one where the picture
# as a whole stays within this PSNR of FP32.
FASTER_FP16_MIN_PSNR_DB = 45.0
FASTER_FP16_MIN_SPEEDUP = 1.15


def speed_mode_of(data: Mapping[str, Any]) -> str:
    """The job's mode; Balanced when it names none (or one this engine does not know)."""
    mode = data.get("speed_mode")
    return mode if mode in MODES else BALANCED


def faster_allows_fp16(entry: object) -> bool:
    """Whether Faster may run a model in FP16 on the backend this gate entry measured."""
    if not isinstance(entry, Mapping) or entry.get("nan_inf") is not False:
        return False
    psnr = entry.get("min_psnr")
    speedup = entry.get("speedup")
    return (
        isinstance(psnr, int | float)
        and psnr >= FASTER_FP16_MIN_PSNR_DB
        and isinstance(speedup, int | float)
        and speedup >= FASTER_FP16_MIN_SPEEDUP
    )


def uses_neural_engine(neural_engine_enabled: bool, speed_mode: str) -> bool:
    """Whether a job may take the Core ML (Neural Engine) route: never in Finest."""
    return bool(neural_engine_enabled) and speed_mode != FINEST
