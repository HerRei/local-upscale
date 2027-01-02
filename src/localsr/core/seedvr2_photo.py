"""SeedVR2 Recover (Labs, off by default): the SeedVR2 video engine on a single photo.

A photo is one frame through ``SeedVR2Engine.process_frames`` (batch 1, so one latent
frame). Results larger than the memory gate allows run in overlapping output tiles; each
tile is a separate one-frame job, and neighbouring tiles are blended with linear ramps over
their whole overlap, so where two tiles drew detail slightly differently the change is
spread over the overlap instead of standing at one column.

The engine already tiles its VAE (128 px with 1/8 overlap, upstream's blend); these photo
tiles only bound the diffusion model's activations, which grow with the frame's area.

The engine lists ``FEATURE`` wherever the SeedVR2 video engine runs; whether the window
offers Recover is the user's Labs switch (Settings > Labs, off by default), which the host
keeps and checks before a job starts.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from localsr.core.memory_errors import Refusal

FEATURE = "image_seedvr2_recover"
# The photo model in the catalog (PHOTO_MODEL_CATALOG) and its engine kind.
PHOTO_MODEL_ID = "seedvr2_recover_3b_q4"
ENGINE_KIND = "seedvr2_photo"
SHOWN_NAME = "Recover"
# The video catalog's 3B Q4 bundle: the only SeedVR2 bundle with the MLX DiT on Macs, and the
# smallest download. Phase A (82 % preferred over Photo M) ran the FP16 3B on the same frames.
MODEL_ID = "seedvr2_3b_q4"
SCALES = (1, 2, 4)
GIB = 1024**3
MP = 1_000_000

# Output pixels per diffusion pass. Fewer pixels per pass cost time (Tesla T4, 3B Q4, warm:
# 6.95 s for 0.49 MP, 20.6 s for 1.98 MP, 76.2 s for 7.96 MP; six 0.6 MP tiles for a 2 MP
# photo took 45-47 s against 19.6-20.7 s in one pass) and detail (the six tiles kept 0.87-1.11
# of the one-pass Laplacian energy), so the gate takes the largest pass that fits and refuses
# below this one instead of crawling.
MIN_TILE_PIXELS = 512 * 512
# The largest pass measured on CUDA (Tesla T4: 7.96 MP in 11.3 GiB reserved, time still linear;
# the Radeon VII also ran 12 MP in 12.5 GiB, at 23.5 s per MP against 20.1 at 8 MP).
MAX_TILE_PIXELS = 8 * MP
# Macs with 16 GB: the largest pass that fits leaves ~1.5 GiB, macOS compresses and swaps, and
# the VAE slows ~4x per tile (lane 441, M1 Pro: a 4 MP result took 420 s in 1.1 MP passes and
# 186 s in 0.5 MP passes; 12 MP in 1.1 MP passes pushed swap past 6.7 GB, 601 s in 0.5 MP
# passes). Larger Macs keep the largest pass that fits.
MPS_16GB_MAX_TILE_PIXELS = MP // 2
MPS_SMALL_MAC_GB = 16
# Output overlap between neighbouring tiles (pixels of the result).
DEFAULT_OVERLAP = 128

# Peak memory of one pass, need = BASE + PER_MP * tile megapixels (3B Q4, batch 1).
# MPS: video_memory.seed_mps_peak_estimate with the MLX DiT resident (M1 Pro 3B Q4 540p/720p
# video peaks, 136-seedvr2-perf), i.e. unified memory the whole process needs. Not measured
# on single photos yet.
# CUDA: Tesla T4 peak reserved 3.57 / 4.26 / 5.19 / 7.06 / 11.27 GiB at 0.49 / 0.99 / 1.98 /
# 3.98 / 7.96 MP (3.1 GiB + 1.02 GiB per MP), rounded up.
# ROCm: Radeon VII (gfx906) peak reserved 3.65 / 3.95 / 4.76 / 6.37 / 9.46 / 12.48 GiB at
# 0.49 / 0.99 / 1.98 / 3.98 / 7.96 / 11.99 MP (3.2 GiB + 0.78 GiB per MP); the card's own
# counter (sysfs, HIP context and MIOpen workspace included) peaked 0.5 GiB above reserved.
BASE_BYTES = {"mps": 5.0 * GIB, "cuda": 3.3 * GIB, "rocm": 3.8 * GIB}
PER_MP_BYTES = {"mps": 2.3 * GIB, "cuda": 1.1 * GIB, "rocm": 0.85 * GIB}
# Macs: SeedVR2 Labs needs 16 GB of unified memory (the video catalog's floor), and the
# system keeps this much of the free memory for itself.
MPS_MIN_TOTAL_BYTES = 16 * GIB
MPS_SYSTEM_RESERVE = 1 * GIB
GPU_RESERVE = int(0.5 * GIB)


class RecoverRefused(Refusal, ValueError):
    """Recover cannot run here; the message says why and what to change."""


def runtime_issue() -> str | None:
    """Why this engine cannot run SeedVR2 (and so Recover), or None."""
    from localsr.core.video_engines import seedvr2_runtime_issue

    return seedvr2_runtime_issue()


def photo_model(model_id: str) -> Any:
    """The catalog's Recover entry when ``model_id`` names it, else None."""
    if model_id != PHOTO_MODEL_ID:
        return None
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID

    return PHOTO_CATALOG_BY_ID.get(model_id)


