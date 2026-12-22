"""Exercise a packaged LocalSR worker without relying on a visible GUI."""

import argparse
import json
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path, help="Path to packaged localsr-worker executable")
    parser.add_argument(
        "--allow-mps-without-neural-engine",
        action="store_true",
        help="Accept MPS reported without Neural Engine / Core ML (Intel Mac edition)",
    )
    args = parser.parse_args()
    worker = args.worker
    if not worker.is_file():
        print(f"Packaged worker not found: {worker}", file=sys.stderr)
        return 2

    requests = "\n".join(
        (
            json.dumps({"type": "handshake_request", "data": {"protocol_version": 1}}),
            json.dumps({"type": "capabilities_request", "data": {}}),
            json.dumps({"type": "shutdown_request", "data": {}}),
            "",
        )
    )
    completed = subprocess.run(
        [str(worker)],
        input=requests,
        text=True,
        capture_output=True,
        timeout=90,
        check=False,
    )
    message_types = []
    devices = []
    features = []
    for line in completed.stdout.splitlines():
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict):
            message_types.append(message.get("type"))
            if message.get("type") == "engine_info":
                features = message.get("data", {}).get("features", [])
            if message.get("type") == "capabilities_info":
                devices = message.get("data", {}).get("devices", [])

    required = {"worker_ready", "engine_info", "capabilities_info"}
    if completed.returncode != 0 or not required.issubset(message_types):
        print(completed.stdout, file=sys.stderr)
        print(completed.stderr, file=sys.stderr)
        print(
            f"Worker smoke test failed (exit {completed.returncode}, messages {message_types}).",
            file=sys.stderr,
        )
        return 1
    if "diagnosis" not in features:
        print(completed.stderr, file=sys.stderr)
        print(
            "The packaged worker does not advertise the 'diagnosis' feature "
            f"(features={features}).",
            file=sys.stderr,
        )
        return 1
    # The frozen worker must keep Core ML's native module on Apple silicon;
    # coremltools would otherwise import without it and silently disable it.
    # Intel Mac builds have no Neural Engine / coremltools and opt in to skip this.
    mps = next((device for device in devices if device.get("id") == "mps"), None)
    if (
        mps is not None
        and not mps.get("neural_engine")
        and not args.allow_mps_without_neural_engine
    ):
        print(completed.stderr, file=sys.stderr)
        print(
            "The packaged worker cannot load Core ML (coremltools native module).", file=sys.stderr
        )
        return 1
    # The worker imports most of itself on first use; a module the freeze left out
    # would otherwise only show at the first job.
    imports = subprocess.run(
        [str(worker), "--import-check"],
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=300,
        check=False,
    )
    # A worker without the check would start serving and exit 0 on the closed input,
    # so success needs the report itself.
    report = {}
    for line in imports.stdout.splitlines():
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(message, dict) and "checked" in message:
            report = message
    if imports.returncode != 0 or not report.get("checked") or report.get("failed") != {}:
        print(imports.stdout, file=sys.stderr)
        print(imports.stderr, file=sys.stderr)
        print(
            "The packaged worker failed its import check "
            f"(exit {imports.returncode}, report {report or 'missing'}).",
            file=sys.stderr,
        )
        return 1
    print("Packaged worker startup, capability IPC, deferred imports and shutdown succeeded.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
