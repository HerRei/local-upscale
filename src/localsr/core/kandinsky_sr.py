"""Kandinsky ImageSR 2.0 (Labs) as a photo job's main model.

The bundle is checked against the catalog, admitted for the job's device from the memory it
was measured to need, loaded once and kept in the engine's model cache, and run over the
photo in its own 1024 px output tiles; finished rows go straight into the job's output file.
The model itself lives in ``localsr.image_models.kandinsky_sr``.
"""

from __future__ import annotations

import gc
import os
import platform
import sys
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any

from localsr.core.disk_space import DiskFullError

if TYPE_CHECKING:
    import numpy as np
from localsr.core.memory_errors import Refusal
from localsr.core.model_catalog import (
    PHOTO_CATALOG_BY_ID,
    CatalogPhotoModel,
    ModelStore,
    default_model_directory,
)
from localsr.core.preparation import PreparationTimeout, bounded_preparation

FEATURE = "image_kandinsky_sr"
# What a result says when a whole tile did not fit and the VAE worked in its own tiles.
VAE_TILES_NOTE = (
    "Kandinsky ImageSR ran its VAE in 512-pixel parts because a whole tile did not fit in "
    "memory; the result can differ slightly where those parts meet."
)
CREATIVITY_PARAM = "creativity"
GIB = 1024**3
# Hashing a 4-8 GB bundle is local disk work; the limits only catch a drive that stopped
# answering (the worker's BUNDLE_CHECK_SECONDS and BUNDLE_LOAD_SECONDS).
CHECK_SECONDS = 600.0
LOAD_SECONDS = 900.0
# Devices whose PyTorch backend the model runs on; ROCm is PyTorch's CUDA device.
SUPPORTED_DEVICES = ("mps", "cuda", "cpu")
# Apple GPUs: the release's BF16 (docs/models/kandinsky-imagesr.md has the measurements).
MPS_DTYPE = "bf16"
MLX_MIN_BYTES = 8 * GIB

_stores: dict[str, ModelStore] = {}
_stores_lock = threading.Lock()


class KandinskyRefused(Refusal, ValueError):
    """The job cannot run here; the message says why and what to change."""


def photo_model(model_id: str) -> CatalogPhotoModel | None:
    """The catalog's Kandinsky ImageSR variant named ``model_id``, or None."""
    model = PHOTO_CATALOG_BY_ID.get(model_id)
    return model if model is not None and model.engine_kind == "kandinsky_sr" else None


def shown_name(model: CatalogPhotoModel) -> str:
    """The variant's name in a sentence: without the library's " — Labs"."""
    return model.name.split(" — ", 1)[0]


def _version(distribution: str) -> tuple[int, int] | None:
    from importlib.metadata import PackageNotFoundError, version

    try:
        return tuple(int(part) for part in version(distribution).split(".")[:2])  # type: ignore[return-value]
    except (PackageNotFoundError, ValueError):
        return None


def runtime_issue() -> str | None:
    """Why this engine cannot run Kandinsky ImageSR, or None when it can. Reads installed
    versions only, so listing the engine's features imports neither PyTorch nor Diffusers."""
    for module in ("gguf", "safetensors"):
        if find_spec(module) is None:
            return f"Kandinsky ImageSR needs {module}, which this engine does not include."
    torch_version = _version("torch")
    if torch_version is None or torch_version < (2, 5):
        # The DirectML engine pins an older PyTorch that modern Diffusers cannot run on.
        return "Kandinsky ImageSR needs PyTorch 2.5 or newer in the engine."
    diffusers_version = _version("diffusers")
    if diffusers_version is None or diffusers_version < (0, 38):
        # Diffusers 0.38 brings the Kandinsky 5 blocks the model is built from.
        return "Kandinsky ImageSR needs Diffusers 0.38 or newer in the engine."
    return None


@dataclass(frozen=True)
class Admission:
    """Where and how the job runs: the device, the compute and VAE dtypes."""

    device: Any
    compute_dtype: Any
    vae_dtype: Any
    backend_id: str

    @property
    def dtype_name(self) -> str:
        return str(self.compute_dtype).removeprefix("torch.")


