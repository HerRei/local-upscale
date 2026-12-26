"""Development-only diagnostics ring buffer and local JSONL sink for the Python engine.

Active only when ``LOCALSR_DEVDIAG=1`` is set in the environment, and excluded from
release PyInstaller builds by ``packaging/tauri_worker.spec``.
Records only scalar telemetry (ids, counts, sizes, timings) — never user file
paths, file names, or media contents.
"""

from __future__ import annotations

import json
import math
import os
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import IO, Any

DEVDIAG_MARKER = "__LOCALSR_DEVDIAG__"
DEFAULT_CAPACITY = 2048
_MAX_FIELD_STRING_LEN = 256

Scalar = bool | int | float | str


def is_enabled() -> bool:
    """Return True only when ``LOCALSR_DEVDIAG=1`` is set in the environment."""
    return os.environ.get("LOCALSR_DEVDIAG") == "1"


def default_devdiag_dir() -> Path:
    """Return the local devdiag folder under LocalSR's app data directory."""
    override = os.environ.get("LOCALSR_DEVDIAG_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
    return base / "LocalSR" / "next" / "devdiag"


def _sanitize_scalar(value: Any) -> Scalar | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return value[:_MAX_FIELD_STRING_LEN]
    return None


def _sanitize_fields(fields: dict[str, Any] | None) -> dict[str, Scalar]:
    if not fields:
        return {}
    clean: dict[str, Scalar] = {}
    for key, value in fields.items():
        scalar = _sanitize_scalar(value)
        if scalar is not None:
            clean[str(key)] = scalar
    return clean


class DevDiagBuffer:
    """Thread-safe bounded ring buffer with an optional local JSONL sink."""

    def __init__(self, capacity: int = DEFAULT_CAPACITY) -> None:
        self._capacity = max(1, int(capacity))
        self._lock = threading.Lock()
        self._events: deque[dict[str, Any]] = deque(maxlen=self._capacity)
        self._recorded = 0
        self._dropped = 0
        self._sink_file: IO[str] | None = None

    def set_sink_dir(self, directory: Path | None = None) -> Path:
        target_dir = directory if directory is not None else default_devdiag_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        path = target_dir / f"engine-{os.getpid()}.jsonl"
        with self._lock:
            if self._sink_file is not None:
                self._sink_file.close()
            handle = path.open("a", encoding="utf-8")
            for event in self._events:
                handle.write(json.dumps(event, separators=(",", ":")) + "\n")
            handle.flush()
            self._sink_file = handle
        return path

    def close_sink(self) -> None:
        with self._lock:
            if self._sink_file is not None:
                self._sink_file.close()
                self._sink_file = None

    def record(
        self,
        kind: str,
        event_id: str,
        fields: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        event = {
            "t_ms": time.time_ns() // 1_000_000,
            "layer": "engine",
            "kind": str(kind),
            "id": str(event_id),
            "fields": _sanitize_fields(fields),
        }
        with self._lock:
            if len(self._events) == self._capacity:
                self._dropped += 1
            self._recorded += 1
            self._events.append(event)
            if self._sink_file is not None:
                self._sink_file.write(json.dumps(event, separators=(",", ":")) + "\n")
                self._sink_file.flush()
        return event

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            events = [
                {
                    "t_ms": event["t_ms"],
                    "layer": event["layer"],
                    "kind": event["kind"],
                    "id": event["id"],
                    "fields": dict(event["fields"]),
                }
                for event in self._events
            ]
            return {
                "marker": DEVDIAG_MARKER,
                "layer": "engine",
                "enabled": is_enabled(),
                "capacity": self._capacity,
                "recorded": self._recorded,
                "dropped": self._dropped,
                "events": events,
            }


_BUFFER = DevDiagBuffer()


def init_sink(directory: Path | None = None) -> Path | None:
    """Attach the JSONL sink when ``LOCALSR_DEVDIAG=1`` is active."""
    if not is_enabled():
        return None
    return _BUFFER.set_sink_dir(directory)


def record(kind: str, event_id: str, fields: dict[str, Any] | None = None) -> bool:
    """Record an event if ``LOCALSR_DEVDIAG=1`` is active; otherwise a fast no-op."""
    if not is_enabled():
        return False
    _BUFFER.record(kind, event_id, fields)
    return True


def snapshot() -> dict[str, Any]:
    """Return a snapshot of the engine devdiag ring buffer."""
    return _BUFFER.snapshot()


def close_sink() -> None:
    """Close the JSONL sink file handle if open."""
    _BUFFER.close_sink()
