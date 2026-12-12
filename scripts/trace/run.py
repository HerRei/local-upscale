"""Single CLI entrypoint for LocalSR's dev-only cross-platform tracing kit."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):
    _repo = Path(__file__).resolve().parents[2]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))
    __package__ = "scripts.trace"

from .backends import apple, nvidia_nsys, onnx_ep, rocm, torch_kineto
from .schema import format_markdown_table
from .workload import REPO_ROOT, redirect_cache_env, validate_out_dir

_BACKENDS = (
    "auto",
    "apple-mps",
    "apple-coreml",
    "cpu",
    "cuda",
    "rocm",
    "openvino",
    "directml",
    "qnn",
    "onnx-cpu",
)


def detect_default_backend() -> str:
    """Pick a sensible default backend for the current host."""
    if sys.platform == "darwin":
        return "apple-coreml"
    try:
        import torch

        if torch.cuda.is_available():
            if getattr(torch.version, "hip", None):
                return "rocm"
            return "cuda"
    except ImportError:
        pass
    return "cpu"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="LocalSR dev-only GPU/NPU/CPU tracing kit.",
    )
    parser.add_argument("--backend", choices=_BACKENDS, default="auto")
    parser.add_argument(
        "--device",
        default="",
        help="Override device string (e.g. cuda:0, directml:0, openvino:<id>, qnn:0)",
    )
    parser.add_argument(
        "--model",
        default="synthetic-span",
        help="Checkpoint path or synthetic-span / synthetic-esrgan",
    )
    parser.add_argument(
        "--image",
        type=Path,
        default=None,
        help="Optional input image path (default: synthetic PNG)",
    )
    parser.add_argument("--precision", default="auto", help="auto, fp16, fp32")
    parser.add_argument("--tile", type=int, default=256, help="Tile size in pixels")
    parser.add_argument("--halo", type=int, default=16, help="Tile halo in pixels")
    parser.add_argument(
        "--wait", type=int, default=2, help="Warmup/wait tiles before active window"
    )
    parser.add_argument("--active", type=int, default=8, help="Active traced tiles")
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="Output directory (must be outside repo, ~/Library, ~/Pictures)",
    )
    parser.add_argument(
        "--keep-raw",
        action="store_true",
        help="Keep raw .trace / ORT / Kineto / nsys intermediates",
    )

    # Apple options
    parser.add_argument(
        "--coreml-unit", choices=("CPU_AND_NE", "CPU_AND_GPU", "ALL"), default="CPU_AND_NE"
    )
    parser.add_argument(
        "--no-xctrace",
        action="store_true",
        help="Skip xctrace and collect IOReport + rusage + MLComputePlan only",
    )
    parser.add_argument(
        "--mps-op-signposts",
        action="store_true",
        help="Opt into torch.mps.profiler with 2-pass reduction workaround",
    )
    parser.add_argument(
        "--metal-capture-tile",
        type=int,
        default=None,
        help="Capture a single MPS tile into .gputrace",
    )
    parser.add_argument(
        "--energy", action="store_true", help="Sample AppleSMC PSTR watts with idle drift guard"
    )
    parser.add_argument("--amc", action="store_true", help="Sample IOReport AMC Stats DRAM bytes")
    parser.add_argument(
        "--window-s", type=int, default=8, help="xctrace ring-buffer window seconds"
    )
    parser.add_argument(
        "--time-limit-s", type=int, default=25, help="xctrace max recording time seconds"
    )

    # Linux / Windows / ONNX options
    parser.add_argument(
        "--rocprofv3",
        action="store_true",
        help="Use version-matched rocprofv3 instead of Kineto on ROCm",
    )
    parser.add_argument(
        "--nsys", action="store_true", help="Use bounded nsys profile + SQLite export on CUDA"
    )
    parser.add_argument("--qnn-level", choices=("basic", "detailed", "optrace"), default="detailed")
    parser.add_argument(
        "--npu-task-trace",
        action="store_true",
        help="Set NPU_PRINT_PROFILING=JSON for OpenVINO NPU",
    )
    parser.add_argument(
        "--profile-memory", action="store_true", help="Enable Kineto per-tensor memory events"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    src_path = str(REPO_ROOT / "src")
    if src_path not in sys.path:
        sys.path.insert(0, src_path)

    out_dir = validate_out_dir(args.out)
    redirect_cache_env(out_dir)

    backend = detect_default_backend() if args.backend == "auto" else args.backend
    if backend in ("apple-mps", "apple-coreml"):
        summary = apple.run_apple_backend(
            out_dir=out_dir,
            backend=backend,
            model_arg=args.model,
            precision=args.precision,
            tile_size=args.tile,
            halo=args.halo,
            wait_tiles=args.wait,
            active_tiles=args.active,
            image_path=args.image,
            coreml_unit=args.coreml_unit,
            use_xctrace=not args.no_xctrace,
            mps_op_signposts=args.mps_op_signposts,
            metal_capture_tile=args.metal_capture_tile,
            with_energy=args.energy,
            with_amc=args.amc,
            keep_raw=args.keep_raw,
            window_s=args.window_s,
            time_limit_s=args.time_limit_s,
        )
    elif backend == "rocm":
        summary = rocm.run_rocm_backend(
            out_dir=out_dir,
            device_str=args.device or "cuda:0",
            model_arg=args.model,
            precision="fp32" if args.precision == "auto" else args.precision,
            tile_size=args.tile,
            halo=args.halo,
            wait_tiles=args.wait,
            active_tiles=args.active,
            image_path=args.image,
            use_rocprofv3=args.rocprofv3,
            keep_raw=args.keep_raw,
        )
    elif backend == "cuda":
        summary = nvidia_nsys.run_nvidia_backend(
            out_dir=out_dir,
            device_str=args.device or "cuda:0",
            model_arg=args.model,
            precision="fp16" if args.precision == "auto" else args.precision,
            tile_size=args.tile,
            halo=args.halo,
            wait_tiles=args.wait,
            active_tiles=args.active,
            image_path=args.image,
            use_nsys=args.nsys,
            keep_raw=args.keep_raw,
        )
    elif backend == "cpu":
        summary = torch_kineto.run_kineto_backend(
            out_dir=out_dir,
            backend="cpu",
            device_str=args.device or "cpu",
            model_arg=args.model,
            precision="fp32" if args.precision == "auto" else args.precision,
            tile_size=args.tile,
            halo=args.halo,
            wait_tiles=args.wait,
            warmup_tiles=1,
            active_tiles=args.active,
            image_path=args.image,
            profile_memory=args.profile_memory,
            keep_raw=args.keep_raw,
        )
    elif backend in ("openvino", "directml", "qnn", "onnx-cpu"):
        default_dev = {
            "directml": "directml:0",
            "qnn": "qnn:0",
            "onnx-cpu": "onnx-cpu",
            "openvino": "openvino:0",
        }[backend]
        summary = onnx_ep.run_onnx_backend(
            out_dir=out_dir,
            backend=backend,
            device_str=args.device or default_dev,
            model_arg=args.model,
            tile_size=args.tile,
            halo=args.halo,
            wait_tiles=args.wait,
            active_tiles=args.active,
            image_path=args.image,
            qnn_level=args.qnn_level,
            npu_task_trace=args.npu_task_trace,
            keep_raw=args.keep_raw,
        )
    else:
        raise ValueError(f"Unsupported backend: {backend}")

    print(format_markdown_table([summary]))
    print(
        f"\nWrote {out_dir / 'summary.json'}, {out_dir / 'summary.md'}, {out_dir / 'trace.json.gz'}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
