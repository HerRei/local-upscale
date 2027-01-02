"""SeedVR2 memory planning and measured temporal-job memory telemetry."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any

from localsr.protocol.messages import VideoMemoryStatus

if TYPE_CHECKING:
    from localsr.core.model_catalog import CatalogVideoModel

GIB = 1024**3
# Measured 1080p host-RAM footprints from model_catalog.py (SPEC §1).
_SEEDVR2_3B_Q4_HOST_1080P_BYTES = int(7.1 * GIB)
_SEEDVR2_7B_HOST_1080P_BYTES = int(11.3 * GIB)
_TEMPORAL_ENGINE_NAMES = {
    "seedvr2": "SeedVR2",
    "flashvsr": "FlashVSR",
    "kandinsky_vsr": "Kandinsky VSR 2.0",
    "live_ane": "Live ×2",
}


def temporal_engine_name(model_kind: str | None) -> str:
    """Display name for a temporal video engine's status and OOM messages."""
    key = str(model_kind or "").strip()
    if not key:
        return "The video model"
    return _TEMPORAL_ENGINE_NAMES.get(key, key)


@dataclass(frozen=True)
class SeedMemoryPlan:
    low_memory: bool
    clip_frames: int
    vae_tile_size: int
    blocks_to_swap: int
    offload_tensors: bool
    keep_dit_resident: bool = False
    vae_tile_overlap: int = 0


@dataclass(frozen=True)
class VideoPlanPreview:
    """Weight-free admission and preset preview shared by the worker and UI (SPEC 'One decision')."""

    model_id: str
    engine_kind: str
    execution_unit: str
    plan: str
    size: int
    missing_bytes: int
    required_gpu_bytes: int
    available_gpu_bytes: int
    required_host_bytes: int
    available_host_bytes: int
    admitted: bool
    preset_eligible: bool
    reason_code: str = ""
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "model_id": self.model_id,
            "engine_kind": self.engine_kind,
            "execution_unit": self.execution_unit,
            "plan": self.plan,
            "size": self.size,
            "missing_bytes": self.missing_bytes,
            "required_bytes": {
                "gpu": self.required_gpu_bytes,
                "host": self.required_host_bytes,
            },
            "available_bytes": {
                "gpu": self.available_gpu_bytes,
                "host": self.available_host_bytes,
            },
            "admitted": self.admitted,
            "preset_eligible": self.preset_eligible,
            "reason_code": self.reason_code,
            "reason": self.reason,
        }


def is_seedvr2_7b(model_id: str) -> bool:
    return "7b" in model_id.lower()


def _missing_bundle_bytes(model: CatalogVideoModel, installed_files: Iterable[str]) -> int:
    present = set(installed_files)
    seen: set[str] = set()
    total = 0
    for entry in model.files:
        key = entry.filename
        if key in seen:
            continue
        seen.add(key)
        if key not in present:
            total += int(entry.size_bytes)
    return total


def _effective_vram_gb(model: CatalogVideoModel, is_rocm: bool) -> int:
    if is_rocm and model.min_rocm_vram_gb > 0:
        return model.min_rocm_vram_gb
    return model.min_vram_gb


def _runtime_is_rocm() -> bool:
    try:
        import torch
    except Exception:
        return False
    return bool(getattr(torch.version, "hip", None))