def _dtypes(kind: str, precision: str, quantized: bool) -> tuple[str, str]:
    """(compute, VAE) dtype names for a device kind and the job's precision setting."""
    if kind == "cpu":
        # BF16 weights stay BF16 (twice the memory in FP32); Q8_0 expands to FP32 per layer.
        return ("bf16", "fp32") if not quantized else ("fp32", "fp32")
    if precision in ("fp16", "bf16"):
        return precision, precision
    return (MPS_DTYPE, MPS_DTYPE) if kind == "mps" else ("bf16", "bf16")


def _release_cuda_cache(device: str) -> None:
    """Hand the allocator's unused blocks of a CUDA or ROCm GPU back to the driver.

    The driver counts the blocks PyTorch keeps after a released model as used, so the check
    that reads the free memory would refuse a job that fits (a second job after one that ran
    another model, on a 16 GB card, saw about 7 GiB free of the 11.5 GiB it needs).
    """
    import torch

    gc.collect()
    index = torch.device(device).index
    if index is None:
        torch.cuda.empty_cache()
    else:
        with torch.cuda.device(index):
            torch.cuda.empty_cache()


def _cuda_index(device: str) -> int:
    import torch

    index = torch.device(device).index
    return torch.cuda.current_device() if index is None else index


def _cuda_supports_bf16(device: str) -> bool:
    import torch

    with torch.cuda.device(torch.device(device)):
        return torch.cuda.is_bf16_supported()


def empty_device_cache(device: str) -> None:
    """Collect unreachable Python objects and flush PyTorch's allocator cache for ``device``."""
    import torch

    from localsr.core.hardware import mps_usable

    gc.collect()
    kind = device.split(":", 1)[0]
    if kind == "cuda" and torch.cuda.is_available():
        _release_cuda_cache(device)
    elif kind == "mps" and mps_usable():
        torch.mps.empty_cache()
    elif kind == "xpu":
        xpu = getattr(torch, "xpu", None)
        if xpu is not None and xpu.is_available():
            xpu.empty_cache()


def bundle_weights_bytes(model: CatalogPhotoModel) -> int:
    """On-disk weight bytes of ``model`` (matches its resident footprint in memory)."""
    return sum(file.size_bytes for file in model.files)


def bundle_peak_bytes(model: CatalogPhotoModel, device_kind: str) -> int:
    """Measured peak memory for ``model`` on ``device_kind``."""
    return model.peak_vram_bytes if device_kind == "cuda" else model.peak_memory_bytes


def can_keep_resident(
    model: CatalogPhotoModel,
    device: str,
    precision: str,
    *,
    loaded_device: Any,
    loaded_compute_dtype: Any = None,
    loaded_vae_dtype: Any = None,
    preprocess_peak_bytes: int = 0,
    safe_memory: bool = True,
    free_memory: int | None = None,
    mps_cap_bytes: int | None = None,
    cuda_bf16: bool | None = None,
    empty_cache: Callable[[str], None] | None = None,
) -> bool:
    """Whether an already-loaded bundle may stay resident while preprocess fix stages run.

    Flushes the device allocator cache before reading free memory, then checks that free
    memory covers at least the larger of the bundle's peak headroom above its resident
    weights (``bundle_peak - bundle_weights``) and the fix step's peak, and on Apple GPUs
    that the resident bundle plus the fix fit inside the Spandrel Metal cap.
    """
    import psutil
    import torch

    from localsr.core.edit_memory import read_host_memory
    from localsr.core.hardware import mps_usable
    from localsr.core.inference import mps_memory_fraction
    from localsr.image_models.kandinsky_sr.engine import COMPUTE_DTYPES

    kind = device.split(":", 1)[0]
    if kind not in SUPPORTED_DEVICES or (kind == "cpu" and model.gpu_only):
        return False
    target_device = torch.device(device)
    if loaded_device != target_device:
        return False
    compute_name, vae_name = _dtypes(kind, precision, model.quantized)
    if kind == "cuda" and compute_name == "bf16":
        supported = _cuda_supports_bf16(device) if cuda_bf16 is None else cuda_bf16
        if not supported:
            compute_name, vae_name = "fp16", "fp16"
    if loaded_compute_dtype is not None and loaded_compute_dtype != COMPUTE_DTYPES[compute_name]:
        return False
    if loaded_vae_dtype is not None and loaded_vae_dtype != COMPUTE_DTYPES[vae_name]:
        return False

    (empty_cache or empty_device_cache)(device)

    if free_memory is None:
        if kind == "cuda":
            free_memory = int(torch.cuda.mem_get_info(_cuda_index(device))[0])
        elif kind == "mps":
            host_memory = read_host_memory(unified=True)
            if host_memory.pressure == "critical":
                return False
            free_memory = host_memory.free_ram
        else:
            free_memory = int(psutil.virtual_memory().available)

    resident = bundle_weights_bytes(model)
    peak = bundle_peak_bytes(model, kind)
    required_free = max(max(0, peak - resident), max(0, int(preprocess_peak_bytes)))
    if free_memory < required_free:
        return False

    if kind == "mps" and preprocess_peak_bytes > 0:
        if mps_cap_bytes is None and mps_usable():
            recommended: Callable[[], int] | None = getattr(
                torch.mps, "recommended_max_memory", None
            )
            if callable(recommended):
                mps_cap_bytes = int(int(recommended()) * mps_memory_fraction(safe_memory))
        if mps_cap_bytes is not None and resident + preprocess_peak_bytes > mps_cap_bytes:
            return False

    return True


