"""LocalSR adapter around the vendored SeedVR2 one-step diffusion upscaler.

Drives the upstream 4-phase pipeline (encode → upscale → decode →
postprocess) exactly the way its reference CLI does, with three LocalSR
specifics: cancellation is injected through the pipeline's interrupt hook,
frames arrive and leave as uint8 numpy arrays, and the model context is
built once and reused across streamed chunks of one job.
"""

from __future__ import annotations

import gc
import os
import threading
from collections.abc import Callable
from contextlib import contextmanager
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
from localsr.core.video_memory import (
    GIB,
    preview_video_bundle,
    read_memory,
    seed_memory_plan,
    seed_mps_peak_estimate,
)

# The vendored optimisation module prints a status report to stdout when it is
# first imported, unless this flag is set. The worker's stdout carries protocol
# JSON lines only, so set it before the first vendored import.
os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")

from .vendor.utils.debug import Debug  # noqa: E402


def _generation_utils():
    # Keep configuration/frame preparation available without importing the
    # optional diffusion runtime. DirectML's Torch 2.4 cannot import Diffusers
    # 0.38's custom operators; it still supports the image/video frame engine.
    from localsr.core.video_engines import TemporalEngineUnavailable, seedvr2_runtime_issue

    if issue := seedvr2_runtime_issue():
        raise TemporalEngineUnavailable(issue)
    from .vendor.core import generation_utils

    return generation_utils


def setup_generation_context(*args, **kwargs):
    return _generation_utils().setup_generation_context(*args, **kwargs)


def prepare_runner(*args, **kwargs):
    return _generation_utils().prepare_runner(*args, **kwargs)


def load_text_embeddings(*args, **kwargs):
    return _generation_utils().load_text_embeddings(*args, **kwargs)


def compute_generation_info(*args, **kwargs):
    return _generation_utils().compute_generation_info(*args, **kwargs)


def encode_all_batches(*args, **kwargs):
    from .vendor.core.generation_phases import encode_all_batches as run

    return run(*args, **kwargs)


def upscale_all_batches(*args, **kwargs):
    from .vendor.core.generation_phases import upscale_all_batches as run

    return run(*args, **kwargs)


def decode_all_batches(*args, **kwargs):
    from .vendor.core.generation_phases import decode_all_batches as run

    return run(*args, **kwargs)


def postprocess_all_batches(*args, **kwargs):
    from .vendor.core.generation_phases import postprocess_all_batches as run

    return run(*args, **kwargs)


# The vendored tree computes its "repo root" three directory levels above
# vendor/utils/constants.py, which is this package directory: configs_3b/,
# configs_7b/, and the text embeddings live here, beside vendor/.
PACKAGE_DIR = str(Path(__file__).parent)
VAE_FILENAME = "ema_vae_fp16.safetensors"
# Preference order among DiT weights that may be present in a bundle.
DIT_PREFERENCE = (
    "seedvr2_ema_3b_fp16.safetensors",
    "seedvr2_ema_3b_fp8_e4m3fn.safetensors",
)


class SeedVR2CancelledError(InterruptedError):
    pass


_TRANSIENT_CTX_KEYS = (
    "video_transform",
    "true_target_dims",
    "all_latents",
    "all_upscaled_latents",
    "all_ori_lengths",
    "all_alpha_channels",
    "all_input_rgb",
    "decode_batch_info",
    "total_padding_removed",
    "batch_metadata",
    "input_images",
    "total_frames",
    "is_rgba",
    "actual_temporal_overlap",
)


def _clear_transient_ctx(ctx: dict | None) -> None:
    if not isinstance(ctx, dict):
        return
    transform = ctx.pop("video_transform", None)
    if transform is not None and hasattr(transform, "transforms"):
        for step in transform.transforms:
            for attr in ("cache", "_cache"):
                if hasattr(step, attr):
                    setattr(step, attr, None)
            if hasattr(step, "__dict__"):
                step.__dict__.clear()
    for key in _TRANSIENT_CTX_KEYS:
        value = ctx.pop(key, None)
        if isinstance(value, list):
            value.clear()
    ctx["final_video"] = None
    ctx["interrupt_fn"] = None


