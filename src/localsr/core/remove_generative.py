"""Remove objects, generative fill: a diffusion inpainting model in the native editing runtime.

The model is a bundle of the editing catalog (``edit_catalog.json``, kind ``step_model``, task
``remove``). One ``sd-cli`` process fills one window: the window, reduced to the model's working
size, goes in with ``-i``, the hole (white) with ``--mask``, and the runtime keeps the known
part of the picture as it is while it samples the hole (stable-diffusion.cpp's inpainting at
the pinned revision: a model trained for it gets the masked picture as its extra input, any
other model is blended with the picture outside the hole at every step). The window's fill
comes back at the working size and ``remove_objects`` enlarges it into the photo.

Memory: as Reflections does (``dereflect.plan_dereflect``), a Mac runs a bundle only with a
measured budget (``UNIFIED_PEAKS``) and the reserve for other apps free; beside a graphics
card, the card must have the catalog's ``min_vram_gb`` and ``MIN_FREE_VRAM`` free. Each window
runs under the edit guard, which checks memory again before it starts and stops the runtime
when memory runs short.
"""

from __future__ import annotations

import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from localsr.core.edit_memory import GIB, MAC_TIERS, EditMemory, EditPlan, reserve_for

if TYPE_CHECKING:
    import numpy as np

TASK = "remove"
# A neutral description of what should be there instead; the hole tells the model where.
PROMPT = "background, empty scene, seamless continuation of the surroundings"
NEGATIVE_PROMPT = "person, people, object, text, letters, sign, watermark, frame, border"
# Sampling per family: steps, guidance, distilled guidance, sampler, working size.
FAMILIES: dict[str, dict] = {
    "flex2": {"steps": 20, "cfg": 1.0, "guidance": 3.5, "sampler": "euler", "side": 768},
    "flux2-klein-4b": {"steps": 4, "cfg": 1.0, "guidance": None, "sampler": "euler", "side": 768},
    "sd15-inpaint": {"steps": 25, "cfg": 7.0, "guidance": None, "sampler": "euler_a", "side": 512},
}
# The runtime's latent grid: sizes are multiples of this.
SIZE_MULTIPLE = 64
# Six times the measured roughly 130 seconds for a 512 px window on an integrated GPU.
WINDOW_DEADLINE_SECONDS = 6 * 130
DISCRETE_ACTIVATIONS = int(1.0 * GIB)
MIN_FREE_VRAM = 4 * GIB
# Measured peak physical footprints of one window on a 16 GB M1 Pro (Metal, encoders and VAE on
# the CPU, stable-diffusion.cpp 3f8527a, 30 November 2026), by bundle. Only a measured bundle
# runs on a Mac.
UNIFIED_PEAKS: dict[str, int] = {}
UNIFIED_MARGIN = 1.10


@dataclass(frozen=True)
class Bundle:
    entry: dict
    files: dict[str, Path]

    @property
    def family(self) -> str:
        return str(self.entry["family"])


def bundles() -> list[dict]:
    from localsr.core.image_edit import step_models

    return step_models(TASK)


def bundle_entry(model_id: str) -> dict:
    entry = next((item for item in bundles() if item["model_id"] == model_id), None)
    if entry is None:
        raise ValueError("This generative fill model is not in the catalog. Download it again.")
    return entry


def working_side(model_id: str) -> int:
    return int(FAMILIES[bundle_entry(model_id)["family"]]["side"])