def admit(
    model: CatalogPhotoModel,
    device: str,
    precision: str,
    *,
    loaded_on: Any = None,
    total_ram: int | None = None,
    cuda_free: int | None = None,
    cuda_bf16: bool | None = None,
) -> Admission:
    """Admit a job for ``device`` from the memory ``model`` needs there.

    Apple GPUs share the Mac's memory: the Mac must have ``min_unified_memory_gb``. A CUDA or
    ROCm GPU needs room for the smallest memory plan (lowmem.py; ``load`` picks the plan) free
    when the job starts, unless the engine already holds the model there (``loaded_on``): its
    weights are then part of what is in use. The CPU needs the measured peak in RAM.
    ``total_ram``, ``cuda_free`` and ``cuda_bf16`` replace the readings in tests.
    """
    import psutil
    import torch

    from localsr.image_models.kandinsky_sr.engine import COMPUTE_DTYPES
    from localsr.image_models.kandinsky_sr.lowmem import choose_plan

    kind = device.split(":", 1)[0]
    if kind not in SUPPORTED_DEVICES:
        raise KandinskyRefused(
            f"{shown_name(model)} runs on Apple, NVIDIA and AMD graphics or on the CPU. "
            "Choose one of those devices, or another model."
        )
    if kind == "cpu" and model.gpu_only:
        raise KandinskyRefused(
            f"{shown_name(model)} is too slow on the CPU to run there: one 1024-pixel tile took "
            "minutes on a fast CPU. Choose an Apple, NVIDIA or AMD graphics device."
        )
    ram = int(psutil.virtual_memory().total) if total_ram is None else int(total_ram)
    if kind == "mps":
        # A Mac sold as 16 GB reports 16 GiB.
        if ram < model.min_unified_memory_gb * GIB:
            raise KandinskyRefused(
                f"{shown_name(model)} needs a Mac with at least {model.min_unified_memory_gb} GB of "
                f"memory; this one has {ram / GIB:.0f} GB."
            )
    elif kind == "cuda" and loaded_on != torch.device(device):
        if cuda_free is None:
            _release_cuda_cache(device)
            cuda_free = int(torch.cuda.mem_get_info(_cuda_index(device))[0])
        plan, need = choose_plan(
            cuda_free, quantized=model.quantized, resident_peak_bytes=model.peak_vram_bytes
        )
        if plan is None:
            raise KandinskyRefused(_graphics_memory_refusal(model, need, cuda_free))
    elif kind == "cpu" and ram < model.peak_memory_bytes + 2 * GIB:
        raise KandinskyRefused(
            f"{shown_name(model)} needs about {(model.peak_memory_bytes + 2 * GIB) / GIB:.0f} GB of "
            f"memory on the CPU; this computer has {ram / GIB:.0f} GB."
        )
    compute, vae = _dtypes(kind, precision, model.quantized)
    if kind == "cuda" and compute == "bf16":
        supported = _cuda_supports_bf16(device) if cuda_bf16 is None else cuda_bf16
        if not supported:
            compute, vae = "fp16", "fp16"
    return Admission(
        device=torch.device(device),
        compute_dtype=COMPUTE_DTYPES[compute],
        vae_dtype=COMPUTE_DTYPES[vae],
        backend_id=f"kandinsky-{kind}",
    )


