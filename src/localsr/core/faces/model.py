"""Running the face model on aligned crops (aligned 512 px RGB in 0..1, a 1x model)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import numpy as np


class NonFiniteOutput(ValueError):
    """The model returned NaN or infinity (an FP16 failure on some graphics backends)."""


def torch_restorer(
    module: Any, device: Any, precision: Any, *, batch: int = 4
) -> Callable[[np.ndarray], np.ndarray]:
    """``module`` (a Spandrel descriptor or a torch module taking (N, 3, H, W) in 0..1) as a
    function on (N, 512, 512, 3) float32 crops; the crops go through in blocks of ``batch``."""
    import torch

    def run(crops: np.ndarray) -> np.ndarray:
        results = []
        for start in range(0, len(crops), max(1, batch)):
            block = torch.from_numpy(np.ascontiguousarray(crops[start : start + batch]))
            block = block.permute(0, 3, 1, 2)
            # Permuting NHWC -> NCHW produces channels_last strides, which crash
            # F.pixel_shuffle on pre-AVX2 / Rosetta x86_64 CPU builds (FBGEMM).
            if torch.device(device).type == "cpu":
                block = block.contiguous()
            block = block.to(device=device, dtype=precision)
            with torch.inference_mode():
                output = module(block)
            low, high = torch.aminmax(output)
            if not bool(torch.isfinite(low) & torch.isfinite(high)):
                raise NonFiniteOutput(
                    "Model produced NaN or Infinity. Precision might be unsupported."
                )
            results.append(output.to(torch.float32).permute(0, 2, 3, 1).cpu().numpy())
        return np.concatenate(results, axis=0)

    return run
