"""DirectML on the same GPU when a Windows edition's own GPU route cannot run.

The Windows Intel XPU and AMD ROCm editions ship a native PyTorch GPU route beside
DirectML's ONNX Runtime, so they list the GPU twice: once through their own route
(``xpu:0``; ROCm keeps torch's ``cuda:0`` id with type ``rocm``) and once through DirectML
(``directml:0``). Automatic prefers the native route. This module decides when that route
is lost and says where the work goes instead:

* ``unsupported``: the runtime sees the GPU but cannot run a kernel on it (Intel Gen9 UHD
  620, which PyTorch's XPU build has no code for, found by a kernel probe; an AMD card
  outside the ROCm edition's targets, found by its ``gcnArchName``);
* ``init_failed``: the runtime did not start (no Level Zero driver, HIP not available, a
  failed device query).

Both leave the device out of the list; the GPU's DirectML device stays and Automatic picks
it before the CPU (``hardware._device_rank``). The capability report carries one
``gpu_fallback`` entry that the app shows as a short note.

A native runtime error during a job (Level Zero, SYCL, HIP; never a full allocator) is
recorded as a crash of the device (``note_job_failure``, ``record_runtime_failure``), and the
engine restarts. The device stays listed: Automatic skips a device with a crash record and
takes the GPU's DirectML device, the app says so with its usual skipped-device note, and Try
again or a driver or LocalSR update clears the record. A device with a crash record is not
probed again either.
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
REASONS = ("unsupported", "init_failed")
# PCI vendor ids of the GPUs each route serves (DXGI adapter listing).
_VENDOR_IDS = {"xpu": 0x8086, "rocm": 0x1002}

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


def is_native_route_failure(
    error: BaseException, sticky: Callable[[BaseException], bool] | None = None
) -> bool:
    """Whether ``error`` is a native GPU runtime failure, not a full allocator or a bug.

    ``sticky`` adds the engine's list of errors that poison a GPU context (an illegal
    memory access, a launch failure), which name no runtime."""
    from .memory_errors import is_device_out_of_memory

    if is_device_out_of_memory(error):
        return False
    current: BaseException | None = error
    seen: set[int] = set()
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if _NATIVE_FAILURE.search(str(current)) or (sticky is not None and sticky(current)):
            return True
        current = current.__cause__ or current.__context__
    return False


def gpu_name_key(name: str) -> str:
    """A GPU's name without route tags or trademark marks, lower case, for matching."""
    return " ".join(_TRADEMARKS.sub("", _ROUTE_TAG.sub("", name or "")).split()).casefold()


class _ProbeIssue(str):
    def __new__(cls, error: Exception):
        from .memory_errors import is_device_out_of_memory

        issue = super().__new__(cls, first_line(error))
        issue.reason = "init_failed" if is_device_out_of_memory(error) else "unsupported"
        return issue


def kernel_probe(torch_module: Any, device: str) -> str | None:
    """Run one tiny kernel on ``device`` and read it back: None when it works, otherwise
    the first line of the error. A GPU the build has no code for fails here."""
    try:
        value = torch_module.ones(8, device=device).add_(1).sum().item()
    except Exception as error:  # noqa: BLE001 - every failure means the route cannot run
        return _ProbeIssue(error)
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
    crashed the engine before stays listed without a new probe until its driver
    (``fingerprint``) or LocalSR changes or Try again clears the record: Automatic skips it
    (``hardware.select_automatic_device``).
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
        if recorded_crash(device_id, notes, driver) is not None:
            logger.info("Not probing %s again: it crashed before", name)
            usable.append(entry)
            continue
        issue = _watched_probe(device_id, name, driver, probe, notes)
        if issue is not None:
            logger.warning("%s cannot run on %s: %s", ROUTE_NAMES.get(route, route), name, issue)
            from .memory_errors import is_device_out_of_memory

            if isinstance(issue, _ProbeIssue):
                reason = issue.reason
            else:
                reason = (
                    "init_failed" if is_device_out_of_memory(RuntimeError(issue)) else "unsupported"
                )
            losses.append(RouteLoss(route, reason, device_id, name, str(issue)))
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


def start_failure(route: str, error: BaseException | str) -> RouteLoss:
    """The route's runtime did not start (it is not available, or device_count raised).
    The GPU it would have served is the first adapter of its vendor that Windows lists."""
    return RouteLoss(route, "init_failed", None, adapter_name(route), first_line(error))


def adapter_name(route: str) -> str | None:
    """The first graphics adapter of the route's vendor that Windows lists, without starting
    a Direct3D device."""
    vendor = _VENDOR_IDS.get(route)
    if vendor is None:
        return None
    try:
        from .windows_adapters import directml_adapters

        for adapter in directml_adapters(probe=False):
            if adapter.get("vendor_id") == vendor and adapter.get("name"):
                return str(adapter["name"])
    except (OSError, RuntimeError):
        logger.debug("Could not list the graphics adapters", exc_info=True)
    return None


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