def _graphics_memory_refusal(model: CatalogPhotoModel, need: int, free: int) -> str:
    return (
        f"{shown_name(model)} needs about {need / GIB:.1f} GB of free graphics memory; "
        f"{free / GIB:.1f} GB is free on this GPU. Close other programs that use it"
        + (", or choose the Q8 variant." if not model.quantized else ".")
    )


# ----- the memory plan ------------------------------------------------------------------------


@dataclass(frozen=True)
class MemoryChoice:
    """The memory plan (lowmem.LowMemoryPlan) a load uses, what it needs and why."""

    plan: Any
    need_bytes: int
    resident_need_bytes: int
    reason: str
    # No plan fit: the smallest runs anyway, and its VAE falls back to tiles if it must.
    short: bool = False

    def sentence(self, model: CatalogPhotoModel) -> str:
        """The job log's line."""
        resident = (
            ""
            if self.plan.is_resident
            else f"; resident needs about {self.resident_need_bytes / GIB:.1f} GB"
        )
        short = (
            "; no plan fits, so the smallest runs and its VAE may work in parts"
            if self.short
            else ""
        )
        return (
            f"{shown_name(model)} memory plan: {self.plan} (needs about "
            f"{self.need_bytes / GIB:.1f} GB; {self.reason}{resident}{short})."
        )


def memory_reading(device: str, *, held_bytes: int = 0) -> tuple[int | None, str]:
    """The memory a Kandinsky load may use on ``device`` and what that number is, or None
    when the backend cannot say. ``held_bytes`` (the loaded bundle's own tensors there) count
    as free: they are what the plan decides about.

    CUDA and ROCm: the selected GPU's free memory once PyTorch's cache went back to the
    driver. Apple GPUs: Metal's recommended working set less what this process holds there.
    The CPU: the available RAM.
    """
    import psutil
    import torch

    from localsr.core.hardware import mps_usable

    kind = device.split(":", 1)[0]
    empty_device_cache(device)
    try:
        if kind == "cuda":
            free = int(torch.cuda.mem_get_info(_cuda_index(device))[0])
            where = f"free on {device}"
        elif kind == "mps" and mps_usable():
            free = int(torch.mps.recommended_max_memory()) - int(
                torch.mps.driver_allocated_memory()
            )
            where = "of the GPU's working set free on mps"
        else:
            free = int(psutil.virtual_memory().available)
            where = "of RAM available"
    except (AssertionError, AttributeError, RuntimeError) as error:
        return None, f"{device} did not say how much memory is free ({error})"
    free = max(0, free + max(0, int(held_bytes)))
    return free, f"{free / GIB:.1f} GB {where}"


def held_device_bytes(pipeline: Any, device: Any) -> int:
    """Bytes of ``pipeline``'s tensors on ``device`` (a streamed bundle's host blocks are
    plain attributes, not counted)."""
    held: dict[int, int] = {}
    for tensor in list(pipeline.parameters()) + list(pipeline.buffers()):
        where = tensor.device
        if where.type == device.type and device.index in (None, where.index):
            held[id(tensor)] = tensor.numel() * tensor.element_size()
    return sum(held.values())


def _resident_peak(model: CatalogPhotoModel, kind: str) -> int | None:
    """The catalog's measured peak where it bounds what ``memory_reading`` reads: a CUDA or
    ROCm GPU's memory, the CPU's RAM. On Apple GPUs ``peak_memory_bytes`` is the Mac's whole
    footprint, not the Metal working set: lowmem.py's Metal measurement decides there."""
    if kind == "cuda":
        return model.peak_vram_bytes
    if kind == "cpu":
        return model.peak_memory_bytes
    return None


def choose_memory_plan(
    model: CatalogPhotoModel, device: str, budget: int | None, reason: str
) -> MemoryChoice:
    """The first plan of the device's ladder (lowmem.py) that fits ``budget`` bytes; resident
    when the device could not say (None). When none fits, a CUDA or ROCm GPU is refused, as
    admission refuses it; Apple GPUs and the CPU, which admission judges by the computer's
    memory, run the smallest plan."""
    from localsr.image_models.kandinsky_sr.lowmem import (
        LowMemoryPlan,
        choose_plan,
        plan_ladder,
        plan_need_bytes,
    )

    kind = device.split(":", 1)[0]
    peak = _resident_peak(model, kind)
    ladder = plan_ladder(kind, quantized=model.quantized)
    resident_need = peak or plan_need_bytes(*ladder[0], quantized=model.quantized, device_kind=kind)
    if budget is None:
        return MemoryChoice(LowMemoryPlan(), resident_need, resident_need, reason)
    plan, need = choose_plan(
        budget, quantized=model.quantized, resident_peak_bytes=peak, device_kind=kind
    )
    if plan is not None:
        return MemoryChoice(plan, need, resident_need, reason)
    if kind == "cuda":
        raise KandinskyRefused(_graphics_memory_refusal(model, need, budget))
    return MemoryChoice(ladder[-1][0], need, resident_need, reason, short=True)


