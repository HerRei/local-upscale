"""Whether an integrated Intel GPU (PyTorch XPU) is faster than the CPU for a model.

An integrated Intel GPU shares the CPU's power budget and memory, and a small one is
slower than the CPU for some models. The ONNX Runtime routes (DirectML, OpenVINO) time
their first tile against the CPU and leave a slower GPU; this does the same for the
PyTorch XPU route. When Automatic hardware loads a model on an integrated XPU device for
the first time, the engine runs one fixed test tile on it and on the CPU, after a
warm-up run on each, and stores both times with the ONNX checks
(``gpu-checks/verdicts.json``). When the GPU took longer, the model runs on the CPU, and
Automatic picks the CPU for it from then on; ``hardware.select_automatic_device`` reads
the same entries. A discrete Arc card, a hand-picked device and a new app version or
driver are not covered by an earlier entry.
"""

from __future__ import annotations

import logging
import math
import re
import time
from collections.abc import Callable

import torch

logger = logging.getLogger(__name__)

# The test tile's side: a multiple of every window size the image models need.
PROBE_SIZE = 128
_XPU_KIND = re.compile(r"\s*\(Intel XPU, (?:integrated|discrete)\)\s*$")


def integrated_xpu(device_str: str, devices: list[dict]) -> dict | None:
    """The hardware entry of ``device_str`` when it is an integrated XPU device."""
    if not device_str.startswith("xpu"):
        return None
    for device in devices:
        if device.get("id") == device_str and device.get("type") == "xpu":
            return device if device.get("is_integrated") else None
    return None


def verdict_key(device: dict, driver: str | None, model_name: str, architecture: str) -> str:
    from .gpu_guard import current_app_version

    return "|".join(
        (
            "xpu-speed",
            str(device.get("name") or device.get("id")),
            driver or "",
            str(getattr(torch.version, "xpu", "") or ""),
            current_app_version(),
            architecture,
            model_name,
        )
    )


def probe_input() -> torch.Tensor:
    """The fixed test tile: the same values on every run."""
    generator = torch.Generator().manual_seed(0)
    return torch.rand((1, 3, PROBE_SIZE, PROBE_SIZE), generator=generator)


def time_run(
    model,
    sample: torch.Tensor,
    device: torch.device,
    dtype: torch.dtype,
    synchronize: Callable[[], None] = lambda: None,
) -> float:
    """Milliseconds of one run of ``model`` on ``sample``, after a warm-up run."""
    tile = sample.to(device).to(dtype)
    with torch.no_grad():
        model(tile)
        synchronize()
        started = time.perf_counter()
        model(tile)
        synchronize()
    return (time.perf_counter() - started) * 1000


def slower_than_cpu(verdict: dict | None) -> bool | None:
    """True or False from a stored entry, None when there is none to go by."""
    if not isinstance(verdict, dict) or verdict.get("accepted") is not True:
        return None
    gpu_ms, cpu_ms = verdict.get("gpu_ms"), verdict.get("cpu_ms")
    if isinstance(gpu_ms, bool) or isinstance(cpu_ms, bool):
        return None
    if not isinstance(gpu_ms, int | float) or not isinstance(cpu_ms, int | float):
        return None
    if not math.isfinite(gpu_ms) or not math.isfinite(cpu_ms):
        return None
    slower = verdict.get("slower_than_cpu")
    if isinstance(slower, bool):
        return slower
    return gpu_ms > cpu_ms


def record(
    store,
    key: str,
    device: dict,
    architecture: str,
    gpu_ms: float,
    cpu_ms: float,
    *,
    driver: str | None = None,
):
    """Store a timing the way the ONNX checks do, so the automatic choice reads it."""
    from .gpu_guard import current_app_version

    if driver is None:
        if isinstance(device.get("driver"), str):
            driver = device["driver"]
        elif isinstance(key, str) and key.startswith("xpu-speed|"):
            parts = key.split("|")
            if len(parts) >= 7:
                driver = parts[2]
    store.put(
        key,
        {
            "accepted": True,
            "driver": driver,
            "app_version": current_app_version(),
            "xpu_runtime": str(getattr(torch.version, "xpu", "") or ""),
            "reason": "timed against the CPU",
            "gpu_ms": round(gpu_ms, 1),
            "cpu_ms": round(cpu_ms, 1),
            "slower_than_cpu": gpu_ms > cpu_ms,
            "shape": [1, 3, PROBE_SIZE, PROBE_SIZE],
            "architecture": architecture,
            "device": str(device.get("name") or device.get("id")),
            "device_id": str(device.get("id")),
        },
    )


def fallback_message(architecture: str, device: dict, gpu_ms: float, cpu_ms: float) -> str:
    from .hardware import clean_device_name

    name = clean_device_name(_XPU_KIND.sub("", str(device.get("name") or device.get("id"))))
    return (
        f"{architecture} runs on the CPU because {name} was slower "
        f"({gpu_ms:.0f} ms against {cpu_ms:.0f} ms per tile)."
    )


def synchronize_xpu() -> None:
    if hasattr(torch, "xpu") and torch.xpu.is_available():
        torch.xpu.synchronize()