def build_command(
    runtime: Path,
    family: str,
    files: dict[str, Path],
    window_in: Path,
    mask_in: Path,
    out: Path,
    size: tuple[int, int],
    seed: int,
    plan: EditPlan,
    gpu: str,
    *,
    cond_file: Path | None = None,
) -> list[str]:
    """The sd-cli command that fills one window (``size`` = width, height of the files)."""
    settings = FAMILIES[family]
    vae_backend = gpu if plan.vae == "gpu" else "cpu"
    width, height = size
    command = [str(runtime)]
    if family == "sd15-inpaint":
        command += ["-m", str(files["checkpoint"])]
    else:
        command += ["--diffusion-model", str(files["diffusion"]), "--vae", str(files["vae"])]
    if family == "flex2":
        command += ["--t5xxl", str(files["t5xxl"]), "--clip_l", str(files["clip_l"])]
    elif family == "flux2-klein-4b":
        if cond_file is not None:
            command += ["--cond-file", str(cond_file)]
        else:
            command += ["--llm", str(files["text_encoder"])]
    command += [
        "-i",
        str(window_in),
        "--mask",
        str(mask_in),
        "-o",
        str(out),
        "-p",
        PROMPT,
        "--strength",
        "1",
        "--steps",
        str(settings["steps"]),
        "--cfg-scale",
        f"{settings['cfg']:g}",
        "--sampling-method",
        settings["sampler"],
        "--seed",
        str(int(seed)),
        "-W",
        str(width),
        "-H",
        str(height),
    ]
    if settings["cfg"] > 1.0:
        command += ["-n", NEGATIVE_PROMPT]
    if settings["guidance"] is not None:
        command += ["--guidance", f"{settings['guidance']:g}"]
    from localsr.core.image_edit import vae_tile_overlap

    command += [
        *(["--offload-to-cpu"] if plan.offload else []),
        "--mmap",
        "--fa",
        "--vae-tiling",
        "--vae-tile-size",
        "256",
        "--vae-tile-overlap",
        vae_tile_overlap(),
        "--disable-image-metadata",
        "--backend",
        f"diffusion={gpu},te=cpu,vae={vae_backend}",
        "--max-vram",
        f"{plan.gpu_budget / GIB:.2f}",
    ]
    return command


def unified_required(model_id: str) -> int:
    return int(UNIFIED_PEAKS[model_id] * UNIFIED_MARGIN)


def unified_memory_gb(model_id: str) -> int:
    """The smallest Mac whose idle memory (about 70 % free) holds a measured bundle's budget
    with the reserve for other apps: the catalog's ``min_unified_memory_gb``."""
    required = unified_required(model_id)
    for tier in MAC_TIERS:
        if required + reserve_for(tier * GIB, True) <= 0.70 * tier * GIB:
            return tier
    raise ValueError(f"No Mac holds {model_id}.")


def plan_fill(model: dict, memory: EditMemory) -> EditPlan:
    """Admission for one window, as an EditPlan for the edit guard; raises MemoryError with
    the sentence to show."""
    sizes = {entry["role"]: int(entry["size_bytes"]) for entry in model["files"]}
    total = sum(sizes.values())
    name = model.get("name", "This model")
    side = int(FAMILIES[model["family"]]["side"])
    if memory.unified:
        if model["model_id"] not in UNIFIED_PEAKS:
            raise MemoryError(f"{name} has not been measured on a Mac yet.")
        required = unified_required(model["model_id"])
        reserve = reserve_for(memory.total_ram, True)
        if memory.free_ram - reserve < required:
            raise MemoryError(
                f"Generative fill needs about {required / GIB:.1f} GB of free memory, and "
                f"{max(0, memory.free_ram - reserve) / GIB:.1f} GB is free now. Close other "
                "apps and start again, or choose Classic or MI-GAN."
            )
        budget = min(required, int(memory.total_ram * 0.60), memory.free_ram - reserve)
        process_limit = max(required, int(total * 1.1))
        return EditPlan(required, reserve, budget, side, process_limit, "cpu", "cpu")
    minimum = int(model.get("min_vram_gb") or 0)
    if memory.gpu_total + 256 * 1024**2 < minimum * GIB:
        raise MemoryError(f"{name} needs a graphics card with {minimum} GB of memory.")
    gpu_reserve = max(1 * GIB, int(memory.gpu_total * 0.08))
    budget = min(int(memory.gpu_total * 0.90), memory.gpu_free - gpu_reserve)
    diffusion = sizes.get("diffusion", sizes.get("checkpoint", 0))
    if budget < MIN_FREE_VRAM:
        raise MemoryError(
            f"Generative fill needs about {(diffusion + DISCRETE_ACTIVATIONS) / GIB:.1f} GB of "
            f"free graphics memory, and {max(0, memory.gpu_free) / GIB:.1f} GB is free now. "
            "Close other apps that use the graphics card and start again."
        )
    vae = "gpu" if diffusion + DISCRETE_ACTIVATIONS + sizes.get("vae", 0) <= budget else "cpu"
    reserve = reserve_for(memory.total_ram, False)
    encoders = sum(sizes.get(role, 0) for role in ("text_encoder", "t5xxl", "clip_l"))
    required = int(
        (encoders + (sizes.get("vae", 0) if vae == "cpu" else 0) + DISCRETE_ACTIVATIONS) * 1.1
    )
    if memory.free_ram - reserve < required:
        raise MemoryError(
            f"Generative fill needs about {required / GIB:.1f} GB of free memory, and "
            f"{max(0, memory.free_ram - reserve) / GIB:.1f} GB is free now. Close other apps "
            "and start again."
        )
    process_limit = int(total * 1.1 + DISCRETE_ACTIVATIONS)
    return EditPlan(required, reserve, budget, side, process_limit, "cpu", vae)