def _store() -> ModelStore:
    root = str(default_model_directory())
    with _stores_lock:
        store = _stores.get(root)
        if store is None:
            store = _stores[root] = ModelStore(root)
        return store


def _bounded(name: str, limit: float, work, cancel_event, status):
    try:
        return bounded_preparation(
            name,
            limit,
            work,
            fallback="the job stops",
            slot="kandinsky-bundle",
            cancel_event=cancel_event,
            status=status,
        )
    except PreparationTimeout as error:
        raise RuntimeError(
            f"{error}. LocalSR stopped the job; check that the drive holding the models "
            "is connected, then try again."
        ) from error


def verify_bundle(
    model: CatalogPhotoModel,
    supplied: str,
    *,
    cancel_event: threading.Event | None = None,
    status: Callable[[str], None] | None = None,
    store: ModelStore | None = None,
) -> Path:
    """The bundle directory, after it matched the catalog's place and SHA-256 digests."""
    store = store or _store()
    try:
        directory = Path(supplied).resolve(strict=True)
        expected = store.bundle_dir_for(model).resolve(strict=True)
    except OSError as error:
        raise FileNotFoundError(
            f"{shown_name(model)} is not installed. Download it in the model library."
        ) from error
    if directory != expected:
        raise ValueError(f"The {shown_name(model)} path does not match the trusted catalog.")
    if not _bounded(
        f"Checking the {shown_name(model)} files",
        CHECK_SECONDS,
        lambda: store.is_bundle_installed(model),
        cancel_event,
        status,
    ):
        raise ValueError(
            f"{shown_name(model)} failed its catalog SHA-256 check. LocalSR refused to load it; "
            "remove it in the model library and download it again."
        )
    return directory


def bundle_files(model: CatalogPhotoModel, directory: Path) -> tuple[Path, Path]:
    """(transformer, VAE) paths of a verified bundle."""
    roles = {file.role: directory / file.filename for file in model.files}
    return roles["transformer"], roles["vae"]


def _apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def _mlx_available() -> bool:
    from localsr.core.video_engines import mlx_installed, mlx_usable

    if not mlx_installed() or not mlx_usable():
        return False
    try:
        from mlx import core as mx

        return mx.is_available(mx.gpu)
    except (ImportError, OSError, RuntimeError):
        return False


def _use_mlx(model: CatalogPhotoModel, device: str, budget: int | None) -> bool:
    return (
        device == "mps"
        and model.quantized
        and budget is not None
        and budget >= MLX_MIN_BYTES
        and os.getenv("LOCALSR_KANDINSKY_MLX", "1") == "1"
        and _apple_silicon()
        and _mlx_available()
    )


