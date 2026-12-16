"""RIFE frame synthesis for LocalSR's frame interpolation stage.

Loads a catalog-verified Practical-RIFE ``flownet.pkl`` as tensors only and
makes in-between frames for :func:`localsr.core.frame_interpolation.interpolate_frames`.
RIFE 4.x takes the timestep as an input, so 23.976 → 60 fps needs no recursive
halving. Backends without a PyTorch route (DirectML and OpenVINO, which LocalSR
reaches through ONNX Runtime) interpolate on the CPU. A frame pair that does not fit
in graphics memory is tried once more after the cache is emptied, then once more with
the job's other models parked in system memory (``memory_relief``; from then on they
are parked before every pair), and only then on the CPU, which gives the same frames
more slowly; the job's result says so.
"""

from __future__ import annotations

import gc
import logging
import math
import os
import threading
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F

from localsr.core.memory_errors import is_device_out_of_memory
from localsr.core.rocm_env import configure_rocm_env_for_device

from .ifnet import IFNet

logger = logging.getLogger(__name__)

# RIFE 4.25/4.26 pad their input to a multiple of 64 / scale (HolyWu/vs-rife).
_MODULO = 64
# Practical-RIFE's Model.inference scale_list for 4.25 and 4.26.
_SCALE_LIST = (16, 8, 4, 2, 1)


def flow_scale_for(height: int, width: int) -> float:
    """Practical-RIFE recommends scale 0.5 for 4K: flow is estimated at a lower resolution."""
    longest = max(height, width)
    if longest > 5120:
        return 0.25
    if longest > 2560:
        return 0.5
    return 1.0


def torch_device_for(device_str: str) -> torch.device:
    kind = device_str.split(":", 1)[0]
    if kind in {"directml", "openvino", "qnn"}:
        return torch.device("cpu")
    return torch.device(device_str)


def _load_state(path: Path) -> dict[str, torch.Tensor]:
    use_mmap = os.environ.get("LOCALSR_MMAP_WEIGHTS", "1").strip() != "0"
    if use_mmap:
        try:
            state = torch.load(path, map_location="cpu", weights_only=True, mmap=True)
        except (OSError, RuntimeError, TypeError):
            state = torch.load(path, map_location="cpu", weights_only=True)
    else:
        state = torch.load(path, map_location="cpu", weights_only=True)
    if not isinstance(state, dict):
        raise ValueError("The RIFE checkpoint is not a state dict.")
    return {name.removeprefix("module."): value for name, value in state.items()}


def _empty_cache(device: torch.device) -> None:
    gc.collect()
    if device.type == "mps":
        torch.mps.empty_cache()
    elif device.type == "cuda":
        torch.cuda.empty_cache()
    elif device.type == "xpu":
        torch.xpu.empty_cache()


