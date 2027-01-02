"""Admission and the worker adapter for the VOSR Labs photo bundle."""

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

FEATURE = "image_vosr"
MODEL_ID = "vosr_2"
GIB = 1024**3
OFFLOAD_RAM = 8 * GIB
MPS_OFFLOAD_RAM = 6 * GIB
# Measured on M1 Pro under a 5.3 GiB Metal cap (full 5.58 GB DiT + DINOv2 + VAE):
# disk-staged mapped (512 px VAE tiles) peaked at 2.05 GiB (1 MP) and 2.11 GiB (4 MP);
# mapped_compact (256 px VAE tiles) peaked at 1.86 GiB (1 MP) and 1.99 GiB (4 MP).
MPS_MAPPED_RAM = int(3.2 * GIB)
MPS_MAPPED_COMPACT_RAM = int(2.75 * GIB)
MIN_UNIFIED_MEMORY_GB = 16
VAE_TILE = 512
DEFAULT_VAE_TILE = VAE_TILE
COMPACT_VAE_TILE = 256
MAX_UNTILED_EDGE = 1024
ACCOUNTED_PIXELS = 4096**2
PLAN_NAMES = ("resident", "staged", "streamed", "compact", "mapped", "mapped_compact")
# Per-backend free-VRAM budgets (GiB) through 4096^2 with 512 px VAE tiles:
# - CUDA: Tesla T4 (sm_75, torch 2.13.0+cu130, real weights) 4096^2 reserved peaks
#   (4.256, 3.137, 1.133, 0.873 GiB; allocated 3.782, 2.934, 0.870, 0.850 GiB) plus
#   15% allocator/driver variance and 0.25 GiB CUDA/cuDNN context headroom, rounded up
#   to 0.05 GiB.
# - ROCm: RX 9060 XT allocated peaks (resident 4.871 GiB at 4096^2, staged 2.890 GiB at
#   2048^2, staged VAE decode 0.974 / DINO 0.859 GiB at 2048^2 + 0.204 GiB streamed DiT
#   slots/outside) plus allocator reserve and MIOpen workspace headroom.
# - MPS: M1 Pro random-weight runs (384 px driver peaks 4.300, 3.196, 1.153, 1.110 GiB;
#   512 px streamed 2.273 GiB driver); kept unchanged pending full multi-tile 512 px runs.
BACKEND_BUDGETS_GIB: dict[str, dict[str, float]] = {
    "cuda": {"resident": 5.15, "staged": 3.90, "streamed": 1.60, "compact": 1.30},
    "rocm": {"resident": 6.00, "staged": 4.00, "streamed": 2.50, "compact": 2.00},
    "mps": {"resident": 6.00, "staged": 4.00, "streamed": 3.25, "compact": 2.90},
}


class VosrRefused(Refusal, ValueError):
    """VOSR cannot start on the current device or with the available memory."""


@dataclass(frozen=True)
class Plan:
    name: str
    vae_tile: int
    need_bytes: int

    @property
    def offload(self) -> bool:
        return self.name != "resident"

    @property
    def stream_blocks(self) -> bool:
        return self.name in ("streamed", "compact", "mapped", "mapped_compact")

    @property
    def stage_from_disk(self) -> bool:
        return self.name in ("mapped", "mapped_compact")

    @property
    def lossless(self) -> bool:
        return self.name not in ("compact", "mapped_compact")

    def sentence(self) -> str:
        vae = f"{self.vae_tile}-pixel VAE tiles" if self.vae_tile else "whole-image VAE"
        pool = "unified memory" if self.stage_from_disk else "graphics memory"
        return (
            f"VOSR 2.0 uses the {self.name} plan with {vae} "
            f"(about {self.need_bytes / GIB:.2f} GiB of {pool})."
        )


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