def load(
    engine: Any,
    model: CatalogPhotoModel,
    directory: Path,
    admission: Admission,
    *,
    cancel_event: threading.Event | None = None,
    status: Callable[[str], None] | None = None,
    memory_budget: int | None = None,
    log: Callable[[str], None] | None = None,
):
    """The loaded bundle under the memory plan the device's memory allows (lowmem.py): the
    engine's cached one when it runs on the same device and dtype with that plan, else a fresh
    load that replaces it in the cache. Where the resident plan fits, the bundle loads exactly
    as before the plans existed. ``memory_budget`` (bytes) caps the device's reading, so tests
    can stand in for a smaller GPU; ``log`` gets the plan and why."""
    import torch

    from localsr.core.rocm_env import configure_rocm_env_for_device
    from localsr.image_models.kandinsky_sr.engine import load_bundle, load_mlx_bundle
    from localsr.image_models.kandinsky_sr.lowmem import LowMemoryPlan

    configure_rocm_env_for_device(
        admission.device.type, getattr(admission.device, "index", None), torch_module=torch
    )

    release_limit = getattr(engine, "release_gpu_memory_limit", None)
    if callable(release_limit):
        release_limit(admission.device)
    key = str(directory)
    cached = engine.loaded_entry(key)
    if cached is not None and not (
        cached[1] == admission.device
        and cached[2] == admission.compute_dtype
        and getattr(cached[0], "vae_dtype", None) == admission.vae_dtype
    ):
        cached = None
        engine.release_model(key)
    device = str(admission.device)
    held = held_device_bytes(cached[0], admission.device) if cached is not None else 0
    budget, reason = memory_reading(device, held_bytes=held)
    if memory_budget is not None and (budget is None or memory_budget < budget):
        budget, reason = int(memory_budget), f"the memory budget of {memory_budget / GIB:.1f} GB"
    choice = choose_memory_plan(model, device, budget, reason)
    use_mlx = admission.dtype_name == "bfloat16" and _use_mlx(model, device, budget)
    if cached is not None:
        cached_mlx = getattr(cached[0], "uses_mlx", False)
        plan_matches = (getattr(cached[0], "low_memory", None) or LowMemoryPlan()) == choice.plan
        if use_mlx and cached_mlx:
            if log is not None:
                log(f"{shown_name(model)} uses the cached MLX ConvRot Q8 transformer on Apple GPU.")
            engine.keep_loaded(key, cached[0], cached[1], cached[2], "kandinsky-mlx")
            return cached[0]
        if not use_mlx and not cached_mlx and plan_matches:
            if log is not None:
                log(choice.sentence(model))
            engine.keep_loaded(key, cached[0], cached[1], cached[2], admission.backend_id)
            return cached[0]
        del cached
        engine.release_model(key)
        empty_device_cache(device)

    transformer_path, vae_path = bundle_files(model, directory)
    if use_mlx:
        # A cached MLX pipeline can be reused down to this budget on later jobs.
        fallback_plan = choose_memory_plan(model, device, MLX_MIN_BYTES, reason).plan
        try:
            pipeline = _bounded(
                "Preparing Kandinsky ImageSR MLX",
                LOAD_SECONDS,
                lambda: load_mlx_bundle(
                    transformer_path,
                    vae_path,
                    device=admission.device,
                    compute_dtype=admission.compute_dtype,
                    vae_dtype=admission.vae_dtype,
                    fallback_plan=fallback_plan,
                    cancel_event=cancel_event,
                    status=status,
                ),
                cancel_event,
                status,
            )
        except InterruptedError:
            raise
        except (DiskFullError, ImportError, OSError, RuntimeError, ValueError) as error:
            if log is not None:
                log(f"Kandinsky ImageSR MLX could not start. Using PyTorch MPS. {error}")
        else:
            if log is not None:
                log(f"{shown_name(model)} uses the MLX ConvRot Q8 transformer on Apple GPU.")
            engine.keep_loaded(
                key, pipeline, admission.device, admission.compute_dtype, "kandinsky-mlx"
            )
            return pipeline

    if log is not None:
        log(choice.sentence(model))
    pipeline = _bounded(
        f"Loading {shown_name(model)}",
        LOAD_SECONDS,
        lambda: load_bundle(
            transformer_path,
            vae_path,
            quantized=model.quantized,
            device=admission.device,
            compute_dtype=admission.compute_dtype,
            vae_dtype=admission.vae_dtype,
            cancel_event=cancel_event,
            plan=None if choice.plan.is_resident else choice.plan,
        ),
        cancel_event,
        status,
    )
    engine.keep_loaded(
        key, pipeline, admission.device, admission.compute_dtype, admission.backend_id
    )
    if log is not None and admission.device.type == "cuda" and getattr(torch.version, "hip", None):
        log(f"{shown_name(model)} attention kernel: {pipeline.sdpa_kernel_name()}.")
    return pipeline


def creativity_of(params: Mapping[str, Any]) -> int:
    """The stage's creativity, the release default (4) when it names none."""
    from localsr.image_models.kandinsky_sr import DEFAULT_CREATIVITY

    value = params.get(CREATIVITY_PARAM, DEFAULT_CREATIVITY)
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 8:
        raise ValueError(f"Creativity must be a whole number from 0 to 8, not {value!r}.")
    return value


@dataclass(frozen=True)
class _TileBox:
    """A finished tile in the progress messages' terms."""

    out_x: int
    out_y: int
    out_w: int
    out_h: int


