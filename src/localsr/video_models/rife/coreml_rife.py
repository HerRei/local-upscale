"""Core ML FLOAT32 (CPU_AND_GPU) runner for Practical-RIFE 4.26 on Apple Silicon.

Compiles ``IFNet`` once per padded ``(height, width, scale_list)`` shape into a Core ML
``mlprogram`` with a dynamic scalar ``timestep`` input so every multiplier/FPS target
(x2, x4, fps60, fps120, VFR) shares one compiled graph. Uses ``FLOAT32`` precision on
``CPU_AND_GPU`` to avoid Core ML FP16 ``resample`` grid drift (coremltools#2299) and ANE
graph partitioning while achieving ~2.5x speedup over PyTorch MPS FP32 at ~77 dB PSNR.

Opt-in via ``LOCALSR_RIFE_COREML=1`` (compiled lazily on first resolution, cached in
memory for subsequent pairs of the same video).
"""

from __future__ import annotations

import os
from collections.abc import Sequence
from typing import Any

import numpy as np
import torch
from torch import nn

from .ifnet import IFNet


def coreml_rife_enabled() -> bool:
    return os.environ.get("LOCALSR_RIFE_COREML", "0") == "1"


class _DynamicTimestepWrapper(nn.Module):
    def __init__(self, model: IFNet, scale_list: tuple[float, ...]) -> None:
        super().__init__()
        self.model = model
        self.scale_list = list(scale_list)

    def forward(
        self, img0: torch.Tensor, img1: torch.Tensor, timestep: torch.Tensor
    ) -> torch.Tensor:
        return self.model(img0, img1, timestep, self.scale_list)


class CoreMLRifeRunner:
    """Lazily compiles and caches Core ML FLOAT32 RIFE models keyed by padded shape."""

    def __init__(self, model: IFNet) -> None:
        self._cpu_model = model.eval().to("cpu", torch.float32)
        self._compiled: dict[tuple[int, int, tuple[float, ...]], tuple[Any, str]] = {}

    def _get_compiled(
        self, padded_h: int, padded_w: int, scales: tuple[float, ...]
    ) -> tuple[Any, str]:
        key = (padded_h, padded_w, scales)
        cached = self._compiled.get(key)
        if cached is not None:
            return cached
        import coremltools as ct

        # Keep at most 2 compiled resolutions in memory to bound RAM.
        if len(self._compiled) >= 2:
            self._compiled.clear()
        wrapper = _DynamicTimestepWrapper(self._cpu_model, scales).eval()
        ex0 = torch.zeros(1, 3, padded_h, padded_w, dtype=torch.float32)
        ex1 = torch.zeros(1, 3, padded_h, padded_w, dtype=torch.float32)
        ext = torch.tensor([0.5], dtype=torch.float32)
        # Always trace IFNet's functional batched path (avoids in-place slice copy_ into
        # torch.empty_like, which coremltools does not lower properly).
        prev_batched = os.environ.get("LOCALSR_RIFE_BATCHED_IFNET")
        os.environ["LOCALSR_RIFE_BATCHED_IFNET"] = "1"
        try:
            with torch.inference_mode():
                traced = torch.jit.trace(wrapper, (ex0, ex1, ext))
        finally:
            if prev_batched is None:
                os.environ.pop("LOCALSR_RIFE_BATCHED_IFNET", None)
            else:
                os.environ["LOCALSR_RIFE_BATCHED_IFNET"] = prev_batched
        mlmodel = ct.convert(
            traced,
            inputs=[
                ct.TensorType(name="img0", shape=ex0.shape, dtype=np.float32),
                ct.TensorType(name="img1", shape=ex1.shape, dtype=np.float32),
                ct.TensorType(name="timestep", shape=(1,), dtype=np.float32),
            ],
            compute_units=ct.ComputeUnit.CPU_AND_GPU,
            compute_precision=ct.precision.FLOAT32,
            minimum_deployment_target=ct.target.macOS14,
        )
        out_name = mlmodel.get_spec().description.output[0].name
        self._compiled[key] = (mlmodel, out_name)
        return mlmodel, out_name

    def clear(self) -> None:
        self._compiled.clear()

    def synthesize_pair(
        self,
        first: np.ndarray,
        second: np.ndarray,
        padded: tuple[int, int],
        scales: Sequence[float],
        timesteps: Sequence[float],
        cancel_event: Any = None,
    ) -> list[np.ndarray]:
        height, width = first.shape[:2]
        ph, pw = padded
        mlmodel, out_name = self._get_compiled(ph, pw, tuple(float(s) for s in scales))

        def _prep(rgb: np.ndarray) -> np.ndarray:
            arr = np.transpose(np.ascontiguousarray(rgb[..., :3]), (2, 0, 1)).astype(np.float32)
            arr *= 1.0 / 255.0
            arr = arr[None]
            if (ph, pw) != (height, width):
                arr = np.pad(arr, ((0, 0), (0, 0), (0, ph - height), (0, pw - width)))
            return np.ascontiguousarray(arr)

        a0 = _prep(first)
        a1 = _prep(second)
        frames: list[np.ndarray] = []
        for step in timesteps:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            pred = mlmodel.predict(
                {
                    "img0": a0,
                    "img1": a1,
                    "timestep": np.array([float(step)], dtype=np.float32),
                }
            )[out_name]
            crop = np.clip(pred[0, :, :height, :width], 0.0, 1.0)
            u8 = np.rint(crop * 255.0).astype(np.uint8)
            frames.append(np.ascontiguousarray(np.transpose(u8, (1, 2, 0))))
        return frames