def runs_on_unified_memory() -> bool:
    return bool(UNIFIED_PEAKS)


def feature_available() -> bool:
    """Whether the engine can offer the generative fill: its own editing runtime passes its
    check, and on a Mac some bundle has been measured."""
    import sys

    if sys.platform == "darwin" and not runs_on_unified_memory():
        return False
    from localsr.core.dereflect import bundled_runtime

    runtime = bundled_runtime()
    if runtime is None or not bundles():
        return False

    from localsr.core.image_edit import check_runtime, supports_mask

    try:
        runtime = check_runtime(str(runtime))
    except (OSError, ValueError):
        return False
    return supports_mask(runtime)


def write_inputs(window: np.ndarray, hole: np.ndarray, size, window_in: Path, mask_in: Path):
    """The window reduced to ``size`` as 8-bit RGB and the hole as a white-on-black mask."""
    import numpy as np
    from PIL import Image

    from localsr.core.remove_objects import resize

    width, height = size
    small = resize(window, width, height)
    eight = np.rint(np.clip(small, 0.0, 1.0) * 255.0).astype(np.uint8)
    if eight.shape[2] == 1:
        eight = np.repeat(eight, 3, axis=2)
    Image.fromarray(eight).save(window_in)
    small_hole = resize(hole.astype(np.float32), width, height) > 0
    Image.fromarray(small_hole.astype(np.uint8) * 255).save(mask_in)


def read_output(path: Path, size: tuple[int, int]) -> np.ndarray:
    import numpy as np
    from PIL import Image

    if not path.is_file():
        raise RuntimeError("The editing runtime returned no picture for a window.")
    with Image.open(path, formats=("PNG",)) as image:
        pixels = np.asarray(image.convert("RGB"), dtype=np.float32) / 255.0
    if (pixels.shape[1], pixels.shape[0]) != tuple(size):
        raise RuntimeError(f"The editing runtime returned a {pixels.shape[1]} px window.")
    return pixels