def _select_dit(bundle_dir: Path) -> str:
    for filename in DIT_PREFERENCE:
        if (bundle_dir / filename).is_file():
            return filename
    # Other checkpoints the vendored loader reads: quantised GGUF files and the
    # community 1.4B distillation (its file name selects configs_1_4b).
    for pattern in ("seedvr2_*.safetensors", "seedvr2_*.gguf"):
        for candidate in sorted(bundle_dir.glob(pattern)):
            return candidate.name
    raise FileNotFoundError(
        f"No SeedVR2 DiT checkpoint found in {bundle_dir}. Download the model bundle first."
    )


def _should_use_mlx_dit(
    device: str, checkpoint_path: Path | None, output_size: tuple[int, int] = (1280, 720)
) -> bool:
    if device != "mps":
        return False
    try:
        from .mlx_dit import should_use_mlx_dit
    except ImportError:
        return False
    return should_use_mlx_dit(device, checkpoint_path, output_size)


def _mlx_vae_hardware_supported() -> bool:
    try:
        import mlx.core as mx
        import psutil
    except ImportError:
        return False
    return mx.metal.is_available() and psutil.virtual_memory().total >= 16 * 2**30


def _should_use_mlx_vae(device: str, model_id: str) -> bool:
    if (
        os.getenv("LOCALSR_DISABLE_SEEDVR2_MLX_VAE") == "1"
        or os.getenv("LOCALSR_ENABLE_SEEDVR2_MLX_VAE") == "0"
    ):
        return False
    if device != "mps" or model_id != "seedvr2_3b_q4":
        return False
    return _mlx_vae_hardware_supported()


