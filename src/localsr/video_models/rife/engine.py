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
from localsr.core.triton_runtime import log_cuda_path

from .ifnet import (
    RIFE_VECTORIZED_CUDA_DEFAULT,
    RIFE_VECTORIZED_ENV,
    RIFE_VECTORIZED_MPS_DEFAULT,
    IFNet,
    clear_grid_cache,
    compile_ifnet_regional,
    should_vectorize_rife,
)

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
    if kind == "mps":
        from localsr.core.edition import is_legacy_apple_silicon_macos

        if is_legacy_apple_silicon_macos():
            return torch.device("cpu")
    return torch.device(device_str)


def _load_state(path: Path) -> dict[str, torch.Tensor]:
    # PyTorch 2.2 requires a str filename when mmap=True (Path raises ValueError).
    file_path = os.fspath(path)
    use_mmap = os.environ.get("LOCALSR_MMAP_WEIGHTS", "1").strip() != "0"
    if use_mmap:
        try:
            state = torch.load(file_path, map_location="cpu", weights_only=True, mmap=True)
        except (OSError, RuntimeError, TypeError):
            state = torch.load(file_path, map_location="cpu", weights_only=True)
    else:
        state = torch.load(file_path, map_location="cpu", weights_only=True)
    if not isinstance(state, dict):
        raise ValueError("The RIFE checkpoint is not a state dict.")
    return {name.removeprefix("module."): value for name, value in state.items()}


