"""Remove reflections (Labs): WindowSeat, run tile by tile in the native editing runtime.

WindowSeat (Zakarin et al., HUAWEI Bayer Lab, Apache-2.0) is a LoRA on Qwen-Image-Edit-2509 that
removes what a pane of glass reflects in one model step: the photo's VAE latent goes into the
transformer at timestep 0.499 with a fixed learned text embedding, and the result is the latent
minus the transformer's output (``flow_step`` in the authors' ``windowseat_inference.py``).
LocalSR merged the LoRA into the base model and quantised the result; the catalog lists three
sizes (``edit_catalog.json``, kind ``step_model``, task ``dereflect``). The editing runtime, built
with LocalSR's patch (``packaging/patches``), runs one tile with ``--cond-file`` (the embedding,
so no text encoder is loaded) and ``--one-step`` (that single model call).

The photo is worked on as the authors' ``TilingDataset`` does by default
(``use_short_edge_tile=True``): square tiles as large as the photo's short edge and at least
768 px, at most four per axis with at least 64 px of overlap, each resized to 768 px for the
model and blended back with a triangular window. A photo whose short edge is under 768 px is
enlarged to it first and brought back to its own size at the end. How a tile's result returns to full resolution is ``tile_carry``: the model's picture where it
changed the photo, the photo minus the layer the model removed where it did not (so detail the
model did not touch stays the photo's own). ``tile_grid`` is the one
statement of that rule; ``tests/fixtures/dereflect_grid.json`` records it for the host's mirror
(``desktop/src-tauri/src/dereflect.rs``).
"""

from __future__ import annotations

import json
import math
import os
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from localsr.core.edit_memory import GIB, MAC_TIERS, EditMemory, EditPlan, reserve_for
from localsr.core.memory_errors import Refusal

if TYPE_CHECKING:
    import numpy as np

    from localsr.core.live_preview import RegionReport

STEP_ID = "dereflect"
# The engine feature the step needs (the registry's), listed only by `feature_available`.
FEATURE = "image_dereflect"

PROCESSING_RESOLUTION = 768
MAX_TILES_PER_AXIS = 4
MIN_OVERLAP = 64
# Cap the long edge when enlarging a narrow strip/banner to PROCESSING_RESOLUTION on its
# short edge, so extreme aspect ratios (e.g. 5000 x 1) do not allocate tens of GB.
MAX_UPSCALED_LONG_EDGE = 8192
# The authors' default: tiles of the photo's short edge (their --more-tiles switches it off).
SHORT_EDGE_TILES = True
# The authors' timestep 499 / 1000, as their bfloat16 transformer sees it (bf16(0.499)).
SIGMAS = "0.498046875,0"

# What the model's working buffers add to its weights for one 768 px tile beside a dedicated
# GPU: peak VRAM less the transformer's file size on a 16 GB RX 9060 XT (Vulkan, stable-
# diffusion.cpp 3f8527a with the prototype of the patch, 28 November 2026): 0.59 GiB with the
# Q4 mix, 0.64 with Q3 and 0.65 with Q2.
DISCRETE_ACTIVATIONS = int(0.66 * GIB)
# The least free graphics memory the step starts with. Weights that do not fit stream from
# system memory (--offload-to-cpu with --max-vram), slower: the Q8_0 master ran so on that card.
MIN_FREE_VRAM = 4 * GIB
# The memory budget one 768 px tile runs with on a Mac with Apple silicon, per bundle: the
# engine passes it to sd-cli as --max-vram (UNIFIED_MARGIN times it, 4.2 GiB), and sd-cli's peak
# physical footprint follows it (within 0.05 GiB). It is not the bundle's own peak: the weights
# stream from the memory-mapped file, so a smaller budget keeps fewer of them resident and
# costs no time. Measured on a 16 GB M1 Pro (Metal, VAE on the CPU, 30 November 2026), budgets
# from 2.1 to 7.85 GiB for Q2 and 3.15 to 9.6 GiB for Q3: a tile took 146 to 160 s at every
# budget (VAE encode 44 s, the model 44 s, decode 72 s; with the VAE on the GPU 668 s, so it
# stays on the CPU here) and the output tiles were byte-identical. At 7.85 GiB the Mac swapped
# and its free memory fell to 13 %; at 4.2 it stayed at 21 % or more. The footprints of 7.47
# GiB (Q2) and 9.56 GiB (Q3) measured on 29 November were those of an unlimited 10 GiB budget,
# with all weights resident. Only a measured bundle goes here; a bundle without an entry does
# not run on a Mac, its catalog entry has no min_unified_memory_gb, and with no entry at all the
# engine does not list the step there.
UNIFIED_PEAKS: dict[str, int] = {
    "windowseat_q2": int(4.0 * GIB),
    "windowseat_q3": int(4.0 * GIB),
}
UNIFIED_MARGIN = 1.05


