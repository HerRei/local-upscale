import copy
import importlib.util
import json
import math
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_path = _ROOT / "packaging/hosting/leaderboard/localsr_leaderboard.py"
_spec = importlib.util.spec_from_file_location("localsr_leaderboard", _path)
lb = importlib.util.module_from_spec(_spec)
sys.modules["localsr_leaderboard"] = lb
_spec.loader.exec_module(lb)

FIXTURE_PATH = _ROOT / "desktop/src/lib/leaderboard-submission-v4.fixture.json"
SAMPLE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))

V4_REFS = {"quick": 0.3591, "best": 7.706, "cleanup": 0.047743}
V4_WEIGHTS = {"quick": 0.42, "best": 0.43, "cleanup": 0.15}
V4_BUCKET_PRESETS = {
    "cpu": ("quick", "best", "cleanup"),
    "gpu": ("quick", "best"),
    "npu": ("quick",),
}
V4_BUCKETS = {
    "cpu": "cpu",
    "mps": "gpu",
    "cuda": "gpu",
    "rocm": "gpu",
    "xpu": "gpu",
    "directml": "gpu",
    "openvino": "gpu",
    "coreml": "npu",
    "npu": "npu",
}

V31_SAMPLE = {
    "schema_version": 2,
    "benchmark_version": "localsr-benchmark-v3.1",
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
    "scores": {"overall": 1176, "cpu": 136, "gpu": 1611, "npu": 855},
    "workloads": [
        {
            "preset": "quick",
            "model_id": "localsr_quick_x4_v1",
            "device_type": "coreml",
            "score": 855,
            "seconds_per_input_mp": 0.42,
            "psnr_db": 52.3,
            "cv_percent": 1.8,
        },
        {
            "preset": "quick",
            "model_id": "localsr_quick_x4_v1",
            "device_type": "mps",
            "score": 748,
            "seconds_per_input_mp": 0.48,
            "psnr_db": 55.1,
            "cv_percent": 1.2,
        },
        {
            "preset": "best",
            "model_id": "realplksr_nomoswebphoto_x4",
            "device_type": "mps",
            "score": 3408,
            "seconds_per_input_mp": 1.85,
            "psnr_db": 56.4,
            "cv_percent": 1.9,
        },
        {
            "preset": "cleanup",
            "model_id": "builtin_cleanup",
            "device_type": "cpu",
            "score": 136,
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
    "model_speeds": [],
}


def js_round(value: float) -> int:
    return math.floor(value + 0.5)


def v4_part_score(preset: str, seconds: float) -> int:
    return max(1, js_round(1000 * V4_REFS[preset] / seconds))


def v4_geomean(pairs: list[tuple[int, float]]) -> int | None:
    pairs = [(s, w) for s, w in pairs if s > 0 and w > 0]
    if not pairs:
        return None
    total = sum(w for _, w in pairs)
    return js_round(math.exp(sum((w / total) * math.log(s) for s, w in pairs)))


def recompute_v4(sub: dict, *, recompute_rows: bool = False) -> dict:
    """Recompute v4 scores and integrity summaries from sub['workloads'] in place."""
    workloads = sub["workloads"]
    if recompute_rows:
        for w in workloads:
            w["score"] = v4_part_score(w["preset"], w["seconds_per_input_mp"])

    by_preset: dict[str, int] = {}
    for w in workloads:
        by_preset[w["preset"]] = max(by_preset.get(w["preset"], 0), w["score"])
    if set(by_preset) == set(V4_WEIGHTS):
        sub["scores"]["overall"] = v4_geomean([(by_preset[p], V4_WEIGHTS[p]) for p in V4_WEIGHTS])
    else:
        sub["scores"]["overall"] = None

    for bucket, required in V4_BUCKET_PRESETS.items():
        by_device: dict[tuple[str, int], dict[str, int]] = {}
        for w in workloads:
            if V4_BUCKETS.get(w["device_type"]) != bucket:
                continue
            by_device.setdefault((w["device_type"], w["device_slot"]), {})[w["preset"]] = w["score"]
        complete = [
            v4_geomean([(parts[p], V4_WEIGHTS[p]) for p in required])
            for parts in by_device.values()
            if all(p in parts for p in required)
        ]
        sub["scores"][bucket] = max(complete) if complete else None

    if workloads:
        sub["integrity"]["max_cv_percent"] = max(w["cv_percent"] for w in workloads)
        psnrs = [
            w["psnr_db"]
            for w in workloads
            if V4_BUCKETS.get(w["device_type"]) != "cpu" and w["psnr_db"] is not None
        ]
        sub["integrity"]["min_psnr_db"] = min(psnrs) if psnrs else None
    return sub


def make(cpu="Apple M1 Pro", overall_factor=1.0, **over):
    """A consistent v4 submission with every second scaled by 1/overall_factor."""
    s = copy.deepcopy(SAMPLE)
    s["hardware"]["cpu"]["name"] = cpu
    s["hardware"]["gpu"]["name"] = cpu
    s["hardware_combo"] = f"{cpu} · {cpu} (Metal) · Apple Neural Engine · 16 GB Unified · macOS"
    for w in s["workloads"]:
        w["seconds_per_input_mp"] = round(w["seconds_per_input_mp"] / overall_factor, 4)
    recompute_v4(s, recompute_rows=True)
    s.update(over)
    return s


def windows_pc(cpu="Intel Core i7-8700K", overall_factor=1.0, gpu="NVIDIA GeForce RTX 3060"):
    """make() as a Windows PC: its Metal rows become CUDA rows, no Neural Engine."""
    s = make(cpu, overall_factor)
    s["hardware"].update(os="Windows", arch="x86_64", unified_memory=False, npu=None)
    s["hardware"]["gpu"] = {"name": gpu, "backend": "CUDA", "vram_gb": 12, "unified_memory": False}
    s["workloads"] = [w for w in s["workloads"] if w["device_type"] != "coreml"]
    for w in s["workloads"]:
        if w["device_type"] == "mps":
            w["device_type"] = "cuda"
    s["hardware_combo"] = f"{cpu} · {gpu} (12 GB · CUDA) · 16 GB RAM · Windows"
    return recompute_v4(s)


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
    srv = lb.Server(("127.0.0.1", 0), lb.make_handler(app))
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield app, f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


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