def _seedvr2_share_of_1080p(output_size: tuple[int, int]) -> float:
    """The part of the measured 1080p SeedVR2 footprint an output size needs, at most all.

    Same shape as ``seed_memory_plan``'s activation estimate: a fixed part for the model
    and buffers plus a part that grows with the padded output area.
    """

    def load(size: tuple[int, int]) -> float:
        width, height = size
        pixels = ((width + 15) // 16 * 16) * ((height + 15) // 16 * 16)
        return 3.5 + 2 * pixels / (1280 * 720)

    return min(1.0, load(output_size) / load((1920, 1080)))


def preview_video_bundle(
    model: CatalogVideoModel,
    *,
    device_id: str,
    video_engines: Sequence[str],
    device_type: str | None = None,
    total_gpu_bytes: int = 0,
    free_gpu_bytes: int = 0,
    total_ram_bytes: int = 0,
    free_ram_bytes: int = 0,
    low_memory: bool = True,
    target_resolution: int = 1080,
    output_size: tuple[int, int] | None = None,
    installed_files: Iterable[str] = (),
) -> VideoPlanPreview:
    """Evaluate one temporal video bundle without loading weights.

    Mirrors the worker's device, catalog-floor, FP8-on-Mac, and host-RAM gates so
    the desktop presets and library use the exact same verdict as `_run_video_job`.
    """
    backend = device_id.split(":", 1)[0].lower()
    is_cuda = backend == "cuda"
    is_rocm = is_cuda and (
        device_type.lower() == "rocm" if device_type is not None else _runtime_is_rocm()
    )
    is_mps = backend == "mps"
    unit = "Apple GPU" if is_mps else ("GPU" if is_cuda else "")
    missing = _missing_bundle_bytes(model, installed_files)
    # SeedVR2-7B variants are manual Labs choices only, never automatic defaults (SPEC §1).
    # Live ×2 (Labs) is a manual choice too: presets restore, it only enlarges, and fast.
    preset_ok = not is_seedvr2_7b(model.model_id) and model.engine_kind != "live_ane"

    min_vram_gb = _effective_vram_gb(model, is_rocm)
    req_gpu = int(min_vram_gb * GIB) if is_cuda else 0
    req_host = int(model.min_unified_memory_gb * GIB) if is_mps else 0
    frame_size = output_size or (round(target_resolution * 16 / 9), target_resolution)
    # The host and GPU floors below were measured at 1080p; smaller outputs need less,
    # and ran before these gates existed, so they get their share of it.
    seed_share = _seedvr2_share_of_1080p(frame_size)
    if model.engine_kind == "seedvr2" and is_cuda:
        if is_seedvr2_7b(model.model_id):
            req_host = _SEEDVR2_7B_HOST_1080P_BYTES
        elif "q4" in model.model_id.lower():
            req_host = _SEEDVR2_3B_Q4_HOST_1080P_BYTES
        else:
            req_host = 10 * GIB
        req_host = int(req_host * seed_share)

    def blocked(code: str, reason: str) -> VideoPlanPreview:
        return VideoPlanPreview(
            model_id=model.model_id,
            engine_kind=model.engine_kind,
            execution_unit=unit,
            plan="blocked",
            size=target_resolution,
            missing_bytes=missing,
            required_gpu_bytes=req_gpu,
            available_gpu_bytes=free_gpu_bytes if is_cuda else 0,
            required_host_bytes=req_host,
            available_host_bytes=free_ram_bytes,
            admitted=False,
            preset_eligible=False,
            reason_code=code,
            reason=reason,
        )

    if model.engine_kind not in video_engines:
        return blocked("engine_unavailable", f"This installation can't run {model.name}.")

    if not (is_cuda or is_mps):
        return blocked(
            "unsupported_device",
            "Redraw isn't available on this device. Use Per frame.",
        )

    if is_mps and "fp8" in model.model_id.lower():
        return blocked(
            "fp8_unsupported_on_mac",
            "FP8 needs an NVIDIA or AMD graphics card. Use SeedVR2-3B Q4.",
        )

    if is_mps and "mps" in model.unsupported_backends:
        return blocked(
            "unsupported_on_mac",
            f"{model.name} needs an NVIDIA or AMD graphics card.",
        )

    if is_cuda and "cuda" in model.unsupported_backends:
        return blocked(
            "unsupported_device",
            "Redraw isn't available on this device. Use Per frame.",
        )

    if is_mps:
        installed_gb = round(total_ram_bytes / GIB) if total_ram_bytes > 0 else 0
        if (
            model.min_unified_memory_gb > 0
            and installed_gb > 0
            and installed_gb < model.min_unified_memory_gb
        ):
            return blocked(
                "mac_too_small",
                f"{model.name} needs {model.min_unified_memory_gb} GB of memory on this Mac. "
                f"This Mac has {installed_gb} GB.",
            )
        if model.engine_kind == "seedvr2" and free_ram_bytes > 0:
            weights = next(file.size_bytes for file in model.files if file.role == "dit")
            req_host = (
                seed_mps_peak_estimate(frame_size, mlx=False) + max(0, weights - 2 * GIB) + GIB
            )
            if free_ram_bytes < req_host:
                return blocked(
                    "host_shortage",
                    f"{model.name} needs about {req_host / GIB:.1f} GB of free memory on this Mac. Use Per frame.",
                )
        elif model.engine_kind == "flashvsr":
            req_host = 5 * GIB
            if 0 < free_ram_bytes < req_host:
                return blocked(
                    "host_shortage",
                    "FlashVSR needs 5 GB of free memory on this Mac. Use Per frame.",
                )
    elif is_cuda:
        installed_gpu_gb = round(total_gpu_bytes / GIB) if total_gpu_bytes > 0 else 0
        if min_vram_gb > 0 and installed_gpu_gb > 0 and installed_gpu_gb < min_vram_gb:
            return blocked(
                "gpu_too_small",
                f"{model.name} needs {min_vram_gb} GB of GPU memory. "
                f"This card has {installed_gpu_gb} GB.",
            )
        if model.engine_kind == "seedvr2":
            # A 1080p low-memory run peaked at 5.56/5.76 GiB allocated;
            # leave room for the allocator and use the higher catalog floors
            # for unquantized models.
            req_gpu = int(max(6.5, min_vram_gb * 0.75) * GIB * seed_share)
            if free_gpu_bytes > 0 and free_gpu_bytes < req_gpu:
                return blocked(
                    "gpu_shortage",
                    f"{model.name} needs {req_gpu / GIB:.1f} GB of free GPU memory. "
                    "Close GPU apps or use Per frame.",
                )
        if req_host > 0 and free_ram_bytes > 0 and free_ram_bytes < req_host:
            needed_gb = req_host / GIB
            free_gb = free_ram_bytes / GIB
            return blocked(
                "host_shortage",
                f"{model.name} needs {needed_gb:.1f} GB of free RAM. {free_gb:.1f} GB is free now. Use Per frame.",
            )

    if model.engine_kind == "flashvsr" and is_cuda:
        req_gpu = 9 * GIB
        if 0 < free_gpu_bytes < req_gpu:
            return blocked(
                "gpu_shortage",
                # A fixed need: a smaller output does not lower it.
                "FlashVSR needs about 9 GB of free GPU memory. Close GPU apps or use Per frame.",
            )
    if model.engine_kind == "kandinsky_vsr":
        from localsr.video_models.kandinsky_vsr.plans import choose_plan, plan_host_need_bytes

        free = free_gpu_bytes if is_cuda else min(free_ram_bytes, free_gpu_bytes or free_ram_bytes)
        if free > 0:
            kind = "cuda" if is_cuda else "mps"
            plan, need = choose_plan(free, kind, 2.0, host_free_bytes=free_ram_bytes or None)
            if plan is None:
                return blocked(
                    "memory_shortage", "Kandinsky VSR needs more available memory. Use Per frame."
                )
            req_gpu = need if is_cuda else 0
            req_host = plan_host_need_bytes(plan, kind, 2.0)
    if model.engine_kind == "seedvr2":
        seed_plan = seed_memory_plan(device_id, low_memory)
        plan_name = "shared" if is_mps else ("reduced" if seed_plan.low_memory else "full")
    elif model.engine_kind == "flashvsr":
        plan_name = "tiled"
    else:
        plan_name = "shared" if is_mps else "tiled"

    return VideoPlanPreview(
        model_id=model.model_id,
        engine_kind=model.engine_kind,
        execution_unit=unit,
        plan=plan_name,
        size=target_resolution,
        missing_bytes=missing,
        required_gpu_bytes=req_gpu,
        available_gpu_bytes=free_gpu_bytes if is_cuda else 0,
        required_host_bytes=req_host,
        available_host_bytes=free_ram_bytes,
        admitted=True,
        preset_eligible=preset_ok,
    )


def choose_video_bundle_from_preview(
    previews: Sequence[VideoPlanPreview],
    quality: str,
    *,
    device_id: str,
    total_gpu_bytes: int = 0,
    total_ram_bytes: int = 0,
) -> VideoPlanPreview | None:
    """Pick the preset video bundle from admitted weight-free previews (SPEC §1, §7)."""
    eligible = [p for p in previews if p.admitted and p.preset_eligible]
    if not eligible:
        return None
    by_id = {p.model_id: p for p in eligible}
    flash = next((p for p in eligible if p.engine_kind == "flashvsr"), None)
    kvsr = next((p for p in eligible if p.engine_kind == "kandinsky_vsr"), None)

    if quality == "quick":
        for candidate in (flash, by_id.get("seedvr2_3b_q4"), kvsr):
            if candidate is not None:
                return candidate
        return next((p for p in eligible if p.engine_kind == "seedvr2"), eligible[0])

    backend = device_id.split(":", 1)[0].lower()
    if backend == "mps":
        ram_gb = total_ram_bytes / GIB if total_ram_bytes > 0 else 0.0
        order = (
            ("seedvr2_3b", "seedvr2_3b_q4") if ram_gb >= 48.0 else ("seedvr2_3b_q4", "seedvr2_3b")
        )
    else:
        vram_gb = total_gpu_bytes / GIB if total_gpu_bytes > 0 else 0.0
        if vram_gb >= 22.0:
            order = ("seedvr2_3b", "seedvr2_3b_fp8", "seedvr2_3b_q4")
        elif vram_gb >= 14.0:
            order = ("seedvr2_3b_fp8", "seedvr2_3b_q4", "seedvr2_3b")
        else:
            order = ("seedvr2_3b_q4", "seedvr2_3b_fp8", "seedvr2_3b")

    for model_id in order:
        if model_id in by_id:
            return by_id[model_id]
    for fallback in (flash, kvsr):
        if fallback is not None:
            return fallback
    return next((p for p in eligible if p.engine_kind == "seedvr2"), eligible[0])


def seed_memory_plan(
    device: str,
    low_memory: bool,
    *,
    free_bytes: int = 0,
    dit_bytes: int = 0,
    output_size: tuple[int, int] | None = None,
    total_frames: int = 0,
) -> SeedMemoryPlan:
    backend = device.split(":", 1)[0].lower()
    if backend == "mps":
        return SeedMemoryPlan(False, 5, 256, 0, False, False, 64)
    if backend != "cuda":  # CUDA is also PyTorch's ROCm device API.
        return SeedMemoryPlan(False, 5, 128, 0, False)

    if os.environ.get("LSR_SEEDVR2_CUDA_MEMORY_PLAN", "1") == "0":
        return SeedMemoryPlan(
            low_memory,
            5 if low_memory else 9,
            128 if low_memory else 512,
            32 if low_memory else 0,
            low_memory,
        )

    width, height = output_size or (1280, 720)
    # Pad like the VAE. L4 residency added 3.2 GiB. T4 round 5 used 5.50 GiB
    # reserved at 704x576 and 33 frames with phase offload. Include resident
    # weights separately and leave space for an FP32 VAE retry and allocator slack.
    pixels = ((width + 15) // 16 * 16) * ((height + 15) // 16 * 16)
    area = pixels / (1280 * 720)
    activation_bytes = int((3.5 + 2 * area) * GIB)
    # At the T4 test size, the allocator reserve grew by 0.118 GiB per
    # added frame. Round the allowance up to 0.132 GiB at that size.
    per_frame_bytes = max(1, int(0.30 * area * GIB))
    keep_resident = dit_bytes > 0 and free_bytes >= dit_bytes + activation_bytes
    clip_frames = 5
    if total_frames > 0:
        if keep_resident:
            spare = free_bytes - dit_bytes
            clip_frames += max(0, spare - activation_bytes) // per_frame_bytes
        clip_frames = 1 + 4 * ((min(clip_frames, total_frames) - 1) // 4)

    # T4 round 7 (3B Q4, 33f): 128 px beat 256 px (+0.10..+0.19 dB, ~1.4% faster, ~1.2 GiB less).
    swap = not keep_resident and (low_memory or bool(free_bytes))
    return SeedMemoryPlan(swap, clip_frames, 128, 32 if swap else 0, swap, keep_resident)


def seed_mps_peak_estimate(output_size: tuple[int, int], *, mlx: bool) -> int:
    # Round above the measured 3B Q4 PyTorch 540p and 720p peaks. The MLX
    # model remains allocated during VAE decode, with +1.86 GIB seen at 540p.
    pixels = output_size[0] * output_size[1]
    return int((3.0 + 2.3 * pixels / 1_000_000 + (2.0 if mlx else 0.0)) * GIB)


def cuda_effective_mem_get_info(device: Any = 0) -> tuple[int, int]:
    """``torch.cuda.mem_get_info`` with shared-RAM sizing on integrated GPUs."""
    import psutil
    import torch

    free, total = torch.cuda.mem_get_info(device)
    integrated = False
    get_properties = getattr(torch.cuda, "get_device_properties", None)
    if callable(get_properties):
        prop_target: Any = device
        if not isinstance(device, int):
            try:
                parsed = None if device is None else torch.device(device)
                if parsed is not None and parsed.index is not None:
                    prop_target = parsed.index
                else:
                    prop_target = torch.cuda.current_device()
            except (AssertionError, AttributeError, RuntimeError, TypeError, ValueError):
                prop_target = 0
        try:
            integrated = bool(getattr(get_properties(prop_target), "is_integrated", False))
        except (
            AssertionError,
            AttributeError,
            IndexError,
            KeyError,
            RuntimeError,
            TypeError,
            ValueError,
        ):
            integrated = False
    if integrated:
        vm = psutil.virtual_memory()
        return max(int(free), int(vm.available) // 2), int(vm.total)
    return int(free), int(total)


def read_memory(device: str) -> dict:
    import psutil
    import torch

    from localsr.core.hardware import mps_usable

    ram = psutil.virtual_memory()
    values = {
        "gpu_sample_available": False,
        "system_ram_available": int(ram.available),
        "process_ram": psutil.Process().memory_info().rss,
    }
    try:
        if device.startswith("cuda") and torch.cuda.is_available():
            free, total = cuda_effective_mem_get_info(device)
            values.update(
                device_total_memory=int(total),
                device_free_memory=int(free),
                device_allocated_memory=torch.cuda.memory_allocated(device),
                device_reserved_memory=torch.cuda.memory_reserved(device),
                device_peak_memory=torch.cuda.max_memory_allocated(device),
                gpu_sample_available=True,
            )
        elif device.startswith("mps") and mps_usable():
            values.update(
                device_allocated_memory=torch.mps.current_allocated_memory(),
                gpu_sample_available=True,
                shared_memory=True,
            )
    except (RuntimeError, AttributeError):
        pass  # A missing measurement stays explicitly unavailable.
    return values


class VideoMemoryMonitor:
    def __init__(
        self,
        job_id,
        device,
        low_memory,
        emit,
        *,
        sampler=read_memory,
        interval=1.0,
        engine_name="SeedVR2",
    ):
        self.emit = emit
        self.engine_name = engine_name
        self.sampler = sampler
        self.interval = interval
        self.stop_event = threading.Event()
        self.lock = threading.Lock()
        self.started = time.monotonic()
        self.requested_low_memory = bool(low_memory)
        self._plan_from_vram = False
        plan = seed_memory_plan(device, low_memory)
        self.latest = VideoMemoryStatus(
            job_id=job_id,
            device=device,
            low_memory=plan.low_memory,
            stage="loading_model",
            clip_frames=plan.clip_frames,
            vae_tile_size=plan.vae_tile_size,
            blocks_to_swap=plan.blocks_to_swap,
            offload_tensors=plan.offload_tensors,
        )
        self.failure = None
        self.thread = threading.Thread(target=self._run, daemon=True)

    def __enter__(self):
        import torch

        try:
            if self.latest.device.startswith("cuda") and torch.cuda.is_available():
                torch.cuda.reset_peak_memory_stats(self.latest.device)
        except RuntimeError:
            pass
        self.sample()
        self.thread.start()
        return self

    def configure(self, width, height, clip_frames):
        with self.lock:
            self.latest.output_width, self.latest.output_height = width, height
            self.latest.clip_frames = clip_frames

    def use_seed_plan(self, plan: SeedMemoryPlan):
        with self.lock:
            self._plan_from_vram = self.latest.device.startswith("cuda") and (
                plan.keep_dit_resident
                or (
                    os.environ.get("LSR_SEEDVR2_CUDA_MEMORY_PLAN", "1") != "0"
                    and (plan.blocks_to_swap > 0 or plan.offload_tensors)
                )
            )
            self.latest.low_memory = plan.low_memory
            self.latest.clip_frames = plan.clip_frames
            self.latest.vae_tile_size = plan.vae_tile_size
            self.latest.blocks_to_swap = plan.blocks_to_swap
            self.latest.offload_tensors = plan.offload_tensors

    def phase(self, stage):
        with self.lock:
            self.latest.stage = stage

    def sample(self):
        try:
            values = self.sampler(self.latest.device)
        except Exception:  # Telemetry must not fail an otherwise valid job.
            values = {"gpu_sample_available": False}
        with self.lock:
            if self.stop_event.is_set() or self.failure is not None:
                return
            previous_peak = self.latest.device_peak_memory
            for key, value in values.items():
                setattr(self.latest, key, value)
            self.latest.device_peak_memory = max(
                previous_peak, self.latest.device_peak_memory, self.latest.device_allocated_memory
            )
            self.latest.elapsed_seconds = time.monotonic() - self.started
            self.emit(replace(self.latest))

    def capture_oom(self):
        """Freeze the last allocation evidence before the model is released."""
        self.sample()
        with self.lock:
            if self.failure is None:
                self.latest.oom = True
                self.failure = replace(self.latest)
                self.emit(replace(self.failure))

    def _run(self):
        while not self.stop_event.wait(self.interval):
            self.sample()

    def oom_message(self):
        self.capture_oom()
        with self.lock:
            info = self.failure
            stage = info.stage.replace("_", " ")
            memory = (
                (
                    f"GPU peak {info.device_peak_memory / 2**30:.2f} GiB allocated; "
                    f"{info.device_reserved_memory / 2**30:.2f} GiB reserved; "
                    f"{info.device_free_memory / 2**30:.2f} GiB free of "
                    f"{info.device_total_memory / 2**30:.2f} GiB. "
                )
                if info.gpu_sample_available and info.device_total_memory
                else ""
            )
            if self.engine_name != "SeedVR2":
                # Its memory plan was chosen from the free memory when it loaded.
                size_detail = (
                    f"{info.output_width} × {info.output_height}, "
                    f"windows of {info.clip_frames} frames"
                    if info.clip_frames
                    else f"{info.output_width} × {info.output_height}"
                )
                return (
                    f"{self.engine_name} ran out of memory during {stage}: {size_detail}. "
                    f"{memory}Close other programs that use the GPU. "
                    "Choose a smaller Size or Target, another video model, or tiled HAT-S. "
                    "GPU capacity alone does not guarantee that this output fits."
                )
            if info.blocks_to_swap and info.offload_tensors:
                offload = f"CPU block swap ({info.blocks_to_swap} blocks) and tensor offload on"
            elif info.blocks_to_swap:
                offload = f"CPU block swap ({info.blocks_to_swap} blocks) on"
            elif info.offload_tensors:
                offload = "CPU tensor offload on"
            else:
                offload = "CPU block swap and tensor offload off"
            if info.device.startswith("mps"):
                recovery = (
                    "Apple GPU memory management is already active. "
                    "Close other programs that use the GPU. "
                )
            elif info.device.startswith("cuda"):
                if info.blocks_to_swap or info.offload_tensors:
                    recovery = (
                        "CPU block swap and tensor offload were already active. "
                        "Close other programs that use the GPU. "
                    )
                elif self.requested_low_memory or self._plan_from_vram:
                    recovery = (
                        "The memory plan was chosen from free GPU memory. "
                        "Close other programs that use the GPU. "
                    )
                else:
                    tiles_note = " and smaller VAE tiles" if info.vae_tile_size > 128 else ""
                    recovery = (
                        f"Enable Reduce GPU memory (CPU block/tensor offload{tiles_note}). "
                        "Close other programs that use the GPU. "
                    )
            else:
                recovery = "Close other programs that use the GPU. "
            return (
                f"{self.engine_name} ran out of memory during {stage}: "
                f"{info.output_width} × {info.output_height}, "
                f"up to {info.clip_frames} frames/clip, "
                f"{info.vae_tile_size} px VAE tiles, {offload}. "
                f"{memory}{recovery}"
                "Choose a smaller Size or Target, another video model, or tiled HAT-S. "
                "GPU capacity alone does not guarantee that this output fits."
            )

    def __exit__(self, *_):
        self.sample()
        self.stop_event.set()
        self.thread.join(timeout=2)
