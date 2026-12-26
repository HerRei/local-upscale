"""Keep a graphics driver that crashes from taking the engine down again.

A native crash in a graphics driver ends the process before any handler runs: Intel's
OpenVINO with a 2020 driver on a UHD 620 crashes while compiling a single convolution.
Two guards, both keyed by the whole GPU (device and driver identity, provider and LocalSR
version):

- Crash notes. Every GPU call (opening a session, each run) leaves a small file while it
  runs. When the engine dies of a native fault, the app starts the next engine with the
  dead engine's process ID; at startup that engine turns the dead engine's notes into a
  crash record and removes all other notes, which belong to engines the app stopped
  itself. A crash on the CPU side, or a kill (the app, the OOM killer, Task Manager),
  never counts.
- A preflight. Before the engine opens its first session on a DirectML or OpenVINO
  device, it runs itself with --gpu-preflight: the child runs a one-convolution model on
  that device through the same code, with its own crash notes. A child that dies of a
  native fault during a GPU call marks the GPU as crashed, and the engine stays up.

Standard library only: the engine runs ``settle`` before it imports anything heavy.
"""

import hashlib
import json
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from . import preparation

logger = logging.getLogger(__name__)

GATE_CACHE_ENV = "LOCALSR_ONNX_GATE_CACHE"
# Set by the app on the engine it starts after one that died of a native fault.
CRASHED_ENGINE_ENV = "LOCALSR_CRASHED_ENGINE"
# Set by the app on the engine it starts after one that hung in a driver call.
HUNG_ENGINE_ENV = "LOCALSR_HUNG_ENGINE"
PREFLIGHT_ARGUMENT = "--gpu-preflight"
COMPILE_ARGUMENT = "--npu-compile"
# Set in the preflight child: it must not start a preflight of its own.
CHILD_ENV = "LOCALSR_GPU_PREFLIGHT_CHILD"
TIMEOUT_SECONDS = 300.0
# A note older than this cannot belong to a GPU call that is still running.
STALE_NOTE_SECONDS = 3600.0
# The child could not run its test (a Python error before or around the GPU call).
UNTESTED = 2
# Start of the crash keys pulse_tensorrt.py notes around its TensorRT calls.
TENSORRT_NOTE_PREFIX = "pulse-tensorrt:"
_NPU_COMPILER_MISSING_FRAGMENTS = (
    "ze_result_error_unsupported_feature",
    "0x78000003",
)
# torch's bundled libdrm_amdgpu.so writes this when /opt/amdgpu/.../amdgpu.ids is absent.
_IGNORABLE_STDERR_LINE = "(null): No such file or directory"


def _filter_stderr_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.strip() != _IGNORABLE_STDERR_LINE]


# Crash records in this process, in case the cache cannot be written.
_CRASHED: dict[str, str] = {}
# Optional metadata for crash records written in this process (device_id, family, driver, ...).
_CRASHED_RECORDS: dict[str, dict] = {}
# GPUs whose preflight ran in this process, whatever its outcome.
_PREFLIGHT_TRIED: set[str] = set()
_PREFLIGHT_TIMEOUTS: set[str] = set()
# NPU programs whose compile ran out of time in this process (device, version, graph).
COMPILE_TIMEOUTS: set[str] = set()

_FAMILY_ALIASES = {"realesrgan": "ESRGAN", "realplksr": "PLKSR"}
_DEVICE_ID_PREFIXES = ("directml:", "openvino:", "qnn:", "cuda:", "xpu:", "mps", "cpu")


def current_app_version() -> str:
    """Current LocalSR version string, used to invalidate crash records on app updates."""
    try:
        from .. import __version__

        return str(__version__)
    except Exception:  # noqa: BLE001
        return "unknown"


def normalize_family(family: str | None) -> str | None:
    """Canonical model family name, or None for device-wide records."""
    if not family:
        return None
    cleaned = str(family).strip()
    if not cleaned or cleaned == "*":
        return None
    return _FAMILY_ALIASES.get(cleaned.casefold(), cleaned)


def crash_target_id(device_id: str, device_identity: str | None = None) -> str:
    """Crash-key device token: persistent DirectML adapter identity when known, else device_id."""
    if device_id.startswith("directml:") and isinstance(device_identity, str):
        cleaned = device_identity.strip()
        if cleaned:
            return f"directml:{cleaned.replace('|', '/')}"
    return device_id


