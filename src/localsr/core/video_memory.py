"""SeedVR2 memory planning and measured temporal-job memory telemetry."""

from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass, replace

from localsr.protocol.messages import VideoMemoryStatus

GiB = 2**30


@dataclass(frozen=True)
class SeedMemoryPlan:
    low_memory: bool
    clip_frames: int
    vae_tile_size: int
    blocks_to_swap: int
    offload_tensors: bool
    keep_dit_resident: bool = False


def seed_memory_plan(
    device: str,
    low_memory: bool,
    *,
    free_bytes: int = 0,
    dit_bytes: int = 0,
    output_size: tuple[int, int] | None = None,
) -> SeedMemoryPlan:
    if not device.startswith("cuda"):  # CUDA is also PyTorch's ROCm device API.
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
    pixels = width * height
    # L4 measured a +3.2 GiB peak with resident 3B FP8. Keep workspace for
    # both VAE and diffusion on top of weights, including full-frame buffers.
    activation_bytes = int((3.5 + 2 * pixels / (1280 * 720)) * GiB)
    keep_resident = dit_bytes > 0 and free_bytes >= dit_bytes + activation_bytes
    spare = free_bytes - (dit_bytes if keep_resident else GiB)
    # A 512 px tile alone requested 8.44 GiB on T4. Leave it as a bench
    # option while its quality and allocator requirements are measured.
    tile = 256 if spare >= activation_bytes + 3 * GiB else 128
    clip_frames = 5
    if (
        os.environ.get("LSR_SEEDVR2_CUDA_BATCH9") == "1"
        and keep_resident
        and spare >= 2 * activation_bytes
    ):
        clip_frames = 9
    swap = not keep_resident and (low_memory or bool(free_bytes))
    return SeedMemoryPlan(swap, clip_frames, tile, 32 if swap else 0, swap, keep_resident)


def seed_mps_peak_estimate(output_size: tuple[int, int], *, mlx: bool) -> int:
    # Round above the measured 3B Q4 PyTorch 540p and 720p peaks. The MLX
    # model remains allocated during VAE decode, with +1.86 GiB seen at 540p.
    pixels = output_size[0] * output_size[1]
    return int((3.0 + 2.3 * pixels / 1_000_000 + (2.0 if mlx else 0.0)) * GiB)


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
            free, total = torch.cuda.mem_get_info(device)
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
            recovery = (
                "Apple GPU memory management is already active. "
                if info.device.startswith("mps")
                else (
                    "Enable Reduce GPU memory (CPU block/tensor offload and smaller VAE tiles). "
                    if not info.low_memory and info.device.startswith("cuda")
                    else "Memory saving is already enabled. "
                )
            )
            if self.engine_name != "SeedVR2":
                # Its memory plan was chosen from the free memory when it loaded.
                recovery = "Close other programs that use the GPU. "
            return (
                f"{self.engine_name} ran out of memory during {stage}: "
                f"{info.output_width} × {info.output_height}, up to {info.clip_frames} frames/clip. "
                f"{memory}{recovery}Choose a smaller Output resolution or use tiled HAT-S. "
                "GPU capacity alone does not guarantee that this output fits."
            )

    def __exit__(self, *_):
        self.sample()
        self.stop_event.set()
        self.thread.join(timeout=2)