def factor_for(kind: str, scale: int | None) -> int:
    """The factor Recover runs at: x1 at the same size, else the smallest of x2 and x4 that
    reaches the requested scale (a larger result is resized down when it is saved)."""
    if kind == "restore":
        return 1
    wanted = 4 if scale is None else int(scale)
    if wanted < 1 or wanted > max(SCALES):
        raise RecoverRefused(f"Recover enlarges up to {max(SCALES)}×; {wanted}× was asked.")
    if wanted == 1:
        return 1
    return 2 if wanted <= 2 else 4


# ---------------------------------------------------------------- memory gate


@dataclass(frozen=True)
class Plan:
    backend: str
    tile_pixels: int
    need_bytes: int

    def parts(self, output_pixels: int) -> bool:
        """Whether a result of ``output_pixels`` runs in more than one pass."""
        return output_pixels > self.tile_pixels

    def sentence(self, output_pixels: int) -> str:
        how = (
            f"in overlapping passes of up to {self.tile_pixels / MP:.1f} MP"
            if self.parts(output_pixels)
            else "in one pass"
        )
        pool = "memory" if self.backend == "mps" else "graphics memory"
        return (
            f"Recover runs the {output_pixels / MP:.1f} MP result {how} "
            f"(about {self.need_bytes / GIB:.1f} GiB of {pool})."
        )


def need_bytes(backend: str, tile_pixels: int) -> int:
    return int(BASE_BYTES[backend] + PER_MP_BYTES[backend] * tile_pixels / MP)


def admit(backend: str, *, total_bytes: int, free_bytes: int, output_pixels: int) -> Plan:
    """The largest pass that fits ``free_bytes`` (unified memory on a Mac, device memory on a
    graphics card), capped at the output's size and MAX_TILE_PIXELS (MPS_16GB_MAX_TILE_PIXELS
    on Macs with 16 GB); refuses below MIN_TILE_PIXELS."""
    if backend not in BASE_BYTES:
        raise RecoverRefused(
            "Recover needs an Apple, NVIDIA CUDA or AMD ROCm graphics processor. "
            "Use Photo M on this device."
        )
    if backend == "mps":
        if total_bytes < MPS_MIN_TOTAL_BYTES:
            raise RecoverRefused(
                "Recover needs a Mac with 16 GB of memory or more. Use Photo M on this Mac."
            )
        budget = free_bytes - MPS_SYSTEM_RESERVE
    else:
        budget = free_bytes - GPU_RESERVE
    fits = (budget - BASE_BYTES[backend]) / PER_MP_BYTES[backend] * MP
    largest = MAX_TILE_PIXELS
    if backend == "mps" and round(total_bytes / GIB) <= MPS_SMALL_MAC_GB:
        largest = MPS_16GB_MAX_TILE_PIXELS
    tile = int(min(fits, largest, max(output_pixels, MIN_TILE_PIXELS)))
    if tile < MIN_TILE_PIXELS:
        smallest = need_bytes(backend, MIN_TILE_PIXELS)
        where = "memory" if backend == "mps" else "graphics memory"
        raise RecoverRefused(
            f"Recover needs about {smallest / GIB:.1f} GiB of free {where}; "
            f"{max(0, free_bytes) / GIB:.1f} GiB is free. Close other apps and try again, "
            "or use Photo M."
        )
    return Plan(backend, tile, need_bytes(backend, tile))