class RifeSynthesizer:
    def __init__(
        self,
        checkpoint: Path,
        device_str: str,
        *,
        status_callback: Callable[[str], None] | None = None,
        note_callback: Callable[[str], None] | None = None,
    ):
        self.status_callback = status_callback
        self.note_callback = note_callback
        # Frees graphics memory held by the job's other models; returns whether it did.
        self.memory_relief: Callable[[], bool] | None = None
        self._relieve_each_pair = False
        self.device = torch_device_for(device_str)
        configure_rocm_env_for_device(
            self.device.type, getattr(self.device, "index", None), torch_module=torch
        )
        if self.device.type == "cpu" and not device_str.startswith("cpu") and status_callback:
            status_callback("Frame interpolation runs on the CPU with this hardware choice.")
        use_meta = os.environ.get("LOCALSR_META_INIT_LOAD", "1").strip() != "0"
        if use_meta:
            with torch.device("meta"):
                model = IFNet()
        else:
            model = IFNet()
        state = _load_state(Path(checkpoint))
        expected = model.state_dict()
        missing = [name for name in expected if name not in state]
        mismatched = [
            name
            for name in expected
            if name in state and tuple(state[name].shape) != tuple(expected[name].shape)
        ]
        if missing or mismatched:
            raise ValueError(
                "This RIFE checkpoint does not match the network "
                f"({len(missing)} missing, {len(mismatched)} mismatched tensors)."
            )
        # Practical-RIFE checkpoints also carry the training-only teacher block.
        model.load_state_dict({name: state[name] for name in expected}, assign=use_meta)
        if self.device.type == "cuda" and torch.version.hip is None:
            from localsr.core.cuda_tuning import select_cuda_rife_half

            self.half = select_cuda_rife_half(self.device)
        elif self.device.type == "cuda":
            self.half = os.environ.get("LOCALSR_RIFE_ROCM_FP16", "0") == "1"
        else:
            self.half = (
                self.device.type == "mps" and os.environ.get("LOCALSR_RIFE_MPS_FP16", "0") == "1"
            )
        self._coreml_runner: Any = None
        self._mlx_model: Any = None
        self._mlx_dtype: Any = None
        self._mlx_cached_second: tuple[tuple[int, int], np.ndarray, Any, Any] | None = None
        if self.device.type == "mps":
            if os.environ.get("LOCALSR_RIFE_COREML", "0") == "1":
                self._coreml_runner = self._try_build_coreml(model)
            if self._coreml_runner is None and os.environ.get("LOCALSR_RIFE_MLX", "1") != "0":
                self._mlx_model, self._mlx_dtype = self._try_build_mlx(model)
        # Keep PyTorch weights on CPU (~22 MB) while Core ML/MLX handles MPS so Metal doesn't hold two copies.
        if self._coreml_runner is not None or self._mlx_model is not None:
            self.model = model.eval()
        else:
            self.model = model.eval().to(self.device, torch.float16 if self.half else torch.float32)
        # Cross-pair feature cache for consecutive video frames (A, B) -> (B, C) when
        # multi-timestep reuse is active and frames fit comfortably in memory (<= 1440p).
        self._cached_second: (
            tuple[int, tuple[int, int], np.ndarray, torch.Tensor, torch.Tensor] | None
        ) = None

    @staticmethod
    def _try_build_coreml(model: IFNet) -> Any:
        try:
            from .coreml_rife import CoreMLRifeRunner, coreml_rife_enabled

            if not coreml_rife_enabled():
                return None
            return CoreMLRifeRunner(model)
        except Exception as exc:
            logger.warning("RIFE Core ML load fell back: %s", exc)
            return None

    @staticmethod
    def _try_build_mlx(model: IFNet) -> tuple[Any, Any]:
        try:
            import mlx.core as mx

            from .mlx_rife import MLX_CACHE_LIMIT, MLXIFNet, mlx_rife_enabled

            if not mlx_rife_enabled() or not mx.is_available(mx.gpu):
                return None, None
            prev = mx.set_cache_limit(MLX_CACHE_LIMIT)
            if prev < MLX_CACHE_LIMIT:
                mx.set_cache_limit(prev)
            dtype = (
                mx.float16 if os.environ.get("LOCALSR_RIFE_MLX_FP16", "0") == "1" else mx.float32
            )
            return MLXIFNet.from_torch(model, dtype=dtype), dtype
        except Exception as exc:
            logger.warning("RIFE MLX load fell back to PyTorch MPS: %s", exc)
            return None, None

    def _clear_pair_cache(self) -> None:
        self._cached_second = None
        self._mlx_cached_second = None
        if self._coreml_runner is not None:
            self._coreml_runner.clear()
        if self._mlx_model is not None:
            try:
                import mlx.core as mx

                mx.clear_cache()
            except Exception:
                pass

    def _tensor(self, rgb: np.ndarray, padded: tuple[int, int]) -> torch.Tensor:
        raw = torch.from_numpy(np.ascontiguousarray(rgb[..., :3])).to(self.device)
        tensor = raw.permute(2, 0, 1).unsqueeze(0).to(torch.float16 if self.half else torch.float32)
        del raw
        tensor.div_(255.0)
        height, width = rgb.shape[:2]
        if padded == (height, width):
            return tensor
        return F.pad(tensor, (0, padded[1] - width, 0, padded[0] - height))

    def synthesize(
        self,
        first: np.ndarray,
        second: np.ndarray,
        timesteps: Sequence[float],
        cancel_event: threading.Event | None = None,
    ) -> list[np.ndarray]:
        if self.device.type == "cpu":
            return self._synthesize(first, second, timesteps, cancel_event)
        if self._relieve_each_pair and self.memory_relief is not None:
            # An earlier pair needed it: the models ran a frame since and are back.
            self.memory_relief()
        for attempt in range(3):
            try:
                return self._synthesize(first, second, timesteps, cancel_event)
            except RuntimeError as error:
                if not is_device_out_of_memory(error):
                    raise
                logger.warning(
                    "RIFE ran out of %s memory (attempt %d): %s", self.device, attempt + 1, error
                )
            # Outside the handler: the failed attempt's tensors are freed by now.
            self._clear_pair_cache()
            _empty_cache(self.device)
            if attempt == 1:
                # An emptied cache was not enough: park the other models, once per job.
                if self._relieve_each_pair or self.memory_relief is None:
                    break
                if not self.memory_relief():
                    break
                self._relieve_each_pair = True
        self._move_to_cpu(first.shape[0], first.shape[1])
        return self._synthesize(first, second, timesteps, cancel_event)

    def _move_to_cpu(self, height: int, width: int) -> None:
        """Run the rest of this job's interpolation on the CPU, in FP32, and say so."""
        self._clear_pair_cache()
        self._coreml_runner = None
        self._mlx_model = None
        self._mlx_dtype = None
        previous = self.device
        self.model = self.model.to("cpu", torch.float32)
        self.device = torch.device("cpu")
        self.half = False
        _empty_cache(previous)
        message = (
            f"Frame interpolation ran on the CPU: its {width} × {height} frames did not fit in "
            "graphics memory. The frames look the same; it is only slower. Interpolate: "
            "Before upscaling keeps it on the GPU."
        )
        if self.status_callback is not None:
            self.status_callback(message)
        if self.note_callback is not None:
            self.note_callback(message)

    def _synthesize_mlx(
        self,
        first: np.ndarray,
        second: np.ndarray,
        timesteps: Sequence[float],
        cancel_event: threading.Event | None,
    ) -> list[np.ndarray]:
        import mlx.core as mx

        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        height, width = first.shape[:2]
        scale = flow_scale_for(height, width)
        multiple = max(_MODULO, int(_MODULO / scale))
        padded = (math.ceil(height / multiple) * multiple, math.ceil(width / multiple) * multiple)
        ph, pw = padded
        scales = [level / scale for level in _SCALE_LIST]
        cache_ok = height * width <= 2560 * 1440
        mx_dtype = self._mlx_dtype

        def _prep(rgb: np.ndarray):
            arr = mx.array(np.ascontiguousarray(rgb[..., :3])).astype(mx_dtype)[None] * (
                1.0 / 255.0
            )
            if (ph, pw) != (height, width):
                arr = mx.pad(arr, [(0, 0), (0, ph - height), (0, pw - width), (0, 0)])
            return arr

        with mx.stream(mx.gpu):
            cached = self._mlx_cached_second
            img0 = f0 = None
            if (
                cache_ok
                and cached is not None
                and cached[0] == padded
                and (
                    first is cached[1]
                    or (first.shape == cached[1].shape and np.array_equal(first, cached[1]))
                )
            ):
                img0, f0 = cached[2], cached[3]
            if img0 is None:
                img0 = _prep(first)
                f0 = self._mlx_model.encode(img0) if (cache_ok or len(timesteps) > 1) else None
            img1 = _prep(second)
            f1 = self._mlx_model.encode(img1) if (cache_ok or len(timesteps) > 1) else None
            if cache_ok and f1 is not None:
                mx.eval(img1, f1)
                keep_second: tuple[tuple[int, int], np.ndarray, Any, Any] | None = (
                    padded,
                    second,
                    img1,
                    f1,
                )
            else:
                keep_second = None

            frames: list[np.ndarray] = []
            if cache_ok:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("video job cancelled")
                merged = self._mlx_model.forward(
                    img0, img1, [float(t) for t in timesteps], scales, f0=f0, f1=f1
                )
                pix = mx.round(mx.clip(merged[:, :height, :width, :], 0.0, 1.0) * 255.0).astype(
                    mx.uint8
                )
                mx.eval(pix)
                out_np = np.array(pix)
                frames = [np.ascontiguousarray(out_np[idx]) for idx in range(out_np.shape[0])]
            else:
                for step in timesteps:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    merged = self._mlx_model.forward(
                        img0, img1, [float(step)], scales, f0=f0, f1=f1
                    )
                    pix = mx.round(mx.clip(merged[0, :height, :width, :], 0.0, 1.0) * 255.0).astype(
                        mx.uint8
                    )
                    mx.eval(pix)
                    frames.append(np.ascontiguousarray(np.array(pix)))
                    mx.clear_cache()
        self._mlx_cached_second = keep_second
        return frames

    @torch.inference_mode()
    def _synthesize(
        self,
        first: np.ndarray,
        second: np.ndarray,
        timesteps: Sequence[float],
        cancel_event: threading.Event | None = None,
    ) -> list[np.ndarray]:
        if self._coreml_runner is not None and os.environ.get("LOCALSR_RIFE_COREML", "0") == "1":
            height, width = first.shape[:2]
            scale = flow_scale_for(height, width)
            multiple = max(_MODULO, int(_MODULO / scale))
            padded = (
                math.ceil(height / multiple) * multiple,
                math.ceil(width / multiple) * multiple,
            )
            scales = [level / scale for level in _SCALE_LIST]
            return self._coreml_runner.synthesize_pair(
                first, second, padded, scales, timesteps, cancel_event
            )
        if self._mlx_model is not None and os.environ.get("LOCALSR_RIFE_MLX", "1") != "0":
            return self._synthesize_mlx(first, second, timesteps, cancel_event)
        if next(self.model.parameters()).device != self.device:
            self.model = self.model.to(self.device, torch.float16 if self.half else torch.float32)
        height, width = first.shape[:2]
        scale = flow_scale_for(height, width)
        multiple = max(_MODULO, int(_MODULO / scale))
        padded = (math.ceil(height / multiple) * multiple, math.ceil(width / multiple) * multiple)
        # For a single timestep (e.g. x2), let IFNet compute and release f0/f1 before the
        # final full-resolution warp instead of pinning 268 MB across the whole call at 4K.
        reuse_features = len(timesteps) > 1
        cache_ok = reuse_features and (height * width <= 2560 * 1440)
        cached = getattr(self, "_cached_second", None)
        img0: torch.Tensor | None = None
        f0: torch.Tensor | None = None
        if (
            cache_ok
            and cached is not None
            and cached[1] == padded
            and (
                first is cached[2]
                or (first.shape == cached[2].shape and np.array_equal(first, cached[2]))
            )
        ):
            img0, f0 = cached[3], cached[4]
        if img0 is None:
            img0 = self._tensor(first, padded)
            f0 = self.model.encode(img0) if reuse_features else None
        img1 = self._tensor(second, padded)
        f1 = self.model.encode(img1) if reuse_features else None
        scales = [level / scale for level in _SCALE_LIST]
        frames = []
        keep_second = (
            (id(second), padded, second, img1, f1) if (cache_ok and f1 is not None) else None
        )
        for idx, step in enumerate(timesteps):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            merged = self.model(img0, img1, float(step), scales, f0, f1)
            if idx + 1 == len(timesteps) and keep_second is None:
                # Drop pair tensors before materialising the output frame on CPU.
                f0 = f1 = None
            pixels = merged.clamp_(0, 1).mul_(255).round_()[0, :, :height, :width].byte()
            del merged
            frames.append(np.ascontiguousarray(pixels.permute(1, 2, 0).cpu().numpy()))
            del pixels
        self._cached_second = keep_second
        del img0, img1, f0, f1
        return frames


__all__ = ["RifeSynthesizer", "flow_scale_for", "torch_device_for"]
