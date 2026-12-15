"""The engine's answer to a `sequence_proxy_request` (Contract C16): build a low-res MP4
playback copy of an image sequence off the main loop, emitting progress and cancelling cleanly."""

from __future__ import annotations

import sys
import threading
import traceback
from collections.abc import Callable
from typing import Any

from localsr.protocol.messages import (
    SequenceProxyFailed,
    SequenceProxyProgress,
    SequenceProxyReady,
)
from localsr.worker.dust_find import _CombinedEvent

# A proxy build is stopped with a `cancel_request` whose job id is this prefix and its request id.
JOB_PREFIX = "sequence_proxy:"


def run_sequence_proxy(
    data: dict[str, Any],
    *,
    send: Callable[[Any], None],
    cancel_event: Any = None,
) -> SequenceProxyReady:
    from localsr.core.sequence_proxy import PROXY_MAX_DIMENSION, make_sequence_proxy

    request_id = int(data["request_id"])
    media_path = str(data["media_path"])
    output_path = str(data["output_path"])
    fps = data.get("sequence_fps")
    max_dimension = int(data.get("max_dimension") or PROXY_MAX_DIMENSION)
    external_ffmpeg = data.get("external_ffmpeg")

    def on_progress(done: int, total: int, pct: float) -> None:
        send(
            SequenceProxyProgress(
                request_id=request_id,
                media_path=media_path,
                completed_frames=int(done),
                total_frames=int(total),
                progress=round(float(pct), 4),
            )
        )

    result = make_sequence_proxy(
        media_path,
        output_path,
        fps=float(fps) if fps is not None else None,
        max_dimension=max_dimension,
        external_ffmpeg=str(external_ffmpeg) if external_ffmpeg else None,
        progress=on_progress,
        cancel_event=cancel_event,
    )
    return SequenceProxyReady(
        request_id=request_id,
        media_path=media_path,
        output_path=result.output_path,
        width=result.width,
        height=result.height,
        frame_count=result.frame_count,
        fps=result.fps,
        duration_seconds=result.duration_seconds,
    )


class SequenceProxyService:
    """Background sequence playback proxy jobs: one at a time beside the main loop."""

    _job_prefix = JOB_PREFIX
    _thread_prefix = "sequence-proxy"

    def __init__(
        self, send: Callable[[Any], None], shutdown: threading.Event | None = None
    ) -> None:
        self._send = send
        self._shutdown = shutdown or threading.Event()
        self._running = threading.Lock()
        self._cancelled: set[int] = set()
        self._cancel_events: dict[int, threading.Event] = {}
        self._state = threading.Lock()
        self.threads: list[threading.Thread] = []

    def start(self, data: dict[str, Any]) -> threading.Thread:
        request_id = int(data["request_id"])
        with self._state:
            event = self._cancel_events.setdefault(request_id, threading.Event())
            if request_id in self._cancelled:
                event.set()
        thread = threading.Thread(
            target=self._run,
            args=(data,),
            name=f"{self._thread_prefix}-{request_id}",
            daemon=True,
        )
        self.threads = [alive for alive in self.threads if alive.is_alive()] + [thread]
        thread.start()
        return thread

    def cancel(self, job_id: str) -> bool:
        """Stop the proxy build a `cancel_request` names; False when it names none."""
        if not job_id.startswith(self._job_prefix) or not job_id[len(self._job_prefix) :].isdigit():
            return False
        request_id = int(job_id[len(self._job_prefix) :])
        with self._state:
            self._cancelled.add(request_id)
            if request_id in self._cancel_events:
                self._cancel_events[request_id].set()
        return True

    def _run(self, data: dict[str, Any]) -> None:
        request_id = int(data["request_id"])
        media_path = str(data.get("media_path") or "")
        with self._state:
            cancel_event = self._cancel_events.setdefault(request_id, threading.Event())
        stop_event = _CombinedEvent(cancel_event, self._shutdown)
        try:
            with self._running:
                if stop_event.is_set():
                    raise InterruptedError("Stopped.")
                ready = run_sequence_proxy(data, send=self._send, cancel_event=stop_event)
                self._send(ready)
        except InterruptedError:
            self._send(
                SequenceProxyFailed(
                    request_id=request_id,
                    media_path=media_path,
                    error_message="Stopped.",
                    cancelled=True,
                )
            )
        except Exception as error:  # noqa: BLE001 - a proxy failure never ends the worker
            traceback.print_exc(file=sys.stderr)
            self._send(
                SequenceProxyFailed(
                    request_id=request_id,
                    media_path=media_path,
                    error_message=str(error),
                    cancelled=False,
                )
            )
        finally:
            with self._state:
                self._cancelled.discard(request_id)
                self._cancel_events.pop(request_id, None)
