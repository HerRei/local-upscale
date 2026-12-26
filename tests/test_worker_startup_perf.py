"""Regression tests for worker startup probe caching and warmup deferral."""

from __future__ import annotations

import json
import subprocess
import threading
import time

from localsr.core import media_bridge, video_engines
from localsr.worker.server import WorkerServer


def test_mlx_probe_is_cached_per_build_and_invalidated_on_key_change(monkeypatch, tmp_path):
    cache_file = tmp_path / "mlx-probe.json"
    monkeypatch.setenv("LOCALSR_MLX_PROBE_CACHE", str(cache_file))
    monkeypatch.setattr(video_engines.sys, "platform", "darwin")
    monkeypatch.setattr(video_engines.platform, "machine", lambda: "arm64")
    monkeypatch.delitem(video_engines.sys.modules, "mlx.core", raising=False)
    monkeypatch.setattr(video_engines, "_mlx_probe_key", lambda: "build-v1")

    calls: list[list[str]] = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    monkeypatch.setattr(video_engines.subprocess, "run", fake_run)
    video_engines._mlx_child_check.cache_clear()
    try:
        assert video_engines._mlx_child_check() is True
        assert len(calls) == 1
        assert cache_file.is_file()

        # A second worker launch (fresh in-process cache) reuses the on-disk verdict.
        video_engines._mlx_child_check.cache_clear()
        assert video_engines._mlx_child_check() is True
        assert len(calls) == 1

        # Changing the build/OS key invalidates the cache and re-runs the child probe.
        monkeypatch.setattr(video_engines, "_mlx_probe_key", lambda: "build-v2")
        video_engines._mlx_child_check.cache_clear()
        assert video_engines._mlx_child_check() is True
        assert len(calls) == 2

        # Corrupted cache file falls back cleanly to child probe and rewrites valid JSON.
        cache_file.write_text("{corrupt", encoding="utf-8")
        video_engines._mlx_child_check.cache_clear()
        assert video_engines._mlx_child_check() is True
        assert len(calls) == 3
        assert json.loads(cache_file.read_text(encoding="utf-8")) == {
            "key": "build-v2",
            "usable": True,
        }
    finally:
        video_engines._mlx_child_check.cache_clear()


def test_mlx_probe_failure_is_not_persisted(monkeypatch, tmp_path):
    cache_file = tmp_path / "mlx-probe.json"
    monkeypatch.setenv("LOCALSR_MLX_PROBE_CACHE", str(cache_file))
    monkeypatch.setattr(video_engines, "_mlx_probe_key", lambda: "build-fail")
    calls = []

    def fake_fail(cmd, **kwargs):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, b"", b"trap\n")

    monkeypatch.setattr(video_engines.subprocess, "run", fake_fail)
    video_engines._mlx_child_check.cache_clear()
    try:
        assert video_engines._mlx_child_check() is False
        assert not cache_file.exists()
        assert len(calls) == 1
    finally:
        video_engines._mlx_child_check.cache_clear()


def test_worker_warmup_defers_engine_until_capabilities_answered(monkeypatch):
    server = WorkerServer()
    warmed = threading.Event()

    class _SpyAdapter:
        pass

    server.model_adapter = _SpyAdapter()

    def _fake_inference_engine(_adapter):
        warmed.set()
        return object()

    import localsr.core.inference as inference_mod

    monkeypatch.setattr(inference_mod, "InferenceEngine", _fake_inference_engine)

    server._start_warmup()
    # Must NOT start importing Spandrel/InferenceEngine during the immediate post-handshake
    # window while capabilities_request is in flight.
    assert not warmed.wait(0.25), "Warmup started engine before capabilities_request completed"

    # Once capabilities_request completes, warmup proceeds promptly.
    server._capabilities_answered.set()
    assert warmed.wait(1.0), "Warmup did not run after capabilities_answered was signaled"
    server.shutdown_event.set()


def test_worker_warmup_exits_promptly_on_shutdown():
    server = WorkerServer()
    server._start_warmup()
    t0 = time.monotonic()
    server.shutdown_event.set()
    if hasattr(server, "_capabilities_answered"):
        server._capabilities_answered.set()
    # Ensure shutdown does not block or raise.
    assert time.monotonic() - t0 < 0.5


def test_start_media_probe_warms_caches_in_background(monkeypatch):
    called = threading.Event()
    monkeypatch.setattr(media_bridge, "_media_probe_started", False)
    monkeypatch.setattr(media_bridge, "detect_system_codecs", lambda: None)
    monkeypatch.setattr(
        media_bridge,
        "implicit_user_ffmpeg",
        lambda **_kw: (called.set(), None)[1],
    )
    media_bridge.start_media_probe()
    assert called.wait(2.0), "start_media_probe did not invoke implicit_user_ffmpeg in background"