def device_crash_key(
    device_id: str,
    *,
    driver: str = "",
    provider: str = "",
    family: str | None = None,
    app_version: str | None = None,
    device_identity: str | None = None,
) -> str:
    """Deterministic key for a device crash/hang record, scoped by version, driver and family."""
    version = app_version or current_app_version()
    norm_family = normalize_family(family)
    target = crash_target_id(device_id, device_identity)
    if provider and norm_family is None:
        return "|".join((driver, target, provider, version))
    return "|".join(("device-crash", target, driver, provider, norm_family or "*", version))


def _parse_legacy_onnx_key(key: str) -> dict:
    """Extract device_id, driver identity, provider and app_version from a legacy ONNX crash key."""
    parts = key.rsplit("|", 3)
    if len(parts) != 4:
        return {}
    identity, device_id, provider, version = parts
    if provider.endswith("ExecutionProvider") and device_id.startswith(_DEVICE_ID_PREFIXES):
        parsed = {
            "driver": identity,
            "device_id": device_id,
            "provider": provider,
            "app_version": version,
        }
        if device_id.startswith("directml:") and "/" in device_id:
            parsed["device_identity"] = device_id.removeprefix("directml:").replace("/", "|", 1)
        return parsed
    return {}


def _enriched_record(entry: dict) -> dict | None:
    key = entry.get("key")
    if not isinstance(key, str) or not key:
        return None
    record = dict(entry)
    if not record.get("device_id") or not record.get("app_version"):
        parsed = _parse_legacy_onnx_key(key)
        for field_name, value in parsed.items():
            record.setdefault(field_name, value)
    if "family" in record:
        record["family"] = normalize_family(record.get("family"))
    return record


def gate_cache_directory() -> Path:
    override = os.environ.get(GATE_CACHE_ENV)
    if override:
        return Path(override)
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "LocalSR" / "gpu-checks"
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
        return base / "LocalSR" / "gpu-checks"
    return Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "LocalSR" / "gpu-checks"


def native_fault(returncode: int | None) -> bool:
    """Whether a process died of a fault in native code: an access violation, an illegal
    instruction, an abort. Kills (SIGKILL from the OOM killer, TerminateProcess) are not."""
    if returncode is None:
        return False
    if os.name == "nt":
        # NTSTATUS error codes (0xC0000005 access violation, 0xC0000409 fast fail, ...)
        # and 3, the exit code of abort().
        return returncode == 3 or returncode & 0xFFFFFFFF >= 0xC0000000
    faults = {signal.SIGSEGV, signal.SIGBUS, signal.SIGILL, signal.SIGFPE, signal.SIGABRT}
    return returncode < 0 and -returncode in faults


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value, indent=2), encoding="utf-8")
    os.replace(temporary, path)


def _read_json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