def tile_work_scale(
    height: int, width: int, factor: int, tile_size: int, *, reduce_overlap: bool = False
) -> float:
    """How much of the picture one pixel of a reported tile box is worth.

    Overlapping tile boxes add up to more than the output area. Scale their reported work
    to the output area so the progress bar reaches 100 % on the last tile.
    """
    from localsr.image_models.kandinsky_sr import plan_tiles

    plan = plan_tiles(height, width, factor, tile_size=tile_size, reduce_overlap=reduce_overlap)
    out_width, out_height = plan.output_width, plan.output_height
    boxes = sum(
        (min(left * factor + tile_size, out_width) - min(left * factor, out_width))
        * (min(top * factor + tile_size, out_height) - min(top * factor, out_height))
        for top in plan.tops
        for left in plan.lefts
    )
    return out_width * out_height / boxes if boxes else 1.0


def _store_rows(target: np.ndarray, top: int, pixels: Any) -> None:
    """Write finished rows (3, n, W float 0..1) into an 8- or 16-bit output, rounded as every
    LocalSR output is."""
    import numpy as np
    import torch

    rows = pixels.clamp(0.0, 1.0)
    if target.dtype == np.uint16:
        values = rows.mul(65535.0).round().to(torch.int32).numpy()
        target[:, top : top + values.shape[1]] = values.astype(np.uint16, copy=False)
    else:
        target[:, top : top + rows.shape[1]] = rows.mul(255.0).round().byte().numpy()


def run_into(
    pipeline: Any,
    image: Any,
    factor: int,
    creativity: int,
    target: np.ndarray,
    *,
    on_tile_started: Callable[[int, int], None] | None = None,
    on_tile_done: Callable[[_TileBox, np.ndarray, int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[list[tuple[int, int, int, int]], int]:
    """Run ``pipeline`` over ``image`` (C, H, W float) into ``target`` (3, H*f, W*f).

    Returns the finished rows as (x, y, width, height) boxes and the tile count. A stop raises
    InterruptedError with ``finished`` and ``total`` attributes for a partial save. Each band
    of finished rows (one tile row's) comes as one box per tile column, so the boxes count the
    tiles that were kept, as every other tiled stop does.
    """
    from localsr.image_models.kandinsky_sr import plan_tiles

    height, width = int(image.shape[-2]), int(image.shape[-1])
    plan = plan_tiles(
        height,
        width,
        factor,
        tile_size=pipeline.tile_size,
        reduce_overlap=getattr(pipeline, "uses_mlx", False),
    )
    finished: list[tuple[int, int, int, int]] = []

    edges = [min(left * factor, width * factor) for left in plan.lefts] + [width * factor]

    def rows(done) -> None:
        _store_rows(target, done.top, done.pixels)
        height_done = int(done.pixels.shape[1])
        for left, right in zip(edges, edges[1:], strict=False):
            if right > left:
                finished.append((left, done.top, right - left, height_done))

    def tile_done(done) -> None:
        if on_tile_done is None:
            return
        pixels = done.pixels.clamp(0.0, 1.0).mul(255.0).round().byte().numpy()
        box = _TileBox(done.x, done.y, done.width, done.height)
        on_tile_done(box, pixels, done.index, done.total)

    try:
        pipeline.run(
            image,
            factor,
            creativity,
            rows=rows,
            tile_done=tile_done,
            tile_started=on_tile_started,
            cancel_event=cancel_event,
        )
    except InterruptedError as error:
        error.finished = list(finished)  # type: ignore[attr-defined]
        error.total = plan.count  # type: ignore[attr-defined]
        raise
    return finished, plan.count


def out_of_memory_message(model: CatalogPhotoModel, device: str) -> str:
    """What a job that ran out of memory on one tile says: the tile cannot get smaller."""
    if device.startswith("mps"):
        where = "this Mac's memory"
    elif device.startswith("cuda"):
        where = "the GPU's memory"
    else:
        where = "the computer's memory"
    advice = (
        "Close other programs and try again"
        if model.quantized
        else "Choose Kandinsky ImageSR 2.0 Q8, which needs about half the memory, or close "
        "other programs"
    )
    return (
        f"{shown_name(model)} works on fixed 1024-pixel tiles and one did not fit in {where}. "
        f"{advice}."
    )