def plan_ladder(
    *,
    vae_tile: int = DEFAULT_VAE_TILE,
    output_shape: tuple[int, int] = (4096, 4096),
    backend: str = "cuda",
) -> tuple[Plan, ...]:
    """Plans in order of increasing transfers, then reduced VAE tile size.

    Through 4096², estimates come from per-backend measurements plus allocator/workspace
    margin. Larger outputs pay for enlarged image or latent buffers on the GPU.
    On Apple Silicon unified memory, disk-staged + file-streamed DiT plans follow
    the RAM-resident offload plans so 8 GB and busy Macs stay under 5 GiB.
    """
    if backend not in BACKEND_BUDGETS_GIB:
        raise ValueError(f"Unknown VOSR memory-budget backend {backend!r}.")
    height, width = (-(-edge // 16) * 16 for edge in output_shape)
    pixels = height * width
    extra_pixels = max(0, pixels - ACCOUNTED_PIXELS)
    if not vae_tile:
        return (Plan("resident", 0, 6 * GIB),)
    budgets = BACKEND_BUDGETS_GIB[backend]
    resident, staged, streamed, compact, mapped, mapped_compact = PLAN_NAMES
    ladder = (
        Plan(resident, vae_tile, int(budgets[resident] * GIB) + 64 * extra_pixels),
        Plan(staged, vae_tile, int(budgets[staged] * GIB) + 4 * extra_pixels),
        Plan(streamed, vae_tile, int(budgets[streamed] * GIB) + 4 * extra_pixels),
    )
    if vae_tile > COMPACT_VAE_TILE:
        ladder += (Plan(compact, COMPACT_VAE_TILE, int(budgets[compact] * GIB) + 4 * extra_pixels),)
    if backend == "mps":
        ladder += (Plan(mapped, vae_tile, MPS_MAPPED_RAM + 80 * pixels),)
        if vae_tile > COMPACT_VAE_TILE:
            ladder += (
                Plan(mapped_compact, COMPACT_VAE_TILE, MPS_MAPPED_COMPACT_RAM + 80 * pixels),
            )
    return ladder


def minimum_unified_need(ladder: tuple[Plan, ...], host_need: int) -> int:
    return min(
        max(plan.need_bytes, host_need)
        if plan.offload and not plan.stage_from_disk
        else plan.need_bytes
        for plan in ladder
    )


def runtime_issue() -> str | None:
    for module in ("torch", "safetensors", "cv2"):
        if find_spec(module) is None:
            return f"VOSR 2.0 needs {module}, which this engine does not include."
    version = kandinsky_sr._version("torch")
    if version is None or version < (2, 5):
        return "VOSR 2.0 needs PyTorch 2.5 or newer in the engine."
    return None


def choose_plan(
    device: str,
    gpu_free: int | None,
    ram_free: int,
    *,
    vae_tile: int = DEFAULT_VAE_TILE,
    total_ram: int | None = None,
    min_unified_memory_gb: int | None = None,
    output_shape: tuple[int, int] = (4096, 4096),
    backend: str | None = None,
) -> Plan:
    kind = device.split(":", 1)[0]
    if kind == "cpu":
        raise VosrRefused(
            "VOSR 2.0 is too slow on the CPU. Choose an Apple, NVIDIA or AMD graphics device."
        )
    if kind not in ("cuda", "mps"):
        raise VosrRefused("VOSR 2.0 runs on Apple, NVIDIA and AMD graphics.")
    catalog_model = PHOTO_CATALOG_BY_ID.get(MODEL_ID)
    min_mac_gb = (
        (
            catalog_model.min_unified_memory_gb
            if catalog_model is not None
            else MIN_UNIFIED_MEMORY_GB
        )
        if min_unified_memory_gb is None
        else min_unified_memory_gb
    )
    if kind == "mps" and total_ram is not None and total_ram < min_mac_gb * GIB:
        raise VosrRefused(
            f"VOSR 2.0 needs a Mac with at least {min_mac_gb} GB of memory. "
            f"This one has {total_ram / GIB:.0f} GB."
        )
    if gpu_free is None:
        raise VosrRefused("VOSR 2.0 could not read the GPU's available graphics memory.")
    resolved = backend if backend is not None else backend_for(device)
    ladder = plan_ladder(vae_tile=vae_tile, output_shape=output_shape, backend=resolved)
    pixels = output_shape[0] * output_shape[1]
    # Metal and host weights share the same physical memory. The measured
    # small-output process footprint for host-resident offload fits within 6 GiB,
    # before full-image buffers. Disk-staged plans (mapped / mapped_compact) only
    # load one component at a time and check both pools against plan.need_bytes.
    host_need = (
        MPS_OFFLOAD_RAM + 80 * pixels
        if kind == "mps"
        else OFFLOAD_RAM + 80 * max(0, pixels - ACCOUNTED_PIXELS)
    )
    effective_gpu = min(gpu_free, ram_free) if kind == "mps" else gpu_free
    fitting = [
        plan
        for plan in ladder
        if plan.need_bytes <= effective_gpu
        and (not plan.offload or plan.stage_from_disk or ram_free >= host_need)
    ]
    if fitting:
        return next((plan for plan in fitting if plan.lossless), fitting[0])
    if kind == "mps":
        need = minimum_unified_need(ladder, host_need)
        raise VosrRefused(
            f"VOSR 2.0 needs {kandinsky_sr._ceil_tenths_gb(need)} GB of free memory on this Mac. "
            f"{kandinsky_sr._floor_tenths_gb(effective_gpu)} GB is free now. Use Faithful."
        )
    minimum = min(plan.need_bytes for plan in ladder)
    if gpu_free < minimum:
        raise VosrRefused(
            f"VOSR 2.0 needs at least {minimum / GIB:.2f} GiB of free graphics memory. "
            f"This GPU has {gpu_free / GIB:.2f} GiB free. Close other programs that use the GPU. Use Faithful."
        )
    raise VosrRefused(
        f"VOSR 2.0 has {gpu_free / GIB:.2f} GiB of free graphics memory. "
        f"The plans that fit need about {host_need / GIB:.2f} GiB of available system memory. "
        f"This computer has {ram_free / GIB:.2f} GiB available. Close other programs. Use Faithful."
    )


def factor_for(kind: str, scale: int | None) -> int:
    if kind != "upscale":
        raise VosrRefused("VOSR 2.0 runs as the primary photo Upscale model.")
    if scale is None:
        return 4
    if not 2 <= scale <= 4:
        raise VosrRefused("VOSR 2.0 runs at 2× or 4×. Choose an upscale above the original size.")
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


VOSR_CUDA_DTYPE_ENV = "LOCALSR_VOSR_CUDA_DTYPE"


def configure_device(device: Any) -> tuple[Any, bool]:
    """Apply lane 56's ROCm defaults and choose compute dtype and kernel policy."""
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
        # VOSR keeps QwenVAE in FP32 and was verified in FP16 on Radeon VII (gfx906).
        dtype = choose_cuda_bf16_dtype(
            device,
            fp16_safe=True,
            env_var=VOSR_CUDA_DTYPE_ENV,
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
    from localsr.image_models.vosr.engine import load_bundle

    if str(device).split(":", 1)[0] == "mps" and is_legacy_apple_silicon_macos():
        raise VosrRefused(LEGACY_APPLE_SILICON_MACOS_REASON)
    target = torch.device(device)
    if target.type not in ("cuda", "mps"):
        choose_plan(device, None, 0, vae_tile=vae_tile)
    issue = runtime_issue()
    if issue is not None:
        raise VosrRefused(issue)
    if not vae_tile and max(output_height, output_width) > MAX_UNTILED_EDGE:
        raise VosrRefused(
            f"VOSR 2.0's whole-image VAE is limited to {MAX_UNTILED_EDGE} pixels on either output "
            "edge. Choose a smaller output or another model."
        )
    dtype, math = configure_device(target)
    engine.release_gpu_memory_limit(target)
    release_recover = getattr(engine, "release_recover_cache", None)
    if callable(release_recover):
        release_recover()
    key = str(directory)
    cached = engine.loaded_entry(key)
    if cached is not None and cached[1:3] != (target, dtype):
        cached = None
        engine.release_model(key)
    held = kandinsky_sr.held_device_bytes(cached[0], target) if cached is not None else 0
    if cached is not None and target.type == "mps":
        held += getattr(cached[0], "mlx_bytes", 0)
    budget, reason = kandinsky_sr.memory_reading(device, held_bytes=held)
    vm = psutil.virtual_memory()
    host_budget = vm.available
    if cached is not None:
        host_budget += kandinsky_sr.held_device_bytes(cached[0], torch.device("cpu"))
        host_budget += cached[0].host_block_bytes
    plan = choose_plan(
        device,
        budget,
        host_budget,
        vae_tile=vae_tile,
        total_ram=vm.total,
        min_unified_memory_gb=model.min_unified_memory_gb,
        output_shape=(output_height, output_width),
    )
    if log:
        log(plan.sentence())
        log(f"VOSR 2.0 admission uses {reason}.")
    backend = f"vosr-{target.type}"
    if cached is not None:
        pipeline = cached[0]
        if (
            pipeline.offload,
            pipeline.stream_blocks,
            pipeline.vae_tile,
            getattr(pipeline, "stage_from_disk", False),
        ) == (
            plan.offload,
            plan.stream_blocks,
            plan.vae_tile,
            plan.stage_from_disk,
        ):
            engine.keep_loaded(key, pipeline, target, dtype, backend)
            return pipeline
        del cached, pipeline
        engine.release_model(key)
        kandinsky_sr.empty_device_cache(device)
    paths = {item.role: directory / item.filename for item in model.files}
    pipeline = kandinsky_sr._bounded(
        "Loading VOSR 2.0",
        kandinsky_sr.LOAD_SECONDS,
        lambda: load_bundle(
            paths,
            target,
            dtype,
            vae_tile=plan.vae_tile,
            offload=plan.offload,
            stream_blocks=plan.stream_blocks,
            stage_from_disk=plan.stage_from_disk,
            math_sdpa=math,
            cancel_event=cancel_event,
        ),
        cancel_event,
        status,
    )
    engine.keep_loaded(key, pipeline, target, dtype, backend)
    return pipeline


def run_into(
    pipeline: Any,
    image: Any,
    factor: int,
    target: np.ndarray,
    *,
    on_tile_started: Callable[[int, int], None],
    on_tile_done: Callable[[Any, np.ndarray, int, int], None],
    cancel_event: Event | None = None,
    status: Callable[[str], None] | None = None,
) -> int:
    from localsr.image_models.vosr.engine import check_cancel
    from localsr.image_models.vosr.tiling import AE_FACTOR

    def progress(phase: str, done: int, total: int) -> None:
        if status:
            status(f"{phase} ({done} of {total})" if done else phase)

    pixels, grid = pipeline.run(image, factor, cancel_event=cancel_event, on_step=progress)
    check_cancel(cancel_event)
    height, width = pixels.shape[-2:]
    edge = grid.edge * AE_FACTOR
    finished = []
    try:
        index = 0
        for row, top in enumerate(grid.tops):
            check_cancel(cancel_event)
            y = top * AE_FACTOR
            bottom = grid.tops[row + 1] * AE_FACTOR if row + 1 < len(grid.tops) else height
            kandinsky_sr._store_rows(target, y, pixels[:, y:bottom])
            for left in grid.lefts:
                x = left * AE_FACTOR
                h, w = min(edge, height - y), min(edge, width - x)
                if h <= 0 or w <= 0:
                    continue
                finished.append((x, y, w, bottom - y))
                index += 1
                on_tile_started(index, grid.count)
                shown = pixels[:, y : y + h, x : x + w].mul(255).round().byte().numpy()
                on_tile_done(kandinsky_sr._TileBox(x, y, w, h), shown, index, grid.count)
    except InterruptedError as error:
        error.finished = finished
        error.total = grid.count
        raise
    return grid.count


def photo_model(model_id: str) -> CatalogPhotoModel | None:
    return PHOTO_CATALOG_BY_ID.get(model_id) if model_id == MODEL_ID else None
