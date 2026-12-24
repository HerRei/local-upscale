"""DirectML on the same GPU when a Windows edition's own GPU route cannot run.

The Windows Intel XPU edition (and any other Windows edition that ships a native PyTorch
GPU route beside DirectML's ONNX Runtime) lists the GPU twice: once through its own route
(``xpu:0``) and once through DirectML (``directml:0``). Automatic prefers the native route.
This module decides when that route is lost and says where the work goes instead:

* ``unsupported``: the runtime sees the GPU but cannot run a kernel on it (Intel Gen9 UHD
  620, which PyTorch's XPU build has no code for);
* ``init_failed``: the runtime did not start (no Level Zero driver, a failed device query);
* ``crashed``: the route crashed the engine before (a native fault while it ran), so the
  check is not repeated until the driver or LocalSR changes;
* ``runtime_error``: a job stopped with a native runtime error (Level Zero, SYCL, HIP)
  that is not a full allocator. It is recorded like a crash, so Automatic moves on.

In every case the GPU's DirectML device stays in the list and Automatic picks it before the
CPU (``hardware._device_rank``). The capability report carries one ``gpu_fallback`` entry
that the app shows as a short note.
"""

from __future__ import annotations

import logging
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

# Torch GPU routes that have a DirectML fallback on Windows.
FALLBACK_ROUTES = frozenset({"xpu", "rocm"})
ROUTE_NAMES = {"xpu": "Intel XPU", "rocm": "AMD ROCm"}
REASONS = ("unsupported", "init_failed", "crashed", "runtime_error")

# What Level Zero, SYCL / Unified Runtime and HIP raise when the device or its code fails.
# Not a full allocator: memory_errors.is_device_out_of_memory decides that first.
_NATIVE_FAILURE = re.compile(
    r"UR_RESULT_ERROR|ZE_RESULT_ERROR|PI_ERROR|Native API failed|Native API returns"
    r"|level[_ ]zero|No device of requested type|SYCL (?:exception|error)|sycl::"
    r"|DEVICE_LOST|device lost|invalid device function|no kernel image is available"
    r"|hipError|HIP error|no binary for gpu|kernel bundle|not supported on this device"
    r"|torch\.xpu\.|XPU (?:error|device)",
    re.IGNORECASE,
)
# "(Intel XPU, discrete)" / "(AMD ROCm)" / "(DirectML)" route tags on device names.
_ROUTE_TAG = re.compile(r"\s*\((?:Intel XPU(?:, \w+)?|ROCm|AMD ROCm|DirectML|CUDA)\)\s*$")
_TRADEMARKS = re.compile(r"\((?:R|TM|C)\)|[®™©]")


@dataclass(frozen=True)
class RouteLoss:
    """A native GPU route (or one of its devices) that this engine cannot use."""

    route: str
    reason: str
    device_id: str | None = None
    device_name: str | None = None
    detail: str = ""


def applies() -> bool:
    """Whether this platform has a DirectML fallback (Windows only)."""
    return sys.platform == "win32"


def first_line(error: BaseException | str) -> str:
    text = str(error).strip()
    return (text.splitlines() or [type(error).__name__])[0][:240]


def is_native_route_failure(error: BaseException) -> bool:
    """Whether ``error`` is a native GPU runtime failure, not a full allocator or a bug."""
    from .memory_errors import is_device_out_of_memory

    if is_device_out_of_memory(error):
        return False
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if _NATIVE_FAILURE.search(str(current)):
            return True
        current = current.__cause__ or current.__context__
    return False


def gpu_name_key(name: str) -> str:
    """A GPU's name without route tags or trademark marks, lower case, for matching."""
    return " ".join(_TRADEMARKS.sub("", _ROUTE_TAG.sub("", name or "")).split()).casefold()


def kernel_probe(torch_module: Any, device: str) -> str | None:
    """Run one tiny kernel on ``device`` and read it back: None when it works, otherwise
    the first line of the error. A GPU the build has no code for fails here."""
    try:
        value = torch_module.ones(8, device=device).add_(1).sum().item()
    except Exception as error:  # noqa: BLE001 - every failure means the route cannot run
        return first_line(error)
    return None if value == 16 else f"kernel check returned {value!r}, expected 16"


def _crash_notes():
    from .gpu_guard import CrashNotes, gate_cache_directory

    return CrashNotes(gate_cache_directory())


def recorded_crash(device_id: str, notes=None, driver: str | None = None) -> dict | None:
    """A device-wide crash record for ``device_id`` that is still valid, or None."""
    try:
        record = (notes or _crash_notes()).active_crash(device_id, family=None, driver=driver)
    except Exception:  # noqa: BLE001 - a broken cache must never hide a device
        logger.debug("Crash record lookup failed for %s", device_id, exc_info=True)
        return None
    if record is None or record.get("family"):
        return None
    return record


