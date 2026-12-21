"""Running out of graphics memory: how to recognise it and how to tell the user.

PyTorch reports a full GPU allocator with its own wording ("MPS backend out of memory
(MPS allocated: ...). Use PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.0 ..."). That text helps
nobody on the status line, so a failed job states what ran out and what to change.
"""

from __future__ import annotations

import re

# What PyTorch's MPS, CUDA (also ROCm), HIP and XPU allocators raise when they are full.
_DEVICE_OUT_OF_MEMORY = re.compile(
    r"(?:MPS backend|CUDA|HIP|XPU) out of memory|PYTORCH_MPS_HIGH_WATERMARK_RATIO"
    r"|PYTORCH_CUDA_ALLOC_CONF|\[(?:metal::)?malloc\] unable to allocate"
    r"|\[metal\] command buffer execution failed"
    r"(?!.*(?:impacting\s*interactivity|timeout|timed\s*out|not\s*permitted|revoked|blacklisted))",
    re.IGNORECASE,
)
# What PyTorch's CPU allocator raises when the system has no memory left for a tensor.
_HOST_OUT_OF_MEMORY = re.compile(
    r"DefaultCPUAllocator: (?:not enough memory|can't allocate memory)", re.IGNORECASE
)
_EDIT_OUT_OF_MEMORY = re.compile(
    r"out of memory|OutOfDeviceMemory|VK_ERROR_OUT_OF_DEVICE_MEMORY|OutOfHostMemory"
    r"|VK_ERROR_OUT_OF_HOST_MEMORY|failed to allocate|cudaErrorMemoryAllocation"
    r"|not enough memory|cannot allocate memory|bad_alloc",
    re.IGNORECASE,
)
# The step id of Reflections (dereflect.STEP_ID), which runs in the editing runtime.
DEREFLECT_STEP = "dereflect"
# The step id of Remove background: BiRefNet makes the matte in one forward pass at a fixed
# 1024 px (about 3.4 GiB in FP16, 6 GiB in FP32), whatever the photo's size, tile size or
# output scale. A job that still does not fit on the GPU is retried on the CPU first.
BACKGROUND_STEP = "remove_background"
BACKGROUND_OUT_OF_MEMORY_MESSAGE = (
    "Remove background ran out of graphics memory. Close other apps that use the GPU and "
    "try again. Safe memory mode, a smaller tile size or output scale do not help: the matte "
    "is always made in one 1024 px pass."
)
EDIT_OUT_OF_MEMORY_MESSAGE = (
    "Not enough memory for this size. Choose a smaller size or let LocalSR "
    "place the models automatically."
)


class Refusal(Exception):
    """A refusal whose text is written for the status line (what is missing and what to
    change). A stage that fails with one shows that text as it is, without the stage's name."""


class DeviceOutOfMemoryError(RuntimeError):
    """A step that still did not fit after LocalSR tried every smaller way to run it."""

    def __init__(self, message: str, *, device_type: str = "", step: str = ""):
        super().__init__(message)
        self.device_type = device_type
        self.step = step


class EditMemoryStop(DeviceOutOfMemoryError):
    """The edit supervisor stopped the editor; the message names what it saw."""


def _chain(error: BaseException):
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        yield current
        seen.add(id(current))
        current = current.__cause__ or current.__context__


def is_device_out_of_memory(error: BaseException) -> bool:
    """Whether ``error`` is a GPU allocator that ran out of memory (not system RAM)."""
    import torch

    out_of_memory = getattr(torch, "OutOfMemoryError", None)
    return (out_of_memory is not None and isinstance(error, out_of_memory)) or bool(
        _DEVICE_OUT_OF_MEMORY.search(str(error))
    )


def is_out_of_memory(error: BaseException) -> bool:
    """Whether ``error`` is any allocator that ran out of memory: a GPU's, PyTorch's CPU
    allocator or Python's own (`MemoryError`)."""
    return (
        isinstance(error, MemoryError)
        or is_device_out_of_memory(error)
        or bool(_HOST_OUT_OF_MEMORY.search(str(error)))
    )


def is_edit_out_of_memory(text: str) -> bool:
    """Whether ``text`` from sd-cli/ggml indicates a GPU or host out-of-memory failure."""
    return bool(_EDIT_OUT_OF_MEMORY.search(text))


def memory_failure_message(
    error: BaseException,
    *,
    video: bool = False,
    interpolating_after_upscale: bool = False,
    edit: bool = False,
) -> str | None:
    """The status-line sentence for a job that ran out of graphics memory, or None.

    A message that already explains itself (SeedVR2's measured report, say) keeps its
    words: only PyTorch's own text, or LocalSR's last-resort error, is replaced.
    """
    raw = bool(_DEVICE_OUT_OF_MEMORY.search(str(error)))
    gave_up = next(
        (link for link in _chain(error) if isinstance(link, DeviceOutOfMemoryError)), None
    )
    if edit:
        if isinstance(gave_up, EditMemoryStop):
            return str(gave_up)
        if raw or gave_up is not None or _EDIT_OUT_OF_MEMORY.search(str(error)):
            return EDIT_OUT_OF_MEMORY_MESSAGE
        return None
    if gave_up is not None and gave_up.step == DEREFLECT_STEP:
        # Reflections runs fixed 768 px tiles in the editing runtime: Safe memory mode, the
        # tile size and the output scale change nothing there, its size in the row does.
        if isinstance(gave_up, EditMemoryStop):
            return str(gave_up)
        what = "memory" if gave_up.device_type == "cpu" else "graphics memory"
        return f"Reflections ran out of {what}. Choose a smaller size in the Reflections row."
    if not raw and gave_up is None:
        return None
    if not video and any(
        getattr(getattr(link, "stage", None), "step_id", "") == BACKGROUND_STEP
        for link in _chain(error)
    ):
        # Safe memory mode gives the GPU a smaller share, which this pass does not fit in.
        return BACKGROUND_OUT_OF_MEMORY_MESSAGE
    if gave_up is not None and gave_up.device_type == "cpu":
        what = "LocalSR ran out of memory"
    else:
        what = "LocalSR ran out of graphics memory"
    step = f" during {gave_up.step}" if gave_up is not None and gave_up.step else ""
    if not video:
        advice = "Turn on Safe memory mode, or choose a smaller tile size or output scale."
    elif interpolating_after_upscale:
        advice = (
            "Turn on Safe memory mode, choose a smaller output scale or fewer fixes, "
            "or set Interpolate to Before upscaling."
        )
    else:
        advice = "Turn on Safe memory mode, or choose a smaller output scale or fewer fixes."
    return f"{what}{step}. {advice}"


__all__ = [
    "DeviceOutOfMemoryError",
    "Refusal",
    "EDIT_OUT_OF_MEMORY_MESSAGE",
    "EditMemoryStop",
    "is_device_out_of_memory",
    "is_edit_out_of_memory",
    "is_out_of_memory",
    "memory_failure_message",
]