class SeedVR2Engine:
    """One job's worth of SeedVR2 state: context, runner, text embeddings."""

    def __init__(
        self,
        bundle_dir: str,
        device: str,
        precision: str,
        *,
        debug: bool = False,
        low_memory: bool = True,
        model_id: str = "",
        output_size: tuple[int, int] | None = None,
        total_frames: int = 0,
    ) -> None:
        del precision  # SeedVR2 selects a safe compute dtype for its device.
        self.bundle_dir = Path(bundle_dir)
        self.device = "mps" if device.startswith("mps") else device
        if self.device == "cpu":
            raise ValueError(
                "SeedVR2 cannot run on the CPU. Choose an Apple, NVIDIA CUDA or AMD ROCm GPU; "
                "Per frame works on this computer."
            )
        self.debug = Debug(enabled=debug)
        if model_id:
            model = VIDEO_CATALOG_BY_ID[model_id]
            if self.device in model.unsupported_backends:
                raise ValueError(
                    "SeedVR2 FP8 needs an NVIDIA CUDA or AMD ROCm GPU and cannot run on an Apple GPU. "
                    "Choose SeedVR2 3B Q4, SeedVR2 3B Full detail, or Per frame instead."
                )
            self.dit_model = next(file.filename for file in model.files if file.role == "dit")
            if not (self.bundle_dir / self.dit_model).is_file():
                raise FileNotFoundError(
                    f"The selected SeedVR2 checkpoint is missing: {self.dit_model}"
                )
        else:
            self.dit_model = _select_dit(self.bundle_dir)
        if self.device == "mps" and "fp8" in self.dit_model.lower():
            raise ValueError(
                "SeedVR2 FP8 needs an NVIDIA CUDA or AMD ROCm GPU and cannot run on an Apple GPU. "
                "Choose SeedVR2 3B Q4, SeedVR2 3B Full detail, or Per frame instead."
            )
        checkpoint = self.bundle_dir / self.dit_model
        frame_size = output_size or (1280, 720)
        memory = read_memory(self.device) if self.device != "cpu" else {}
        if self.device == "mps":
            from localsr.core import hardware

            # What macOS can free for this job; psutil's "available" leaves out the memory it
            # compresses and swaps on demand (hardware.macos_obtainable).
            obtainable = hardware.macos_obtainable_memory()
            if obtainable is not None:
                memory["system_ram_available"] = obtainable
        if output_size is not None:
            import psutil

            catalog_model = VIDEO_CATALOG_BY_ID.get(model_id) or next(
                (
                    model
                    for model in VIDEO_CATALOG_BY_ID.values()
                    if model.engine_kind == "seedvr2"
                    and any(file.filename == self.dit_model for file in model.files)
                ),
                None,
            )
            if catalog_model is not None:
                # mem_get_info counts PyTorch's own cached blocks as used; this job reuses them.
                cached = max(
                    0,
                    memory.get("device_reserved_memory", 0)
                    - memory.get("device_allocated_memory", 0),
                )
                free_gpu = memory.get("device_free_memory", 0)
                preview = preview_video_bundle(
                    catalog_model,
                    device_id=self.device,
                    video_engines=("seedvr2",),
                    total_gpu_bytes=memory.get("device_total_memory", 0),
                    free_gpu_bytes=free_gpu + cached if free_gpu > 0 else 0,
                    total_ram_bytes=psutil.virtual_memory().total,
                    free_ram_bytes=memory.get("system_ram_available", 0),
                    low_memory=low_memory,
                    target_resolution=min(frame_size),
                    output_size=frame_size,
                )
                if not preview.admitted:
                    reason = preview.reason
                    if "Per frame" not in reason:
                        reason += " Choose a smaller model or Per frame."
                    raise RuntimeError(reason)

        if self.device == "mps" and output_size is not None:
            # Leave unified memory for the OS and account for the checkpoint
            # chosen by the job, including dense expansion of fp8 weights.
            checkpoint_bytes = checkpoint.stat().st_size
            expansion = 2 if "fp8" in checkpoint.name else 1
            extra_weights = max(0, expansion * checkpoint_bytes - 2 * GIB)
            required = seed_mps_peak_estimate(frame_size, mlx=False) + extra_weights + GIB
            available_ram = memory.get("system_ram_available")
            if available_ram is not None and available_ram < required:
                raise RuntimeError(
                    f"SeedVR2 needs about {required / GIB:.1f} GiB of available unified memory "
                    "for this checkpoint and output size. Choose a smaller output or model."
                )

        if self.device.startswith("cuda"):
            from localsr.core.rocm_env import configure_rocm_env_for_device

            dev = torch.device(self.device)
            configure_rocm_env_for_device(dev.type, dev.index, torch_module=torch, model="seedvr2")
        self.ctx = setup_generation_context(
            dit_device=self.device,
            vae_device=self.device,
            # Loading via CPU also avoids registering the entire SafeTensors
            # file as one large MPS allocation before the model can run.
            dit_offload_device="cpu" if self.device != "cpu" else None,
            # Do not keep the VAE resident alongside the 3B diffusion model.
            vae_offload_device="cpu" if self.device != "cpu" else None,
            tensor_offload_device=None,
            debug=self.debug,
        )
        # The real-weight FP16 GEMM quality run used the 3B Q4 checkpoint.
        if self.ctx.get("dit_fp16_gemm"):
            self.ctx["dit_fp16_gemm"] = "3b-q4" in self.dit_model.lower()
        dit_bytes = checkpoint.stat().st_size
        # FP32 compute widens dense FP16/FP8 storage; packed codes stay packed.
        if self.ctx["compute_dtype"] == torch.float32 and checkpoint.suffix != ".gguf":
            if "int8" in checkpoint.name:
                from .int8_convrot import fp32_checkpoint_bytes

                dit_bytes = fp32_checkpoint_bytes(checkpoint)
            else:
                dit_bytes *= 4 if "fp8" in checkpoint.name else 2

        from localsr.core.cuda_tuning import SEEDVR2_FP8_RESIDENT_SWITCH

        if "fp8" in self.dit_model and os.getenv(SEEDVR2_FP8_RESIDENT_SWITCH) == "0":
            dit_bytes = 0
        self.adaptive_temporal_window = (
            self.device.startswith("cuda")
            and total_frames > 0
            and os.getenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", "1") != "0"
        )
        plan = seed_memory_plan(
            self.device,
            low_memory,
            free_bytes=memory.get("device_free_memory", 0),
            dit_bytes=dit_bytes,
            output_size=frame_size,
            total_frames=total_frames,
        )
        # Test the original-host INT8 checkpoint alongside a catalog Q4 bundle.
        # The explicit switch never changes a low-memory Q4 job into a larger
        # streamed checkpoint; retain Q4 when the candidate cannot stay resident.
        if model_id == "seedvr2_3b_q4" and self.device.startswith("cuda"):
            from .int8_convrot import INT8_3B_FILENAME, INT8_MM_ENV, int8_mm_available

            candidate = self.bundle_dir / INT8_3B_FILENAME
            if (
                os.getenv(INT8_MM_ENV) == "1"
                and candidate.is_file()
                and int8_mm_available(torch.device(self.device))
            ):
                candidate_bytes = candidate.stat().st_size
                if self.ctx["compute_dtype"] == torch.float32:
                    from .int8_convrot import fp32_checkpoint_bytes

                    candidate_bytes = fp32_checkpoint_bytes(candidate)
                candidate_plan = seed_memory_plan(
                    self.device,
                    low_memory,
                    free_bytes=memory.get("device_free_memory", 0),
                    dit_bytes=candidate_bytes,
                    output_size=frame_size,
                    total_frames=total_frames,
                )
                if candidate_plan.keep_dit_resident:
                    self.dit_model = candidate.name
                    checkpoint = candidate
                    self.ctx["dit_fp16_gemm"] = False
                    plan = candidate_plan
        self.memory_plan = plan
        self.max_temporal_window = plan.clip_frames
        if plan.keep_dit_resident:
            from localsr.core.cuda_tuning import select_cuda_seedvr2_resident

            self.ctx["dit_offload_device"] = None
            if select_cuda_seedvr2_resident(model_id or self.dit_model, self.device):
                self.ctx["vae_offload_device"] = None
        if plan.offload_tensors:
            self.ctx["tensor_offload_device"] = torch.device("cpu")
        vae_tile = plan.vae_tile_size
        overlap_override = (os.getenv("LSR_SEEDVR2_VAE_OVERLAP") or "").strip().lower()
        if overlap_override == "quarter":
            vae_overlap = vae_tile // 4
        elif overlap_override == "eighth":
            vae_overlap = vae_tile // 8
        elif plan.vae_tile_overlap > 0:
            vae_overlap = plan.vae_tile_overlap
        else:
            vae_overlap = vae_tile // 8

        runner, cache_context = prepare_runner(
            dit_model=self.dit_model,
            vae_model=VAE_FILENAME,
            model_dir=str(self.bundle_dir),
            debug=self.debug,
            ctx=self.ctx,
            dit_cache=False,
            vae_cache=False,
            dit_id=None,
            vae_id=None,
            block_swap_config={"blocks_to_swap": plan.blocks_to_swap, "swap_io_components": True}
            if plan.blocks_to_swap
            else None,
            encode_tiled=True,
            encode_tile_size=(vae_tile, vae_tile),
            encode_tile_overlap=(vae_overlap, vae_overlap),
            decode_tiled=True,
            decode_tile_size=(vae_tile, vae_tile),
            decode_tile_overlap=(vae_overlap, vae_overlap),
            tile_debug="false",
            attention_mode="sdpa",
            torch_compile_args_dit=None,
            torch_compile_args_vae=None,
        )
        self.runner = runner
        self._mlx_dit_enabled = not self.ctx.get("vae_direct_fp16") and _should_use_mlx_dit(
            self.device, checkpoint, frame_size
        )
        self._mlx_vae_enabled = not self.ctx.get("vae_direct_fp16") and _should_use_mlx_vae(
            self.device, model_id
        )
        self.ctx["use_mlx_vae"] = self._mlx_vae_enabled
        self.ctx["use_mlx_dit"] = self._mlx_dit_enabled and not self._mlx_vae_enabled
        self.ctx["cache_context"] = cache_context
        self.ctx["text_embeds"] = load_text_embeddings(
            PACKAGE_DIR, self.ctx["dit_device"], self.ctx["compute_dtype"], self.debug
        )

    @staticmethod
    def prepare_frame(frame: np.ndarray, resolution: int) -> np.ndarray:
        """Honor a smaller requested output before buffering or uploading frames.

        Upstream resizes after uploading the clip to the GPU. A CPU downsample
        first avoids retaining and uploading 4K inputs when choosing 512p.
        """
        height, width = frame.shape[:2]
        if resolution <= 0 or min(height, width) <= resolution:
            return frame
        ratio = resolution / min(height, width)
        size = (max(2, int(width * ratio) // 2 * 2), max(2, int(height * ratio) // 2 * 2))
        return np.array(Image.fromarray(frame).resize(size, Image.Resampling.LANCZOS))

    @contextmanager
    def _mlx_vae_phase(self, ctx, *, encode):
        if not ctx.get("use_mlx_vae"):
            yield
            return
        from .mlx_vae import MLXVAEPhase

        phase = MLXVAEPhase(
            encode=encode,
            device=ctx["vae_device"],
            debug=self.debug,
            interrupt=ctx.get("interrupt_fn"),
        )
        ctx["prepare_mlx_vae_tiles"] = phase.bind
        try:
            yield
        finally:
            ctx.pop("prepare_mlx_vae_tiles", None)
            phase.close()

    def _release_phase_cache(self) -> None:
        if self.device == "mps":
            # Offloaded weights and the preceding phase's kernels must finish
            # before the next VAE/diffusion allocation uses the same budget.
            torch.mps.synchronize()
            gc.collect()
            torch.mps.empty_cache()

    def close(self) -> None:
        """Release runner references and clear device caches."""
        if isinstance(getattr(self, "ctx", None), dict):
            self.ctx.clear()
        self.runner = None
        gc.collect()
        if getattr(self, "_mlx_dit_enabled", False) or getattr(self, "_mlx_vae_enabled", False):
            try:
                from .mlx_dit import clear_mlx_cache

                clear_mlx_cache()
            except ImportError:
                pass
        if self.device == "mps" and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        elif self.device.startswith("cuda") and torch.cuda.is_available():
            torch.cuda.empty_cache()

    @contextmanager
    def _observe_tiles(self, callback, report, *, report_progress=False):
        """Report actual VAE work, clipped to the unpadded exported frame."""
        previous = getattr(self.debug, "tile_callback", None)

        def observe(stage, phase, done, total, x, y, width, height, image_w, image_h):
            if phase == "completed":
                if self.device == "mps":
                    # Finish queued tile work before starting the next tile's
                    # Metal allocations, including in jobs without previews.
                    torch.mps.synchronize()
                elif self.device.startswith("cuda") and (callback is not None or report_progress):
                    torch.cuda.synchronize(self.device)
            report(stage, done, total)
            true_h, true_w = self.ctx.get("true_target_dims", (image_h, image_w))
            width, height = min(width, true_w - x), min(height, true_h - y)
            if callback is not None and width > 0 and height > 0:
                callback(stage, phase, done, total, x, y, width, height, true_w, true_h)

        self.debug.tile_callback = observe
        try:
            yield
        finally:
            self.debug.tile_callback = previous

    @torch.inference_mode()
    def process_frames(
        self,
        frames: list[np.ndarray],
        **kwargs,
    ) -> list[np.ndarray]:
        # Upstream's clip-level interrupt checks can be minutes apart with
        # large VAE tiles. Check before each torch module, including DiT blocks
        # and VAE layers, even when visual previews are disabled. Global hooks
        # also cover modules loaded lazily by the upstream phase runner.
        cancel_event = kwargs.get("cancel_event")
        if cancel_event is None:
            return self._process_frames(frames, **kwargs)
        owner_thread = threading.get_ident()
        is_set = cancel_event.is_set

        def interrupt(_module=None, _inputs=None):
            if is_set() and threading.get_ident() == owner_thread:
                raise SeedVR2CancelledError("Video cancelled")

        interrupt()
        handle = torch.nn.modules.module.register_module_forward_pre_hook(interrupt)
        try:
            return self._process_frames(frames, **kwargs)
        finally:
            handle.remove()

    def _process_frames(
        self,
        frames: list[np.ndarray],
        *,
        resolution: int,
        batch_size: int = 5,
        temporal_overlap: int = 0,
        seed: int = 42,
        cancel_event: threading.Event | None = None,
        progress_callback: Callable[[str, int, int], None] | None = None,
        tile_callback: Callable[..., None] | None = None,
    ) -> list[np.ndarray]:
        """Upscale uint8 HxWx3 frames; returns uint8 frames at the target size.

        `resolution` is the target shortest-edge in pixels (SeedVR2 has no
        fixed scale factor). `batch_size` should satisfy 4n+1; other values
        work but waste compute on mirror padding. Cancellation raises
        SeedVR2CancelledError between pipeline batches.
        """
        _clear_transient_ctx(self.ctx)
        if cancel_event is not None:

            def interrupt() -> None:
                if cancel_event.is_set():
                    raise SeedVR2CancelledError()

            self.ctx["interrupt_fn"] = interrupt
        else:
            self.ctx["interrupt_fn"] = None

        def report(stage: str, completed: int = 0, total: int = 0) -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise SeedVR2CancelledError()
            if progress_callback is not None:
                progress_callback(stage, completed, total)

        def phase_callback(stage: str):
            return lambda current, total, _frames, _name: report(stage, current, total)

        ctx = self.ctx
        try:
            # Upstream releases these after diffusion; reload for subsequent clips.
            if not self.ctx.get("text_embeds"):
                self.ctx["text_embeds"] = load_text_embeddings(
                    PACKAGE_DIR, self.ctx["dit_device"], self.ctx["compute_dtype"], self.debug
                )
            self.ctx["final_video"] = None
            report("preparing_clip")
            stacked = np.stack([self.prepare_frame(frame, resolution) for frame in frames]).astype(
                np.float32
            )
            stacked /= 255.0
            tensor = torch.from_numpy(stacked)

            tensor, _info = compute_generation_info(
                ctx=self.ctx,
                images=tensor,
                resolution=resolution,
                max_resolution=0,
                batch_size=batch_size,
                uniform_batch_size=False,
                seed=seed,
                prepend_frames=0,
                temporal_overlap=temporal_overlap,
                debug=self.debug,
            )
            height, width = self.ctx.get("true_target_dims", (0, 0))
            use_mlx_vae = (
                getattr(self, "_mlx_vae_enabled", False)
                and 0 < height * width <= 1280 * 720
                and 0 < len(frames) <= 5
                and 0 < batch_size <= 5
            )
            self.ctx["use_mlx_vae"] = use_mlx_vae
            if getattr(self, "_mlx_dit_enabled", False):
                self.ctx["use_mlx_dit"] = not use_mlx_vae
            report("encoding")
            with (
                self._observe_tiles(
                    tile_callback, report, report_progress=progress_callback is not None
                ),
                self._mlx_vae_phase(self.ctx, encode=True),
            ):
                ctx = encode_all_batches(
                    self.runner,
                    ctx=self.ctx,
                    images=tensor,
                    debug=self.debug,
                    batch_size=batch_size,
                    uniform_batch_size=False,
                    seed=seed,
                    progress_callback=phase_callback("encoding"),
                    temporal_overlap=temporal_overlap,
                    resolution=resolution,
                    max_resolution=0,
                    input_noise_scale=0.0,
                    color_correction="lab",
                )
            self._release_phase_cache()
            report("enhancing")
            if tile_callback is not None:
                height, width = ctx["true_target_dims"]
                # DiT processes the whole clip, rather than independent image tiles.
                tile_callback("enhancing", "started", 0, 1, 0, 0, width, height, width, height)
            ctx = upscale_all_batches(
                self.runner,
                ctx=ctx,
                debug=self.debug,
                progress_callback=phase_callback("enhancing"),
                seed=seed,
                latent_noise_scale=0.0,
                # Retain this job's structure on CPU between phases/clips. With
                # False upstream destroys runner.dit/vae after the first clip.
                cache_model=True,
            )
            self._release_phase_cache()
            if tile_callback is not None:
                tile_callback("enhancing", "completed", 1, 1, 0, 0, width, height, width, height)
            report("decoding")
            with (
                self._observe_tiles(
                    tile_callback, report, report_progress=progress_callback is not None
                ),
                self._mlx_vae_phase(ctx, encode=False),
            ):
                ctx = decode_all_batches(
                    self.runner,
                    ctx=ctx,
                    debug=self.debug,
                    progress_callback=phase_callback("decoding"),
                    cache_model=True,
                )
            self._release_phase_cache()
            report("finishing")
            ctx = postprocess_all_batches(
                ctx=ctx,
                debug=self.debug,
                progress_callback=phase_callback("finishing"),
                color_correction="lab",
                prepend_frames=0,
                temporal_overlap=temporal_overlap,
                batch_size=batch_size,
            )
            result = ctx["final_video"]
            if result.device.type != "cpu":
                result = result.cpu()
            result = result.to(torch.float32)
            if not torch.isfinite(result).all():
                raise RuntimeError("SeedVR2 produced non-finite output values.")
            result.clamp_(0.0, 1.0)
            output = (result * 255.0).round().to(torch.uint8).numpy()
            return [np.ascontiguousarray(frame) for frame in output]
        finally:
            _clear_transient_ctx(self.ctx)
            if ctx is not self.ctx:
                _clear_transient_ctx(ctx)