def _empty_cache(device: torch.device) -> None:
    gc.collect()
    if device.type == "mps":
        from localsr.core.hardware import mps_usable

        if mps_usable():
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
        self._vectorized: bool | None = None
        self._vectorized_signature: tuple[str, int, int, torch.dtype] | None = None
        self._vectorized_oom_disabled = False
        self.device = torch_device_for(device_str)
        configure_rocm_env_for_device(
            self.device.type, getattr(self.device, "index", None), torch_module=torch, model="rife"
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
        self._checkpoint = Path(checkpoint)
        self._coreml_decisions: dict[tuple[tuple[int, int], int], bool] = {}
        self._mlx_model: Any = None
        self._mlx_dtype: Any = None
        self._mlx_cached_second: tuple[tuple[int, int], np.ndarray, Any, Any] | None = None
        if self.device.type == "mps":
            if os.environ.get("LOCALSR_RIFE_COREML", "0") == "1":
                self._coreml_runner = self._try_build_coreml(model, self._checkpoint)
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
    def _try_build_coreml(model: IFNet, checkpoint: Path) -> Any:
        try:
            from .coreml_rife import CoreMLRifeRunner, coreml_rife_enabled

            if not coreml_rife_enabled():
                return None
            return CoreMLRifeRunner(model, checkpoint)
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
            clear_grid_cache()
            if self._vectorized:
                self._vectorized = False
                self._vectorized_oom_disabled = True
                if hasattr(self.model, "vectorized"):
                    self.model.vectorized = False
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
        self._coreml_decisions.clear()
        if self._coreml_runner is not None:
            self._coreml_runner.clear()
        self._vectorized = None
        self._vectorized_signature = None
        self._vectorized_oom_disabled = False
        if self._compiled_model is None and not self._compile_disabled:
            self._compile_attempted = False

    def _select_vectorized(self, padded: tuple[int, int], dtype: torch.dtype) -> bool:
        """Choose vectorized vs per-plane execution once per job/shape from frame size & memory."""
        if self._vectorized_oom_disabled:
            self._vectorized = False
            if hasattr(self.model, "vectorized"):
                self.model.vectorized = False
            return False
        signature = (str(self.device), padded[0], padded[1], dtype)
        if self._vectorized is None or self._vectorized_signature != signature:
            enabled, reason = should_vectorize_rife(
                self.device,
                padded[0],
                padded[1],
                dtype=dtype,
                env=self._compile_env,
            )
            self._vectorized = enabled
            self._vectorized_signature = signature
            logger.debug(
                "RIFE execution path for %dx%d (%s, %s): %s (%s)",
                padded[1],
                padded[0],
                self.device,
                dtype,
                "vectorized" if enabled else "per-plane",
                reason,
            )
        if hasattr(self.model, "vectorized"):
            self.model.vectorized = self._vectorized
        return self._vectorized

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

        def log_path(mode: str | None, reason: str) -> None:
            if self.device.type == "cuda" and not torch.version.hip:
                log_cuda_path(logger, "RIFE CUDA compile: %s (%s)", mode or "eager", reason)

        pre_mode, pre_reason = should_compile_rife(
            self._expected_frames,
            cache_warm=True,
            env=self._compile_env,
            default_enabled=default_enabled,
        )
        if pre_mode is None:
            log_path(None, pre_reason)
            return None

        from localsr.core.triton_runtime import (
            inductor_cache_is_warm,
            safe_compile_module,
            torch_compile_supported_for_device,
        )

        supported, reason, cap = torch_compile_supported_for_device(
            self.device,
            env=self._compile_env,
            torch_module=torch,
            require_nvidia_cuda=True,
        )
        if not supported:
            log_path(None, reason)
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
        mode, decision = should_compile_rife(
            self._expected_frames,
            cache_warm=cache_warm,
            env=self._compile_env,
            default_enabled=default_enabled,
        )
        if mode is None:
            log_path(None, decision)
            return None

        dtype = torch.float16 if self.half else torch.float32
        scales = [level / scale for level in _SCALE_LIST]

        def _sample(mod):
            dummy0 = torch.zeros((1, 3, padded[0], padded[1]), device=self.device, dtype=dtype)
            dummy1 = torch.zeros((1, 3, padded[0], padded[1]), device=self.device, dtype=dtype)
            f0 = self.model.encode(dummy0) if reuse_features else None
            f1 = self.model.encode(dummy1) if reuse_features else None
            step_tensor = torch.tensor([[[[0.5]]]], device=self.device, dtype=dtype)
            out = mod(dummy0, dummy1, step_tensor, scales, f0, f1)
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
        log_path(
            mode if outcome.compiled else None, decision if outcome.compiled else outcome.reason
        )
        return outcome

    def _move_to_cpu(self, height: int, width: int) -> None:
        """Run the rest of this job's interpolation on the CPU, in FP32, and say so."""
        self._clear_pair_cache()
        clear_grid_cache()
        self._coreml_runner = None
        self._mlx_model = None
        self._mlx_dtype = None
        previous = self.device
        self._compiled_model = None
        self._compiled_signature = None
        self._compile_disabled = True
        self._vectorized = None
        self._vectorized_signature = None
        self._vectorized_oom_disabled = False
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
        if self.device.type == "mps":
            from .coreml_rife import auto_route_for_job, cold_compile_allowed

            height, width = first.shape[:2]
            scale = flow_scale_for(height, width)
            multiple = max(_MODULO, int(_MODULO / scale))
            padded = (
                math.ceil(height / multiple) * multiple,
                math.ceil(width / multiple) * multiple,
            )
            key = (padded, len(timesteps))
            if key not in self._coreml_decisions:
                self._coreml_decisions[key] = auto_route_for_job(
                    padded, self._expected_frames, len(timesteps), self._checkpoint
                )
            if self._coreml_decisions[key]:
                if self._coreml_runner is None:
                    self._coreml_runner = self._try_build_coreml(self.model, self._checkpoint)
                try:
                    if self._coreml_runner is not None:
                        scales = [level / scale for level in _SCALE_LIST]
                        return self._coreml_runner.synthesize_pair(
                            first,
                            second,
                            padded,
                            scales,
                            timesteps,
                            cancel_event,
                            allow_compile=cold_compile_allowed(padded, self._expected_frames),
                        )
                except InterruptedError:
                    raise
                except Exception as exc:
                    logger.warning("RIFE Core ML execution fell back: %s", exc)
                    self._coreml_runner.clear()
                    self._coreml_runner = None
                self._coreml_decisions[key] = False
                if self._mlx_model is None and os.environ.get("LOCALSR_RIFE_MLX", "1") != "0":
                    self._mlx_model, self._mlx_dtype = self._try_build_mlx(self.model)
        if self._mlx_model is not None and os.environ.get("LOCALSR_RIFE_MLX", "1") != "0":
            return self._synthesize_mlx(first, second, timesteps, cancel_event)
        if next(self.model.parameters()).device != self.device:
            self.model = self.model.to(self.device, torch.float16 if self.half else torch.float32)
        height, width = first.shape[:2]
        scale = flow_scale_for(height, width)
        multiple = max(_MODULO, int(_MODULO / scale))
        padded = (math.ceil(height / multiple) * multiple, math.ceil(width / multiple) * multiple)
        compute_dtype = torch.float16 if self.half else torch.float32
        self._select_vectorized(padded, compute_dtype)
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
        step_tensors = (
            torch.tensor([float(s) for s in timesteps], dtype=img0.dtype, device=self.device).view(
                -1, 1, 1, 1, 1
            )
            if timesteps
            else None
        )
        for idx, _step in enumerate(timesteps):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            assert step_tensors is not None
            step_tensor = step_tensors[idx]
            if use_compiled:
                try:
                    merged = self._compiled_model(img0, img1, step_tensor, scales, f0, f1)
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
                    merged = self.model(img0, img1, step_tensor, scales, f0, f1)
            else:
                merged = self.model(img0, img1, step_tensor, scales, f0, f1)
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


__all__ = [
    "RIFE_COMPILE_ENV",
    "RIFE_COMPILE_MIN_FRAMES_COLD",
    "RIFE_COMPILE_MIN_FRAMES_WARM",
    "RIFE_CUDA_COMPILE_DEFAULT",
    "RIFE_CUDA_COMPILE_MODE",
    "RIFE_VECTORIZED_CUDA_DEFAULT",
    "RIFE_VECTORIZED_ENV",
    "RIFE_VECTORIZED_MPS_DEFAULT",
    "RifeSynthesizer",
    "compile_ifnet_regional",
    "flow_scale_for",
    "should_compile_rife",
    "should_vectorize_rife",
    "torch_device_for",
]