# ---------------------------------------------------------------- tiles


def _spans(length: int, tile: int, overlap: int, align: int) -> list[tuple[int, int]]:
    tile = max(align, tile // align * align)
    if length <= tile:
        return [(0, length)]
    stride = max(align, tile - overlap - align)
    count = 1 + math.ceil((length - tile) / stride)
    starts = [i * (length - tile) // (count - 1) // align * align for i in range(count - 1)]
    starts.append(-(-(length - tile) // align) * align)
    return [(start, min(start + tile, length)) for start in starts]


def plan_tiles(
    width: int, height: int, tile: int, overlap: int, *, align: int = 1
) -> list[tuple[int, int, int, int]]:
    """(x0, y0, x1, y1) boxes, at most ``tile`` on a side, starting on ``align`` and
    overlapping their neighbours by at least ``overlap``."""
    xs = _spans(width, tile, overlap, align)
    ys = _spans(height, tile, overlap, align)
    return [(x0, y0, x1, y1) for y0, y1 in ys for x0, x1 in xs]


def _ramp(spans: list[tuple[int, int]], index: int, scale: int) -> np.ndarray:
    """1-D weights of one span: ramps across the whole overlap with each neighbour."""
    start, end = spans[index]
    weights = np.ones((end - start) * scale, np.float32)
    if index > 0:
        left = (spans[index - 1][1] - start) * scale
        weights[:left] *= (np.arange(left, dtype=np.float32) + 0.5) / left
    if index + 1 < len(spans):
        right = (end - spans[index + 1][0]) * scale
        weights[len(weights) - right :] *= (np.arange(right, 0, -1, dtype=np.float32) - 0.5) / right
    return weights


def recover(
    image: np.ndarray,
    scale: int,
    run_tile: Callable[[np.ndarray], np.ndarray],
    *,
    tile_pixels: int,
    overlap: int = DEFAULT_OVERLAP,
    progress: Callable[[int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    on_tile_done: Callable[[tuple[int, int, int, int], np.ndarray], None] | None = None,
) -> np.ndarray:
    """Run ``run_tile`` (one uint8 frame in, ``scale`` x out) over ``image``.

    ``tile_pixels`` and ``overlap`` are in pixels of the result. A result that fits one pass
    is one call with the whole photo. ``on_tile_done`` gets each pass's place in the result
    (x, y, width, height) and its pixels; a set ``cancel_event`` stops before the next pass.
    """
    height, width = image.shape[:2]
    out_h, out_w = height * scale, width * scale
    if out_h * out_w <= tile_pixels:
        _check_cancel(cancel_event)
        if progress is not None:
            progress(0, 1)
        result = _exact(run_tile(image), out_h, out_w)
        if on_tile_done is not None:
            on_tile_done((0, 0, out_w, out_h), result)
        if progress is not None:
            progress(1, 1)
        return result

    align = max(2, 16 // scale)
    side = max(align, int(math.isqrt(int(tile_pixels)) // scale))
    lap = max(align, -(-overlap // scale))
    xs = _spans(width, side, lap, align)
    ys = _spans(height, side, lap, align)
    total = len(xs) * len(ys)
    acc = np.zeros((out_h, out_w, image.shape[2]), np.float32)
    weight = np.zeros((out_h, out_w, 1), np.float32)
    done = 0
    for iy, (y0, y1) in enumerate(ys):
        wy = _ramp(ys, iy, scale)
        for ix, (x0, x1) in enumerate(xs):
            _check_cancel(cancel_event)
            if progress is not None:
                progress(done, total)
            tile = np.ascontiguousarray(image[y0:y1, x0:x1])
            out = _exact(run_tile(tile), (y1 - y0) * scale, (x1 - x0) * scale)
            if on_tile_done is not None:
                on_tile_done((x0 * scale, y0 * scale, out.shape[1], out.shape[0]), out)
            w = wy[:, None, None] * _ramp(xs, ix, scale)[None, :, None]
            sy, sx = slice(y0 * scale, y1 * scale), slice(x0 * scale, x1 * scale)
            acc[sy, sx] += out.astype(np.float32) * w
            weight[sy, sx] += w
            done += 1
    if progress is not None:
        progress(total, total)
    acc /= weight
    return np.clip(np.rint(acc), 0, 255).astype(np.uint8)


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise InterruptedError("Recover was stopped.")


def _exact(result: np.ndarray, height: int, width: int) -> np.ndarray:
    if result.shape[:2] == (height, width):
        return result
    from PIL import Image

    return np.asarray(Image.fromarray(result).resize((width, height), Image.Resampling.LANCZOS))


def engine_runner(
    engine: Any,
    scale: int,
    *,
    seed: int = 42,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[str, int, int], None] | None = None,
) -> Callable[[np.ndarray], np.ndarray]:
    """One photo tile as a one-frame SeedVR2 clip at ``scale`` x its short edge.

    SeedVR2 rounds its result to even sizes; an odd tile is padded by one edge pixel and the
    result cut back, so tiles keep their exact place on the output grid.
    """

    def run(tile: np.ndarray) -> np.ndarray:
        height, width = tile.shape[:2]
        pad_h, pad_w = height % 2, width % 2
        if pad_h or pad_w:
            tile = np.pad(tile, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
        kwargs: dict[str, Any] = {
            "resolution": scale * min(tile.shape[:2]),
            "batch_size": 1,
            "seed": seed,
        }
        if cancel_event is not None:
            kwargs["cancel_event"] = cancel_event
        if progress_callback is not None:
            kwargs["progress_callback"] = progress_callback
        out = engine.process_frames([tile], **kwargs)[0]
        return out[: height * scale, : width * scale]

    return run


def backend_for(device: str) -> str:
    """'mps', 'cuda' or 'rocm' (PyTorch calls AMD GPUs "cuda"), else the device kind."""
    kind = device.split(":", 1)[0]
    if kind == "cuda":
        import torch

        return "rocm" if getattr(torch.version, "hip", None) else "cuda"
    return kind


def device_memory(device: str) -> tuple[int, int]:
    """(total, free) bytes of the pool the gate checks: unified memory macOS can free on a
    Mac, device memory on a graphics card."""
    import psutil

    from localsr.core.video_memory import read_memory

    if device.startswith("mps"):
        from localsr.core import hardware

        ram = psutil.virtual_memory()
        # What macOS can free for the job (hardware.macos_obtainable), not psutil's "available".
        obtainable = hardware.macos_obtainable_memory()
        return int(ram.total), int(ram.available if obtainable is None else obtainable)
    values = read_memory(device)
    return int(values.get("device_total_memory", 0)), int(values.get("device_free_memory", 0))


def _normalize_device(device: str) -> str:
    return "mps" if device.startswith("mps") else device


def _normalize_precision(precision: str | None) -> str:
    cleaned = str(precision or "auto").strip().lower()
    return cleaned or "auto"


def _module_tensor_bytes(obj: Any, *, device_kind: str | None = None) -> int:
    """Bytes held by PyTorch tensors or MLX arrays inside a SeedVR2 component."""
    total = 0
    seen: set[int] = set()

    def add_tensor(tensor: Any) -> None:
        nonlocal total
        if tensor is None or id(tensor) in seen:
            return
        seen.add(id(tensor))
        if hasattr(tensor, "element_size") and hasattr(tensor, "numel"):
            if device_kind is not None:
                t_dev = getattr(getattr(tensor, "device", None), "type", None)
                if t_dev != device_kind:
                    return
            total += int(tensor.numel()) * int(tensor.element_size())
        elif device_kind in (None, "mps") and hasattr(tensor, "nbytes"):
            total += int(tensor.nbytes)

    if hasattr(obj, "parameters") and hasattr(obj, "buffers"):
        for param in obj.parameters():
            add_tensor(param)
        for buf in obj.buffers():
            add_tensor(buf)
        return total
    if isinstance(obj, dict):
        for val in obj.values():
            total += _module_tensor_bytes(val, device_kind=device_kind)
        return total
    if isinstance(obj, (list, tuple)):
        for val in obj:
            total += _module_tensor_bytes(val, device_kind=device_kind)
        return total
    for attr in (
        "blocks",
        "vid_in",
        "txt_in",
        "emb_in",
        "vid_out",
        "weight",
        "scales",
        "biases",
        "bias",
    ):
        child = getattr(obj, attr, None)
        if child is not None:
            if hasattr(child, "nbytes") or (
                hasattr(child, "numel") and hasattr(child, "element_size")
            ):
                add_tensor(child)
            else:
                total += _module_tensor_bytes(child, device_kind=device_kind)
    return total


class _CachedRecover:
    """A loaded SeedVR2Engine kept across consecutive Recover photo jobs."""

    def __init__(
        self,
        engine: Any,
        *,
        bundle_dir: str,
        model_id: str,
        device: str,
        precision: str,
        max_pass_pixels: int,
    ) -> None:
        self.engine = engine
        self.bundle_dir = bundle_dir
        self.model_id = model_id
        self.device = device
        self.precision = precision
        self.max_pass_pixels = max_pass_pixels
        self.closed = False

    def matches_config(
        self, *, bundle_dir: str, model_id: str, device: str, precision: str
    ) -> bool:
        return (
            not self.closed
            and self.bundle_dir == bundle_dir
            and self.model_id == model_id
            and self.device == device
            and self.precision == precision
        )

    def held_bytes(self, device: str, backend: str) -> int:
        """Bytes already held in the target pool by this cached SeedVR2Engine."""
        if self.closed:
            return 0
        runner = getattr(self.engine, "runner", None)
        ctx = getattr(self.engine, "ctx", None)
        if backend in ("cuda", "rocm"):
            held = _module_tensor_bytes(getattr(runner, "dit", None), device_kind="cuda")
            held += _module_tensor_bytes(getattr(runner, "vae", None), device_kind="cuda")
            if isinstance(ctx, dict):
                held += _module_tensor_bytes(ctx.get("text_embeds"), device_kind="cuda")
            import torch

            if torch.cuda.is_available():
                try:
                    reserved = int(torch.cuda.memory_reserved(device))
                    allocated = int(torch.cuda.memory_allocated(device))
                except (AttributeError, RuntimeError, ValueError):
                    reserved = allocated = 0
                held += max(0, reserved - allocated)
            return held
        if backend == "mps":
            from localsr.core import hardware

            level = hardware.macos_vm_pressure_level()
            if level is not None and level != 1:
                return 0
            held = _module_tensor_bytes(getattr(runner, "dit", None))
            held += _module_tensor_bytes(getattr(runner, "vae", None))
            if isinstance(ctx, dict):
                held += _module_tensor_bytes(ctx.get("text_embeds"))
            return held
        return 0

    def can_reuse_for_pass(
        self, pass_size: tuple[int, int], *, effective_free: int, backend: str
    ) -> bool:
        """Whether the loaded runner's memory plan safely covers ``pass_size``."""
        if self.closed:
            return False
        pass_pixels = pass_size[0] * pass_size[1]
        if pass_pixels <= self.max_pass_pixels:
            return True
        plan = getattr(self.engine, "memory_plan", None)
        if backend in ("cuda", "rocm") and plan is not None:
            if getattr(plan, "keep_dit_resident", False) and not getattr(plan, "blocks_to_swap", 0):
                width, height = pass_size
                padded = ((width + 15) // 16 * 16) * ((height + 15) // 16 * 16)
                activation_bytes = int((3.5 + 2 * (padded / (1280 * 720))) * GIB)
                dit_bytes = _module_tensor_bytes(
                    getattr(getattr(self.engine, "runner", None), "dit", None)
                )
                if dit_bytes > 0 and effective_free < dit_bytes + activation_bytes:
                    return False
        if backend == "mps" and getattr(self.engine, "_mlx_dit_enabled", False):
            from localsr.core.video_memory import seed_mps_peak_estimate

            if effective_free < seed_mps_peak_estimate(pass_size, mlx=True) + GIB:
                return False
        self.max_pass_pixels = max(self.max_pass_pixels, pass_pixels)
        return True

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        close = getattr(self.engine, "close", None)
        if callable(close):
            close()


def release_cached(cache: Any) -> int:
    """Evict and close any cached Recover runner held in ``cache`` (an InferenceEngine)."""
    if cache is None:
        return 0
    loaded = getattr(cache, "_loaded_models", None)
    release = getattr(cache, "release_model", None)
    if not isinstance(loaded, dict) or not callable(release):
        return 0
    keys = [key for key, entry in list(loaded.items()) if isinstance(entry[0], _CachedRecover)]
    for key in keys:
        release(key)
    return len(keys)


def _torch_cache_device(device: str) -> Any:
    import torch

    kind = device.split(":", 1)[0]
    if kind in ("cuda", "mps", "cpu"):
        return torch.device(device)
    return torch.device("cpu")


def recover_photo(
    image: np.ndarray,
    scale: int,
    *,
    bundle_dir: str,
    device: str,
    precision: str = "auto",
    seed: int = 42,
    overlap: int = DEFAULT_OVERLAP,
    cancel_event: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
    on_tile_done: Callable[[tuple[int, int, int, int], np.ndarray], None] | None = None,
    engine_factory: Callable[..., Any] | None = None,
    memory: tuple[int, int] | None = None,
    log: Callable[[str], None] | None = None,
    cache: Any = None,
    cache_key: str | None = None,
) -> np.ndarray:
    """Recover one photo (uint8 HxWx3) at ``scale`` x: admit, load or reuse SeedVR2 3B Q4
    for the admitted pass size, run one frame per tile, and release (unless cached)."""
    if scale not in SCALES:
        raise RecoverRefused(f"Recover enlarges 1x, 2x or 4x, not {scale}x.")
    height, width = image.shape[:2]
    backend = backend_for(device)
    norm_device = _normalize_device(device)
    norm_precision = _normalize_precision(precision)
    key = cache_key or str(bundle_dir)
    cached: _CachedRecover | None = None
    if cache is not None:
        release_except = getattr(cache, "release_models_except", None)
        if callable(release_except):
            release_except({key})
        loaded_entry = getattr(cache, "loaded_entry", None)
        existing = loaded_entry(key) if callable(loaded_entry) else None
        if existing is not None:
            if isinstance(existing[0], _CachedRecover) and existing[0].matches_config(
                bundle_dir=str(bundle_dir),
                model_id=MODEL_ID,
                device=norm_device,
                precision=norm_precision,
            ):
                cached = existing[0]
            else:
                cache.release_model(key)

    total, free = memory if memory is not None else device_memory(device)
    held = cached.held_bytes(norm_device, backend) if cached is not None else 0
    effective_free = min(total, free + held) if total > 0 else free + held
    admitted = False
    try:
        plan = admit(
            backend,
            total_bytes=total,
            free_bytes=effective_free,
            output_pixels=height * width * scale * scale,
        )
        _check_cancel(cancel_event)
        admitted = True
    finally:
        if not admitted and cache is not None and cached is not None:
            cache.release_model(key)

    out_h, out_w = height * scale, width * scale
    if out_h * out_w <= plan.tile_pixels:
        pass_size = (out_w, out_h)
    else:
        tile_side = math.isqrt(plan.tile_pixels)
        pass_size = (min(out_w, tile_side), min(out_h, tile_side))
    if log is not None:
        log(plan.sentence(height * width * scale * scale))
    if engine_factory is None:
        engine_factory = _engine_class()
    swap_at_start = _swap_used() if backend == "mps" else None

    if cached is not None and not cached.can_reuse_for_pass(
        pass_size, effective_free=effective_free, backend=backend
    ):
        cache.release_model(key)
        cached = None

    if cache is None:
        engine = engine_factory(
            bundle_dir,
            device,
            norm_precision,
            model_id=MODEL_ID,
            output_size=pass_size,
            total_frames=1,
        )
        try:
            run = engine_runner(engine, scale, seed=seed, cancel_event=cancel_event)
            if backend == "mps":
                run = _stop_past_swap_ceiling(run, swap_at_start, total_bytes=total)
            return recover(
                image,
                scale,
                run,
                tile_pixels=plan.tile_pixels,
                overlap=overlap,
                progress=progress,
                cancel_event=cancel_event,
                on_tile_done=on_tile_done,
            )
        finally:
            engine.close()

    if cached is None:
        if log is not None:
            log("Loading Recover (SeedVR2-3B Q4)...")
        raw_engine = engine_factory(
            bundle_dir,
            device,
            norm_precision,
            model_id=MODEL_ID,
            output_size=pass_size,
            total_frames=1,
        )
        cached = _CachedRecover(
            raw_engine,
            bundle_dir=str(bundle_dir),
            model_id=MODEL_ID,
            device=norm_device,
            precision=norm_precision,
            max_pass_pixels=pass_size[0] * pass_size[1],
        )
        import torch

        cache.keep_loaded(
            key,
            cached,
            _torch_cache_device(norm_device),
            torch.float32,
            f"seedvr2-{backend}",
        )
    else:
        import torch

        if log is not None:
            log("Using cached Recover (SeedVR2-3B Q4)...")
        cache.keep_loaded(
            key,
            cached,
            _torch_cache_device(norm_device),
            torch.float32,
            f"seedvr2-{backend}",
        )

    succeeded = False
    try:
        run = engine_runner(cached.engine, scale, seed=seed, cancel_event=cancel_event)
        if backend == "mps":
            run = _stop_past_swap_ceiling(run, swap_at_start, total_bytes=total)
        output = recover(
            image,
            scale,
            run,
            tile_pixels=plan.tile_pixels,
            overlap=overlap,
            progress=progress,
            cancel_event=cancel_event,
            on_tile_done=on_tile_done,
        )
        succeeded = True
        return output
    finally:
        if not succeeded:
            cache.release_model(key)


SWAP_STOP = (
    "Recover stopped: the Mac is short of memory and is swapping to the startup disk. "
    "Close other apps and try again, or use Photo M."
)
# How far swap may grow during a job that started with swap already past the ceiling.
SWAP_GROWTH_LIMIT = 1024**3


def _swap_used() -> int | None:
    from localsr.core import hardware

    return hardware.macos_swap_used()


def _stop_past_swap_ceiling(
    run: Callable[[np.ndarray], np.ndarray],
    swap_at_start: int | None = None,
    *,
    total_bytes: int | None = None,
) -> Callable:
    """``run`` that refuses the next pass once swap is past hardware.macos_swap_ceiling: the
    gate reads memory once, at the start, and other apps can keep growing. Swap rarely
    shrinks on macOS, so a job that starts past the ceiling stops only once it has grown
    by SWAP_GROWTH_LIMIT since ``swap_at_start``."""
    from localsr.core import hardware

    limit = hardware.macos_swap_ceiling(total_bytes)
    if swap_at_start is not None and swap_at_start > limit:
        limit = swap_at_start + SWAP_GROWTH_LIMIT

    def guarded(tile: np.ndarray) -> np.ndarray:
        used = hardware.macos_swap_used()
        if used is not None and used > limit:
            raise RecoverRefused(SWAP_STOP)
        return run(tile)

    return guarded


def _engine_class() -> Callable[..., Any]:
    from localsr.core.video_engines import seedvr2_runtime_issue

    if issue := seedvr2_runtime_issue():
        raise RecoverRefused(issue)
    from localsr.video_models.seedvr2.engine import SeedVR2Engine

    return SeedVR2Engine


# Out of memory in the middle of a pass: the gate's numbers were measured on other machines.
OUT_OF_MEMORY = (
    "Recover ran out of memory. Close other apps that use the graphics processor and try "
    "again, or choose a smaller size or Photo M."
)


def run_into(
    image: Any,
    factor: int,
    target: np.ndarray,
    *,
    bundle_dir: str,
    device: str,
    precision: str = "auto",
    cancel_event: threading.Event | None = None,
    on_tile_started: Callable[[int, int], None] | None = None,
    on_tile_done: Callable[[Any, np.ndarray, int, int], None] | None = None,
    log: Callable[[str], None] | None = None,
    cache: Any = None,
    cache_key: str | None = None,
) -> int:
    """Recover ``image`` (C, H, W float 0..1, RGB first) at ``factor`` into ``target``
    (3, H*f, W*f, 8 or 16 bit). Returns the number of passes."""
    from localsr.core.kandinsky_sr import _TileBox

    pixels = image[:3].clamp(0.0, 1.0).mul(255.0).round().byte().permute(1, 2, 0).numpy()
    if pixels.shape[2] == 1:
        pixels = np.repeat(pixels, 3, axis=2)
    pixels = np.ascontiguousarray(pixels)
    counts = {"done": 0, "total": 1}

    def progress(done: int, total: int) -> None:
        counts["total"] = total
        if done < total and on_tile_started is not None:
            on_tile_started(done + 1, total)

    def finished(box: tuple[int, int, int, int], tile: np.ndarray) -> None:
        counts["done"] += 1
        if on_tile_done is not None:
            shown = np.ascontiguousarray(tile.transpose(2, 0, 1))
            on_tile_done(_TileBox(*box), shown, counts["done"], counts["total"])

    result = recover_photo(
        pixels,
        factor,
        bundle_dir=bundle_dir,
        device=device,
        precision=precision,
        cancel_event=cancel_event,
        progress=progress,
        on_tile_done=finished,
        log=log,
        cache=cache,
        cache_key=cache_key,
    )
    planes = result.transpose(2, 0, 1)
    if target.dtype == np.uint16:
        target[:] = planes.astype(np.uint16) * 257
    else:
        target[:] = planes
    return counts["total"]


def preview_entry(
    model: Any,
    device: str,
    *,
    budget: int,
    total_bytes: int,
    output_shape: tuple[int, int],
    entry: Callable[..., dict[str, Any]],
) -> dict[str, Any]:
    """The weight-free plan preview of Recover for ``output_shape`` (height, width), from the
    same gate a job runs (``admit``); ``entry`` builds the preview dict."""
    backend = backend_for(device)
    kind = device.split(":", 1)[0]
    pool = "unified" if backend == "mps" else "gpu"
    output_pixels = max(1, int(output_shape[0])) * max(1, int(output_shape[1]))
    try:
        plan = admit(
            backend, total_bytes=total_bytes, free_bytes=budget, output_pixels=output_pixels
        )
    except RecoverRefused:
        if backend not in BASE_BYTES:
            return entry(model.model_id, admitted=False, reason_code="unsupported_device")
        reserve = MPS_SYSTEM_RESERVE if backend == "mps" else GPU_RESERVE
        return entry(
            model.model_id,
            admitted=False,
            execution_unit=kind,
            reason_code="busy_mac" if backend == "mps" else "busy_gpu",
            pool=pool,
            required_bytes=need_bytes(backend, MIN_TILE_PIXELS) + reserve,
            available_bytes=budget,
        )
    parts = plan.parts(output_pixels)
    return entry(
        model.model_id,
        admitted=True,
        execution_unit=kind,
        plan=plan.sentence(output_pixels),
        runs_in_parts=parts,
        may_change_seams=parts,
        pool=pool,
        required_bytes=plan.need_bytes,
        available_bytes=budget,
    )


# ---------------------------------------------------------------- seam measure


def seam_score(
    image: np.ndarray, positions: Sequence[int], *, axis: int, context: int = 8
) -> float:
    """How much stronger the step across each seam line is than the steps beside it
    (1 = like its surroundings; a hard tile edge on smooth content scores far above 2).

    ``positions`` are the first index after each seam along ``axis`` (1 = columns)."""
    data = image.astype(np.float32).mean(axis=2) if image.ndim == 3 else image.astype(np.float32)
    if axis == 0:
        data = data.T
    steps = np.abs(np.diff(data, axis=1)).mean(axis=0)
    ratios = []
    for p in positions:
        i = p - 1
        if i < 1 or i >= len(steps) - 1:
            continue
        around = np.r_[steps[max(0, i - context) : i], steps[i + 1 : i + 1 + context]]
        ratios.append(steps[i] / max(float(np.median(around)), 1.0))
    return float(max(ratios)) if ratios else 0.0