@dataclass(frozen=True)
class TileGrid:
    """Square tiles over the picture the step works on (``width`` x ``height``: the photo, or
    the photo enlarged so its short edge is 768 px), each ``side`` px, as (x0, y0, x1, y1)."""

    width: int
    height: int
    side: int
    tiles: tuple[tuple[int, int, int, int], ...]


def _required_side(size: int) -> int:
    """The smallest side that covers ``size`` with at most four tiles and the least overlap
    (``_required_side_for_axis``)."""
    if MAX_TILES_PER_AXIS <= 1:
        return size
    return math.ceil((size + (MAX_TILES_PER_AXIS - 1) * MIN_OVERLAP) / MAX_TILES_PER_AXIS)


def _starts(size: int, side: int) -> list[int]:
    """Tile starts on one axis: a stride of side - overlap, the last tile flush with the edge
    (``_starts``)."""
    if size <= side:
        return [0]
    starts = list(range(0, size - side + 1, max(1, side - MIN_OVERLAP)))
    if starts[-1] != size - side:
        starts.append(size - side)
    return sorted(set(starts))


def tile_grid(width: int, height: int, *, short_edge: bool = SHORT_EDGE_TILES) -> TileGrid:
    """The tiles of a ``width`` x ``height`` photo (``TilingDataset.__init__``).

    The authors refuse a photo whose short edge is too small for four square tiles on its long
    axis (about 3.75 times as wide as high, or more); the step then takes tiles of the short
    edge and as many as the long axis needs.
    """
    if width <= 0 or height <= 0:
        raise ValueError("The photo has no pixels.")
    preferred = max(min(width, height), PROCESSING_RESOLUTION) if short_edge else None
    target = preferred or PROCESSING_RESOLUTION
    if width < target or height < target:
        scale = target / min(width, height)
        width = min(round(scale * width), MAX_UPSCALED_LONG_EDGE)
        height = min(round(scale * height), MAX_UPSCALED_LONG_EDGE)
    low = max(_required_side(width), _required_side(height), MIN_OVERLAP + 1)
    high = min(width, height)
    side = high if low > high else max(low, min(target, high))
    tiles = tuple(
        (x, y, x + side, y + side) for y in _starts(height, side) for x in _starts(width, side)
    )
    return TileGrid(width, height, side, tiles)


def tile_window(side: int) -> np.ndarray:
    """The triangular blending weights of one tile, ``side`` x ``side``, never under 1e-3."""
    import numpy as np

    ramp = 1.0 - np.abs(2.0 * np.arange(side, dtype=np.float64) / max(side - 1, 1) - 1.0)
    return np.clip(ramp[:, None] * ramp[None, :], 1e-3, None).astype(np.float32)


