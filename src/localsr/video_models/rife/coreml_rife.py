"""Core ML FLOAT32 (CPU_AND_GPU) runner for Practical-RIFE 4.26 on Apple Silicon.

Compiles ``IFNet`` once per padded ``(height, width, scale_list)`` shape into a Core ML
``mlprogram`` with a dynamic scalar ``timestep`` input so every multiplier/FPS target
(x2, x4, fps60, fps120, VFR) shares one compiled graph. Uses ``FLOAT32`` precision on
``CPU_AND_GPU`` to avoid Core ML FP16 ``resample`` grid drift (coremltools#2299) and ANE
graph partitioning while achieving ~2.5x speedup over PyTorch MPS FP32 at ~77 dB PSNR.

Compiled lazily at the first selected resolution, with a persistent cache for the
measured padded shapes. ``LOCALSR_RIFE_COREML=1`` forces the experimental route.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import tempfile
import threading
from collections.abc import Mapping, Sequence
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any

import numpy as np
import torch
from torch import nn

from localsr.core.coreml_runtime import (
    _chip_name,
    _coreml_disabled,
    cache_directory,
    coreml_available,
)
from localsr.core.model_catalog import cached_file_sha256

from .ifnet import IFNet, _query_free_memory_bytes

# Real-weight RC2 M1 Pro: 720p cold 9.16s, MLX/Core ML 67.69/51.40ms (x2)
# and 64.49/49.22ms (x4); 1080p cold 8.49s, 140.07/105.04ms and
# 144.34/102.12ms. Warm first calls were 0.33s and 0.44s. Leave margin
# for conversion variance, a new process's imports and memory pressure.
# (cold, warm) minimum synthesized frames for the measured padded shapes.
_AUTO_SHAPES = {(768, 1280): (800, 160), (1088, 1920): (350, 96)}
_SCALE_ONE = (16.0, 8.0, 4.0, 2.0, 1.0)
_RECIPE = 1
_OUTPUT_NAME = "interpolated"
_GIB = 1024**3


def should_use_coreml_rife(
    padded: tuple[int, int],
    expected_frames: int | None,
    steps: int,
    *,
    free_bytes: int | None,
    chip: str,
    total_bytes: int,
    env: Mapping[str, str],
    cache_warm: bool = False,
) -> bool:
    """Select the measured M1 Pro FP32 route when its cold cost is amortized."""
    if env.get("LOCALSR_DISABLE_COREML", "").strip().lower() in {"1", "true", "yes", "on"}:
        return False
    setting = env.get("LOCALSR_RIFE_COREML", "auto")
    if setting == "1":
        return True
    if (
        setting != "auto"
        or env.get("LOCALSR_RIFE_MLX", "1") == "0"
        or env.get("LOCALSR_RIFE_MLX_FP16", "0") == "1"
    ):
        return False
    thresholds = _AUTO_SHAPES.get(padded)
    return (
        chip == "Apple M1 Pro"
        and total_bytes >= 16 * _GIB
        and thresholds is not None
        and expected_frames is not None
        and expected_frames >= thresholds[int(cache_warm)]
        and steps in (1, 3)
        and free_bytes is not None
        and free_bytes >= 4 * _GIB
    )


def coreml_rife_enabled() -> bool:
    return (
        not _coreml_disabled()
        and coreml_available()
        and os.environ.get("LOCALSR_RIFE_COREML", "auto") in {"auto", "1"}
    )


def _persistent_cache_path(identity: str, key, ct_version: str) -> Path:
    recipe = (
        identity,
        key,
        _RECIPE,
        ct_version,
        str(torch.__version__),
        platform.mac_ver()[0],
        _chip_name(),
    )
    digest = hashlib.sha256(json.dumps(recipe).encode()).hexdigest()
    return cache_directory() / "rife" / f"{digest}.mlmodelc"


def auto_route_for_job(
    padded: tuple[int, int], expected_frames: int | None, steps: int, checkpoint: Path
) -> bool:
    if not coreml_rife_enabled():
        return False
    if os.environ.get("LOCALSR_RIFE_COREML") == "1":
        return True
    thresholds = _AUTO_SHAPES.get(padded)
    if thresholds is None or expected_frames is None or expected_frames < thresholds[1]:
        return False
    import psutil

    warm = False
    if expected_frames < thresholds[0] and (cache_directory() / "rife").is_dir():
        try:
            path = _persistent_cache_path(
                cached_file_sha256(checkpoint), (*padded, _SCALE_ONE), version("coremltools")
            )
            warm = (path / "coremldata.bin").is_file()
        except (OSError, PackageNotFoundError):
            # Frozen workers without distribution metadata can still use the cold threshold.
            pass
    return should_use_coreml_rife(
        padded,
        expected_frames,
        steps,
        free_bytes=_query_free_memory_bytes(torch.device("mps")),
        chip=_chip_name(),
        total_bytes=psutil.virtual_memory().total,
        env=os.environ,
        cache_warm=warm,
    )


def cold_compile_allowed(padded: tuple[int, int], expected_frames: int | None) -> bool:
    if os.environ.get("LOCALSR_RIFE_COREML") == "1":
        return True
    thresholds = _AUTO_SHAPES.get(padded)
    return (
        thresholds is not None and expected_frames is not None and expected_frames >= thresholds[0]
    )


class _DynamicTimestepWrapper(nn.Module):
    def __init__(self, model: IFNet, scale_list: tuple[float, ...]) -> None:
        super().__init__()
        self.model = model
        self.scale_list = list(scale_list)

    def forward(
        self, img0: torch.Tensor, img1: torch.Tensor, timestep: torch.Tensor
    ) -> torch.Tensor:
        return self.model(img0, img1, timestep, self.scale_list, vectorized=True)


class CoreMLRifeRunner:
    """Lazily compiles and caches Core ML FLOAT32 RIFE models keyed by padded shape."""

    def __init__(self, model: IFNet, checkpoint: Path) -> None:
        self._cpu_model = model.eval().to("cpu", torch.float32)
        self._identity = cached_file_sha256(checkpoint)
        self._compiled: dict[tuple[int, int, tuple[float, ...]], tuple[Any, str]] = {}

    def _disk_path(self, key, ct) -> Path:
        return _persistent_cache_path(self._identity, key, str(ct.__version__))

    def _get_compiled(
        self, padded_h: int, padded_w: int, scales: tuple[float, ...], *, allow_compile: bool = True
    ) -> tuple[Any, str]:
        key = (padded_h, padded_w, scales)
        cached = self._compiled.get(key)
        if cached is not None:
            return cached
        import coremltools as ct

        # Keep at most 2 compiled resolutions in memory to bound RAM.
        if len(self._compiled) >= 2:
            self._compiled.clear()
        disk_path = self._disk_path(key, ct) if key[:2] in _AUTO_SHAPES else None
        if disk_path is not None and disk_path.is_dir():
            try:
                mlmodel = ct.models.CompiledMLModel(
                    str(disk_path), compute_units=ct.ComputeUnit.CPU_AND_GPU
                )
                self._compiled[key] = (mlmodel, _OUTPUT_NAME)
                return mlmodel, _OUTPUT_NAME
            except Exception:
                # An incomplete or invalid cache must never prevent the eager fallback.
                disk_path = None
        if not allow_compile:
            raise RuntimeError("The cached RIFE program could not be loaded")

        wrapper = _DynamicTimestepWrapper(self._cpu_model, scales).eval()
        ex0 = torch.zeros(1, 3, padded_h, padded_w, dtype=torch.float32)
        ex1 = torch.zeros(1, 3, padded_h, padded_w, dtype=torch.float32)
        ext = torch.tensor([0.5], dtype=torch.float32)
        # Trace IFNet's functional vectorized path (avoids in-place slice copy_ into
        # torch.empty_like, which coremltools does not lower properly).
        with torch.inference_mode():
            traced = torch.jit.trace(wrapper, (ex0, ex1, ext))
        # Avoid tqdm's multiprocessing semaphore in the frozen worker.
        import tqdm

        tqdm.tqdm.set_lock(threading.RLock())
        mlmodel = ct.convert(
            traced,
            inputs=[
                ct.TensorType(name="img0", shape=ex0.shape, dtype=np.float32),
                ct.TensorType(name="img1", shape=ex1.shape, dtype=np.float32),
                ct.TensorType(name="timestep", shape=(1,), dtype=np.float32),
            ],
            outputs=[ct.TensorType(name=_OUTPUT_NAME, dtype=np.float32)],
            compute_units=ct.ComputeUnit.CPU_AND_GPU,
            compute_precision=ct.precision.FLOAT32,
            minimum_deployment_target=ct.target.macOS14,
        )
        if disk_path is not None:
            # The converted model has already been compiled by Core ML. Copy the existing
            # compiled bundle into a staging directory and publish it with an atomic rename.
            try:
                disk_path.parent.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(prefix=".staging-", dir=disk_path.parent) as tmp:
                    staged = Path(tmp) / "model.mlmodelc"
                    shutil.copytree(mlmodel.get_compiled_model_path(), staged)
                    if not disk_path.exists():
                        staged.rename(disk_path)
            except (OSError, RuntimeError):
                # A race with another worker, or a full/unwritable cache, is harmless.
                pass
        self._compiled[key] = (mlmodel, _OUTPUT_NAME)
        return mlmodel, _OUTPUT_NAME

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
        *,
        allow_compile: bool = True,
    ) -> list[np.ndarray]:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        height, width = first.shape[:2]
        ph, pw = padded
        mlmodel, out_name = self._get_compiled(
            ph, pw, tuple(float(s) for s in scales), allow_compile=allow_compile
        )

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
            if not np.isfinite(pred).all():
                raise RuntimeError("Core ML RIFE returned non-finite pixels")
            crop = np.clip(pred[0, :, :height, :width], 0.0, 1.0)
            u8 = np.rint(crop * 255.0).astype(np.uint8)
            frames.append(np.ascontiguousarray(np.transpose(u8, (1, 2, 0))))
        return frames
