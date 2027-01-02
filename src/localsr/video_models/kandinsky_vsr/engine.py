"""Run Kandinsky VSR 2.0 on bounded groups of overlapping 1 + 4k frame windows.

Select a plan from measured free memory at load time and check it again for each chunk.
The worker holds shared frames until the engine can blend them. It preserves the source
rate and timing. Size selects the model scale and the final resize dimensions.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import numpy as np
import torch
from PIL import Image

from localsr.core.memory_errors import is_out_of_memory
from localsr.core.rocm_env import is_rocm_gfx906
from localsr.core.video_engines import TemporalEngineUnavailable
from localsr.video_models.flashvsr.engine import _to_output

from .pipeline import (
    KVSRCancelled,
    KVSRModels,
    _available_host_ram_bytes,
    load_gguf_transformer,
    load_vae,
    output_geometry,
    plan_tile_grid,
    release_cached,
    run_windows,
    seeded_noise,
    use_sdpa_attention,
)
from .plans import (
    LADDERS,
    MAC_HOST_BYTES,
    MAC_MAX_WINDOW,
    MAC_WORKER_BASE_BYTES,
    TRANSFORMER_BYTES,
    UPSCALER_BYTES,
    KVSRPlan,
    choose_plan,
    host_refusal,
    mac_budget_bytes,
    mac_metal_cap_bytes,
    next_smaller_plan,
    oom_exhausted,
    plan_host_need_bytes,
    plan_need_bytes,
    refusal,
    smallest_host_plan,
)
from .windows import crossfade_context, plan_windows

logger = logging.getLogger(__name__)

DEFAULT_MODEL_ID = "kandinsky_vsr_2_q8"
ROLES = ("transformer", "vae", "latent_upscaler")
MAC_SCALE_ERROR = "Native 4x Kandinsky VSR 2.0 is unavailable on Apple GPUs. Choose a smaller output size or another video model."
MAC_WINDOW_ERROR = f"Kandinsky VSR 2.0 on Apple GPUs uses windows of at most {MAC_MAX_WINDOW} frames to fit the memory budget."


def resolution_scale_for(in_width: int, in_height: int, out_width: int, out_height: int) -> float:
    """The model scale for an output size: the smallest of 2, 2.25 and 4 that reaches it
    (beyond 4x the 4x result is enlarged)."""
    ratio = max(out_width / in_width, out_height / in_height)
    if ratio <= 2.0:
        return 2
    if ratio <= 2.25:
        return 2.25
    return 4


def output_size(in_width: int, in_height: int, resolution: int) -> tuple[int, int]:
    """Output size for a requested shorter edge, in the source's proportions with even
    sides, as every temporal engine reports it; 0 means the model's 2x."""
    shorter = min(in_width, in_height)
    if resolution <= 0:
        resolution = shorter * 2
    ratio = resolution / shorter
    return max(2, int(in_width * ratio) // 2 * 2), max(2, int(in_height * ratio) // 2 * 2)


def resolve_device(device: str) -> torch.device:
    """The torch device for the job's device id, or a refusal fit for the status bar."""
    from localsr.core.edition import (
        LEGACY_APPLE_SILICON_MACOS_REASON,
        is_legacy_apple_silicon_macos,
    )
    from localsr.core.hardware import mps_usable

    kind = str(device).split(":", 1)[0]
    if kind == "auto":
        if mps_usable():
            return torch.device("mps")
        if torch.cuda.is_available():
            return torch.device("cuda")
        if is_legacy_apple_silicon_macos():
            raise TemporalEngineUnavailable(LEGACY_APPLE_SILICON_MACOS_REASON)
        kind = "cpu"
    if kind == "mps":
        if is_legacy_apple_silicon_macos():
            raise TemporalEngineUnavailable(LEGACY_APPLE_SILICON_MACOS_REASON)
        if not mps_usable():
            raise TemporalEngineUnavailable("This Mac's GPU is not available to PyTorch.")
        return torch.device("mps")
    if kind == "cuda":
        if not torch.cuda.is_available():
            raise TemporalEngineUnavailable("No NVIDIA CUDA or AMD ROCm GPU is available.")
        return torch.device(device)
    if kind == "cpu":
        raise TemporalEngineUnavailable(
            "Kandinsky VSR 2.0 runs on Apple, NVIDIA and AMD graphics, not on the CPU. "
            "Choose a graphics device or a frame-by-frame model."
        )
    raise TemporalEngineUnavailable(
        "Kandinsky VSR 2.0 cannot run on this device. Choose an Apple, NVIDIA CUDA or AMD "
        "ROCm device, or a frame-by-frame model."
    )


KANDINSKY_VSR_CUDA_DTYPE_ENV = "LOCALSR_KANDINSKY_VSR_CUDA_DTYPE"


def compute_dtype(
    device: torch.device,
    precision: str,
    *,
    env: Mapping[str, str] | None = None,
    torch_module: Any = None,
) -> torch.dtype:
    """Native BF16 where the device has it, else FP16 (verified 44.93 dB on L4 and finite on T4)."""
    if precision == "fp16":
        return torch.float16
    if precision == "fp32":
        return torch.float32
    if device.type == "cuda":
        from localsr.core.cuda_precision import choose_cuda_bf16_dtype

        return choose_cuda_bf16_dtype(
            device,
            fp16_safe=True,
            env_var=KANDINSKY_VSR_CUDA_DTYPE_ENV,
            env=env,
            torch_module=torch_module,
        )
    if device.type == "mps" and not torch.backends.mps.is_macos_or_newer(14, 0):
        return torch.float16
    return torch.bfloat16


def bundle_paths(bundle_dir: Path, model_id: str) -> dict[str, Path]:
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID

    model = VIDEO_CATALOG_BY_ID[model_id or DEFAULT_MODEL_ID]
    paths = {file.role: bundle_dir / file.filename for file in model.files}
    for role in ROLES:
        path = paths.get(role)
        if path is None or not path.is_file():
            name = path.name if path is not None else role
            raise FileNotFoundError(
                f"The Kandinsky VSR 2.0 file {name} is missing. Download the model again."
            )
    return paths


def free_memory(device: torch.device) -> tuple[int, str]:
    """The memory a plan may use. CUDA and ROCm: the GPU's free memory. Apple GPUs: the
    smaller of what Metal's working set has left and the RAM the Mac has available, since
    the GPU's memory is the Mac's memory and other programs hold part of it."""
    from localsr.core.kandinsky_sr import memory_reading

    free, where = memory_reading(str(device))
    if free is None:
        raise TemporalEngineUnavailable(f"Kandinsky VSR 2.0 cannot plan its memory: {where}.")
    if device.type == "mps":
        import psutil

        available = int(psutil.virtual_memory().available)
        if available < free:
            free, where = available, f"{available / 2**30:.1f} GB of RAM available"
    return free, where


def host_free_memory() -> int:
    """Available system RAM on discrete-GPU hosts (respecting any Linux cgroup limit)."""
    return _available_host_ram_bytes()


def device_bytes(models: KVSRModels) -> int:
    """Bytes of the loaded models' tensors on their device (a staged plan holds none
    between calls)."""
    held: dict[int, int] = {}
    modules = (models.transformer, models.vae, *models.upscalers.values())
    for module in (module for module in modules if module is not None):
        for tensor in (*module.parameters(), *module.buffers()):
            if tensor.device.type == models.device.type:
                held[id(tensor)] = tensor.numel() * tensor.element_size()
    return sum(held.values())


class KandinskyVSREngine:
    """One job's Kandinsky VSR 2.0: the bundle (loaded, or read stage by stage), its memory
    plan and the last frames of the previous chunk (for the blended seam)."""

    # The worker holds back each chunk's last frames until the next chunk blends them.
    blends_context = True

    def __init__(
        self,
        bundle_dir: str,
        device: str = "mps",
        precision: str = "bf16",
        *,
        model_id: str = DEFAULT_MODEL_ID,
        files: dict[str, Path] | None = None,
        plan: KVSRPlan | None = None,
        model_scale: float = 2,
        free_bytes: int | None = None,
        host_free_bytes: int | None = None,
        cancel_event: threading.Event | None = None,
        log_callback: Callable[[str], None] | None = None,
    ) -> None:
        self.device = resolve_device(device)
        self.dtype = compute_dtype(self.device, precision)
        self.kind = "mps" if self.device.type == "mps" else "cuda"
        self._native_conv3d_decode = is_rocm_gfx906(
            self.device.type, self.device.index, torch_module=torch
        )
        self._element_bytes = self.dtype.itemsize
        if self.kind == "mps" and model_scale == 4:
            raise TemporalEngineUnavailable(MAC_SCALE_ERROR)
        self.paths = files or bundle_paths(Path(bundle_dir), model_id)
        # A fixed reading (tests, benchmarks) stands for the memory a plan may use;
        # otherwise every admission measures it.
        self._free_bytes = free_bytes
        self._host_free_bytes = host_free_bytes
        self._cancel_event = cancel_event
        self.log_callback = log_callback
        self.step_downs: list[dict[str, object]] = []
        self._previous_cap: float | None = None
        self.models = None
        free, where = self._free()
        host_free = self._host_free()
        mac_budget = mac_budget_bytes() if self.kind == "mps" else None
        plan_opts = {
            "native_conv3d_decode": self._native_conv3d_decode,
            "element_bytes": self._element_bytes,
        }
        if plan is None:
            plan, need = choose_plan(
                free,
                self.kind,
                model_scale,
                host_free_bytes=host_free,
                mac_budget=mac_budget,
                **plan_opts,
            )
            if plan is None:
                if host_free is not None and self.kind != "mps":
                    host_fit = smallest_host_plan(free, self.kind, model_scale, **plan_opts)
                    if host_fit is not None:
                        raise TemporalEngineUnavailable(
                            host_refusal(host_free, host_fit[1], model_scale, plan=host_fit[0])
                        )
                raise TemporalEngineUnavailable(
                    refusal(
                        free,
                        need,
                        self.kind,
                        where,
                        model_scale,
                        mac_budget=mac_budget,
                        **plan_opts,
                    )
                )
        elif (need := plan_need_bytes(plan, self.kind, model_scale, **plan_opts)) > free:
            raise TemporalEngineUnavailable(
                refusal(
                    free,
                    need,
                    self.kind,
                    where,
                    model_scale,
                    plan=plan,
                    mac_budget=mac_budget,
                    **plan_opts,
                )
            )
        elif (
            host_free is not None
            and self.kind != "mps"
            and (host_need := plan_host_need_bytes(plan, self.kind, model_scale)) > host_free
        ):
            raise TemporalEngineUnavailable(
                host_refusal(host_free, host_need, model_scale, plan=plan)
            )
        if self.kind == "mps":
            if plan.window > MAC_MAX_WINDOW:
                raise TemporalEngineUnavailable(MAC_WINDOW_ERROR)
            if not plan.staged or (mac_budget is not None and need > mac_budget):
                raise TemporalEngineUnavailable(
                    "This Kandinsky VSR memory plan exceeds the Apple GPU budget."
                )
        self._tail: list[np.ndarray] = []
        self.temporary_directory: str | os.PathLike | None = None
        self._attach(self._load(plan), plan)

    @classmethod
    def from_models(cls, models: KVSRModels, plan: KVSRPlan) -> KandinskyVSREngine:
        """An engine around models that are already loaded (benchmarks and tests)."""
        engine = cls.__new__(cls)
        engine.device, engine.dtype = models.device, models.dtype
        engine.kind = "mps" if models.device.type == "mps" else "cuda"
        engine._native_conv3d_decode = is_rocm_gfx906(
            models.device.type, models.device.index, torch_module=torch
        )
        engine._element_bytes = models.dtype.itemsize
        engine.paths = None
        engine._free_bytes = None
        engine._host_free_bytes = None
        engine._cancel_event = models.cancel_event
        engine.log_callback = None
        engine.step_downs = []
        engine._previous_cap = None
        engine._tail = []
        engine.temporary_directory = None
        engine._attach(models, plan)
        return engine

    def _free(self) -> tuple[int, str]:
        if self._free_bytes is not None:
            return self._free_bytes, "as given"
        return free_memory(self.device)

    def _host_free(self) -> int | None:
        if self.kind == "mps":
            return None
        if self._host_free_bytes is not None:
            return self._host_free_bytes
        return host_free_memory()

    def _load(self, plan: KVSRPlan) -> KVSRModels:
        """The bundle for ``plan``: nothing read yet for a staged plan, else the transformer
        and the KVAE on the device (or in host memory for an offload plan)."""
        paths = self.paths
        files = {
            "upscaler_path": paths["latent_upscaler"],
            "transformer_path": paths["transformer"],
            "vae_path": paths["vae"],
        }
        if plan.staged:
            # Streamed plans read weights through memory-mapped views and release each stage
            # immediately to keep host RAM bounded on 16 GB PCs.
            return KVSRModels(
                transformer=None, vae=None, device=self.device, dtype=self.dtype,
                cancel_event=self._cancel_event, staged=True,
                host_cache=(self.device.type == "cuda" and not plan.stream_blocks), **files,
            )  # fmt: skip
        host = torch.device("cpu") if plan.offload else self.device
        transformer = load_gguf_transformer(
            paths["transformer"], host, self.dtype, cancel_event=self._cancel_event
        )
        vae = load_vae(paths["vae"], host, self.dtype, cancel_event=self._cancel_event)
        return KVSRModels(
            transformer=transformer, vae=vae, device=self.device, dtype=self.dtype,
            cancel_event=self._cancel_event, **files,
        )  # fmt: skip

    def _attach(self, models: KVSRModels, plan: KVSRPlan) -> None:
        models.offload = plan.offload
        models.vae_segment = plan.vae_segment
        models.attention_chunk = plan.attention_chunk
        models.decode_tile = plan.decode_piece
        models.stream_blocks = plan.stream_blocks
        models.stream_upscaler = plan.stream_upscaler
        models.host_decode_cache = plan.host_decode_cache
        models.tiled_encode = plan.tiled_encode
        if models.transformer is not None:
            use_sdpa_attention(models.transformer, plan.attention_chunk)
        if plan.stream_blocks and plan != getattr(self, "plan", None):
            logger.info("Kandinsky VSR 2.0 uses %s.", plan.describe())
        self.models = models
        self.plan = plan
        self.temporal_window = plan.window
        self.max_temporal_window = plan.chunk_frames
        self.max_temporal_overlap = max(getattr(self, "max_temporal_overlap", 0), plan.overlap)

    def _cap_mps(self, free: int, host_extra: int) -> None:
        """Bound Metal's allocations independently of the plan's host buffers."""
        if self.device.type != "mps":
            return
        import psutil

        from localsr.worker.edit_guard import process_memory

        if self._previous_cap is None:
            self._previous_cap = float(os.environ.get("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "1.7"))
        mac_budget = mac_budget_bytes()
        metal_cap = mac_metal_cap_bytes(mac_budget)
        driver_bytes = int(torch.mps.driver_allocated_memory())
        other_bytes = max(0, process_memory(psutil.Process()) - driver_bytes)
        excess_other = max(0, other_bytes - MAC_WORKER_BASE_BYTES)
        limit = min(
            metal_cap,
            driver_bytes + free - MAC_HOST_BYTES,
            mac_budget - MAC_HOST_BYTES - host_extra - excess_other,
        )
        # Both Apple scale routes use the x2 latent bank beside the transformer.
        if limit < TRANSFORMER_BYTES + UPSCALER_BYTES[2]:
            raise TemporalEngineUnavailable(
                "Kandinsky VSR 2.0 has too little memory for its Apple GPU plan. "
                "Close other programs or choose a smaller output size."
            )
        recommended = max(1, int(torch.mps.recommended_max_memory()))
        torch.mps.set_per_process_memory_fraction(min(2.0, limit / recommended))

    def _admit(
        self,
        scale: float,
        host_extra: int | Callable[[KVSRPlan], int] = 0,
        encode_extra: int = 0,
    ) -> None:
        """Before each call: measure the free memory again and keep the plan only if its
        need for ``scale`` fits; otherwise step down the ladder (reloading the bundle when
        where the weights wait changes), or refuse. No plan runs above what is free. Models
        handed in from outside (``from_models``) were sized by their caller."""
        if self.kind == "mps" and scale == 4:
            raise TemporalEngineUnavailable(MAC_SCALE_ERROR)
        if self.kind == "mps" and self.plan.window > MAC_MAX_WINDOW:
            raise TemporalEngineUnavailable(MAC_WINDOW_ERROR)
        if self.paths is None:
            return
        free, where = self._free()
        host_free = self._host_free()
        # The bundle's own tensors on the device are what the plan decides about.
        available = free if self._free_bytes is not None else free + device_bytes(self.models)
        host_extra_for_plan = host_extra if callable(host_extra) else lambda _plan: host_extra
        current_extra = 0
        mac_budget = mac_budget_bytes() if self.kind == "mps" else None
        if self.kind == "mps" and mac_budget is not None:
            available = min(available, mac_budget)
            current_extra = host_extra_for_plan(self.plan)
        plan_opts = {
            "native_conv3d_decode": self._native_conv3d_decode,
            "element_bytes": self._element_bytes,
        }
        current_need = plan_need_bytes(
            self.plan, self.kind, scale, encode_extra=encode_extra, **plan_opts
        )
        current_host_need = plan_host_need_bytes(self.plan, self.kind, scale)
        if current_need + current_extra <= available and (
            host_free is None or self.kind == "mps" or current_host_need <= host_free
        ):
            self._cap_mps(available - current_extra, current_extra)
            return
        ladder = LADDERS[self.kind]
        names = [step.name for step in ladder]
        below = ladder[names.index(self.plan.name) :] if self.plan.name in names else ladder
        if encode_extra and not self.plan.staged:
            below = tuple(plan for plan in below if plan.staged)
        plan, need = choose_plan(
            available,
            self.kind,
            scale,
            below,
            encode_extra=encode_extra,
            host_extra=host_extra_for_plan,
            host_free_bytes=host_free,
            mac_budget=mac_budget,
            **plan_opts,
        )
        if plan is None:
            if host_free is not None and self.kind != "mps":
                host_fit = smallest_host_plan(
                    available, self.kind, scale, below, encode_extra=encode_extra, **plan_opts
                )
                if host_fit is not None:
                    raise TemporalEngineUnavailable(
                        host_refusal(host_free, host_fit[1], scale, plan=host_fit[0])
                    )
            raise TemporalEngineUnavailable(
                refusal(
                    available, need, self.kind, where, scale, mac_budget=mac_budget, **plan_opts
                )
            )
        models = self.models
        if (plan.staged, plan.offload, plan.stream_blocks) != (
            self.plan.staged,
            self.plan.offload,
            self.plan.stream_blocks,
        ):
            models.release()
            models = self._load(plan)
        self._attach(models, plan)
        selected_extra = host_extra_for_plan(plan) if self.kind == "mps" else 0
        self._cap_mps(available - selected_extra, selected_extra)

    @staticmethod
    def prepare_frame(frame: np.ndarray, resolution: int) -> np.ndarray:
        """An output smaller than the source runs from frames shrunk to half that size."""
        height, width = frame.shape[:2]
        shorter = min(height, width)
        if resolution <= 0 or shorter <= resolution:
            return frame
        ratio = (resolution / 2) / shorter
        size = (max(2, int(width * ratio) // 2 * 2), max(2, int(height * ratio) // 2 * 2))
        return np.array(Image.fromarray(frame).resize(size, Image.Resampling.LANCZOS))

    def step_down_note(self) -> str:
        """Report memory-plan changes and the use of streamed spatial pieces."""
        if self.step_downs:
            chain = [str(self.step_downs[0]["from_plan"])]
            chain.extend(str(entry["to_plan"]) for entry in self.step_downs)
            message = (
                f"Kandinsky VSR 2.0 stepped down its memory plan ({' -> '.join(chain)}) "
                "to fit available graphics memory."
            )
        elif self.plan.stream_blocks:
            message = f"Kandinsky VSR 2.0 used the {self.plan.name} memory plan."
        else:
            return ""
        if self.plan.stream_blocks and self.plan.decode_tile:
            message += " Blending smaller decoder pieces can change detail near their boundaries."
        return message

    def _step_down(self, scale: float, *, frame_start: int, error: BaseException) -> bool:
        """Free cached device memory and move to the next smaller plan after an OOM."""
        release_cached(self.device)
        next_plan = next_smaller_plan(
            self.plan,
            self.kind,
            scale,
            allow_storage_change=self.paths is not None,
            ladder=LADDERS[self.kind],
            host_free_bytes=self._host_free(),
            native_conv3d_decode=self._native_conv3d_decode,
            element_bytes=self._element_bytes,
        )
        if next_plan is None:
            return False
        previous = self.plan
        models = self.models
        if (next_plan.staged, next_plan.offload, next_plan.stream_blocks) != (
            previous.staged,
            previous.offload,
            previous.stream_blocks,
        ):
            models.release()
            models = self._load(next_plan)
        self._attach(models, next_plan)
        self.step_downs.append(
            {
                "from_plan": previous.name,
                "to_plan": next_plan.name,
                "from_decode_tile": previous.decode_piece,
                "to_decode_tile": next_plan.decode_piece,
                "frame_start": frame_start,
                "reason": "out_of_memory",
            }
        )
        message = (
            f"Kandinsky VSR 2.0 ran out of graphics memory on plan {previous.name}; "
            f"stepping down to {next_plan.name} and retrying from frame {frame_start}."
        )
        logger.warning("%s (%s)", message, error)
        if self.log_callback is not None:
            self.log_callback(message)
        return True

    def close(self) -> None:
        models = getattr(self, "models", None)
        if models is not None:
            models.release()
            self.models = None
        self._tail.clear()
        if self._previous_cap is not None and self.device.type == "mps":
            torch.mps.set_per_process_memory_fraction(self._previous_cap)
            self._previous_cap = None

    def process_frames(
        self,
        frames: list[np.ndarray],
        *,
        resolution: int = 0,
        batch_size: int = 0,
        temporal_overlap: int = 0,
        seed: int = 42,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
        tile_callback: Callable[..., None] | None = None,
        temporary_directory: str | os.PathLike | None = None,
    ) -> list[np.ndarray]:
        """Upscale RGB uint8 frames to ``resolution`` (shorter edge); one output per frame."""
        del batch_size, temporary_directory
        if self.models is None:
            raise RuntimeError("The Kandinsky VSR engine has been released.")
        owner = threading.get_ident()

        def check(_module=None, _inputs=None) -> None:
            if (
                cancel_event is not None
                and cancel_event.is_set()
                and threading.get_ident() == owner
            ):
                raise KVSRCancelled("Video cancelled")

        check()
        if not frames:
            return []
        self.models.cancel_event = cancel_event
        hook = (
            torch.nn.modules.module.register_module_forward_pre_hook(check)
            if cancel_event is not None
            else nullcontext()
        )
        with hook:
            return self._process(
                frames, resolution, seed, temporal_overlap, check, progress_callback, tile_callback
            )

    def _process(
        self, frames, resolution, seed, context_frames, check, progress_callback, tile_callback
    ):
        in_height, in_width = frames[0].shape[:2]
        final_width, final_height = output_size(in_width, in_height, resolution)
        scale = resolution_scale_for(in_width, in_height, final_width, final_height)
        model_in_h, model_in_w, model_height, model_width = output_geometry(
            in_height, in_width, scale
        )
        grid = plan_tile_grid(
            model_in_h, model_in_w, 4 if scale == 4 else 2, self.models.tile_sizes
        )
        # The caller retains RGB outputs. The largest transient host buffers are the
        # prepared float32 clips, the decoder row band and its blend workspace.
        count = len(frames)

        def host_extra(plan: KVSRPlan) -> int:
            prepared_pixels = min(
                count + plan.overlap * plan.chunk_windows,
                plan.window * plan.chunk_windows,
            )
            host_bytes = (
                12 * prepared_pixels * grid.padded_height * grid.padded_width
                + 36 * min(count, plan.window) * grid.base_height * grid.padded_width * grid.scale
                + 3 * count * (final_width * final_height + in_width * in_height)
            )
            return max(0, host_bytes - MAC_HOST_BYTES)

        extra_pixels = grid.padded_height * grid.padded_width - grid.tile_height * grid.tile_width
        encode_extra = max(0, extra_pixels) * min(self.plan.vae_segment + 1, count) * 768
        self._admit(scale, host_extra, encode_extra)
        ratio_x, ratio_y = final_width / model_width, final_height / model_height

        def report(stage: str, done: int, total: int) -> None:
            check()
            if progress_callback is not None:
                progress_callback(stage, done, total)

        def tile(stage, phase, done, total, x, y, width, height) -> None:
            if tile_callback is None:
                return
            left, top = round(x * ratio_x), round(y * ratio_y)
            right, bottom = round((x + width) * ratio_x), round((y + height) * ratio_y)
            tile_callback(
                stage, phase, done, total, left, top, right - left, bottom - top,
                final_width, final_height,
            )  # fmt: skip

        report("preparing_clip", 0, 0)
        outputs: list[np.ndarray] = []
        pending_tail: list[np.ndarray] = []
        pos = 0
        total_frames = len(frames)

        while pos < total_frames:
            if len(pending_tail) > self.plan.overlap:
                extra = len(pending_tail) - self.plan.overlap
                outputs.extend(pending_tail[:extra])
                pending_tail = pending_tail[extra:]
                pos += extra
                if pos >= total_frames:
                    break
            if pos + len(pending_tail) >= total_frames:
                outputs.extend(pending_tail[: total_frames - pos])
                pending_tail = []
                pos = total_frames
                break

            rel_windows = plan_windows(total_frames - pos, self.plan.window, self.plan.overlap)
            batch = rel_windows[: self.plan.chunk_windows]
            batch_base = pos
            plan_overlap = self.plan.overlap

            def consume(
                index: int,
                result: np.ndarray,
                *,
                _batch=batch,
                _base=batch_base,
                _overlap=plan_overlap,
            ) -> None:
                nonlocal pos, pending_tail
                window = _batch[index]
                converted = [_to_output(f, final_width, final_height) for f in result]
                if pending_tail:
                    shared = len(pending_tail)
                    converted[:shared] = crossfade_context(pending_tail, converted[:shared])
                abs_stop = _base + window.stop
                if abs_stop >= total_frames:
                    outputs.extend(converted)
                    pending_tail = []
                    pos = total_frames
                else:
                    ov = min(_overlap, len(converted))
                    outputs.extend(converted[: len(converted) - ov])
                    pending_tail = converted[len(converted) - ov :]
                    pos = abs_stop - ov

            try:
                run_windows(
                    self.models,
                    [np.stack(frames[batch_base + w.start : batch_base + w.stop]) for w in batch],
                    scale,
                    padded_frames=[w.padded for w in batch],
                    noises=[seeded_noise(seed, batch_base + w.start) for w in batch],
                    report=report,
                    tile_report=tile,
                    check=check,
                    consume=consume,
                )
            except (RuntimeError, MemoryError) as error:
                if not is_out_of_memory(error):
                    raise
                # Failed operators otherwise leave tensors in the traceback during the retry.
                error = error.with_traceback(None)
                if not self._step_down(scale, frame_start=pos, error=error):
                    raise TemporalEngineUnavailable(oom_exhausted(self.plan, self.kind)) from error
        if context_frames:
            outputs[:context_frames] = crossfade_context(
                self._tail[-context_frames:], outputs[:context_frames]
            )
        keep = min(self.max_temporal_overlap, len(frames))
        self._tail = outputs[len(outputs) - keep :]
        report("finishing", 1, 1)
        return outputs