@dataclass
class GenerativeFill:
    """A ``WindowFill`` that runs one window per sd-cli process under the edit guard."""

    runtime: Path
    bundle: Bundle
    plan: EditPlan
    memory: EditMemory
    gpu: str
    work: Path
    cancel: threading.Event
    on_wait: Callable[[], None] = lambda: None
    log: Callable[[str], None] | None = None
    seconds: list[float] | None = None
    sampler: Callable[[str], EditMemory] | None = None
    device: str = ""

    def __call__(self, window: np.ndarray, hole: np.ndarray, seed: int) -> np.ndarray:
        from localsr.core.image_edit import run_guarded
        from localsr.core.remove_objects import resize, work_size

        if self.cancel.is_set():
            raise InterruptedError("Removing objects cancelled.")
        if self.sampler is not None:
            self.memory = self.sampler(self.device)
            self.plan = plan_fill(self.bundle.entry, self.memory)
        height, width = hole.shape
        side = int(FAMILIES[self.bundle.family]["side"])
        size = work_size(width, height, side, SIZE_MULTIPLE)
        window_in, mask_in = self.work / "window.png", self.work / "mask.png"
        out = self.work / "window-out.png"
        write_inputs(window, hole, size, window_in, mask_in)
        cond_for_run = self._resolve_cond_file()
        started = time.monotonic()
        try:
            run_guarded(
                build_command(
                    self.runtime,
                    self.bundle.family,
                    self.bundle.files,
                    window_in,
                    mask_in,
                    out,
                    size,
                    seed,
                    self.plan,
                    self.gpu,
                    cond_file=cond_for_run,
                ),
                self.plan,
                self.memory,
                self.work,
                self.cancel,
                on_line=lambda _line: None,
                on_wait=self.on_wait,
                step=TASK,
                what="Removing objects",
                log=self.log,
                deadline_seconds=WINDOW_DEADLINE_SECONDS,
            )
            filled = read_output(out, size)
        finally:
            if self.seconds is not None:
                self.seconds.append(time.monotonic() - started)
            for path in (window_in, mask_in, out):
                path.unlink(missing_ok=True)
        if window.shape[2] == 1:
            filled = filled.mean(axis=2, keepdims=True)
        return resize(filled, width, height)

    def _resolve_cond_file(self) -> Path | None:
        from localsr.core.edit_conditioning_cache import (
            build_dgl_encode_command,
            can_use_conditioning_cache,
            make_cache_key,
            session_conditioning_cache,
            stage_cond_file,
        )
        from localsr.core.image_edit import run_guarded, supports_cond_file
        from localsr.core.memory_errors import DeviceOutOfMemoryError, EditMemoryStop

        settings = FAMILIES[self.bundle.family]
        if not can_use_conditioning_cache(
            self.runtime,
            self.bundle.entry,
            self.bundle.files,
            float(settings["cfg"]),
            runtime_supports_cond_file=supports_cond_file(self.runtime),
        ):
            return None
        te_backend = self.gpu if self.plan.text_encoder == "gpu" else "cpu"
        try:
            cache_key = make_cache_key(
                family=self.bundle.family,
                text_encoder=self.bundle.files["text_encoder"],
                runtime=self.runtime,
                te_backend=te_backend,
                offload=bool(self.plan.offload),
                prompt=PROMPT,
            )
            cache = session_conditioning_cache()
            cached = cache.get(cache_key)
            if cached is not None:
                return stage_cond_file(cached, self.work / "fill-cond.sdcond")
            cond_npy = self.work / "fill-cond.npy"
            dgl_cmd = build_dgl_encode_command(
                self.runtime,
                family=self.bundle.family,
                text_encoder=self.bundle.files["text_encoder"],
                prompt=PROMPT,
                te_backend=te_backend,
                plan=self.plan,
                work=self.work,
                out_npy=cond_npy,
            )
            run_guarded(
                dgl_cmd,
                self.plan,
                self.memory,
                self.work,
                self.cancel,
                on_line=lambda _line: None,
                on_wait=self.on_wait,
                step=TASK,
                what="Removing objects",
                log=self.log,
                deadline_seconds=WINDOW_DEADLINE_SECONDS,
            )
            if cond_npy.is_file():
                stored = cache.put_from_npy(cache_key, cond_npy)
                cond_npy.unlink(missing_ok=True)
                return stage_cond_file(stored, self.work / "fill-cond.sdcond")
            return None
        except (InterruptedError, EditMemoryStop, DeviceOutOfMemoryError):
            raise
        except (OSError, ValueError, RuntimeError):
            return None


def open_fill(
    model_id: str,
    bundle_dir: Path,
    device: str,
    cancel: threading.Event,
    work: Path,
    *,
    sampler=None,
    log: Callable[[str], None] | None = None,
    seconds: list[float] | None = None,
) -> GenerativeFill:
    """Check memory, the runtime and the bundle's files (SHA-256), then memory again, and
    return the fill. Raises MemoryError, ValueError or FileNotFoundError with the sentence to
    show."""
    from localsr.core.dereflect import bundled_runtime, runtime_backend
    from localsr.core.edit_memory import read_edit_memory
    from localsr.core.image_edit import (
        check_runtime,
        resolve_edit_gpu,
        supports_mask,
        verify_bundle,
    )

    sample = sampler or read_edit_memory
    model = bundle_entry(model_id)
    try:
        first = sample(device)
    except ValueError as error:
        raise ValueError(
            "Generative fill needs Apple silicon or a CUDA or ROCm graphics card."
        ) from error
    plan_fill(model, first)
    runtime = bundled_runtime()
    if runtime is None:
        raise ValueError("This engine has no editing runtime. Reinstall LocalSR.")
    runtime = check_runtime(str(runtime))
    if not supports_mask(runtime):
        raise ValueError("This editing runtime does not support a mask. Reinstall LocalSR.")
    files = verify_bundle(model, bundle_dir, cancel)
    memory = sample(device)
    plan = plan_fill(model, memory)
    gpu = resolve_edit_gpu(runtime, device, runtime_backend(runtime))
    return GenerativeFill(
        runtime,
        Bundle(model, files),
        plan,
        memory,
        gpu,
        work,
        cancel,
        log=log,
        seconds=seconds,
        sampler=sample,
        device=device,
    )


def scratch_directory(scratch: str | None) -> tempfile.TemporaryDirectory:
    return tempfile.TemporaryDirectory(prefix="localsr-remove-", dir=scratch)
