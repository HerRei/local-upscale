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
from collections.abc import Callable, Mapping, Sequence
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

RIFE_COMPILE_ENV = "LOCALSR_RIFE_COMPILE"
# RIFE compile stays OFF: L4 round 5 (torch 2.15.0+cu132, kit 56dd9b29b, 1280x720x33)
# measured -52.8% (slower) steady state for both "default" and "reduce-overhead",
# +118-190 MiB peak VRAM, 188 s cold compile, and 3,169 Inductor cache files (driven by
# per-plane IFNet unrolling and Inductor's slower Triton grid_sampler_2d lowering; the
# earlier +54% came from 640x384x5 where eager was host-launch-bound).
RIFE_CUDA_COMPILE_DEFAULT: bool = False
# Preferred compile mode if a future vectorized/regional IFNet rewrite re-enables compile.
RIFE_CUDA_COMPILE_MODE: str = "reduce-overhead"
# None disables thresholded "auto" compilation completely (round 5 showed compile loses
# at realistic 720p). Explicit LOCALSR_RIFE_COMPILE=default|reduce-overhead still works
# for benchmarking future IFNet changes.
RIFE_COMPILE_MIN_FRAMES_COLD: int | None = None
RIFE_COMPILE_MIN_FRAMES_WARM: int | None = None