class CrashNotes:
    def __init__(self, directory: Path):
        self.directory = directory
        self.depth: dict[str, int] = {}

    @staticmethod
    def _digest(key: str) -> str:
        return hashlib.sha256(key.encode()).hexdigest()[:16]

    def _note(self, key: str) -> Path:
        return self.directory / f"running-{self._digest(key)}-{os.getpid()}.json"

    def _record(self, key: str) -> Path:
        # One file per GPU: processes recording different GPUs never overwrite each other.
        return self.directory / f"crash-{self._digest(key)}.json"

    def crashed(self, key: str) -> str | None:
        """How this GPU crashed before ("engine" or "preflight"), or None."""
        if key in _CRASHED:
            return _CRASHED[key]
        entry = _read_json(self._record(key))
        return entry.get("cause", "engine") if entry.get("key") == key else None

    def mark(
        self,
        key: str,
        cause: str,
        *,
        device_id: str | None = None,
        device_identity: str | None = None,
        device_name: str | None = None,
        family: str | None = None,
        driver: str | None = None,
        app_version: str | None = None,
    ) -> bool:
        """Record a crash; False when the record could not be stored on disk."""
        _CRASHED[key] = cause
        record: dict[str, object] = {
            "key": key,
            "cause": cause,
            "recorded": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        if device_id:
            record["device_id"] = device_id
        if isinstance(device_identity, str) and device_identity.strip():
            record["device_identity"] = device_identity.strip()
        if device_name:
            record["device_name"] = device_name
        norm_family = normalize_family(family)
        if norm_family is not None:
            record["family"] = norm_family
        if driver:
            record["driver"] = driver
        if app_version:
            record["app_version"] = app_version
        _CRASHED_RECORDS[key] = record
        try:
            _write_json(self._record(key), record)
        except OSError:
            logger.warning("Could not store the GPU crash record", exc_info=True)
            return False
        return True

    def record_device_crash(
        self,
        device_id: str,
        cause: str,
        *,
        family: str | None = None,
        device_identity: str | None = None,
        device_name: str | None = None,
        driver: str = "",
        provider: str = "",
        app_version: str | None = None,
        key: str | None = None,
    ) -> str:
        """Record a crash or hang for a device (optionally scoped to a model family)."""
        version = app_version or current_app_version()
        resolved_key = key or device_crash_key(
            device_id,
            driver=driver,
            provider=provider,
            family=family,
            app_version=version,
            device_identity=device_identity,
        )
        self.mark(
            resolved_key,
            cause,
            device_id=device_id,
            device_identity=device_identity,
            device_name=device_name,
            family=family,
            driver=driver or None,
            app_version=version,
        )
        return resolved_key

    def records(self) -> list[dict]:
        """All recorded crashes from disk and this process, enriched with parsed metadata."""
        by_key: dict[str, dict] = {}
        try:
            paths = sorted(self.directory.glob("crash-*.json"))
        except OSError:
            paths = []
        for path in paths:
            enriched = _enriched_record(_read_json(path))
            if enriched is not None:
                enriched["_path"] = path
                by_key[enriched["key"]] = enriched
        for key, cause in list(_CRASHED.items()):
            raw = dict(_CRASHED_RECORDS.get(key) or {"key": key, "cause": cause})
            raw["cause"] = cause
            enriched = _enriched_record(raw)
            if enriched is not None:
                existing = by_key.get(key)
                if existing and "_path" in existing:
                    enriched["_path"] = existing["_path"]
                by_key[key] = enriched
        return list(by_key.values())

    def _delete_record(self, record: dict) -> None:
        key = record.get("key")
        if isinstance(key, str):
            _CRASHED.pop(key, None)
            _CRASHED_RECORDS.pop(key, None)
            path = record.get("_path") or self._record(key)
        else:
            path = record.get("_path")
        if isinstance(path, Path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove stale GPU crash record %s", path, exc_info=True)

    @staticmethod
    def _is_stale(
        record: dict,
        *,
        app_version: str,
        driver: str | None = None,
        crash_key: str | None = None,
    ) -> bool:
        rec_version = record.get("app_version")
        if isinstance(rec_version, str) and rec_version and rec_version != app_version:
            return True
        if crash_key and record.get("key") == crash_key:
            return False
        rec_driver = record.get("driver")
        if (
            isinstance(driver, str)
            and driver
            and isinstance(rec_driver, str)
            and rec_driver
            and rec_driver != driver
        ):
            return True
        return False

    @staticmethod
    def _matches_device(
        record: dict,
        device_id: str,
        device_identity: str | None = None,
        *,
        crash_key: str | None = None,
    ) -> bool:
        if crash_key and record.get("key") == crash_key:
            return True
        if device_id.startswith("directml:"):
            raw_rec_ident = record.get("device_identity")
            rec_ident = (
                raw_rec_ident.strip()
                if isinstance(raw_rec_ident, str) and raw_rec_ident.strip()
                else None
            )
            wanted_ident = (
                device_identity.strip()
                if isinstance(device_identity, str) and device_identity.strip()
                else None
            )
            if wanted_ident is not None:
                return rec_ident == wanted_ident
            return rec_ident is None and record.get("device_id") == device_id
        return record.get("device_id") == device_id

    def active_crash(
        self,
        device_id: str,
        *,
        family: str | None = None,
        driver: str | None = None,
        app_version: str | None = None,
        crash_key: str | None = None,
        device_identity: str | None = None,
        prune_stale: bool = False,
    ) -> dict | None:
        """Active crash/hang record for ``device_id`` (and ``family``), or None."""
        version = app_version or current_app_version()
        wanted_family = normalize_family(family)
        matched: dict | None = None
        for record in self.records():
            if not self._matches_device(record, device_id, device_identity, crash_key=crash_key):
                continue
            if self._is_stale(record, app_version=version, driver=driver, crash_key=crash_key):
                if prune_stale:
                    self._delete_record(record)
                continue
            rec_family = normalize_family(record.get("family"))
            if rec_family is None:
                matched = record
                break
            if wanted_family is not None and rec_family.casefold() == wanted_family.casefold():
                matched = record
        if matched is None:
            return None
        return {k: v for k, v in matched.items() if k != "_path"}

    def active_family_crashes(
        self,
        device_id: str,
        *,
        driver: str | None = None,
        app_version: str | None = None,
        crash_key: str | None = None,
        device_identity: str | None = None,
        prune_stale: bool = False,
    ) -> dict[str, dict]:
        """Map of canonical model family -> active crash record for ``device_id``."""
        version = app_version or current_app_version()
        found: dict[str, dict] = {}
        for record in self.records():
            if not self._matches_device(record, device_id, device_identity):
                continue
            if self._is_stale(record, app_version=version, driver=driver, crash_key=crash_key):
                if prune_stale:
                    self._delete_record(record)
                continue
            rec_family = normalize_family(record.get("family"))
            if rec_family is not None:
                found[rec_family] = {k: v for k, v in record.items() if k != "_path"}
        return found

    def prune_stale(
        self,
        *,
        app_version: str | None = None,
        driver_by_device: dict[str, str] | None = None,
        crash_key_by_device: dict[str, str | None] | None = None,
        driver_by_identity: dict[str, str] | None = None,
        crash_key_by_identity: dict[str, str | None] | None = None,
        has_identified_directml: bool = False,
    ) -> int:
        """Delete crash records invalidated by an app or driver update."""
        version = app_version or current_app_version()
        drivers = driver_by_device or {}
        crash_keys = crash_key_by_device or {}
        ident_drivers = driver_by_identity or {}
        ident_crash_keys = crash_key_by_identity or {}
        removed = 0
        for record in self.records():
            dev_id = record.get("device_id")
            raw_ident = record.get("device_identity")
            rec_ident = (
                raw_ident.strip() if isinstance(raw_ident, str) and raw_ident.strip() else None
            )
            if (
                has_identified_directml
                and rec_ident is None
                and isinstance(dev_id, str)
                and dev_id.startswith("directml:")
            ):
                self._delete_record(record)
                removed += 1
                continue
            if rec_ident is not None:
                driver = ident_drivers.get(rec_ident)
                crash_key = ident_crash_keys.get(rec_ident)
            else:
                driver = drivers.get(dev_id) if isinstance(dev_id, str) else None
                crash_key = crash_keys.get(dev_id) if isinstance(dev_id, str) else None
            if self._is_stale(record, app_version=version, driver=driver, crash_key=crash_key):
                self._delete_record(record)
                removed += 1
        return removed

    def clear_device(
        self,
        device_id: str,
        *,
        family: str | None = None,
        all_families: bool = False,
        device_identity: str | None = None,
    ) -> int:
        """Clear crash records for ``device_id`` (on successful run or Try again)."""
        wanted_family = normalize_family(family)
        cleared = 0
        for record in self.records():
            if not self._matches_device(record, device_id, device_identity):
                continue
            rec_family = normalize_family(record.get("family"))
            should_clear = (
                all_families
                or rec_family is None
                or (wanted_family is not None and rec_family.casefold() == wanted_family.casefold())
            )
            if not should_clear:
                continue
            self._delete_record(record)
            cleared += 1
        # Also clear in-process preflight/compile-timeout caches for this device when retrying.
        if all_families or wanted_family is None:
            targets = {device_id, crash_target_id(device_id, device_identity)}
            for cache in (_PREFLIGHT_TRIED, _PREFLIGHT_TIMEOUTS, COMPILE_TIMEOUTS):
                to_drop = {
                    key
                    for key in cache
                    if any(
                        f"|{target}|" in key or key.startswith(f"device-crash|{target}|")
                        for target in targets
                    )
                }
                cache.difference_update(to_drop)
        return cleared

    def running(self) -> list[dict]:
        notes = []
        for path in self.directory.glob("running-*.json"):
            notes.append({**_read_json(path), "path": path})
        return notes

    def settle(self, crashed_pid: int, hung_pid: int = 0) -> None:
        """At engine startup: the dead engine's notes become crash records. Notes from an
        earlier process with this engine's process ID, or too old to be running, were
        left by engines the app stopped itself and are removed; younger notes of other
        processes may belong to a GPU call still running elsewhere and stay."""
        notes = self.running()
        # A crash inside PULSE TensorRT is TensorRT's: its own record turns TensorRT off and
        # PyTorch keeps the same GPU. The device note open around that call must not also
        # make Auto skip the GPU for the whole model family.
        tensorrt_pids = {
            note.get("pid")
            for note in notes
            if str(note.get("key") or "").startswith(TENSORRT_NOTE_PREFIX)
        }
        for note in notes:
            path = note["path"]
            pid = note.get("pid")
            cause = None
            if crashed_pid and pid == crashed_pid:
                cause = "engine"
            elif hung_pid and pid == hung_pid:
                cause = "hang"
            if (
                cause is not None
                and pid in tensorrt_pids
                and str(note.get("key") or "").startswith("device-crash|")
            ):
                self._remove(path)
                continue
            if cause is not None and isinstance(note.get("key"), str):
                logger.warning("The engine crashed during a GPU call before: %s", note["key"])
                if not self.mark(
                    note["key"],
                    cause,
                    device_id=note.get("device_id")
                    if isinstance(note.get("device_id"), str)
                    else None,
                    device_identity=note.get("device_identity")
                    if isinstance(note.get("device_identity"), str)
                    else None,
                    device_name=note.get("device_name")
                    if isinstance(note.get("device_name"), str)
                    else None,
                    family=note.get("family") if isinstance(note.get("family"), str) else None,
                    driver=note.get("driver") if isinstance(note.get("driver"), str) else None,
                    app_version=note.get("app_version")
                    if isinstance(note.get("app_version"), str)
                    else None,
                ):
                    continue  # the note stays as the evidence
            elif pid != os.getpid():
                try:
                    if time.time() - path.stat().st_mtime < STALE_NOTE_SECONDS:
                        continue
                except OSError:
                    continue
            self._remove(path)

    @contextmanager
    def watch(
        self,
        key: str,
        *,
        device_id: str | None = None,
        device_identity: str | None = None,
        device_name: str | None = None,
        family: str | None = None,
        driver: str | None = None,
        app_version: str | None = None,
    ):
        # Re-entrant, so nested GPU calls keep one note.
        if self.depth.get(key):
            self.depth[key] += 1
            try:
                yield
            finally:
                self.depth[key] -= 1
            return
        self.depth[key] = 1
        note = self._note(key)
        payload: dict[str, object] = {"key": key, "pid": os.getpid()}
        if device_id:
            payload["device_id"] = device_id
        if isinstance(device_identity, str) and device_identity.strip():
            payload["device_identity"] = device_identity.strip()
        if device_name:
            payload["device_name"] = device_name
        norm_family = normalize_family(family)
        if norm_family is not None:
            payload["family"] = norm_family
        if driver:
            payload["driver"] = driver
        if app_version:
            payload["app_version"] = app_version
        try:
            _write_json(note, payload)
        except OSError:
            logger.warning("Could not note a GPU call", exc_info=True)
        try:
            yield
        finally:
            self.depth[key] = 0
            self._remove(note)

    def _remove(self, note: Path) -> None:
        """Remove a finished call's note. Cleaning up never fails the GPU call: a note
        that cannot be removed is defused, so it can blame nothing later."""
        try:
            note.unlink(missing_ok=True)
        except OSError:
            logger.warning("Could not remove a GPU call note", exc_info=True)
            try:
                _write_json(note, {"pid": 0})
            except OSError:
                pass


def settle() -> None:
    """Run once at engine startup, before anything heavy is imported."""
    try:
        crashed_pid = int(os.environ.pop(CRASHED_ENGINE_ENV, "0"))
    except ValueError:
        crashed_pid = 0
    try:
        hung_pid = int(os.environ.pop(HUNG_ENGINE_ENV, "0"))
    except ValueError:
        hung_pid = 0
    try:
        CrashNotes(gate_cache_directory()).settle(crashed_pid, hung_pid=hung_pid)
    except OSError:
        logger.warning("Could not read the GPU crash notes", exc_info=True)


def _bind_to_this_process(process: subprocess.Popen):
    """Windows: put the child in a job object that ends it when the last handle to the job
    closes. Only this engine holds that handle, so an engine that is killed takes its
    preflight child along at once, even while the child blocks in a driver. Returns the
    job handle to close afterwards, or None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class Basic(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class Extended(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", Basic),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.SetInformationJobObject.argtypes = (
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    )
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        return None
    info = Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    extended_limit_information = 9
    if not (
        kernel32.SetInformationJobObject(
            job, extended_limit_information, ctypes.byref(info), ctypes.sizeof(info)
        )
        and kernel32.AssignProcessToJobObject(job, int(process._handle))
    ):
        logger.warning("Could not tie the preflight to the engine: %s", ctypes.get_last_error())
        kernel32.CloseHandle(job)
        return None
    return job


def _release_binding(job) -> None:
    if job is not None:
        import ctypes

        ctypes.WinDLL("kernel32").CloseHandle(ctypes.c_void_p(job))


def child_main(argv: list[str]) -> int:
    """Run a one-convolution model on the device ``argv[0]`` through the engine's ONNX
    route, including its comparison with the CPU. Exit 0 when the GPU ran, UNTESTED when
    the test could not run."""
    if os.name != "nt":
        # A hard limit for a child whose engine is gone, which holds even while a driver
        # call blocks the interpreter: SIGALRM's default action ends the process, and
        # Python installs no handler for it. On Windows the engine's job object does this.
        signal.alarm(int(TIMEOUT_SECONDS) + 30)
    try:
        from types import SimpleNamespace

        import spandrel
        import torch

        from .inference import _onnx_route
        from .onnx_runtime import GpuRouteRejected, OnnxImageDescriptor

        route = _onnx_route(argv[0])
        if route is None:
            raise RuntimeError(f"{argv[0]} is not an ONNX Runtime GPU")
        network = torch.nn.Conv2d(3, 3, 3, padding=1)
        descriptor = spandrel.ImageModelDescriptor(
            network,
            state_dict=network.state_dict(),
            architecture=SimpleNamespace(name="GPU preflight"),
            purpose="Restoration",
            tags=[],
            supports_half=False,
            supports_bfloat16=False,
            scale=1,
            input_channels=3,
            output_channels=3,
            size_requirements=spandrel.SizeRequirements(minimum=8, multiple_of=8),
        )
        converted = OnnxImageDescriptor(descriptor, route=route)
        try:
            with torch.no_grad():
                converted(torch.rand(1, 3, 64, 64, generator=torch.Generator().manual_seed(0)))
        except GpuRouteRejected:
            pass  # it ran without crashing; the engine's own check decides the rest
    except Exception:  # noqa: BLE001 - reported through the exit code
        logger.exception("The GPU preflight could not run")
        return UNTESTED
    return 0


def _child_command(*arguments: str) -> list[str]:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command += ["-m", "localsr.worker"]
    return [*command, *arguments]


def _command(device: str) -> list[str]:
    return _child_command(PREFLIGHT_ARGUMENT, device)


def compile_main(argv: list[str]) -> int:
    """Compile the graph in file ``argv[1]`` of architecture ``argv[2]`` for the NPU ``argv[0]`` into the engine's NPU
    cache. Exit 0 when the program is cached, UNTESTED when it could not be built."""
    if os.name != "nt":
        signal.alarm(int(TIMEOUT_SECONDS) + 30)  # as in child_main
    try:
        from .inference import _onnx_route
        from .onnx_runtime import compile_into_cache

        route = _onnx_route(argv[0])
        if route is None:
            raise RuntimeError(f"{argv[0]} is not an ONNX Runtime device")
        compile_into_cache(route, Path(argv[1]).read_bytes(), argv[2])
    except Exception:  # noqa: BLE001 - reported through the exit code
        logger.exception("The NPU compile could not run")
        return UNTESTED
    return 0


def compile_npu(device: str, graph: bytes, architecture: str, stop: threading.Event) -> str:
    """Compile a graph for an NPU in a separate process, which leaves the program in the
    NPU cache: "done", "failed" or "crashed" (a native fault). A compiler that never
    returns holds the interpreter's lock for good, so the engine only waits here: the
    child is killed when ``stop`` is set."""
    with tempfile.TemporaryDirectory(
        prefix="localsr-npu-compile-", ignore_cleanup_errors=True
    ) as directory:
        graph_path = Path(directory) / "graph.onnx"
        graph_path.write_bytes(graph)
        log_path = Path(directory) / "child.log"
        # The child shares the engine's cache directory: that is where it leaves its result.
        env = dict(os.environ, **{CHILD_ENV: "1"})
        env.pop(CRASHED_ENGINE_ENV, None)
        with log_path.open("wb") as log:
            process = subprocess.Popen(
                _child_command(COMPILE_ARGUMENT, device, str(graph_path), architecture),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env=env,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            job = _bind_to_this_process(process)
            try:
                while process.poll() is None:
                    if stop.wait(0.1):
                        process.kill()
                        process.wait()
                        return "stopped"
            finally:
                _release_binding(job)
        code = process.returncode
        if code == 0:
            return "done"
        log_text = log_path.read_text(encoding="utf-8", errors="replace")
        tail = _filter_stderr_lines(log_text.splitlines())[-12:]
        logger.warning("The NPU compile ended with exit code %s:\n%s", code, "\n".join(tail))
        if native_fault(code):
            return "crashed"
        lowered = log_text.lower()
        if any(fragment in lowered for fragment in _NPU_COMPILER_MISSING_FRAGMENTS):
            return "compiler-missing"
        return "failed"


def run(
    device: str,
    cancel_event: threading.Event | None = None,
    status: Callable[[int, int], None] | None = None,
) -> str:
    """ "passed", "crashed", "timeout" or "unknown".

    ``status(elapsed, left)`` is called every few seconds with whole seconds, so the
    window shows the test is alive and when it gives up.
    """

    def check_cancelled():
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Cancelled")

    check_cancelled()
    with tempfile.TemporaryDirectory(
        prefix="localsr-gpu-preflight-", ignore_cleanup_errors=True
    ) as directory:
        env = dict(os.environ, **{CHILD_ENV: "1", GATE_CACHE_ENV: directory})
        env.pop(CRASHED_ENGINE_ENV, None)
        log_path = Path(directory) / "child.log"
        with log_path.open("wb") as log:
            try:
                process = subprocess.Popen(
                    _command(device),
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    env=env,
                    creationflags=0x08000000 if os.name == "nt" else 0,
                )
            except OSError:
                logger.warning("Could not start the GPU preflight", exc_info=True)
                return "unknown"
            job = _bind_to_this_process(process)
            try:
                started = time.monotonic()
                deadline = started + TIMEOUT_SECONDS
                next_status = started
                while process.poll() is None:
                    if status is not None and time.monotonic() >= next_status:
                        next_status = time.monotonic() + preparation.STATUS_INTERVAL_SECONDS
                        status(
                            round(time.monotonic() - started),
                            max(0, round(deadline - time.monotonic())),
                        )
                    if cancel_event is not None and cancel_event.is_set():
                        process.kill()
                        process.wait()
                        raise InterruptedError("Cancelled")
                    if time.monotonic() > deadline:
                        process.kill()
                        process.wait()
                        logger.warning("The GPU preflight on %s did not finish in time", device)
                        return "timeout"
                    time.sleep(0.1)
            finally:
                _release_binding(job)
        check_cancelled()
        code = process.returncode
        if code == 0:
            return "passed"
        during_gpu_call = bool(CrashNotes(Path(directory)).running())
        tail = _filter_stderr_lines(
            log_path.read_text(encoding="utf-8", errors="replace").splitlines()
        )[-12:]
        logger.warning(
            "The GPU preflight on %s ended with exit code %s%s:\n%s",
            device,
            code,
            " during a GPU call" if during_gpu_call else "",
            "\n".join(tail),
        )
        return "crashed" if during_gpu_call and native_fault(code) else "unknown"


class Passed:
    """GPUs whose preflight finished, by the same key as the crash records."""

    def __init__(self, directory: Path):
        self.path = directory / "preflight.json"

    def __contains__(self, key: str) -> bool:
        return key in _read_json(self.path)

    def add(self, key: str) -> None:
        entries = _read_json(self.path)
        entries[key] = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            _write_json(self.path, entries)
        except OSError:
            logger.warning("Could not store the GPU preflight result", exc_info=True)
