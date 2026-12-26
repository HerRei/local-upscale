"""The Windows XPU Labs leg's edition check (scripts/check_xpu_edition.py)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from check_xpu_edition import check

RUNNER_PROBE = {
    "backend": "Intel-XPU",
    "xpu_build": True,
    "xpu_runtime_files_verified": True,
    "xpu_runtime_hashes_verified": True,
    "xpu_runtime_platform": "windows",
    "onnx_providers": ["DmlExecutionProvider", "CPUExecutionProvider"],
    "devices": ["cpu"],
    "gpu_fallback": None,
    "fallback_device": "cpu",
    "runtime_verified": True,
}


@pytest.fixture
def build(tmp_path: Path):
    engine = tmp_path / "engine"
    internal = engine / "_internal"
    for rel, size in (
        ("Library/bin/sycl9.dll", 300),
        ("Library/bin/mkl_core.3.dll", 700),
        ("torch/lib/torch_xpu.dll", 5000),
        ("onnxruntime/capi/DirectML.dll", 180),
        ("onnxruntime/capi/onnxruntime.dll", 210),
        ("localsr-worker.exe", 10),
    ):
        path = (engine if rel.endswith(".exe") else internal) / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * size)
    installer = tmp_path / "LocalSR-Windows-XPU-x86_64.exe"
    installer.write_bytes(b"i" * 4000)
    portable = tmp_path / "LocalSR-Windows-XPU-x86_64-portable.zip"
    portable.write_bytes(b"z" * 4500)
    part = tmp_path / "LocalSR-Windows-XPU-x86_64.engine.tar.gz.part-000"
    part.write_bytes(b"p" * 2000)

    def run(installed=RUNNER_PROBE, frozen=RUNNER_PROBE):
        smoke = tmp_path / "smoke.json"
        smoke.write_text(json.dumps({"passed": True, "backend_probe": installed}))
        probe = tmp_path / "probe.json"
        probe.write_text(json.dumps(frozen))
        return check(smoke, probe, engine, installer, [portable], [part])

    run.engine = engine
    return run


def test_passes_a_runner_build_and_reports_what_each_part_adds(build) -> None:
    result = build()

    assert result["passed"] is True, result["problems"]
    assert result["sizes"] == {
        "installer_bytes": 4000,
        "engine_bytes": 6400,
        "intel_runtime_bytes": 1000,
        "torch_xpu_bytes": 5000,
        "directml_fallback_bytes": 390,
        "portable_zip_bytes": 4500,
        "engine_parts_bytes": 2000,
    }
    assert result["installed_fallback_device"] == "cpu"


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        ({"onnx_providers": ["CPUExecutionProvider"]}, "DirectML fallback provider"),
        ({"xpu_runtime_files_verified": False}, "Intel runtime was not verified"),
        ({"xpu_runtime_platform": None}, "not the Windows one"),
        ({"devices": ["directml:0"]}, "does not end in the CPU"),
        ({"fallback_device": "directml:3"}, "no fallback device"),
    ],
)
def test_fails_an_engine_that_cannot_fall_back(build, change, problem) -> None:
    result = build(installed={**RUNNER_PROBE, **change})

    assert result["passed"] is False
    assert any(problem in item and "installed engine" in item for item in result["problems"])


def test_fails_an_xpu_engine_that_ships_openvino(build) -> None:
    (build.engine / "_internal/onnxruntime_ep_openvino").mkdir()

    assert "omits" in " ".join(build()["problems"])


def test_an_engine_that_finds_an_arc_gpu_needs_no_fallback_device(build) -> None:
    arc = {**RUNNER_PROBE, "devices": ["xpu:0", "directml:0", "cpu"], "fallback_device": None}

    assert build(installed=arc, frozen=arc)["passed"] is True


@pytest.mark.parametrize("where", ["installed", "frozen"])
@pytest.mark.parametrize("missing", [True, False])
def test_requires_verified_runtime_hashes(build, where, missing):
    probe = {**RUNNER_PROBE, "xpu_runtime_hashes_verified": False}
    if missing:
        del probe["xpu_runtime_hashes_verified"]
    result = build(**{where: probe})
    assert not result["passed"]
    assert f"{where} engine: bundled Intel runtime hashes were not verified" in result["problems"]
