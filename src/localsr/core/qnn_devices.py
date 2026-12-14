"""Qualcomm Snapdragon NPU (HTP) discovery through ONNX Runtime's QNN execution provider.

Supports both the standalone ``onnxruntime-qnn`` (>= 2.0) plugin EP and monolithic
``onnxruntime-qnn`` (1.x) builds. Off Windows ARM64, no QNN device is ever exposed.
When ONNX Runtime advertises ``QNNExecutionProvider``, a tiny static-shape session is
probed once against ``QnnHtp.dll`` and the verdict is cached under the gate cache.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import platform
import re
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

EP_NAME = "QNNExecutionProvider"
DEFAULT_HTP_BACKEND = "QnnHtp.dll"
# Minimal valid ONNX ModelProto (ir_version=8, opset 17, Relu(image)->restored on [1, 3, 8, 8])
# so probing HTP availability requires neither torch nor onnx at startup.
_PROBE_GRAPH = (
    b'\x08\x08:m\n\x17\n\x05image\x12\x08restored"\x04Relu\x12\rqnn_htp_probe'
    b"Z\x1f\n\x05image\x12\x16\n\x14\x08\x01\x12\x10\n\x02\x08\x01\n\x02\x08\x03"
    b'\n\x02\x08\x08\n\x02\x08\x08b"\n\x08restored\x12\x16\n\x14\x08\x01\x12\x10'
    b"\n\x02\x08\x01\n\x02\x08\x03\n\x02\x08\x08\n\x02\x08\x08B\x04\n\x00\x10\x11"
)
_SNAPDRAGON_MODEL = re.compile(r"\bSnapdragon(?:\(R\))?\s+([A-Za-z0-9]+(?:\s+[A-Za-z0-9]+)?)")
_TRADEMARKS = re.compile(r"\((?:R|TM|C)\)|[®™©]")

registration_error = ""
_PROBE_MEMORY_CACHE: dict[str, bool] = {}


def is_supported_platform() -> bool:
    """QNN HTP inference is only exposed on native Windows ARM64."""
    return sys.platform == "win32" and platform.machine().lower() in {"arm64", "aarch64"}


def discovery_key() -> str:
    """Crash-note key for QNN discovery and HTP probing in this LocalSR version."""
    from .. import __version__

    return f"qnn-discovery|{__version__}"


def _crash_notes():
    from .gpu_guard import CrashNotes, gate_cache_directory

    return CrashNotes(gate_cache_directory())


def _probe_cache_path() -> Path:
    from .gpu_guard import gate_cache_directory

    return gate_cache_directory() / "qnn-probe.json"


def _read_probe_cache() -> dict:
    try:
        data = json.loads(_probe_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_probe_cache(key: str, passed: bool, error: str = "") -> None:
    path = _probe_cache_path()
    entries = _read_probe_cache()
    entries[key] = {"passed": passed, "error": error[:500]}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(f".{os.getpid()}.tmp")
        temporary.write_text(json.dumps(entries, indent=2), encoding="utf-8")
        os.replace(temporary, path)
    except OSError:
        logger.debug("Could not write QNN probe cache", exc_info=True)


@functools.cache
def _register_plugin(_ort_id: int, _plugin_id: int, _cache_dir: str) -> bool:
    global registration_error
    notes = _crash_notes()
    if notes.crashed(discovery_key()):
        registration_error = "QNN crashed the engine while probing the NPU before"
        return False
    try:
        import onnxruntime as ort
        import onnxruntime_qnn as plugin
    except ImportError:
        return False
    try:
        with notes.watch(discovery_key()):
            disable_telemetry = getattr(ort, "disable_telemetry_events", None)
            if callable(disable_telemetry):
                disable_telemetry()
            register = getattr(ort, "register_execution_provider_library", None)
            get_lib = getattr(plugin, "get_library_path", None)
            if callable(register) and callable(get_lib):
                register(EP_NAME, get_lib())
    except Exception as error:  # noqa: BLE001 - a native load failure means no QNN route
        registration_error = f"{type(error).__name__}: {error}"[:500]
        logger.info("QNN plugin could not be registered: %s", error)
        return False
    return True


def plugin_registered() -> bool:
    """Register the standalone ``onnxruntime_qnn`` plugin EP once when installed."""
    try:
        import onnxruntime as ort
        import onnxruntime_qnn as plugin
    except ImportError:
        return False
    from .gpu_guard import gate_cache_directory

    return _register_plugin(id(ort), id(plugin), str(gate_cache_directory()))


def clear_cache() -> None:
    """Reset in-process QNN discovery and probe caches (primarily for tests)."""
    global registration_error
    _register_plugin.cache_clear()
    _PROBE_MEMORY_CACHE.clear()
    registration_error = ""


def _probe_key(ort, qnn_ep, backend_path: str) -> str:
    from .. import __version__

    ort_version = str(getattr(ort, "__version__", "") or "")
    qnn_version = str(getattr(qnn_ep, "__version__", "") or "") if qnn_ep is not None else ""
    parts = [
        __version__,
        ort_version,
        qnn_version,
        platform.version(),
        backend_path,
    ]
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()[:24]


def _probe_htp_session(ort, ep_device, backend_path: str) -> tuple[bool, str]:
    """Verify that a real QNN HTP session can be created without falling back to CPU."""
    notes = _crash_notes()
    if notes.crashed(discovery_key()):
        return False, "QNN crashed during an earlier probe"
    try:
        with notes.watch(discovery_key()):
            disable_telemetry = getattr(ort, "disable_telemetry_events", None)
            if callable(disable_telemetry):
                disable_telemetry()
            session_options_cls = getattr(ort, "SessionOptions", None)
            options = session_options_cls() if callable(session_options_cls) else None
            if options is not None:
                add_entry = getattr(options, "add_session_config_entry", None)
                if callable(add_entry):
                    add_entry("session.disable_cpu_ep_fallback", "1")
            ep_options = {"backend_path": backend_path}
            if ep_device is not None and options is not None:
                add_provider = getattr(options, "add_provider_for_devices", None)
                if callable(add_provider):
                    add_provider([ep_device], ep_options)
                    session = ort.InferenceSession(_PROBE_GRAPH, sess_options=options)
                else:
                    session = ort.InferenceSession(
                        _PROBE_GRAPH,
                        sess_options=options,
                        providers=[(EP_NAME, ep_options)],
                    )
            else:
                kwargs: dict[str, object] = {"providers": [(EP_NAME, ep_options)]}
                if options is not None:
                    kwargs["sess_options"] = options
                session = ort.InferenceSession(_PROBE_GRAPH, **kwargs)
            disable_fallback = getattr(session, "disable_fallback", None)
            if callable(disable_fallback):
                disable_fallback()
            get_providers = getattr(session, "get_providers", None)
            if callable(get_providers) and EP_NAME not in get_providers():
                return False, f"{EP_NAME} was not active in probe session"
            del session
    except Exception as error:  # noqa: BLE001 - unavailable HTP backend must degrade cleanly
        logger.info("QNN HTP session probe failed: %s", error)
        return False, f"{type(error).__name__}: {error}"
    return True, ""


def _htp_probe_verdict(ort, qnn_ep, ep_device, backend_path: str) -> bool:
    key = _probe_key(ort, qnn_ep, backend_path)
    mem_key = f"{_probe_cache_path()}|{key}"
    if mem_key in _PROBE_MEMORY_CACHE:
        return _PROBE_MEMORY_CACHE[mem_key]
    cached = _read_probe_cache().get(key)
    if isinstance(cached, dict) and isinstance(cached.get("passed"), bool):
        passed = cached["passed"]
        _PROBE_MEMORY_CACHE[mem_key] = passed
        return passed
    passed, error = _probe_htp_session(ort, ep_device, backend_path)
    _write_probe_cache(key, passed, error)
    _PROBE_MEMORY_CACHE[mem_key] = passed
    return passed


def _windows_snapdragon_name() -> str:
    """Best-effort human name for the Snapdragon NPU from the Windows processor string."""
    if sys.platform != "win32":
        return "Qualcomm Hexagon NPU"
    raw = ""
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
        ) as key:
            raw, _ = winreg.QueryValueEx(key, "ProcessorNameString")
    except OSError:
        raw = platform.processor() or ""
    cleaned = " ".join(_TRADEMARKS.sub("", str(raw)).split())
    match = _SNAPDRAGON_MODEL.search(cleaned)
    if match:
        suffix = match.group(1).strip()
        # e.g. "Snapdragon X Elite", "Snapdragon X Plus", "Snapdragon 8cx"
        if suffix.lower().startswith("x ") and suffix.split()[1].lower() in {"elite", "plus"}:
            return f"Snapdragon {suffix} NPU"
        if suffix.lower().startswith("x"):
            return "Snapdragon X NPU"
        return "Snapdragon NPU"
    return "Qualcomm Hexagon NPU"


def _device_name_from_ep(ep_device) -> str:
    if ep_device is None:
        return _windows_snapdragon_name()
    metadata = getattr(ep_device, "ep_metadata", None) or {}
    if isinstance(metadata, dict):
        for key in ("FULL_DEVICE_NAME", "DEVICE_NAME", "name"):
            value = str(metadata.get(key) or "").strip()
            if value and value.upper() not in {"NPU", "HTP", "QNN"}:
                return value
    device = getattr(ep_device, "device", None)
    dev_meta = getattr(device, "metadata", None) or {}
    if isinstance(dev_meta, dict):
        for key in ("FULL_DEVICE_NAME", "DEVICE_NAME", "name"):
            value = str(dev_meta.get(key) or "").strip()
            if value and value.upper() not in {"NPU", "HTP", "QNN"}:
                return value
    return _windows_snapdragon_name()


def _qnn_driver_identity(ort, qnn_ep, ep_device, backend_path: str) -> str:
    ort_version = str(getattr(ort, "__version__", "") or "")
    qnn_version = str(getattr(qnn_ep, "__version__", "") or "") if qnn_ep is not None else ""
    parts = [
        f"qnn:{qnn_version}" if qnn_version else "",
        f"ort:{ort_version}" if ort_version else "",
        f"os:{platform.version()}",
        f"backend:{Path(backend_path).name}",
    ]
    if ep_device is not None:
        metadata = getattr(ep_device, "ep_metadata", None) or {}
        if isinstance(metadata, dict) and metadata.get("version"):
            parts.append(f"ep:{metadata['version']}")
    return "|".join(part for part in parts if part)


def _find_qnn_htp_ep_device(ort):
    get_ep_devices = getattr(ort, "get_ep_devices", None)
    if not callable(get_ep_devices):
        return None
    try:
        ep_devices = get_ep_devices()
    except Exception as error:  # noqa: BLE001
        logger.info("QNN EP device enumeration failed: %s", error)
        return None
    candidates = [d for d in ep_devices if getattr(d, "ep_name", None) == EP_NAME]
    for candidate in candidates:
        device = getattr(candidate, "device", None)
        if "NPU" in str(getattr(device, "type", "")).upper():
            return candidate
    return None


def npu_devices() -> list[dict]:
    """Return the Snapdragon NPU entry when QNNExecutionProvider and HTP probe succeed."""
    if not is_supported_platform():
        return []
    if _crash_notes().crashed(discovery_key()):
        return []
    try:
        import onnxruntime as ort
    except ImportError:
        return []
    try:
        import onnxruntime_qnn as qnn_ep
    except ImportError:
        qnn_ep = None

    ep_device = None
    backend_path = DEFAULT_HTP_BACKEND
    if qnn_ep is not None:
        if not plugin_registered():
            return []
        get_htp = getattr(qnn_ep, "get_qnn_htp_path", None)
        if callable(get_htp):
            backend_path = str(get_htp())
        ep_device = _find_qnn_htp_ep_device(ort)
        providers = set(getattr(ort, "get_available_providers", lambda: [])())
        if ep_device is None and EP_NAME not in providers:
            return []
    else:
        providers = set(getattr(ort, "get_available_providers", lambda: [])())
        if EP_NAME not in providers:
            return []

    if not _htp_probe_verdict(ort, qnn_ep, ep_device, backend_path):
        return []

    qnn_version = str(getattr(qnn_ep, "__version__", "") or "") if qnn_ep is not None else ""
    return [
        {
            "key": "0",
            "kind": "NPU",
            "name": _device_name_from_ep(ep_device),
            "backend_path": backend_path,
            "driver": _qnn_driver_identity(ort, qnn_ep, ep_device, backend_path),
            "plugin_version": qnn_version,
            "ep_device": ep_device,
        }
    ]


def device_for(key: str) -> dict | None:
    """Return the discovered QNN device matching ``key`` (typically ``"0"``)."""
    return next((device for device in npu_devices() if device["key"] == key), None)