def fallback_notice(
    losses: list[RouteLoss], devices: list[dict], device_choice: dict | None = None
) -> dict | None:
    """Report the GPU that lost its native route and the device Automatic selected."""
    from . import hardware

    if not losses:
        return None
    loss = losses[0]
    if any(device.get("type") == loss.route for device in devices):
        # The route still serves another GPU, and Automatic takes that one: no note.
        return None
    directml = [device for device in devices if device.get("type") == "directml"]
    lost_gpu = _same_gpu(loss, directml)
    if lost_gpu is None and not loss.device_name:
        # The runtime did not start and no GPU of its vendor is visible: nothing was lost.
        return None
    if device_choice is None and devices:
        device_choice = hardware.select_automatic_device(devices)
    chosen_id = device_choice.get("device_id") if isinstance(device_choice, dict) else None
    if not chosen_id:
        chosen_id = lost_gpu["id"] if lost_gpu else "cpu"
    chosen = next((d for d in devices if d.get("id") == chosen_id), None)
    if chosen is None or chosen.get("type") == "cpu" or chosen_id == "cpu":
        fallback_id, fallback_name = "cpu", "CPU"
    else:
        fallback_id = str(chosen["id"])
        if chosen.get("type") == "directml":
            fallback_name = f"{display(chosen['name'])} (DirectML)"
        else:
            fallback_name = hardware._device_display_label(str(chosen.get("name") or fallback_id))
    notice: dict[str, Any] = {
        "route": loss.route,
        "route_name": ROUTE_NAMES.get(loss.route, loss.route),
        "reason": loss.reason,
        "device_name": display(loss.device_name or lost_gpu["name"]),
        "fallback_device_id": fallback_id,
        "fallback_name": fallback_name,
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
    sticky: Callable[[BaseException], bool] | None = None,
) -> bool:
    """Record a native runtime error on a fallback route as a device crash, so Automatic
    takes the GPU's DirectML device from the next run. Returns whether it was recorded."""
    if not applies() or route not in FALLBACK_ROUTES or not is_native_route_failure(error, sticky):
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


def job_route(device_id: str) -> str | None:
    """The fallback route a job's device id runs on in this engine, or None: ``xpu:N`` on
    the Windows XPU edition, ``cuda:N`` on the Windows ROCm edition (a HIP Torch)."""
    if not applies():
        return None
    import torch

    if device_id.startswith("xpu:") and (
        "+xpu" in str(torch.__version__) or getattr(torch.version, "xpu", None)
    ):
        return "xpu"
    if device_id.startswith("cuda:") and getattr(torch.version, "hip", None):
        return "rocm"
    return None


def _device_name(route: str, device_id: str) -> str:
    try:
        import torch

        index = int(device_id.split(":", 1)[1])
        if route == "rocm":
            return f"{torch.cuda.get_device_name(index)} (ROCm)"
        return f"{torch.xpu.get_device_properties(index).name} (Intel XPU)"
    except Exception:  # noqa: BLE001 - a poisoned context may refuse even this call
        logger.debug("Could not read the name of %s", device_id, exc_info=True)
        return device_id


def note_job_failure(
    device_id: object,
    error: BaseException,
    sticky: Callable[[BaseException], bool] | None = None,
) -> bool:
    """After a failed job: whether it failed natively on a fallback route, so the engine
    must restart. Such a failure is recorded as a crash of the job's GPU (unless the
    inference engine already did, raising ``RouteFailure``), so Automatic moves the work to
    DirectML on the same GPU."""
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if isinstance(current, RouteFailure):
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    if not isinstance(device_id, str):
        return False
    route = job_route(device_id)
    if route is None or not is_native_route_failure(error, sticky):
        return False
    from .hardware import device_driver_fingerprint

    driver = device_driver_fingerprint({"id": device_id, "type": route})
    return record_runtime_failure(
        route, device_id, _device_name(route, device_id), error, driver=driver, sticky=sticky
    )


def runtime_failure_message(
    route: str,
    device_name: str,
    error: BaseException,
    *,
    device_id: str | None = None,
    devices: list[dict] | None = None,
    device_choice: dict | None = None,
) -> str:
    """The job's error after a native route failure: what failed and what happens next."""
    from . import hardware

    next_step = "Automatic uses DirectML on this GPU from the next run."
    if device_choice is not None or devices:
        candidates = list(devices or ())
        if device_choice is None:
            remaining = [
                device
                for device in candidates
                if device_id is None or device.get("id") != device_id
            ]
            if remaining:
                device_choice = hardware.select_automatic_device(
                    remaining, crash_notes=_crash_notes()
                )
        chosen_id = device_choice.get("device_id") if isinstance(device_choice, dict) else None
        chosen = next((d for d in candidates if d.get("id") == chosen_id), None)
        if chosen is None or chosen.get("type") == "cpu" or chosen_id == "cpu":
            next_step = "Automatic uses the CPU from the next run."
        elif chosen.get("type") == "directml" and gpu_name_key(
            str(chosen.get("name") or "")
        ) == gpu_name_key(device_name):
            next_step = "Automatic uses DirectML on this GPU from the next run."
        else:
            if chosen.get("type") == "directml":
                fallback_name = f"{display(chosen['name'])} (DirectML)"
            else:
                fallback_name = hardware._device_display_label(str(chosen.get("name") or chosen_id))
            next_step = f"Automatic uses {fallback_name} from the next run."
    return (
        f"{ROUTE_NAMES.get(route, route)} stopped on {display(device_name)} "
        f"({first_line(error)}). {next_step}"
    )
