import copy
import importlib.util
import json
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

_path = Path(__file__).resolve().parents[2] / "packaging/hosting/leaderboard/localsr_leaderboard.py"
_spec = importlib.util.spec_from_file_location("localsr_leaderboard", _path)
lb = importlib.util.module_from_spec(_spec)
sys.modules["localsr_leaderboard"] = lb
_spec.loader.exec_module(lb)

# Written by hand to match buildLeaderboardSubmission's output field by field
# (desktop/src/lib/benchmarkScore.ts:692-760) for the M1 Pro sample in benchmarkScore.test.ts.
SAMPLE = {
    "schema_version": 1,
    "benchmark_version": "localsr-benchmark-v3",
    "app_version": "0.8.0",
    "suite_tier": "standard",
    "hardware_combo": "Apple M1 Pro (10c) · Apple M1 Pro (Metal) · Apple Neural Engine · 16 GB Unified · macOS (arm64)",
    "hardware": {
        "cpu": {"name": "Apple M1 Pro", "physical_cores": 10, "logical_cores": 10, "avx2": False},
        "gpu": {
            "name": "Apple M1 Pro",
            "backend": "Metal",
            "vram_gb": None,
            "unified_memory": True,
        },
        "npu": {"name": "Apple Neural Engine", "backend": "Core ML"},
        "ram_gb": 16,
        "unified_memory": True,
        "os": "macOS",
        "arch": "arm64",
    },
    "scores": {"overall": 1058, "cpu": 1000, "gpu": 1000, "npu": 1143},
    "workloads": [
        {
            "preset": "quick",
            "model_id": "localsr_quick_x4_v1",
            "device_type": "coreml",
            "score": 1143,
            "seconds_per_input_mp": 0.42,
            "psnr_db": 52.3,
            "cv_percent": 1.8,
        },
        {
            "preset": "quick",
            "model_id": "localsr_quick_x4_v1",
            "device_type": "mps",
            "score": 1000,
            "seconds_per_input_mp": 0.48,
            "psnr_db": 55.1,
            "cv_percent": 1.2,
        },
        {
            "preset": "best",
            "model_id": "realplksr_nomoswebphoto_x4",
            "device_type": "mps",
            "score": 1000,
            "seconds_per_input_mp": 1.85,
            "psnr_db": 56.4,
            "cv_percent": 1.9,
        },
        {
            "preset": "cleanup",
            "model_id": "builtin_cleanup",
            "device_type": "cpu",
            "score": 1000,
            "seconds_per_input_mp": 0.35,
            "psnr_db": None,
            "cv_percent": 0.9,
        },
    ],
    "integrity": {
        "stable": True,
        "max_cv_percent": 1.9,
        "min_psnr_db": 52.3,
        "thermal_state": "nominal",
        "elapsed_seconds": 212.4,
    },
}


def make(cpu="Apple M1 Pro", overall_factor=1.0, **over):
    """A consistent submission with every second scaled by 1/overall_factor."""
    s = copy.deepcopy(SAMPLE)
    s["hardware"]["cpu"]["name"] = cpu
    s["hardware"]["gpu"]["name"] = cpu
    s["hardware_combo"] = f"{cpu} · {cpu} (Metal) · Apple Neural Engine · 16 GB Unified · macOS"
    for w in s["workloads"]:
        w["seconds_per_input_mp"] = round(w["seconds_per_input_mp"] / overall_factor, 4)
        w["score"] = lb.task_score(w["preset"], w["seconds_per_input_mp"])
    by = {}
    for w in s["workloads"]:
        by[w["preset"]] = max(by.get(w["preset"], 0), w["score"])
    s["scores"]["overall"] = lb.weighted_geomean([(v, lb.PRESET_WEIGHTS[k]) for k, v in by.items()])
    for name, bucket in (("cpu", "cpu"), ("gpu", "gpu"), ("npu", "npu")):
        s["scores"][name] = lb._bucket_score(s["workloads"], bucket)[0]
    s.update(over)
    return s


@pytest.fixture
def sample():
    return copy.deepcopy(SAMPLE)


@pytest.fixture
def served(tmp_path):
    """A running server on a random localhost port; yields (app, base_url)."""
    clock = {"t": 1_790_000_000.0}
    store = lb.Store(tmp_path / "lb.sqlite3")
    app = lb.App(
        store, tmp_path / "READONLY", per_client=3, per_hour_global=50, clock=lambda: clock["t"]
    )
    app.clock_state = clock
    srv = ThreadingHTTPServer(("127.0.0.1", 0), lb.make_handler(app))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def call(url, body=None, headers=None, method=None, raw=None):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    h = {"User-Agent": "LocalSR/0.8.0"}
    if data is not None:
        h["Content-Type"] = "application/json"
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read(), dict(e.headers)
