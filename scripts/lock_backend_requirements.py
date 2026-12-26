#!/usr/bin/env python3
"""Refresh reviewed backend locks with uv; release builds never run this resolver."""

from __future__ import annotations

import argparse
import json
import subprocess

from release_targets import REGISTRY, ROOT, targets

# AMD's stable TheRock wheel index (ROCm and HIP Torch for Windows).
AMD_WINDOWS_ROCM_INDEX = "https://stable.repo.amd.com/rocm/whl-next/"

# Editions whose PyTorch is not the one of their backend's default pins: the CUDA 12 (Legacy)
# AppImage keeps PyTorch 2.14.1, the newest release with CUDA 12.6 wheels (Pascal and Volta).
TORCH_PINS = {"linux-x86_64-cuda12-legacy": "backend-cuda12-legacy.in"}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    release_targets = targets()
    # Keep the source-only withheld locks current without adding them to the release matrix.
    withheld = json.loads(REGISTRY.read_text())["withheld_targets"]
    source_targets = []
    for entry in withheld:
        if entry["backend"] == "QNN":
            source_targets.append(
                dict(entry, platform="windows", architecture="arm64", index="cpu")
            )
    if not any(entry["id"] == "macos-x86_64-cpu" for entry in release_targets):
        source_targets.append(
            {
                "id": "macos-x86_64-cpu",
                "platform": "macos",
                "architecture": "x86_64",
                "backend": "CPU",
                "index": "",
            }
        )
    all_targets = [*release_targets, *source_targets]
    parser.add_argument("--target", choices=[target["id"] for target in all_targets])
    parser.add_argument(
        "--upgrade-package",
        action="append",
        default=[],
        metavar="NAME[==VERSION]",
        help="move one package (and only it) to a newer pin; repeatable. Without it uv keeps "
        "every existing pin, so a dependency update never reaches the shipped backend locks.",
    )
    args = parser.parse_args()
    upgrades = [flag for name in args.upgrade_package for flag in ("--upgrade-package", name)]
    resolver = subprocess.check_output(["uv", "--version"], text=True).strip()
    for target in all_targets:
        if args.target and target["id"] != args.target:
            continue
        if target.get("engine_target"):
            continue  # This package reuses another target's worker and lock.
        if target["platform"] == "macos" and target["architecture"] == "arm64":
            continue  # Apple silicon macOS resolves natively through uv.lock.
        lock = ROOT / "requirements/locks" / f"{target['id']}.txt"
        extra_flags: list[str] = []
        backend: str | None
        if target["platform"] == "macos":
            sources = ["backend-macos-intel.in"]
            # Override pyproject.toml's onnxruntime>=1.24 with 1.23.2 (the newest x86_64 macOS
            # wheel on PyPI) without altering pyproject.toml or uv.lock.
            extra_flags.extend(["--override", "requirements/backend-macos-intel.in"])
            backend = None
            platform = "x86_64-apple-darwin"
        elif target["backend"] == "DirectML":
            sources = ["backend-directml.in"]
            # Both wheels install the `onnxruntime` module; plain onnxruntime would replace
            # DirectML's build (see tests/test_backend_packaging.py).
            extra_flags.extend(["--no-emit-package", "onnxruntime"])
            backend = "cpu"
            platform = "x86_64-pc-windows-msvc"
        elif target["backend"] == "Intel-XPU" and target["platform"] == "windows":
            sources = ["backend-windows-xpu.in"]
            # DirectML's ONNX Runtime is the fallback route on the same GPU; plain onnxruntime
            # would replace its build, as in the DirectML edition.
            extra_flags.extend(["--no-emit-package", "onnxruntime"])
            backend = target["index"]
            platform = "x86_64-pc-windows-msvc"
        elif target["backend"] == "AMD-ROCm" and target["platform"] == "windows":
            sources = ["backend-rocm-windows.in"]
            # AMD's index holds the HIP Torch build, its ROCm wheels and copies of a few PyPI
            # packages; the best match keeps every other pin (NumPy 1.26) on PyPI.
            extra_flags.extend(
                [
                    "--extra-index-url",
                    AMD_WINDOWS_ROCM_INDEX,
                    "--index-strategy",
                    "unsafe-best-match",
                    "--no-emit-package",
                    "onnxruntime",
                ]
            )
            backend = None
            platform = "x86_64-pc-windows-msvc"
        elif target["backend"] == "QNN":
            sources = ["backend-qnn.in"]
            # Snapdragon NPU standalone plugin requires standard onnxruntime and cannot coexist
            # with onnxruntime-directml (no win_arm64 wheel, collides on top-level onnxruntime).
            extra_flags.extend(["--no-emit-package", "onnxruntime-directml"])
            backend = "cpu"
            platform = "aarch64-pc-windows-msvc"
        else:
            torch_pins = TORCH_PINS.get(
                target["id"],
                "backend-rocm.in" if target["backend"] == "AMD-ROCm" else "backend-modern.in",
            )
            sources = [torch_pins]
            # Distributed x86 engines also support Intel GPUs and NPUs through OpenVINO.
            if target["backend"] != "Intel-XPU":
                sources.append("backend-openvino.in")
            backend = target["index"]
            if target["platform"] == "windows":
                platform = (
                    "aarch64-pc-windows-msvc"
                    if target["architecture"] == "arm64"
                    else "x86_64-pc-windows-msvc"
                )
            else:
                platform = "x86_64-manylinux_2_28"
        torch_flags = ["--torch-backend", backend] if backend is not None else []
        print(f"Resolving {target['id']}", flush=True)
        subprocess.run(
            [
                "uv",
                "pip",
                "compile",
                "pyproject.toml",
                *(f"requirements/{source}" for source in sources),
                "--extra",
                "package",
                "--extra",
                "video",
                "--extra",
                "face",
                "--python-platform",
                platform,
                "--python-version",
                "3.11",
                "--generate-hashes",
                "--emit-index-url",
                "--no-header",
                "--no-annotate",
                *torch_flags,
                "--output-file",
                str(lock),
                "--quiet",
                *extra_flags,
                *upgrades,
            ],
            cwd=ROOT,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        content = lock.read_text()
        header = f"# Generated by scripts/lock_backend_requirements.py; {resolver}.\n"
        if backend is not None:
            header += f"--extra-index-url https://download.pytorch.org/whl/{backend}\n"
        lock.write_text(header + content)


if __name__ == "__main__":
    main()