def should_compile_rife(
    expected_frames: int | None,
    *,
    cache_warm: bool = False,
    env: Mapping[str, str] | None = None,
    default_enabled: bool = RIFE_CUDA_COMPILE_DEFAULT,
) -> tuple[str | None, str]:
    """Decide whether RIFE should compile for a job synthesizing ``expected_frames`` frames."""
    target_env = os.environ if env is None else env
    raw = target_env.get(RIFE_COMPILE_ENV, "").strip().lower()
    if raw in ("0", "false", "no", "off", "eager"):
        return None, "disabled_by_env"
    if raw in ("default", "reduce-overhead"):
        return raw, "forced_by_env"
    if raw == "":
        if not default_enabled:
            return None, "default_off"
    elif raw != "auto":
        raise ValueError(
            f"{RIFE_COMPILE_ENV} must be eager, auto, default, or reduce-overhead, got {raw!r}"
        )
    threshold = RIFE_COMPILE_MIN_FRAMES_WARM if cache_warm else RIFE_COMPILE_MIN_FRAMES_COLD
    if threshold is None:
        return None, "disabled_by_policy"
    if expected_frames is None:
        return None, "unknown_frame_count"
    if expected_frames >= threshold:
        return RIFE_CUDA_COMPILE_MODE, f"threshold_met_{'warm' if cache_warm else 'cold'}"
    return None, f"below_threshold_{'warm' if cache_warm else 'cold'}"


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
        expected_frames: int | None = None,
        compile_cache_root: Path | None = None,
        compile_env: Mapping[str, str] | None = None,
    ):
        self.status_callback = status_callback
        self.note_callback = note_callback
        # Frees graphics memory held by the job's other models; returns whether it did.
        self.memory_relief: Callable[[], bool] | None = None
        self._relieve_each_pair = False
        self._expected_frames = expected_frames
        self._compile_cache_root = compile_cache_root
        self._compile_env = compile_env
        self._compiled_model: Any = None
        self._compiled_signature: tuple[int, int, bool, float] | None = None
        self._compile_attempted = False
        self._compile_disabled = False
        self._shape_fallback_logged = False
        self.device = torch_device_for(device_str)
        configure_rocm_env_for_device(
            self.device.type, getattr(self.device, "index", None), torch_module=torch
        )
        if self.device.type == "cpu" and not device_str.startswith("cpu") and status_callback:
            status_callback("Frame interpolation runs on the CPU with this hardware choice.")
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
        model.load_state_dict({name: state[name] for name in expected})
        # FP16 only where the community runs RIFE that way (NVIDIA CUDA); FP32 elsewhere.
        self.half = self.device.type == "cuda" and torch.version.hip is None
        self.model = model.eval().to(self.device, torch.float16 if self.half else torch.float32)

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

    def configure_for_job(self, expected_frames: int | None) -> None:
        """Record the current job's expected synthesized frame count for compile thresholding."""
        self._expected_frames = expected_frames
        if self._compiled_model is None and not self._compile_disabled:
            self._compile_attempted = False

    def maybe_compile_for_shape(
        self,
        padded: tuple[int, int],
        reuse_features: bool,
        scale: float,
        *,
        compile_fn: Callable[..., Any] | None = None,
        default_enabled: bool = RIFE_CUDA_COMPILE_DEFAULT,
    ):
        """Optionally compile IFNet for a static padded shape on NVIDIA CUDA sm_80+.

        ``reduce-overhead`` uses CUDA graphs and requires static tensor shapes, so the
        compiled callable is pinned to ``(padded_h, padded_w, reuse_features, scale)``;
        variable-size inputs fall back cleanly to the eager ``self.model``.
        """
        if self._compile_disabled or self._compile_attempted or self._compiled_model is not None:
            return None
        self._compile_attempted = True
        pre_mode, _ = should_compile_rife(
            self._expected_frames,
            cache_warm=True,
            env=self._compile_env,
            default_enabled=default_enabled,
        )
        if pre_mode is None:
            return None

        from localsr.core.triton_runtime import (
            inductor_cache_is_warm,
            safe_compile_module,
            torch_compile_supported_for_device,
        )

        supported, _reason, cap = torch_compile_supported_for_device(
            self.device,
            env=self._compile_env,
            torch_module=torch,
            require_nvidia_cuda=True,
        )
        if not supported:
            return None
        device_key = f"cuda-{cap.arch or 'unknown'}"
        model_key = f"rife_ifnet_{padded[0]}x{padded[1]}_{'reuse' if reuse_features else 'single'}"
        cache_warm = inductor_cache_is_warm(
            model_key=model_key,
            device_key=device_key,
            mode=RIFE_CUDA_COMPILE_MODE,
            regional=False,
            cache_root=self._compile_cache_root,
            torch_version=str(torch.__version__),
            triton_version=cap.triton_version,
            env=self._compile_env,
        )
        mode, _decision = should_compile_rife(
            self._expected_frames,
            cache_warm=cache_warm,
            env=self._compile_env,
            default_enabled=default_enabled,
        )
        if mode is None:
            return None

        dtype = torch.float16 if self.half else torch.float32
        scales = [level / scale for level in _SCALE_LIST]

        def _sample(mod):
            dummy0 = torch.zeros((1, 3, padded[0], padded[1]), device=self.device, dtype=dtype)
            dummy1 = torch.zeros((1, 3, padded[0], padded[1]), device=self.device, dtype=dtype)
            f0 = self.model.encode(dummy0) if reuse_features else None
            f1 = self.model.encode(dummy1) if reuse_features else None
            out = mod(dummy0, dummy1, 0.5, scales, f0, f1)
            if self.device.type == "cuda":
                torch.cuda.synchronize(self.device)
            return out

        outcome = safe_compile_module(
            self.model,
            _sample,
            model_key=model_key,
            device_key=device_key,
            cache_root=self._compile_cache_root,
            capability=cap,
            mode=mode,
            compile_fn=compile_fn,
            env=self._compile_env,
        )
        if outcome.compiled:
            self._compiled_model = outcome.module
            self._compiled_signature = (padded[0], padded[1], reuse_features, scale)
        else:
            self._compile_disabled = True
        return outcome

    def _move_to_cpu(self, height: int, width: int) -> None:
        """Run the rest of this job's interpolation on the CPU, in FP32, and say so."""
        previous = self.device
        self._compiled_model = None
        self._compiled_signature = None
        self._compile_disabled = True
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

    @torch.inference_mode()
    def _synthesize(
        self,
        first: np.ndarray,
        second: np.ndarray,
        timesteps: Sequence[float],
        cancel_event: threading.Event | None = None,
    ) -> list[np.ndarray]:
        height, width = first.shape[:2]
        scale = flow_scale_for(height, width)
        multiple = max(_MODULO, int(_MODULO / scale))
        padded = (math.ceil(height / multiple) * multiple, math.ceil(width / multiple) * multiple)
        img0, img1 = self._tensor(first, padded), self._tensor(second, padded)
        # For a single timestep (e.g. x2), let IFNet compute and release f0/f1 before the
        # final full-resolution warp instead of pinning 268 MB across the whole call at 4K.
        reuse_features = len(timesteps) > 1
        signature = (padded[0], padded[1], reuse_features, scale)
        if not self._compile_attempted and self._compiled_model is None:
            self.maybe_compile_for_shape(padded, reuse_features, scale)
        use_compiled = self._compiled_model is not None and signature == self._compiled_signature
        if (
            self._compiled_model is not None
            and not use_compiled
            and not self._shape_fallback_logged
        ):
            self._shape_fallback_logged = True
            logger.info(
                "RIFE input shape/mode %s differs from compiled static shape %s; "
                "falling back cleanly to eager for mismatched frames.",
                signature,
                self._compiled_signature,
            )
        f0 = self.model.encode(img0) if reuse_features else None
        f1 = self.model.encode(img1) if reuse_features else None
        scales = [level / scale for level in _SCALE_LIST]
        frames = []
        for idx, step in enumerate(timesteps):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if use_compiled:
                try:
                    merged = self._compiled_model(img0, img1, float(step), scales, f0, f1)
                except RuntimeError as error:
                    if is_device_out_of_memory(error):
                        raise
                    logger.warning(
                        "RIFE compiled execution failed (%s); falling back to eager.", error
                    )
                    self._compiled_model = None
                    self._compiled_signature = None
                    self._compile_disabled = True
                    use_compiled = False
                    merged = self.model(img0, img1, float(step), scales, f0, f1)
            else:
                merged = self.model(img0, img1, float(step), scales, f0, f1)
            if idx + 1 == len(timesteps):
                # Drop pair tensors before materialising the output frame on CPU.
                f0 = f1 = None
            pixels = merged.clamp_(0, 1).mul_(255).round_()[0, :, :height, :width].byte()
            del merged
            frames.append(np.ascontiguousarray(pixels.permute(1, 2, 0).cpu().numpy()))
            del pixels
        del img0, img1, f0, f1
        return frames


__all__ = [
    "RIFE_COMPILE_ENV",
    "RIFE_COMPILE_MIN_FRAMES_COLD",
    "RIFE_COMPILE_MIN_FRAMES_WARM",
    "RIFE_CUDA_COMPILE_DEFAULT",
    "RIFE_CUDA_COMPILE_MODE",
    "RifeSynthesizer",
    "flow_scale_for",
    "should_compile_rife",
    "torch_device_for",
]
