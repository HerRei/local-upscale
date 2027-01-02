"""Admission and worker adapter for the Steppe 2.1 Recursive Labs photo bundles."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from threading import Event
from typing import TYPE_CHECKING, Any

from localsr.core import kandinsky_sr
from localsr.core.memory_errors import Refusal
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID, CatalogPhotoModel

if TYPE_CHECKING:
    import numpy as np

FEATURE = "image_steppe"
ENGINE_KIND = "steppe"
MODEL_20M = "steppe_2_1_recursive_20m"
MODEL_100M = "steppe_2_1_recursive_100m"
MODEL_500M = "steppe_2_1_recursive_500m"
MODEL_IDS = (MODEL_20M, MODEL_100M, MODEL_500M)

GIB = 1024**3
OFFLOAD_RAM = 4 * GIB
MPS_OFFLOAD_RAM = 3 * GIB
DEFAULT_VAE_TILE = 512
COMPACT_VAE_TILE = 256
RESIDENT_VAE_BUDGET = int(1.2 * GIB)
COMPACT_VAE_BUDGET = int(0.6 * GIB)
ACCOUNTED_PIXELS = 4096**2
MAX_TARGET_LATENT_CELLS = 512
PLAN_NAMES = ("resident", "compact", "offload")

# Per-backend free-memory budgets (GiB) through 4096^2 with bounded AyVAE outer=128 / inner<=64:
# - AyVAE (encoder + teacher) is ~340 MB in BF16/FP16; transformers are 41 MB (20M), 205 MB (100M)
#   and 1.01 GB (500M).
# - On ROCm with MIOPEN_FIND_MODE=FAST, 512 px inner tiles allocate ~1.7 GiB MIOpen im2col
#   workspace (reserved for >= 6-7 GiB cards), while 256 px inner tiles with MAX_OUTER=128 keep
#   resident peak allocations around 1.1-2.2 GiB on Radeon VII / RX 9060 XT with identical pixels.
BACKEND_BUDGETS_GIB: dict[str, dict[str, dict[str, float]]] = {
    "cuda": {
        MODEL_20M: {"resident": 1.80, "compact": 1.50, "offload": 1.35},
        MODEL_100M: {"resident": 2.10, "compact": 1.80, "offload": 1.35},
        MODEL_500M: {"resident": 3.20, "compact": 2.85, "offload": 2.20},
    },
    "rocm": {
        MODEL_20M: {"resident": 5.50, "compact": 2.20, "offload": 1.80},
        MODEL_100M: {"resident": 5.80, "compact": 2.50, "offload": 1.80},
        MODEL_500M: {"resident": 6.80, "compact": 3.70, "offload": 2.60},
    },
    "mps": {
        MODEL_20M: {"resident": 2.20, "compact": 1.80, "offload": 1.55},
        MODEL_100M: {"resident": 2.50, "compact": 2.10, "offload": 1.80},
        MODEL_500M: {"resident": 3.70, "compact": 3.30, "offload": 2.80},
    },
}

STEPPE_CUDA_DTYPE_ENV = "LOCALSR_STEPPE_CUDA_DTYPE"


class SteppeRefused(Refusal, ValueError):
    """Steppe 2.1 cannot start on the current device or with the available memory."""


@dataclass(frozen=True)
class Plan:
    name: str
    vae_tile: int
    vae_budget_bytes: int
    need_bytes: int

    @property
    def offload(self) -> bool:
        return self.name == "offload"

    @property
    def lossless(self) -> bool:
        # AyVAE uses ChannelAffine with exact bounded halos (no GroupNorm), so 256 px and 512 px
        # VAE tiles produce the same values up to floating-point rounding.
        return True

    def sentence(self, label: str = "Steppe 2.1") -> str:
        pool = "graphics memory"
        return (
            f"{label} uses the {self.name} plan with {self.vae_tile}-pixel AyVAE tiles "
            f"(about {self.need_bytes / GIB:.2f} GiB of {pool})."
        )


def cache_key(directory: Path | str, model_id: str) -> str:
    """Distinct engine-cache key for a Steppe variant sharing the `steppe_2_1` bundle folder."""
    return f"{directory}:{model_id}"


def shown_name(model_id: str) -> str:
    model = PHOTO_CATALOG_BY_ID.get(model_id)
    if model is not None:
        return kandinsky_sr.shown_name(model)
    return "Steppe 2.1 Recursive"


def backend_for(device: str) -> str:
    """Resolve a PyTorch device string to its memory-budget backend ('cuda', 'rocm' or 'mps')."""
    kind = device.split(":", 1)[0]
    if kind == "cuda":
        try:
            import torch
        except ImportError:
            return "cuda"
        return "rocm" if getattr(getattr(torch, "version", None), "hip", None) else "cuda"
    return kind


def host_need_bytes(kind: str, output_shape: tuple[int, int] = (4096, 4096)) -> int:
    pixels = max(1, int(output_shape[0])) * max(1, int(output_shape[1]))
    extra = max(0, pixels - ACCOUNTED_PIXELS)
    if kind == "mps":
        return MPS_OFFLOAD_RAM + 16 * extra
    return OFFLOAD_RAM + 16 * extra


def resident_host_need_bytes(kind: str, output_shape: tuple[int, int] = (4096, 4096)) -> int:
    """Host RAM headroom required on discrete-GPU resident/compact runs for CPU image, latent,
    and tiled accumulation buffers."""
    if kind == "mps":
        return 0
    pixels = max(1, int(output_shape[0])) * max(1, int(output_shape[1]))
    extra = max(0, pixels - ACCOUNTED_PIXELS)
    return 1 * GIB + 16 * extra


def plan_ladder(
    model_id: str = MODEL_100M,
    *,
    vae_tile: int = DEFAULT_VAE_TILE,
    output_shape: tuple[int, int] = (4096, 4096),
    backend: str = "cuda",
) -> tuple[Plan, ...]:
    if backend not in BACKEND_BUDGETS_GIB:
        raise ValueError(f"Unknown Steppe memory-budget backend {backend!r}.")
    variant_key = model_id if model_id in BACKEND_BUDGETS_GIB[backend] else MODEL_500M
    budgets = BACKEND_BUDGETS_GIB[backend][variant_key]
    height, width = (-(-max(1, int(edge)) // 8) * 8 for edge in output_shape)
    extra_pixels = max(0, height * width - ACCOUNTED_PIXELS)
    # Above 4096 px, latent upscaling is tiled to 512 target cells and AyVAE streams tiles to CPU,
    # so only CPU/unified latent buffers grow slightly with output pixels.
    extra_bytes = (12 if backend == "mps" else 4) * extra_pixels
    tile = max(COMPACT_VAE_TILE, int(vae_tile))
    ladder: list[Plan] = []
    if tile > COMPACT_VAE_TILE:
        ladder.append(
            Plan(
                "resident",
                tile,
                RESIDENT_VAE_BUDGET,
                int(budgets["resident"] * GIB) + extra_bytes,
            )
        )
    ladder.append(
        Plan(
            "compact",
            COMPACT_VAE_TILE,
            COMPACT_VAE_BUDGET,
            int(budgets["compact"] * GIB) + extra_bytes,
        )
    )
    ladder.append(
        Plan(
            "offload",
            COMPACT_VAE_TILE,
            COMPACT_VAE_BUDGET,
            int(budgets["offload"] * GIB) + extra_bytes,
        )
    )
    return tuple(ladder)


def minimum_unified_need(ladder: tuple[Plan, ...], host_need: int) -> int:
    return min(
        max(plan.need_bytes, host_need) if plan.offload else plan.need_bytes for plan in ladder
    )


def runtime_issue() -> str | None:
    for module in ("torch", "safetensors"):
        if find_spec(module) is None:
            return f"Steppe 2.1 needs {module}, which this engine does not include."
    version = kandinsky_sr._version("torch")
    if version is None or version < (2, 5):
        return "Steppe 2.1 needs PyTorch 2.5 or newer in the engine."
    return None


def choose_plan(
    device: str,
    gpu_free: int | None,
    ram_free: int,
    *,
    model_id: str = MODEL_100M,
    vae_tile: int = DEFAULT_VAE_TILE,
    total_ram: int | None = None,
    total_vram: int | None = None,
    min_unified_memory_gb: int | None = None,
    min_vram_gb: int | None = None,
    output_shape: tuple[int, int] = (4096, 4096),
    backend: str | None = None,
) -> Plan:
    label = shown_name(model_id)
    kind = device.split(":", 1)[0]
    if kind == "cpu":
        raise SteppeRefused(
            f"{label} is too slow on the CPU. Choose an Apple, NVIDIA or AMD graphics device."
        )
    if kind not in ("cuda", "mps"):
        raise SteppeRefused(f"{label} runs on Apple, NVIDIA and AMD graphics.")
    catalog_model = PHOTO_CATALOG_BY_ID.get(model_id)
    min_mac_gb = (
        (catalog_model.min_unified_memory_gb if catalog_model is not None else 16)
        if min_unified_memory_gb is None
        else min_unified_memory_gb
    )
    min_gpu_gb = (
        (catalog_model.min_vram_gb if catalog_model is not None else 4)
        if min_vram_gb is None
        else min_vram_gb
    )
    if kind == "mps" and total_ram is not None and total_ram > 0:
        installed_mac_gb = round(total_ram / GIB)
        if installed_mac_gb < min_mac_gb:
            raise SteppeRefused(
                f"{label} needs a Mac with at least {min_mac_gb} GB of memory. "
                f"This one has {installed_mac_gb} GB."
            )
    if kind == "cuda" and total_vram is not None and total_vram > 0 and min_gpu_gb > 0:
        installed_gpu_gb = round(total_vram / GIB)
        if installed_gpu_gb < min_gpu_gb:
            raise SteppeRefused(
                f"{label} needs a graphics card with at least {min_gpu_gb} GB of memory. "
                f"This card has {installed_gpu_gb} GB. Use Faithful."
            )
    if gpu_free is None:
        raise SteppeRefused(f"{label} could not read the GPU's available graphics memory.")
    resolved = backend if backend is not None else backend_for(device)
    ladder = plan_ladder(model_id, vae_tile=vae_tile, output_shape=output_shape, backend=resolved)
    host_need = host_need_bytes(kind, output_shape)
    resident_host_need = resident_host_need_bytes(kind, output_shape)
    effective_gpu = min(gpu_free, ram_free) if kind == "mps" else gpu_free
    fitting = [
        plan
        for plan in ladder
        if plan.need_bytes <= effective_gpu
        and ram_free >= (host_need if plan.offload else resident_host_need)
    ]
    if fitting:
        return fitting[0]
    if kind == "mps":
        need = minimum_unified_need(ladder, host_need)
        raise SteppeRefused(
            f"{label} needs {kandinsky_sr._ceil_tenths_gb(need)} GB of free memory on this Mac. "
            f"{kandinsky_sr._floor_tenths_gb(effective_gpu)} GB is free now. Use Faithful."
        )
    minimum = min(plan.need_bytes for plan in ladder)
    if gpu_free < minimum:
        raise SteppeRefused(
            f"{label} needs at least {minimum / GIB:.2f} GiB of free graphics memory. "
            f"This GPU has {gpu_free / GIB:.2f} GiB free. Close other programs that use the GPU. "
            "Use Faithful."
        )
    needed_ram = min(
        host_need if plan.offload else resident_host_need
        for plan in ladder
        if plan.need_bytes <= effective_gpu
    )
    raise SteppeRefused(
        f"{label} has {gpu_free / GIB:.2f} GiB of free graphics memory. "
        f"The plans that fit need about {needed_ram / GIB:.2f} GiB of available system memory. "
        f"This computer has {ram_free / GIB:.2f} GiB available. Close other programs. Use Faithful."
    )


def factor_for(kind: str, scale: int | None) -> int:
    if kind != "upscale":
        raise SteppeRefused("Steppe 2.1 runs as the primary photo Upscale model.")
    if scale is None:
        return 4
    if not 2 <= scale <= 4:
        raise SteppeRefused(
            "Steppe 2.1 runs at 2× or 4×. Choose an upscale above the original size."
        )
    return 2 if scale == 2 else 4


def _mps_supports_bf16(device: Any) -> bool:
    import torch

    from localsr.core.edition import is_legacy_apple_silicon_macos

    if is_legacy_apple_silicon_macos():
        return False
    try:
        torch.zeros(1, device=device, dtype=torch.bfloat16)
    except (RuntimeError, TypeError):
        return False
    return True


def configure_device(device: Any) -> tuple[Any, bool]:
    """Apply ROCm defaults and choose compute dtype and SDPA kernel policy."""
    import torch

    from localsr.core.cuda_precision import choose_cuda_bf16_dtype
    from localsr.core.rocm_env import (
        GFX906_ARCH,
        configure_rocm_env_for_device,
        rocm_gfx_arch,
        rocm_sdpa_kernel_name,
    )

    configure_rocm_env_for_device(device.type, device.index, torch_module=torch)
    math = False
    dtype = torch.bfloat16
    if device.type == "cuda":
        if getattr(torch.version, "hip", None):
            arch = rocm_gfx_arch(device.index, torch_module=torch)
            if arch == GFX906_ARCH:
                os.environ.setdefault("TORCHDYNAMO_DISABLE", "1")
            math = rocm_sdpa_kernel_name(device.type, device.index, torch_module=torch).startswith(
                "rocm-math"
            )
        dtype = choose_cuda_bf16_dtype(
            device,
            fp16_safe=True,
            env_var=STEPPE_CUDA_DTYPE_ENV,
            torch_module=torch,
        )
    elif device.type == "mps" and not _mps_supports_bf16(device):
        dtype = torch.float16
    return dtype, math


def load(
    engine: Any,
    model: CatalogPhotoModel,
    directory: Path,
    device: str,
    output_height: int,
    output_width: int,
    *,
    vae_tile: int = DEFAULT_VAE_TILE,
    cancel_event: Event | None = None,
    status: Callable[[str], None] | None = None,
    log: Callable[[str], None] | None = None,
):
    import psutil
    import torch

    from localsr.core.edition import (
        LEGACY_APPLE_SILICON_MACOS_REASON,
        is_legacy_apple_silicon_macos,
    )
    from localsr.core.video_memory import cuda_effective_mem_get_info
    from localsr.image_models.steppe.engine import load_bundle

    if str(device).split(":", 1)[0] == "mps" and is_legacy_apple_silicon_macos():
        raise SteppeRefused(LEGACY_APPLE_SILICON_MACOS_REASON)
    target = torch.device(device)
    if target.type not in ("cuda", "mps"):
        choose_plan(device, None, 0, model_id=model.model_id, vae_tile=vae_tile)
    issue = runtime_issue()
    if issue is not None:
        raise SteppeRefused(issue)
    dtype, math = configure_device(target)
    engine.release_gpu_memory_limit(target)
    release_recover = getattr(engine, "release_recover_cache", None)
    if callable(release_recover):
        release_recover()

    key = cache_key(directory, model.model_id)
    # Evict any sibling Steppe variant cached from the same shared bundle folder first so its
    # device/host memory is returned before reading memory telemetry for the newly chosen variant.
    for sibling_id in MODEL_IDS:
        if sibling_id == model.model_id:
            continue
        for candidate_dir in {str(directory), str(directory.resolve())}:
            sibling_key = cache_key(candidate_dir, sibling_id)
            if engine.loaded_entry(sibling_key) is not None:
                engine.release_model(sibling_key)
                kandinsky_sr.empty_device_cache(device)

    cached = engine.loaded_entry(key)
    if cached is not None and cached[1:3] != (target, dtype):
        cached = None
        engine.release_model(key)
    held = kandinsky_sr.held_device_bytes(cached[0], target) if cached is not None else 0
    budget, reason = kandinsky_sr.memory_reading(device, held_bytes=held)
    vm = psutil.virtual_memory()
    host_budget = vm.available
    if cached is not None:
        host_budget += kandinsky_sr.held_device_bytes(cached[0], torch.device("cpu"))
    total_vram: int | None = None
    if target.type == "cuda" and torch.cuda.is_available():
        try:
            total_vram = int(
                cuda_effective_mem_get_info(0 if target.index is None else int(target.index))[1]
            )
        except (AssertionError, AttributeError, RuntimeError):
            total_vram = None

    plan = choose_plan(
        device,
        budget,
        host_budget,
        model_id=model.model_id,
        vae_tile=vae_tile,
        total_ram=vm.total,
        total_vram=total_vram,
        min_unified_memory_gb=model.min_unified_memory_gb,
        min_vram_gb=model.min_vram_gb,
        output_shape=(output_height, output_width),
    )
    label = kandinsky_sr.shown_name(model)
    if log:
        log(plan.sentence(label))
        log(f"{label} admission uses {reason}.")
    backend = f"steppe-{target.type}"
    if cached is not None:
        pipeline = cached[0]
        if (pipeline.offload, pipeline.vae_tile) == (plan.offload, plan.vae_tile):
            pipeline.vae_budget_bytes = plan.vae_budget_bytes
            pipeline.vae.memory_budget = float(plan.vae_budget_bytes)
            engine.keep_loaded(key, pipeline, target, dtype, backend)
            return pipeline
        del cached, pipeline
        engine.release_model(key)
        kandinsky_sr.empty_device_cache(device)

    paths = {item.role: directory / item.filename for item in model.files}
    pipeline = kandinsky_sr._bounded(
        f"Loading {label}",
        kandinsky_sr.LOAD_SECONDS,
        lambda: load_bundle(
            paths,
            target,
            dtype,
            vae_tile=plan.vae_tile,
            vae_budget_bytes=plan.vae_budget_bytes,
            offload=plan.offload,
            math_sdpa=math,
            cancel_event=cancel_event,
        ),
        cancel_event,
        status,
    )
    engine.keep_loaded(key, pipeline, target, dtype, backend)
    return pipeline


def _alpha_to_tensor(alpha_image: Any) -> tuple[Any, bool]:
    import numpy as np
    import torch

    arr = np.asarray(alpha_image)
    if arr.ndim == 3:
        arr = arr[..., 0]
    source_is_16bit = arr.dtype == np.uint16
    scale = 65535.0 if source_is_16bit else 255.0
    tensor = torch.from_numpy(np.ascontiguousarray(arr, dtype=np.float32) / scale)[None, None]
    return tensor, source_is_16bit


def run_into(
    pipeline: Any,
    image: Any,
    factor: int,
    target: np.ndarray,
    *,
    alpha_image: Any = None,
    bit_depth: int = 8,
    max_target_cells: int = MAX_TARGET_LATENT_CELLS,
    on_tile_started: Callable[[int, int], None],
    on_tile_done: Callable[[Any, np.ndarray, int, int], None],
    cancel_event: Event | None = None,
    status: Callable[[str], None] | None = None,
) -> tuple[int, Any]:
    import numpy as np
    import torch
    from PIL import Image

    from localsr.image_models.steppe.engine import check_cancel

    def progress(phase: str, done: int, total: int) -> None:
        if status:
            status(f"{phase} ({done} of {total})" if done else phase)

    in_h, in_w = (int(edge) for edge in image.shape[-2:])
    out_h, out_w = in_h * factor, in_w * factor
    alpha_tensor = None
    alpha_buf: np.ndarray | None = None
    alpha_16 = False
    if alpha_image is not None:
        alpha_tensor, src_alpha_16 = _alpha_to_tensor(alpha_image)
        alpha_16 = bool(bit_depth == 16 or target.dtype == np.uint16 or src_alpha_16)
        alpha_buf = np.full(
            (out_h, out_w),
            65535 if alpha_16 else 255,
            dtype=np.uint16 if alpha_16 else np.uint8,
        )

    finished: list[tuple[int, int, int, int]] = []
    seen_total = [1]

    def _tile_started(index: int, total: int) -> None:
        seen_total[0] = total
        on_tile_started(index, total)

    def _tile_done(tile: Any, top: int, left: int, index: int, total: int) -> None:
        seen_total[0] = total
        h = min(int(tile.shape[2]), out_h - top)
        w = min(int(tile.shape[3]), out_w - left)
        if h <= 0 or w <= 0:
            return
        cropped = tile[0, :, :h, :w].detach().float().cpu().clamp_(0.0, 1.0)
        rgb = cropped[:3]
        shown = rgb.mul(255.0).round().byte().numpy()
        if target.dtype == np.uint16:
            rgb16 = rgb.mul(65535.0).round().to(torch.int32).numpy().astype(np.uint16, copy=False)
            target[:, top : top + h, left : left + w] = rgb16
        else:
            target[:, top : top + h, left : left + w] = shown
        if alpha_buf is not None and cropped.shape[0] >= 4:
            a = cropped[3]
            if alpha_16:
                a16 = a.mul(65535.0).round().to(torch.int32).numpy().astype(np.uint16, copy=False)
                alpha_buf[top : top + h, left : left + w] = a16
            else:
                alpha_buf[top : top + h, left : left + w] = a.mul(255.0).round().byte().numpy()
        finished.append((left, top, w, h))
        on_tile_done(kandinsky_sr._TileBox(left, top, w, h), shown, index, total)

    try:
        _, tile_count = pipeline.run(
            image,
            factor,
            alpha=alpha_tensor,
            max_target_cells=max_target_cells,
            assemble=False,
            cancel_event=cancel_event,
            on_step=progress,
            on_decode_tile_started=_tile_started,
            on_decode_tile_done=_tile_done,
        )
        check_cancel(cancel_event)
    except InterruptedError as error:
        error.finished = finished
        error.total = seen_total[0]
        if alpha_buf is not None and finished:
            error.partial_alpha = alpha_buf
        raise

    alpha_out = None
    if alpha_buf is not None:
        if alpha_16:
            alpha_out = Image.fromarray(np.ascontiguousarray(alpha_buf))
        else:
            alpha_out = Image.fromarray(alpha_buf, mode="L")
    return tile_count, alpha_out


def photo_model(model_id: str) -> CatalogPhotoModel | None:
    return PHOTO_CATALOG_BY_ID.get(model_id) if model_id in MODEL_IDS else None
