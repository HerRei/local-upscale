"""Load and run every catalog architecture on this computer's CPU, with generated weights.

The Intel Mac smoke (.github/workflows/intel-mac-smoke.yml) runs this on GitHub's
macos-15-intel runner: a real x86_64 CPU with AVX2, PyTorch 2.2.2, no downloads. Each profile
in core/benchmark_profiles.json.gz is the shape of one or more catalog checkpoints; a profile
that loads and gives an output of the right size here means the catalog models of that shape
run in the Intel Mac edition. Under Rosetta on Apple silicon PyTorch sees no AVX2 unless
ROSETTA_ADVERTISE_AVX=1 is set, and PyTorch 2.2 then fails pixel_shuffle on channels-last
tensors (DAT) with an FBGEMM error that an Intel Mac (all of them run AVX2) never shows; set it
for a local run (arch -x86_64). Rosetta still says nothing about Intel speed or AMD GPUs.

It also records whether PyTorch sees an MPS device and, when it does, whether the smallest
profile gives the CPU's result there. The Intel Mac edition never uses MPS (core/hardware.py,
mps_usable); this is evidence for a later decision, never a failure.

Usage: python scripts/intel_mac_arch_sweep.py --output build/intel-smoke/arch-sweep.json
Exit code 1 when any profile fails on the CPU.
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import torch  # noqa: E402

from localsr.core import benchmark_sweep  # noqa: E402
from localsr.core.model_adapter import ModelAdapter  # noqa: E402
from localsr.core.synthetic_weights import build_state, write_safetensors  # noqa: E402

INPUT_SIDE = 64


def _run(path: Path, device: str) -> torch.Tensor:
    descriptor, _ = ModelAdapter(allow_unverified_checkpoints=True).load(
        str(path), torch.device(device), torch.float32
    )
    generator = torch.Generator().manual_seed(0)
    image = torch.rand(1, descriptor.input_channels, INPUT_SIDE, INPUT_SIDE, generator=generator)
    with torch.inference_mode():
        return descriptor(image.to(device)).float().cpu()


def sweep(profile_ids: list[str] | None = None, *, mps_check: bool = True) -> dict:
    """One row per profile: its catalog models, size, and whether it ran on the CPU."""
    profiles = benchmark_sweep.profiles()["profiles"]
    chosen = sorted(profiles) if not profile_ids else profile_ids
    get_cap = getattr(getattr(torch.backends, "cpu", None), "get_cpu_capability", None)
    mps = getattr(torch.backends, "mps", None)
    result: dict = {
        "machine": platform.machine(),
        "torch": torch.__version__,
        "cpu_capability": str(get_cap()) if callable(get_cap) else None,
        "mps_built": bool(mps and mps.is_built()),
        "mps_available": bool(mps and mps.is_available()),
        "input_side": INPUT_SIDE,
        "profiles": {},
    }
    with tempfile.TemporaryDirectory(prefix="localsr-arch-sweep-") as folder:
        for profile_id in chosen:
            profile = profiles[profile_id]
            scale = int(profile["scale"])
            row: dict = {
                "architecture": profile.get("architecture"),
                "models": list(profile.get("models") or []),
                "weights_mb": round(benchmark_sweep.profile_bytes(profile) / 1e6, 1),
            }
            path = Path(folder) / f"{profile_id}.safetensors"
            started = time.perf_counter()
            try:
                write_safetensors(build_state(profile["entries"]), path)
                output = _run(path, "cpu")
                expected = [INPUT_SIDE * scale, INPUT_SIDE * scale]
                if list(output.shape[-2:]) != expected:
                    raise RuntimeError(f"output {list(output.shape)}, expected {expected}")
                row.update(status="ok", seconds=round(time.perf_counter() - started, 2))
            except Exception as error:  # noqa: BLE001 - every failure is a row of the report
                row.update(status="failed", error=f"{type(error).__name__}: {error}"[:400])
            finally:
                path.unlink(missing_ok=True)
            result["profiles"][profile_id] = row
            print(f"{profile_id}: {row['status']} {row.get('error', '')}".rstrip(), flush=True)
        if mps_check and result["mps_available"]:
            result["mps_probe"] = _mps_probe(profiles, Path(folder))
    result["failed"] = sorted(
        profile_id for profile_id, row in result["profiles"].items() if row["status"] != "ok"
    )
    return result


def _mps_probe(profiles: dict, folder: Path) -> dict:
    smallest = min(profiles, key=lambda pid: benchmark_sweep.profile_bytes(profiles[pid]))
    path = folder / f"mps-{smallest}.safetensors"
    try:
        write_safetensors(build_state(profiles[smallest]["entries"]), path)
        difference = (_run(path, "mps") - _run(path, "cpu")).abs().max().item()
        return {"profile": smallest, "status": "ok", "max_abs_difference": difference}
    except Exception as error:  # noqa: BLE001 - informational only
        return {
            "profile": smallest,
            "status": "failed",
            "error": f"{type(error).__name__}: {error}"[:400],
        }
    finally:
        path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--profile", action="append", help="profile id (default: all)")
    parser.add_argument("--no-mps-check", action="store_true")
    args = parser.parse_args(argv)
    result = sweep(args.profile, mps_check=not args.no_mps_check)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
