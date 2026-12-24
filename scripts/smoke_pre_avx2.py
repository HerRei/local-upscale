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
when PyTorch saw AVX2 (then the run was not on the emulated processor). Linux x86-64 only.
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
    capability = data.get("processor", {}).get("torch_cpu_capability")
    if capability not in {"DEFAULT", None}:
        problems.append(f"PyTorch saw {capability}: the run was not on a processor without AVX2")
    if data.get("processor", {}).get("numpy_avx2"):
        problems.append("NumPy saw AVX2: the run was not on a processor without AVX2")
    return problems


def check_edit_runtime(completed: subprocess.CompletedProcess) -> list[str]:
    if completed.returncode in ILLEGAL_INSTRUCTION:
        return ["illegal instruction (SIGILL) in sd-cli --list-devices"]
    if completed.returncode != 0:
        output = (completed.stdout or "") + (completed.stderr or "")
        return [f"sd-cli --list-devices failed (exit {completed.returncode}): {output[-2000:]}"]
    return []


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
            command = [*emulate, str(args.worker), "--cpu-smoke", str(engine_report)]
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
                environment = {
                    **os.environ,
                    "LD_LIBRARY_PATH": os.pathsep.join(
                        filter(None, (str(args.edit_runtime), os.environ.get("LD_LIBRARY_PATH")))
                    ),
                }
                listed = subprocess.run(
                    [*emulate, str(sd_cli), "--list-devices"],
                    capture_output=True,
                    text=True,
                    timeout=args.timeout,
                    check=False,
                    env=environment,
                    cwd=args.edit_runtime,
                )
                print(listed.stdout, end="", flush=True)
                print(listed.stderr, end="", file=sys.stderr, flush=True)
                result["edit_runtime_exit"] = listed.returncode
                result["edit_runtime_output"] = (listed.stdout + listed.stderr)[-4000:]
                problems += check_edit_runtime(listed)
    result["problems"] = problems
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for problem in problems:
        print(f"pre-AVX2 smoke: {problem}", file=sys.stderr)
    if not problems:
        print(f"pre-AVX2 smoke: passed under {args.qemu} -cpu {args.cpu}")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
