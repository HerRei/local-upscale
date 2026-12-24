"""The CPU engine smoke run and its check for processors without AVX2 (scripts/smoke_pre_avx2.py)."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from localsr.core import cpu_smoke

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("smoke_pre_avx2", ROOT / "scripts/smoke_pre_avx2.py")
smoke = importlib.util.module_from_spec(spec)
spec.loader.exec_module(smoke)


def finished(returncode, stdout="", stderr=""):
    return subprocess.CompletedProcess([], returncode, stdout, stderr)


def report(tmp_path, capability="DEFAULT", numpy_avx2=False):
    path = tmp_path / "cpu-smoke.json"
    data = {
        "steps": dict.fromkeys(cpu_smoke.STEPS, 0.1),
        "processor": {"torch_cpu_capability": capability, "numpy_avx2": numpy_avx2},
    }
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_an_illegal_instruction_names_the_step_it_died_in(tmp_path):
    output = "cpu-smoke step: numpy\ncpu-smoke step: pillow\ncpu-smoke step: onnxruntime\n"

    for code in (-signal.SIGILL, 128 + signal.SIGILL):
        assert smoke.check_engine(finished(code, output), tmp_path / "none.json") == [
            "illegal instruction (SIGILL) in step onnxruntime"
        ]
    assert smoke.check_edit_runtime(finished(-signal.SIGILL)) == [
        "illegal instruction (SIGILL) in sd-cli --list-devices"
    ]


def test_another_failure_names_its_step_too(tmp_path):
    problems = smoke.check_engine(finished(1, "cpu-smoke step: engine\n"), tmp_path / "x.json")

    assert problems == ["step engine failed (exit 1)"]


def test_a_run_without_avx2_passes_and_one_that_saw_avx2_does_not(tmp_path):
    assert smoke.check_engine(finished(0), report(tmp_path)) == []
    assert smoke.check_engine(finished(0), report(tmp_path, "AVX2")) == [
        "PyTorch saw AVX2: the run was not on a processor without AVX2"
    ]
    assert smoke.check_engine(finished(0), report(tmp_path, numpy_avx2=True)) == [
        "NumPy saw AVX2: the run was not on a processor without AVX2"
    ]


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell stands in for QEMU")
def test_main_fails_on_a_worker_killed_by_an_illegal_instruction(tmp_path):
    emulator = tmp_path / "qemu-x86_64"
    emulator.write_text('#!/bin/sh\necho "cpu-smoke step: torch"\nkill -ILL $$\n')
    emulator.chmod(0o755)
    out = tmp_path / "result.json"

    code = smoke.main(["--qemu", str(emulator), "--worker", "worker", "--report", str(out)])

    result = json.loads(out.read_text(encoding="utf-8"))
    assert code == 1
    assert result["problems"] == ["illegal instruction (SIGILL) in step torch"]


def test_the_cpu_smoke_runs_every_library_and_an_upscale_through_the_engine(tmp_path):
    path = tmp_path / "cpu-smoke.json"

    assert cpu_smoke.main([str(path)]) == 0

    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data["steps"]) == sorted(cpu_smoke.STEPS)
    assert "torch_cpu_capability" in data["processor"]


def test_the_worker_runs_it_before_the_engine_starts(monkeypatch, tmp_path):
    from localsr.worker import cli

    calls = []
    monkeypatch.setattr(sys, "argv", ["localsr-worker", "--cpu-smoke", str(tmp_path / "r.json")])
    monkeypatch.setattr(cpu_smoke, "main", lambda args: calls.append(args) or 0)

    with pytest.raises(SystemExit) as stopped:
        cli.main()

    assert stopped.value.code == 0 and calls == [[str(tmp_path / "r.json")]]
