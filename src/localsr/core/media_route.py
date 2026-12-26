"""Which decoder and encoder a video job used, as one info line per job.

The video code names each part of its route here when it picks it (the hardware decode and
encode probes decide while the job runs); the worker collects the notes while it runs a job
and sends them as one log line when the job ends (lane 464 could not tell from the logs
which path had run).
"""

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager

_logger = logging.getLogger("localsr.media_route")
# The worker installs no logging handler of its own: without these, info records would be
# dropped (level) or printed to stderr (propagation to a handler someone else installed).
_logger.setLevel(logging.INFO)
_logger.propagate = False

_KINDS = (("convert", "source copied by"), ("decode", "decode"), ("encode", "encode"))


def note_route(kind: str, text: str) -> None:
    """``kind`` is ``convert``, ``decode`` or ``encode``; a later note replaces an earlier
    one of the same kind (the scan check decodes before the job's own decoder starts)."""
    _logger.info(text, extra={"media_route": kind})


class _Collector(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.INFO)
        self.routes: dict[str, str] = {}
        self._routes_lock = threading.Lock()

    def emit(self, record: logging.LogRecord) -> None:
        kind = getattr(record, "media_route", None)
        if kind:
            with self._routes_lock:
                self.routes[kind] = record.getMessage()


@contextmanager
def collected_routes() -> Iterator[dict[str, str]]:
    """The route notes made while the block runs, by kind."""
    collector = _Collector()
    _logger.addHandler(collector)
    try:
        yield collector.routes
    finally:
        _logger.removeHandler(collector)


def route_line(routes: dict[str, str]) -> str:
    """``Video route: decode vp9, software; encode libsvtav1, software``, or ``""``."""
    parts = [f"{label} {routes[kind]}" for kind, label in _KINDS if kind in routes]
    return "Video route: " + "; ".join(parts) if parts else ""