def checked_devices(
    route: str,
    indices: range | list[int],
    describe: Callable[[int], dict],
    probe: Callable[[str], str | None],
    *,
    fingerprint: Callable[[dict], str | None] | None = None,
    notes=None,
) -> tuple[list[dict], list[RouteLoss]]:
    """The route's devices that can run work, and the ones it lost (with why).

    ``describe(index)`` returns the capability entry of one device (it may raise: the
    device query itself failed), ``probe(device_id)`` runs a kernel on it. A device that
    crashed the engine before is not probed again until its driver (``fingerprint``) or
    LocalSR changes.
    """
    usable: list[dict] = []
    losses: list[RouteLoss] = []
    for index in indices:
        device_id = f"{route}:{index}"
        try:
            entry = describe(index)
        except Exception as error:  # noqa: BLE001 - the device query failed
            losses.append(RouteLoss(route, "init_failed", device_id, None, first_line(error)))
            continue
        name = str(entry.get("name") or device_id)
        driver = _fingerprint(fingerprint, entry)
        crash = recorded_crash(device_id, notes, driver)
        if crash is not None:
            losses.append(RouteLoss(route, "crashed", device_id, name, str(crash.get("cause", ""))))
            continue
        issue = _watched_probe(device_id, name, driver, probe, notes)
        if issue is not None:
            logger.warning("%s cannot run on %s: %s", ROUTE_NAMES.get(route, route), name, issue)
            losses.append(RouteLoss(route, "unsupported", device_id, name, issue))
            continue
        usable.append(entry)
    return usable, losses


def _fingerprint(fingerprint, entry: dict) -> str | None:
    if fingerprint is None:
        return None
    try:
        return fingerprint(entry)
    except Exception:  # noqa: BLE001 - an unreadable driver version keeps the record
        return None


def _watched_probe(device_id: str, name: str, driver, probe, notes) -> str | None:
    """Probe inside a crash note, so a native fault in the probe records the device and the
    next start skips it instead of crashing again."""
    try:
        from .gpu_guard import current_app_version, device_crash_key

        crash_notes = notes or _crash_notes()
        watch = crash_notes.watch(
            device_crash_key(device_id, driver=driver or ""),
            device_id=device_id,
            device_name=name,
            driver=driver,
            app_version=current_app_version(),
        )
    except Exception:  # noqa: BLE001 - no cache directory: probe without the note
        logger.debug("No crash note for the %s probe", device_id, exc_info=True)
        return probe(device_id)
    with watch:
        return probe(device_id)


def start_failure(route: str, error: BaseException) -> RouteLoss:
    """The route's runtime did not start (is_available or device_count raised)."""
    return RouteLoss(route, "init_failed", None, None, first_line(error))


def _same_gpu(loss: RouteLoss, candidates: list[dict]) -> dict | None:
    if not candidates:
        return None
    if loss.device_name:
        wanted = gpu_name_key(loss.device_name)
        named = [device for device in candidates if gpu_name_key(device["name"]) == wanted]
        if len(named) == 1:
            return named[0]
    vendor = {"xpu": "intel", "rocm": "amd"}.get(loss.route)
    if vendor is not None:
        same_vendor = [
            device
            for device in candidates
            if vendor in gpu_name_key(device["name"])
            or (vendor == "amd" and "radeon" in gpu_name_key(device["name"]))
        ]
        if same_vendor:
            return max(same_vendor, key=lambda device: int(device.get("total_memory") or 0))
    return None


def fallback_notice(losses: list[RouteLoss], devices: list[dict]) -> dict | None:
    """What the app says when a native route was lost: the first loss, and the DirectML
    device of the same GPU that takes the work (the CPU when there is none)."""
    if not losses:
        return None
    loss = losses[0]
    directml = [device for device in devices if device.get("type") == "directml"]
    target = _same_gpu(loss, directml)
    if target is None and loss.device_name is None:
        # The runtime did not start and no GPU of its vendor is visible: nothing was lost.
        return None
    notice: dict[str, Any] = {
        "route": loss.route,
        "route_name": ROUTE_NAMES.get(loss.route, loss.route),
        "reason": loss.reason,
        "device_name": display(loss.device_name or target["name"]),
        "fallback_device_id": target["id"] if target is not None else "cpu",
        "fallback_name": f"{display(target['name'])} (DirectML)" if target is not None else "CPU",
    }
    if loss.detail:
        notice["detail"] = loss.detail
    return notice


def display(name: str) -> str:
    """A device name without its route tag or trademark marks, as the Hardware menu shows it."""
    return " ".join(_TRADEMARKS.sub("", _ROUTE_TAG.sub("", name or "")).split())


class RouteFailure(RuntimeError):
    """A job stopped on a native GPU route; the GPU's DirectML device takes the next run."""


def record_runtime_failure(
    route: str,
    device_id: str,
    device_name: str,
    error: BaseException,
    *,
    driver: str | None = None,
) -> bool:
    """Record a native runtime error on a fallback route as a device crash, so Automatic
    takes the GPU's DirectML device from the next run. Returns whether it was recorded."""
    if not applies() or route not in FALLBACK_ROUTES or not is_native_route_failure(error):
        return False
    try:
        _crash_notes().record_device_crash(
            device_id,
            f"runtime_error: {first_line(error)}",
            device_name=device_name,
            driver=driver or "",
        )
    except Exception:  # noqa: BLE001 - recording must never hide the job's own error
        logger.warning("Could not record the %s failure", device_id, exc_info=True)
        return False
    return True


def runtime_failure_message(route: str, device_name: str, error: BaseException) -> str:
    """The job's error after a native route failure: what failed and what happens next."""
    return (
        f"{ROUTE_NAMES.get(route, route)} stopped on {display(device_name)} "
        f"({first_line(error)}). Automatic uses DirectML on this GPU from the next run."
    )
