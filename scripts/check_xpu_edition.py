"""Check a built Windows Intel XPU edition and report its size.

Run by the windows-installers Labs leg after the installer smoke test. It reads the
``--backend-probe Intel-XPU`` results of the installed engine (in the smoke report) and of
the frozen engine folder, and fails unless both show:

- an XPU Torch build whose bundled oneAPI runtime matched its wheel hashes (Windows DLLs
  in Library/bin, src/localsr/core/xpu_runtime.py);
- ONNX Runtime's DirectML provider loaded in the same engine (the fallback of
  src/localsr/core/gpu_fallback.py);
- a device list that ends in the CPU and, without a usable Intel GPU (a CI runner has none),
  a fallback device that is in that list.

The engine must not carry the OpenVINO plugin: like the Linux XPU edition, this one
omits it. The report records the installer, engine, engine parts and portable zip sizes
and what the Intel runtime and the DirectML fallback add.
"""

from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

DIRECTML_FILES = (
    "DirectML.dll",
    "onnxruntime.dll",
    "onnxruntime_providers_shared.dll",
    "onnxruntime_pybind11_state.pyd",
)


def check_probe(probe: dict, where: str) -> list[str]:
    problems = []
    if probe.get("xpu_build") is not True:
        problems.append(f"{where}: not an XPU Torch build")
    if probe.get("xpu_runtime_files_verified") is not True:
        problems.append(f"{where}: bundled Intel runtime was not verified")
    if probe.get("xpu_runtime_hashes_verified") is not True:
        problems.append(f"{where}: bundled Intel runtime hashes were not verified")
    if probe.get("xpu_runtime_platform") != "windows":
        problems.append(f"{where}: Intel runtime manifest is not the Windows one")
    if "DmlExecutionProvider" not in (probe.get("onnx_providers") or []):
        problems.append(f"{where}: DirectML fallback provider did not load")
    devices = probe.get("devices") or []
    if not devices or devices[-1] != "cpu":
        problems.append(f"{where}: device list does not end in the CPU: {devices}")
    if not any(str(device).startswith("xpu:") for device in devices):
        if probe.get("fallback_device") not in devices:
            problems.append(f"{where}: no fallback device without an Intel GPU: {probe}")
    if probe.get("runtime_verified") is not True:
        problems.append(f"{where}: CPU inference check did not run")
    return problems


def _size(paths) -> int:
    return sum(path.stat().st_size for path in paths if path.is_file())


def measure(
    engine: Path, installer: Path, portable: list[Path], parts: list[Path]
) -> dict[str, int]:
    internal = engine / "_internal"
    return {
        "installer_bytes": installer.stat().st_size,
        "engine_bytes": _size(engine.rglob("*")),
        "intel_runtime_bytes": _size((internal / "Library" / "bin").glob("*")),
        "torch_xpu_bytes": _size(
            internal / "torch" / "lib" / name for name in ("torch_xpu.dll", "c10_xpu.dll")
        ),
        "directml_fallback_bytes": _size(
            internal / "onnxruntime" / "capi" / name for name in DIRECTML_FILES
        ),
        "portable_zip_bytes": _size(portable),
        "engine_parts_bytes": _size(parts),
    }


def check(
    smoke_report: Path,
    engine_probe: Path,
    engine: Path,
    installer: Path,
    portable: list[Path],
    parts: list[Path] = (),
) -> dict:
    smoke = json.loads(smoke_report.read_text(encoding="utf-8"))
    installed = smoke.get("backend_probe")
    problems = (
        check_probe(installed, "installed engine")
        if isinstance(installed, dict)
        else ["installed engine: smoke report has no backend probe"]
    )
    problems += check_probe(json.loads(engine_probe.read_text(encoding="utf-8")), "frozen engine")
    if (engine / "_internal" / "onnxruntime_ep_openvino").exists():
        problems.append("the XPU edition ships the OpenVINO plugin, which it omits")
    if not portable:
        problems.append("no portable zip was built")
    return {
        "passed": not problems,
        "problems": problems,
        "sizes": measure(engine, installer, portable, list(parts)),
        "installed_devices": (installed or {}).get("devices"),
        "installed_fallback_device": (installed or {}).get("fallback_device"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--smoke-report", type=Path, required=True)
    parser.add_argument("--engine-probe", type=Path, required=True)
    parser.add_argument("--engine", type=Path, required=True)
    parser.add_argument("--installer", type=Path, required=True)
    parser.add_argument("--portable-glob", required=True)
    parser.add_argument("--parts-glob", default="", help="The engine parts beside the installer")
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    portable = [Path(path) for path in sorted(glob.glob(args.portable_glob))]
    parts = [Path(path) for path in sorted(glob.glob(args.parts_glob))] if args.parts_glob else []
    result = check(
        args.smoke_report, args.engine_probe, args.engine, args.installer, portable, parts
    )
    args.report.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for key, value in result["sizes"].items():
        print(f"{key}: {value} ({value / 1024**2:.1f} MiB)")
    if not result["passed"]:
        raise SystemExit("Intel XPU edition check failed:\n  " + "\n  ".join(result["problems"]))
    print("Intel XPU edition check passed")


if __name__ == "__main__":
    main()