def resize(pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    """A height x width x channels float picture resized with Lanczos, channel by channel in
    32-bit float as the authors' ``_lanczos_resize_chw``, so a 16-bit photo keeps its depth."""
    import numpy as np
    from PIL import Image

    if pixels.shape[1] == width and pixels.shape[0] == height:
        return pixels.astype(np.float32, copy=False)
    planes = [
        np.asarray(
            Image.fromarray(np.ascontiguousarray(pixels[..., channel], dtype=np.float32)).resize(
                (width, height), Image.Resampling.LANCZOS
            ),
            dtype=np.float32,
        )
        for channel in range(pixels.shape[2])
    ]
    return np.stack(planes, axis=-1)


def working_picture(picture: np.ndarray, grid: TileGrid) -> np.ndarray:
    """The photo (height x width x 3, 0..1) at the size the grid covers."""
    return resize(picture, grid.width, grid.height)


def tile_input(work: np.ndarray, tile: tuple[int, int, int, int]) -> np.ndarray:
    """What the model gets for one tile: the tile at 768 x 768 px, 8-bit RGB."""
    import numpy as np

    x0, y0, x1, y1 = tile
    small = resize(work[y0:y1, x0:x1], PROCESSING_RESOLUTION, PROCESSING_RESOLUTION)
    return np.rint(np.clip(small, 0.0, 1.0) * 255.0).astype(np.uint8)


def tile_result(output: np.ndarray, side: int) -> np.ndarray:
    """The model's 768 px result for a tile, back at the tile's size (0..1 float)."""
    import numpy as np

    return resize(output.astype(np.float32) / 255.0, side, side)


# How a tile's result is carried back to the tile's size: "masked" (the default), or "direct"
# (the model's picture alone; kept for tests and diagnostics, no UI).
MIX = "masked"
# Where the model changed the picture (blurred |output - input| on luma, 8-bit levels) by less
# than CHANGE_LOW the photo minus the removed layer is taken, above CHANGE_HIGH the model's
# picture, smoothly between; the blur is BLUR_SIGMA px at the model's 768 px.
CHANGE_LOW = 3.0
CHANGE_HIGH = 8.0
BLUR_SIGMA = 4.0
LUMA = (0.299, 0.587, 0.114)


def gaussian(plane: np.ndarray, sigma: float) -> np.ndarray:
    """A separable Gaussian blur of a height x width float plane (reflected edges, radius 3 sigma)."""
    import numpy as np

    radius = max(1, round(3 * sigma))
    taps = np.exp(-(np.arange(-radius, radius + 1, dtype=np.float32) ** 2) / (2 * sigma**2))
    taps /= taps.sum()
    out = np.asarray(plane, dtype=np.float32)
    try:
        import cv2

        return cv2.sepFilter2D(out, cv2.CV_32F, taps, taps, borderType=cv2.BORDER_REFLECT_101)
    except ImportError:
        pass
    for axis in (1, 0):
        padded = np.pad(out, [(radius, radius) if a == axis else (0, 0) for a in (0, 1)], "reflect")
        length = out.shape[axis]
        out = sum(
            taps[k] * np.take(padded, range(k, k + length), axis=axis)
            for k in range(2 * radius + 1)
        ).astype(np.float32)
    return out


def change_weight(tile_in: np.ndarray, tile_out: np.ndarray) -> np.ndarray:
    """Per pixel of the 768 px tile, 0 where the model changed the picture by less than
    CHANGE_LOW levels and 1 above CHANGE_HIGH: the blurred luma difference, less its median
    (the brightening of the whole tile), taken as a size."""
    import numpy as np

    weights = np.asarray(LUMA, dtype=np.float32)
    difference = (tile_out.astype(np.float32) - tile_in.astype(np.float32)) @ weights
    change = gaussian(difference, BLUR_SIGMA)
    change = np.abs(change - np.median(change))
    ramp = np.clip((change - CHANGE_LOW) / (CHANGE_HIGH - CHANGE_LOW), 0.0, 1.0)
    return gaussian(ramp, BLUR_SIGMA)


def tile_carry(
    tile: np.ndarray, tile_in: np.ndarray, output: np.ndarray, mix: str = MIX
) -> np.ndarray:
    """A tile's result at the tile's size (0..1 float, not clipped).

    ``tile`` is the working picture's tile at full resolution, ``tile_in`` and ``output`` the
    768 px 8-bit picture the model got and gave. D is the model's picture enlarged to the tile
    (``tile_result``); R is the tile minus the removed layer (``tile_in`` minus ``output``)
    enlarged. "masked" takes R where the model changed little and D where it changed the picture,
    "direct" always D.
    """
    import numpy as np

    side = tile.shape[0]
    direct = tile_result(output, side)
    if mix == "direct":
        return direct
    if mix != "masked":
        raise ValueError(f"Unknown mix {mix!r}.")
    removed = (tile_in.astype(np.float32) - output.astype(np.float32)) / 255.0
    residual = tile - resize(removed, side, side)
    weight = np.clip(resize(change_weight(tile_in, output)[..., None], side, side), 0.0, 1.0)
    return weight * direct + (1.0 - weight) * residual


def blend(
    grid: TileGrid,
    results: dict[int, np.ndarray],
    region: tuple[int, int, int, int] | None = None,
) -> np.ndarray:
    """The tiles' results blended with their triangular windows (the authors' stitching).

    Without ``region`` every tile must be in ``results`` and the whole picture comes back.
    With a region (x0, y0, x1, y1 of the working picture) only the tiles that touch it are
    needed, and the region comes back exactly as the whole picture has it there.
    """
    import numpy as np

    x0, y0, x1, y1 = region or (0, 0, grid.width, grid.height)
    channels = next(iter(results.values())).shape[2]
    total = np.zeros((y1 - y0, x1 - x0, channels), np.float32)
    weights = np.zeros((y1 - y0, x1 - x0), np.float32)
    window = tile_window(grid.side)
    for index, (tx0, ty0, tx1, ty1) in enumerate(grid.tiles):
        left, top, right, bottom = max(tx0, x0), max(ty0, y0), min(tx1, x1), min(ty1, y1)
        if left >= right or top >= bottom:
            continue
        if index not in results:
            raise ValueError(f"Tile {index} is needed for this part of the picture.")
        part = (slice(top - ty0, bottom - ty0), slice(left - tx0, right - tx0))
        here = (slice(top - y0, bottom - y0), slice(left - x0, right - x0))
        total[here] += results[index][part] * window[part][..., None]
        weights[here] += window[part]
    return total / np.maximum(weights, 1e-6)[..., None]


def tiles_touching(grid: TileGrid, region: tuple[int, int, int, int]) -> list[int]:
    """The tiles whose pixels a region of the working picture blends."""
    x0, y0, x1, y1 = region
    return [
        index
        for index, (tx0, ty0, tx1, ty1) in enumerate(grid.tiles)
        if tx0 < x1 and x0 < tx1 and ty0 < y1 and y0 < ty1
    ]


def compose(
    grid: TileGrid,
    work: np.ndarray,
    inputs: dict[int, np.ndarray],
    outputs: dict[int, np.ndarray],
    width: int,
    height: int,
    mix: str = MIX,
) -> np.ndarray:
    """The photo from every tile's 768 px 8-bit result: each carried back to its tile's size
    (``tile_carry``, from the working picture ``work`` and the 768 px ``inputs``), blended, and
    the picture brought back to the photo's ``width`` x ``height`` (0..1 float)."""
    import numpy as np

    results = {
        index: tile_carry(work[y0:y1, x0:x1], inputs[index], output, mix)
        for index, output in outputs.items()
        for (x0, y0, x1, y1) in [grid.tiles[index]]
    }
    return np.clip(resize(blend(grid, results), width, height), 0.0, 1.0)


# --- memory ------------------------------------------------------------------------------------


def _sizes(model: dict) -> dict[str, int]:
    return {entry["role"]: int(entry["size_bytes"]) for entry in model["files"]}


class DereflectRefused(Refusal, MemoryError):
    """Reflections does not fit in the memory this computer has free; the text says what to do."""


def plan_dereflect(model: dict, memory: EditMemory) -> EditPlan:
    """Admission for one tile, as an EditPlan for the edit guard.

    On a Mac the bundle's measured budget (``UNIFIED_PEAKS``, with its margin) and the usual
    reserve for other apps must be free, and sd-cli runs with that budget; a bundle without a
    measurement does not run there. Beside a dedicated GPU the card must have the catalog's
    ``min_vram_gb`` and at least ``MIN_FREE_VRAM`` free; weights beyond the free memory stream
    from system memory, and the VAE runs on the GPU when it fits beside the transformer.
    Raises DereflectRefused (a MemoryError) with the sentence to show.
    """
    sizes = _sizes(model)
    name = model.get("name", "This size")
    if memory.unified:
        if model["model_id"] not in UNIFIED_PEAKS:
            raise DereflectRefused(f"{name} has not been measured on a Mac yet.")
        required = unified_required(model["model_id"])
        reserve = reserve_for(memory.total_ram, True)
        if memory.free_ram - reserve < required:
            raise DereflectRefused(
                f"Reflections needs about {required / GIB:.1f} GB of free memory, and "
                f"{max(0, memory.free_ram - reserve) / GIB:.1f} GB is free now. Close other "
                "apps and start again, or choose a smaller size in the Reflections row."
            )
        budget = min(required, int(memory.total_ram * 0.60), memory.free_ram - reserve)
        # The guard's limit on the runtime's own memory lets every mapped file stay resident,
        # as an edit's does; the free memory checked above is what keeps the Mac safe.
        process_limit = max(required, int(sum(sizes.values()) * 1.1))
        return EditPlan(
            required, reserve, budget, PROCESSING_RESOLUTION, process_limit, "cpu", "cpu"
        )
    minimum = int(model.get("min_vram_gb") or 0)
    if memory.gpu_total + 256 * 1024**2 < minimum * GIB:
        raise DereflectRefused(f"{name} needs a graphics card with {minimum} GB of memory.")
    gpu_reserve = max(1 * GIB, int(memory.gpu_total * 0.08))
    budget = min(int(memory.gpu_total * 0.90), memory.gpu_free - gpu_reserve)
    resident = sizes["diffusion"] + DISCRETE_ACTIVATIONS
    if budget < MIN_FREE_VRAM:
        raise DereflectRefused(
            f"Reflections needs about {resident / GIB:.1f} GB of free graphics memory, and "
            f"{max(0, memory.gpu_free) / GIB:.1f} GB is free now. Close other apps that use the "
            "graphics card and start again, or choose a smaller size in the Reflections row."
        )
    vae = "gpu" if resident + sizes.get("vae", 0) <= budget else "cpu"
    reserve = reserve_for(memory.total_ram, False)
    # System memory holds the VAE when it runs there, the working buffers and the weights that
    # stream; the mapped weights themselves are file cache the system can drop.
    required = int(((sizes.get("vae", 0) if vae == "cpu" else 0) + DISCRETE_ACTIVATIONS) * 1.1)
    if memory.free_ram - reserve < required:
        raise DereflectRefused(
            f"Reflections needs about {required / GIB:.1f} GB of free memory, and "
            f"{max(0, memory.free_ram - reserve) / GIB:.1f} GB is free now. Close other apps "
            "and start again."
        )
    process_limit = int(sum(sizes.values()) * 1.1 + DISCRETE_ACTIVATIONS)
    return EditPlan(required, reserve, budget, PROCESSING_RESOLUTION, process_limit, "cpu", vae)


def runs_on_unified_memory() -> bool:
    """Whether some size has a Mac measurement, so the step can run on a Mac at all."""
    return bool(UNIFIED_PEAKS)


def unified_required(model_id: str) -> int:
    """The free memory a measured size needs on a Mac, without the reserve for other apps:
    its measured budget plus the margin; the engine passes this as sd-cli's --max-vram. Admission uses it, and the catalog's
    ``peak_unified_bytes`` is this number, so the window's fit labels read what the engine
    asks for."""
    return int(UNIFIED_PEAKS[model_id] * UNIFIED_MARGIN)


def unified_memory_gb(model_id: str) -> int:
    """The smallest Mac whose idle memory (about 70 % free) holds a measured size's budget with
    the reserve for other apps: the catalog's ``min_unified_memory_gb``."""
    required = unified_required(model_id)
    for tier in MAC_TIERS:
        if required + reserve_for(tier * GIB, True) <= 0.70 * tier * GIB:
            return tier
    raise ValueError(f"No Mac holds {model_id}.")


# --- the runtime -------------------------------------------------------------------------------


def runtime_name() -> str:
    return "sd-cli.exe" if os.name == "nt" else "sd-cli"


def bundled_runtime() -> Path | None:
    """The editing runtime that ships with this engine, the one the step runs.

    ``LOCALSR_EDIT_RUNTIME`` names another, as it does for the app; a frozen engine has its
    own beside it (``edit``, packaging/tauri_worker.spec); a source checkout has the one
    scripts/build_edit_runtime.py builds into ``.cache/edit-runtime``.
    """
    explicit = os.environ.get("LOCALSR_EDIT_RUNTIME", "").strip()
    if explicit:
        path = Path(explicit)
    elif getattr(sys, "frozen", False):
        path = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "edit"
        path = path / runtime_name()
    else:
        path = Path(__file__).resolve().parents[3] / ".cache" / "edit-runtime" / runtime_name()
    return path if path.is_file() else None


def runtime_patch(runtime: Path) -> str:
    """The digest of LocalSR's patch the runtime was built with (runtime.json), or ''."""
    metadata = runtime.parent / "runtime.json"
    try:
        return str(json.loads(metadata.read_text(encoding="utf-8")).get("patch_sha256") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def runtime_backend(runtime: Path) -> str:
    """The runtime's native backend (runtime.json): MPS, CUDA, ROCM, VULKAN, CPU, or ''."""
    metadata = runtime.parent / "runtime.json"
    try:
        return str(json.loads(metadata.read_text(encoding="utf-8")).get("backend") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def require_runtime() -> Path:
    """The engine's own runtime, refused unless its --help lists the options the step needs."""
    from localsr.core.image_edit import check_runtime, supports_one_step

    runtime = bundled_runtime()
    if runtime is None:
        raise ValueError("This engine has no editing runtime. Reinstall LocalSR.")
    runtime = check_runtime(str(runtime))
    if not supports_one_step(runtime):
        raise ValueError("This engine cannot remove reflections. Update LocalSR.")
    return runtime


# The runtime backends that run the step on a GPU (runtime.json, scripts/build_edit_runtime.py).
# The Linux CPU and XPU editions bundle a CPU runtime, which every size is too heavy for.
GPU_RUNTIME_BACKENDS = frozenset({"MPS", "CUDA", "ROCM", "VULKAN"})


def has_edit_gpu() -> bool:
    """Whether this machine has a GPU the editing runtime runs on: Apple silicon's Metal, or a
    CUDA or ROCm card that is not integrated (the window's ``editGpuDevice`` and
    ``read_edit_memory`` refuse the rest)."""
    from localsr.core import hardware

    if hardware.mps_usable():
        return True
    import torch

    if not torch.cuda.is_available():
        return False
    return any(
        not getattr(torch.cuda.get_device_properties(index), "is_integrated", False)
        for index in range(torch.cuda.device_count())
    )


def feature_available() -> bool:
    """Whether the engine lists the step: its own runtime was built with LocalSR's patch for a
    GPU and lists the options, the machine has a GPU it runs on, and on a Mac some size has been
    measured.

    A runtime without the patch's digest in its runtime.json (the prebuilt Windows archives) is
    not started for the check.
    """
    if sys.platform == "darwin" and not runs_on_unified_memory():
        return False
    runtime = bundled_runtime()
    if runtime is None or not runtime_patch(runtime):
        return False
    if runtime_backend(runtime) not in GPU_RUNTIME_BACKENDS or not has_edit_gpu():
        return False
    try:
        require_runtime()
    except (OSError, ValueError):
        return False
    return True


def build_tile_command(
    runtime: Path,
    files: dict[str, Path],
    tile_in: Path,
    tile_out: Path,
    plan: EditPlan,
    gpu: str,
) -> list[str]:
    """The sd-cli command for one tile: the bundle's transformer and VAE, the embedding as
    the conditioning, one model step at the authors' timestep on the clean tile, no guidance;
    memory flags as an edit's (build_edit_command)."""
    from localsr.core.image_edit import vae_tile_overlap

    vae_backend = gpu if plan.vae == "gpu" else "cpu"
    side = str(PROCESSING_RESOLUTION)
    return [
        str(runtime),
        "--diffusion-model",
        str(files["diffusion"]),
        "--vae",
        str(files["vae"]),
        "--cond-file",
        str(files["conditioning"]),
        "--one-step",
        "-i",
        str(tile_in),
        "-o",
        str(tile_out),
        "--strength",
        "1",
        "--steps",
        "1",
        "--sigmas",
        SIGMAS,
        "--cfg-scale",
        "1",
        "-W",
        side,
        "-H",
        side,
        "--sampling-method",
        "euler",
        "--seed",
        "42",
        *(["--offload-to-cpu"] if plan.offload else []),
        "--mmap",
        "--disable-prefetch",
        "--fa",
        "--vae-tiling",
        "--vae-tile-size",
        "256",
        "--vae-tile-overlap",
        vae_tile_overlap(),
        "--conditioning-cache-size",
        "0",
        "--disable-image-metadata",
        "--backend",
        f"diffusion={gpu},te=cpu,vae={vae_backend}",
        "--max-vram",
        f"{plan.gpu_budget / GIB:.2f}",
    ]


def read_tile(path: Path) -> np.ndarray:
    """The runtime's 768 px result as 8-bit RGB, checked for its size."""
    import numpy as np
    from PIL import Image

    if not path.is_file():
        raise RuntimeError("The editing runtime returned no picture for a tile.")
    with Image.open(path, formats=("PNG",)) as image:
        pixels = np.asarray(image.convert("RGB"), dtype=np.uint8)
    if pixels.shape[:2] != (PROCESSING_RESOLUTION, PROCESSING_RESOLUTION):
        raise RuntimeError(f"The editing runtime returned a tile of {pixels.shape[1]} px.")
    return pixels


@dataclass
class TileRunner:
    """Runs tiles through the native runtime under the edit guard, one process per tile.

    sd-cli is a one-shot program: every tile loads the bundle again, from the mapped files the
    system keeps in its cache after the first tile.
    """

    runtime: Path
    files: dict[str, Path]
    plan: EditPlan
    memory: EditMemory
    gpu: str
    work: Path
    cancel: threading.Event
    on_wait: Callable[[], None] = lambda: None
    on_line: Callable[[str], None] = lambda _line: None
    seconds: list[float] | None = None
    log: Callable[[str], None] | None = None

    def __call__(self, index: int, tile: np.ndarray) -> np.ndarray:
        from PIL import Image

        from localsr.core.image_edit import run_guarded

        if self.cancel.is_set():
            raise InterruptedError("Removing reflections cancelled.")
        tile_in, tile_out = self.work / f"tile-{index}.png", self.work / f"tile-{index}-out.png"
        Image.fromarray(tile).save(tile_in)
        started = time.monotonic()
        try:
            run_guarded(
                build_tile_command(
                    self.runtime, self.files, tile_in, tile_out, self.plan, self.gpu
                ),
                self.plan,
                self.memory,
                self.work,
                self.cancel,
                on_line=self.on_line,
                on_wait=self.on_wait,
                step="dereflect",
                what="Removing reflections",
                log=self.log,
            )
            return read_tile(tile_out)
        finally:
            if self.seconds is not None:
                self.seconds.append(time.monotonic() - started)
            for path in (tile_in, tile_out):
                path.unlink(missing_ok=True)


def bundle_entry(model_id: str) -> dict:
    """The catalog entry of one of the step's sizes."""
    from localsr.core.image_edit import step_models

    entry = next((item for item in step_models(STEP_ID) if item["model_id"] == model_id), None)
    if entry is None:
        raise ValueError("This Reflections model is not in the catalog. Choose another size.")
    return entry


def run_tiles(
    model_id: str,
    bundle_dir: Path,
    device: str,
    cancel: threading.Event,
    tiles: list[tuple[int, np.ndarray]],
    *,
    scratch: str | None,
    on_tile: Callable[[int], None] = lambda _index: None,
    on_wait: Callable[[], None] = lambda: None,
    sampler=None,
    log: Callable[[str], None] | None = None,
    on_start: Callable[[int], None] = lambda _index: None,
    on_output: Callable[[int, np.ndarray], None] = lambda _index, _output: None,
) -> tuple[dict[int, np.ndarray], list[float]]:
    """The model's results for ``tiles`` ((index, 8-bit 768 px tile) pairs), one at a time.

    Memory is checked before anything is read, the bundle's files against the catalog's
    SHA-256 (once per file while it is unchanged), then memory again; each tile runs under the
    edit guard. ``on_start(index)`` comes before each tile, ``on_output(index, output)`` gives
    each result as it is made and ``on_tile(index)`` follows it; ``log`` gets the runtime's last
    lines when a tile fails. Returns the results by index and the seconds each tile took.
    """
    from localsr.core.edit_memory import read_edit_memory
    from localsr.core.image_edit import edit_device_supports, resolve_edit_gpu, verify_bundle

    if not edit_device_supports(device, {}):
        raise ValueError("Reflections needs Apple silicon or a CUDA or ROCm graphics card.")
    sample = sampler or read_edit_memory
    model = bundle_entry(model_id)
    try:
        first = sample(device)
    except ValueError as error:
        # read_edit_memory refuses devices the editing runtime does not use.
        raise ValueError("Reflections needs Apple silicon or a CUDA or ROCm graphics card.") from (
            error
        )
    plan_dereflect(model, first)
    runtime = require_runtime()
    files = verify_bundle(model, bundle_dir, cancel)
    memory = sample(device)
    plan = plan_dereflect(model, memory)
    gpu = resolve_edit_gpu(runtime, device, runtime_backend(runtime))
    seconds: list[float] = []
    outputs: dict[int, np.ndarray] = {}
    with tempfile.TemporaryDirectory(prefix="localsr-dereflect-", dir=scratch) as work:
        runner = TileRunner(
            runtime, files, plan, memory, gpu, Path(work), cancel, on_wait, seconds=seconds, log=log
        )
        for index, tile in tiles:
            on_start(index)
            outputs[index] = runner(index, tile)
            on_output(index, outputs[index])
            on_tile(index)
    return outputs, seconds


def run_stage(
    picture: np.ndarray,
    model_id: str,
    bundle_dir: Path,
    device: str,
    cancel: threading.Event,
    *,
    scratch: str | None,
    on_tile: Callable[[int, int], None],
    on_wait: Callable[[], None] = lambda: None,
    log: Callable[[str], None] = lambda _message: None,
    sampler=None,
    on_region: RegionReport | None = None,
) -> np.ndarray:
    """Remove the reflections of one photo (height x width x 3, float 0..1), same size.
    ``on_tile(done, total)`` follows the tiles, from (0, total) on.

    ``on_region`` shows the tiles as they are made: "started" with the tile's box in the photo
    (left, top, right, bottom) and "completed" with a function that returns the tile's own
    result (``tile_carry``: height x width x 3, float 0..1, at the working picture's scale,
    before the tiles are blended). The result of the step does not depend on it."""
    height, width = picture.shape[:2]
    grid = tile_grid(width, height)
    work = working_picture(picture, grid)
    total = len(grid.tiles)
    done = [0]

    def finished(_index: int) -> None:
        done[0] += 1
        on_tile(done[0], total)

    inputs = [(index, tile_input(work, tile)) for index, tile in enumerate(grid.tiles)]
    given = dict(inputs)

    def photo_box(index: int) -> tuple[int, int, int, int]:
        """The tile's box on the photo (the grid may be the photo enlarged)."""
        x0, y0, x1, y1 = grid.tiles[index]
        left, top = x0 * width // grid.width, y0 * height // grid.height
        right = max(left + 1, min(width, -(-x1 * width // grid.width)))
        bottom = max(top + 1, min(height, -(-y1 * height // grid.height)))
        return left, top, right, bottom

    def started(index: int) -> None:
        if on_region is not None:
            on_region("started", photo_box(index), None, done[0], total)

    def made(index: int, output: np.ndarray) -> None:
        if on_region is not None:
            x0, y0, x1, y1 = grid.tiles[index]

            def pixels() -> np.ndarray:
                import numpy as np

                return np.clip(tile_carry(work[y0:y1, x0:x1], given[index], output), 0.0, 1.0)

            on_region("completed", photo_box(index), pixels, done[0] + 1, total)

    on_tile(0, total)
    outputs, seconds = run_tiles(
        model_id,
        bundle_dir,
        device,
        cancel,
        inputs,
        scratch=scratch,
        on_tile=finished,
        on_wait=on_wait,
        sampler=sampler,
        log=log,
        **({"on_start": started, "on_output": made} if on_region is not None else {}),
    )
    result = compose(grid, work, given, outputs, width, height)
    log(
        f"Reflections: {bundle_entry(model_id)['name']}, {total} tiles of {grid.side} px at "
        f"{PROCESSING_RESOLUTION} px, {sum(seconds):.1f} s ("
        + ", ".join(f"{value:.1f}" for value in seconds)
        + " s per tile)."
    )
    return result
