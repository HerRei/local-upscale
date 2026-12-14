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
OFFLOAD_HEADROOM = int(3.1 * GIB)
OFFLOAD_RAM = 8 * GIB
MIN_UNIFIED_MEMORY_GB = 16
VAE_TILE = 512
DEFAULT_VAE_TILE = VAE_TILE
MAX_UNTILED_EDGE = 1024


class VosrRefused(Refusal, ValueError):
    """VOSR cannot start on the current device or with the available memory."""


@dataclass(frozen=True)
class Plan:
    offload: bool
    vae_tile: int
    need_bytes: int

    def sentence(self) -> str:
        location = "CPU offload" if self.offload else "GPU resident"
        vae = f"{self.vae_tile}-pixel VAE tiles" if self.vae_tile else "whole-image VAE"
        return f"VOSR 2.0 uses {location} with {vae} (about {self.need_bytes / GIB:.1f} GB of GPU memory)."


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
) -> Plan:
    kind = device.split(":", 1)[0]
    if kind == "cpu":
        raise VosrRefused(
            "VOSR 2.0 is too slow on the CPU. Choose an Apple, NVIDIA or AMD graphics device."
        )
    if kind == "mps":
        if total_ram is not None and total_ram < MIN_UNIFIED_MEMORY_GB * GIB:
            raise VosrRefused(
                f"VOSR 2.0 needs a Mac with at least {MIN_UNIFIED_MEMORY_GB} GB of memory; "
                f"this one has {total_ram / GIB:.0f} GB."
            )
        resident = int((5.0 if vae_tile else 6.0) * GIB)
        if gpu_free is None:
            raise VosrRefused("VOSR 2.0 could not read the Mac's available graphics memory.")
        if gpu_free < resident:
            raise VosrRefused(
                f"VOSR 2.0 needs at least {resident / GIB:.1f} GB of free graphics memory. "
                f"This Mac has {gpu_free / GIB:.1f} GB available. Close other programs."
            )
        return Plan(False, vae_tile, resident)
    if kind != "cuda":
        raise VosrRefused("VOSR 2.0 runs on Apple, NVIDIA and AMD graphics.")
    if gpu_free is None:
        raise VosrRefused("VOSR 2.0 could not read the GPU's available graphics memory.")
    resident = int((5.0 if vae_tile else 6.0) * GIB)
    if gpu_free >= resident:
        return Plan(False, vae_tile, resident)
    if gpu_free < OFFLOAD_HEADROOM:
        raise VosrRefused(
            f"VOSR 2.0 needs at least {OFFLOAD_HEADROOM / GIB:.1f} GB of free graphics memory. "
            f"This GPU has {gpu_free / GIB:.1f} GB free. Close other programs that use the GPU."
        )
    if ram_free < OFFLOAD_RAM:
        raise VosrRefused(
            f"VOSR 2.0 CPU offload needs about {OFFLOAD_RAM / GIB:.0f} GB of available system "
            f"memory. This computer has {ram_free / GIB:.1f} GB available. Close other programs."
        )
    return Plan(True, vae_tile, OFFLOAD_HEADROOM)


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

    try:
        torch.zeros(1, device=device, dtype=torch.bfloat16)
    except (RuntimeError, TypeError):
        return False
    return True


def configure_device(device: Any) -> tuple[Any, bool]:
    """Apply lane 56's ROCm defaults and choose compute dtype and kernel policy."""
    import torch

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
                dtype = torch.float16
            math = rocm_sdpa_kernel_name(device.type, device.index, torch_module=torch).startswith(
                "rocm-math"
            )
        if dtype == torch.bfloat16 and not kandinsky_sr._cuda_supports_bf16(str(device)):
            dtype = torch.float16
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

    from localsr.image_models.vosr.engine import load_bundle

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
    key = str(directory)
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
    plan = choose_plan(device, budget, host_budget, vae_tile=vae_tile, total_ram=vm.total)
    if log:
        log(plan.sentence())
        log(f"VOSR 2.0 admission uses {reason}.")
    backend = f"vosr-{target.type}"
    if cached is not None:
        if cached[0].offload == plan.offload and cached[0].vae_tile == plan.vae_tile:
            engine.keep_loaded(key, cached[0], target, dtype, backend)
            return cached[0]
        del cached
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
