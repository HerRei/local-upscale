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
    assert smoke.check_edit_runtime(finished(0), finished(-signal.SIGILL)) == [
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


def recording_emulator(tmp_path, body=""):
    """A stand-in for qemu-x86_64 that logs its arguments and LD_LIBRARY_PATH, then runs body."""
    log = tmp_path / "emulator.log"
    emulator = tmp_path / "qemu-x86_64"
    emulator.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "ARGS $*" "HOST_LD ${{LD_LIBRARY_PATH:-}}" >> "{log}"\n' + body
    )
    emulator.chmod(0o755)
    return emulator, log


def frozen_worker(tmp_path):
    engine = tmp_path / "engine"
    (engine / "_internal" / "edit").mkdir(parents=True)
    worker = engine / "localsr-worker"
    worker.write_text("")
    return worker


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell stands in for QEMU")
def test_a_frozen_worker_starts_in_the_state_its_bootloader_restarts_into(tmp_path, monkeypatch):
    # PyInstaller's onedir bootloader on Linux sets LD_LIBRARY_PATH and restarts itself with
    # execvp. QEMU's user mode does not follow an execve, so the restarted worker ran on the
    # runner's own processor (CI run 51712400433: PyTorch and NumPy saw AVX2).
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    emulator, log = recording_emulator(tmp_path)
    worker = frozen_worker(tmp_path)

    smoke.main(["--qemu", str(emulator), "--worker", str(worker), "--report", str(tmp_path / "r")])

    arguments = log.read_text().splitlines()[0].split()
    internal = worker.resolve().parent / "_internal"
    assert arguments[:3] == ["ARGS", "-cpu", "Nehalem"]
    assert arguments[arguments.index(str(worker.resolve())) + 1] == "--cpu-smoke"
    settings = arguments[3 : arguments.index(str(worker.resolve()))]
    assert settings == [
        "-E",
        f"_PYI_ARCHIVE_FILE={worker.resolve()}",
        "-E",
        "_PYI_PARENT_PROCESS_LEVEL=-1",
        "-E",
        f"LD_LIBRARY_PATH={internal}",
    ]


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell stands in for QEMU and sd-cli")
def test_sd_cli_runs_as_the_app_starts_it_natively_and_then_emulated(tmp_path, monkeypatch):
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    emulator, log = recording_emulator(tmp_path, 'echo "cpu-smoke step: engine"\n')
    worker = frozen_worker(tmp_path)
    edit = worker.parent / "_internal" / "edit"
    marker = tmp_path / "native.log"
    sd_cli = edit / "sd-cli"
    sd_cli.write_text(f'#!/bin/sh\necho "$* ${{LD_LIBRARY_PATH:-none}}" >> "{marker}"\n')
    sd_cli.chmod(0o755)

    smoke.main(
        ["--qemu", str(emulator), "--worker", str(worker), "--edit-runtime", str(edit)]
        + ["--report", str(tmp_path / "r.json")]
    )

    # The app runs sd-cli with the system's library path (child_processes.native_environment),
    # never LocalSR's folders: the emulator and sd-cli get none here either.
    assert marker.read_text() == "--list-devices none\n"
    lines = log.read_text().splitlines()
    assert lines[2:] == ["ARGS -cpu Nehalem " + f"{sd_cli} --list-devices", "HOST_LD "]


@pytest.mark.skipif(os.name == "nt", reason="a POSIX shell stands in for QEMU and sd-cli")
def test_an_sd_cli_failure_shows_its_output_and_where_it_failed(tmp_path):
    native_failure = smoke.check_edit_runtime(finished(1, "", "no backend"), finished(1))
    assert native_failure == [
        "sd-cli --list-devices fails on the runner's own processor too (exit 1): no backend"
    ]
    emulated = smoke.check_edit_runtime(
        finished(0, "CPU\tcpu\n"), finished(1), finished(1, "", "1 openat(...)\n2 exit_group(1)\n")
    )
    assert emulated == [
        "sd-cli --list-devices failed under QEMU (exit 1) with no output; its last system calls:"
        "\n1 openat(...)\n2 exit_group(1)\n"
    ]


@pytest.mark.parametrize(
    "processor",
    [
        None,
        {},
        {"torch_cpu_capability": None, "numpy_avx2": False},
        {"torch_cpu_capability": "", "numpy_avx2": False},
        {"torch_cpu_capability": "DEFAULT"},
        {"torch_cpu_capability": "DEFAULT", "numpy_avx2": 0},
    ],
)
def test_rejects_missing_processor_evidence(tmp_path, processor):
    path = report(tmp_path)
    data = json.loads(path.read_text())
    del data["processor"]
    if processor is not None:
        data["processor"] = processor
    path.write_text(json.dumps(data))
    problems = smoke.check_engine(finished(0), path)
    if not processor or not processor.get("torch_cpu_capability"):
        assert "no PyTorch CPU capability in the report" in problems
    if not processor or not isinstance(processor.get("numpy_avx2"), bool):
        assert "no NumPy AVX2 check in the report" in problems
