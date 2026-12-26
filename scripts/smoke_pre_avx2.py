"""Run the CPU engine on a processor without AVX2, emulated by QEMU, and fail on SIGILL.

LocalSR's x86-64 editions claim to run on CPUs without AVX2 (docs/hardware-support.md). A
wheel built for a newer processor than its own dispatch allows dies there with an illegal
instruction, which no test on an AVX2 runner sees. This runs, under
``qemu-x86_64 -cpu Nehalem`` (SSE4.2, no AVX):

- the worker's ``--cpu-smoke`` (NumPy, Pillow, OpenCV, ONNX Runtime, PyTorch and a SPAN
  upscale through the engine; ``localsr/core/cpu_smoke.py``), from a frozen worker or, with
  ``--python``, from source;
- with ``--edit-runtime``, the bundled ``sd-cli --list-devices``, which loads the ggml CPU
  backends and picks the variant for the processor (the x64 and SSE4.2 ones here).

It fails when a step dies with SIGILL (naming the step), when a step fails otherwise, and
when PyTorch or NumPy saw AVX2 (then the run was not on the emulated processor). Linux x86-64
only.

QEMU's user mode emulates the process it starts, not the programs that process executes: an
execve of an x86-64 binary runs it natively. PyInstaller's onedir bootloader restarts itself
that way on Linux, so a frozen worker starts in the state the restart leaves it in.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
import tempfile
from pathlib import Path

ILLEGAL_INSTRUCTION = {-signal.SIGILL, 128 + signal.SIGILL}


def last_step(output: str) -> str:
    steps = [
        line.removeprefix("cpu-smoke step: ").strip()
        for line in output.splitlines()
        if line.startswith("cpu-smoke step: ")
    ]
    return steps[-1] if steps else "start-up"


def check_engine(completed: subprocess.CompletedProcess, report: Path) -> list[str]:
    """What went wrong in the engine's run; empty when it passed."""
    output = (completed.stdout or "") + (completed.stderr or "")
    if completed.returncode in ILLEGAL_INSTRUCTION:
        return [f"illegal instruction (SIGILL) in step {last_step(completed.stdout or '')}"]
    if completed.returncode != 0:
        return [f"step {last_step(completed.stdout or '')} failed (exit {completed.returncode})"]
    try:
        data = json.loads(report.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return [f"no report from the engine: {output[-2000:]}"]
    problems = []
    processor = data.get("processor") if isinstance(data, dict) else None
    if not isinstance(processor, dict):
        processor = {}
    capability = processor.get("torch_cpu_capability")
    if not isinstance(capability, str) or not capability.strip():
        problems.append("no PyTorch CPU capability in the report")
    elif capability != "DEFAULT":
        problems.append(f"PyTorch saw {capability}: the run was not on a processor without AVX2")
    if not isinstance(processor.get("numpy_avx2"), bool):
        problems.append("no NumPy AVX2 check in the report")
    elif processor["numpy_avx2"]:
        problems.append("NumPy saw AVX2: the run was not on a processor without AVX2")
    return problems


def check_edit_runtime(
    native: subprocess.CompletedProcess,
    emulated: subprocess.CompletedProcess,
    traced: subprocess.CompletedProcess | None = None,
) -> list[str]:
    """What went wrong with sd-cli; native is the run on the runner's own processor."""
    if native.returncode != 0:
        return [
            "sd-cli --list-devices fails on the runner's own processor too "
            f"(exit {native.returncode}): {output_of(native)}"
        ]
    if emulated.returncode in ILLEGAL_INSTRUCTION:
        return ["illegal instruction (SIGILL) in sd-cli --list-devices"]
    if emulated.returncode != 0:
        problem = f"sd-cli --list-devices failed under QEMU (exit {emulated.returncode})"
        problem += f": {output_of(emulated)}" if output_of(emulated) else " with no output"
        if traced is not None:
            calls = "\n".join((traced.stderr or "").splitlines()[-60:])
            problem += f"; its last system calls:\n{calls}\n"
        return [problem]
    return []


def output_of(completed: subprocess.CompletedProcess) -> str:
    return ((completed.stdout or "") + (completed.stderr or ""))[-2000:]


def frozen_worker_settings(worker: Path) -> list[str]:
    """QEMU -E settings that start a frozen onedir worker as its bootloader's restart would.

    PyInstaller 6's onedir bootloader on Linux sets LD_LIBRARY_PATH to its _internal folder
    and restarts itself with execvp (bootloader/src/pyi_main.c), which QEMU's user mode does
    not follow. With the archive and the process level that restart passes on, it goes on
    in this process. Should a later PyInstaller want other values, it restarts natively
    again and the AVX2 check fails the run.
    """
    executable = worker.resolve()
    library_path = [str(executable.parent / "_internal")]
    settings = {"_PYI_ARCHIVE_FILE": str(executable), "_PYI_PARENT_PROCESS_LEVEL": "-1"}
    if os.environ.get("LD_LIBRARY_PATH"):
        settings["LD_LIBRARY_PATH_ORIG"] = os.environ["LD_LIBRARY_PATH"]
        library_path.append(os.environ["LD_LIBRARY_PATH"])
    settings["LD_LIBRARY_PATH"] = os.pathsep.join(library_path)
    return [item for name, value in settings.items() for item in ("-E", f"{name}={value}")]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qemu", default="qemu-x86_64", help="QEMU user-mode x86-64 emulator")
    parser.add_argument("--cpu", default="Nehalem", help="QEMU CPU model (default: Nehalem)")
    engine = parser.add_mutually_exclusive_group(required=True)
    engine.add_argument("--worker", type=Path, help="Frozen localsr-worker")
    engine.add_argument("--python", type=Path, help="Python with localsr importable")
    parser.add_argument("--edit-runtime", type=Path, help="Folder with the bundled sd-cli")
    parser.add_argument("--report", type=Path, required=True, help="Where to write the result")
    parser.add_argument("--timeout", type=float, default=1800)
    args = parser.parse_args(argv)

    emulate = [args.qemu, "-cpu", args.cpu]
    problems: list[str] = []
    result: dict[str, object] = {"cpu": args.cpu}
    with tempfile.TemporaryDirectory(prefix="localsr-pre-avx2-") as folder:
        engine_report = Path(folder) / "cpu-smoke.json"
        if args.worker is not None:
            worker = args.worker.resolve()
            command = [
                *emulate,
                *frozen_worker_settings(worker),
                str(worker),
                "--cpu-smoke",
                str(engine_report),
            ]
        else:
            command = [
                *emulate,
                str(args.python),
                "-m",
                "localsr.core.cpu_smoke",
                str(engine_report),
            ]
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=args.timeout, check=False
        )
        print(completed.stdout, end="", flush=True)
        print(completed.stderr, end="", file=sys.stderr, flush=True)
        problems += check_engine(completed, engine_report)
        result["engine_exit"] = completed.returncode
        if engine_report.is_file():
            result["engine"] = json.loads(engine_report.read_text(encoding="utf-8"))
        if args.edit_runtime is not None:
            sd_cli = next(
                (
                    args.edit_runtime / name
                    for name in ("sd-cli", "sd")
                    if (args.edit_runtime / name).is_file()
                ),
                None,
            )
            if sd_cli is None:
                problems.append(f"no sd-cli in {args.edit_runtime}")
            else:
                # As the app starts it (image_edit.probe_runtime): no stdin, and only the
                # system's library path; sd-cli finds its own libraries through $ORIGIN.
                runs = {}
                for name, prefix in (("native", []), ("emulated", emulate)):
                    runs[name] = subprocess.run(
                        [*prefix, str(sd_cli), "--list-devices"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=args.timeout,
                        check=False,
                    )
                    print(f"sd-cli --list-devices ({name}, exit {runs[name].returncode}):")
                    print(output_of(runs[name]), flush=True)
                    result[f"edit_runtime_{name}_exit"] = runs[name].returncode
                    result[f"edit_runtime_{name}_output"] = output_of(runs[name])
                    if runs[name].returncode != 0:
                        break
                traced = None
                emulated = runs.get("emulated")
                if emulated is not None and emulated.returncode not in (0, *ILLEGAL_INSTRUCTION):
                    traced = subprocess.run(
                        [*emulate, "-strace", str(sd_cli), "--list-devices"],
                        stdin=subprocess.DEVNULL,
                        capture_output=True,
                        text=True,
                        timeout=args.timeout,
                        check=False,
                    )
                problems += check_edit_runtime(
                    runs["native"], emulated or subprocess.CompletedProcess([], 0), traced
                )
    result["problems"] = problems
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for problem in problems:
        print(f"pre-AVX2 smoke: {problem}", file=sys.stderr)
    if not problems:
        print(f"pre-AVX2 smoke: passed under {args.qemu} -cpu {args.cpu}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
