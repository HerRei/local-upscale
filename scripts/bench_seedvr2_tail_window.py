#!/usr/bin/env python3
"""Re-measure SeedVR2 3B FP8 short-tail recovery on CUDA (task 183 / RC2 item 1).

Reproduces the G4 item 1 setup on the 33-frame newfane clip at 720p (seed 42):
- full: uncapped GPU, one 33-frame window through WorkerServer._run_temporal_video_job
- sim16_before: simulated 15 GiB free (same read_memory + per-process allocator cap as item 1),
  pre-fix short tail (25 frames + 2 context / 8 new)
- sim16_after: simulated 15 GiB free through the patched WorkerServer._run_temporal_video_job
  (25 frames + 17 context / 8 new)

Reports per-frame PSNR vs ground truth and vs the one-window run so the tail frames (25-32)
can be compared directly before and after the fix.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import subprocess
import sys
import threading
import time
from fractions import Fraction
from functools import partial
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))


def _psnr_db(a: np.ndarray, b: np.ndarray) -> float:
    diff = a.astype(np.float64) - b.astype(np.float64)
    mse = float(np.mean(diff * diff))
    return float("inf") if mse == 0.0 else 10.0 * math.log10((255.0**2) / mse)


def compare_clips(xs: np.ndarray, ys: np.ndarray, *, tail_start: int = 25) -> dict[str, object]:
    """Compute clip PSNR, per-frame PSNR, worst frame, and head/tail means."""
    if len(xs) != len(ys):
        raise ValueError(f"Frame count mismatch: {len(xs)} vs {len(ys)}")
    per_frame: list[float] = []
    mses: list[float] = []
    max_abs = 0
    for a, b in zip(xs, ys, strict=True):
        a_arr = np.asarray(a)
        b_arr = np.asarray(b)
        if a_arr.shape != b_arr.shape:
            raise ValueError(f"Frame shape mismatch: {a_arr.shape} vs {b_arr.shape}")
        diff = a_arr.astype(np.float64) - b_arr.astype(np.float64)
        mses.append(float(np.mean(diff * diff)))
        per_frame.append(_psnr_db(a_arr, b_arr))
        max_abs = max(max_abs, int(np.max(np.abs(diff))))
    pooled_mse = float(np.mean(mses))
    finite = [value for value in per_frame if math.isfinite(value)]
    worst_idx = int(np.argmin([value if math.isfinite(value) else 1e9 for value in per_frame]))
    head = per_frame[:tail_start]
    tail = per_frame[tail_start:]
    return {
        "psnr_db": float("inf")
        if pooled_mse == 0.0
        else round(10.0 * math.log10((255.0**2) / pooled_mse), 3),
        "max_abs_u8": max_abs,
        "worst_frame": worst_idx,
        "worst_frame_psnr_db": round(min(finite), 3) if finite else "inf",
        "head_mean_psnr_db": round(float(np.mean(head)), 3) if head else None,
        "tail_mean_psnr_db": round(float(np.mean(tail)), 3) if tail else None,
        "frame_28_psnr_db": round(per_frame[28], 3) if len(per_frame) > 28 else None,
        "per_frame_psnr_db": [
            round(value, 2) if math.isfinite(value) else "inf" for value in per_frame
        ],
    }


def _load_png_dir(directory: Path, count: int) -> list[np.ndarray]:
    paths = sorted(directory.glob("f*.png"))
    if not paths:
        paths = sorted(directory.glob("*.png"))
    if count > 0:
        paths = paths[:count]
    if not paths:
        raise FileNotFoundError(f"No PNG frames found in {directory}")
    return [np.asarray(Image.open(path).convert("RGB")) for path in paths]


def _prepare_clip_dirs(
    *,
    source_video: Path | None,
    gt_dir: Path | None,
    lr_dir: Path | None,
    out_dir: Path,
    count: int,
) -> tuple[Path, Path]:
    """Ensure 720p GT frames and 2x-downscaled LR frames exist, matching item 1."""
    if gt_dir is None:
        if source_video is None:
            raise ValueError("Provide either --source-video or --gt-frames.")
        gt_dir = out_dir / "gt"
        gt_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(gt_dir.glob("f*.png"))
        if len(existing) < count:
            subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-loglevel",
                    "error",
                    "-y",
                    "-i",
                    str(source_video),
                    "-vf",
                    "scale=in_color_matrix=bt709:in_range=tv,format=rgb24",
                    "-frames:v",
                    str(count),
                    "-start_number",
                    "0",
                    str(gt_dir / "f%02d.png"),
                ],
                check=True,
            )
    if lr_dir is None:
        lr_dir = out_dir / "lr"
        lr_dir.mkdir(parents=True, exist_ok=True)
        gt_files = sorted(gt_dir.glob("f*.png"))[:count]
        if not gt_files:
            gt_files = sorted(gt_dir.glob("*.png"))[:count]
        for path in gt_files:
            target = lr_dir / path.name
            if not target.exists():
                with Image.open(path) as image:
                    rgb = image.convert("RGB")
                    rgb.resize((rgb.width // 2, rgb.height // 2), Image.Resampling.LANCZOS).save(
                        target
                    )
    return gt_dir, lr_dir


def _apply_sim_free_cap(sim_free_gib: float, device: str) -> None:
    """Match item 1's 16 GB simulation: cap read_memory and the PyTorch CUDA allocator."""
    import torch

    import localsr.video_models.seedvr2.engine as seed_engine

    dev = torch.device(device)
    dev_index = 0 if dev.index is None else int(dev.index)
    real_read = seed_engine.read_memory
    fake_free = int(sim_free_gib * (2**30))

    def fake_read_memory(target_device: str):
        info = dict(real_read(target_device))
        info["device_free_memory"] = fake_free
        return info

    seed_engine.read_memory = fake_read_memory
    total_mem = torch.cuda.get_device_properties(dev_index).total_memory
    fraction = min(1.0, (sim_free_gib + 0.5) * (2**30) / total_mem)
    torch.cuda.set_per_process_memory_fraction(fraction, dev_index)


def _to_uint8(frame: np.ndarray) -> np.ndarray:
    arr = np.asarray(frame)
    if arr.dtype != np.uint8:
        scale = 255.0 if arr.max() <= 1.5 else 1.0
        arr = np.clip(np.rint(arr * scale), 0, 255).astype(np.uint8)
    return arr


def _run_worker_path(
    *,
    frames: list[np.ndarray],
    model_id: str,
    bundle_dir: Path,
    device: str,
    resolution: int,
    out_dir: Path,
) -> tuple[list[np.ndarray], dict[str, object]]:
    """Run SeedVR2 through WorkerServer._run_temporal_video_job with lossless frame capture."""
    import localsr.core.video_io as video_io
    import localsr.worker.server as server_module
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
    from localsr.core.video_engines import resolve_video_engine
    from localsr.core.video_io import TimedVideoFrame, VideoProbe
    from localsr.worker.server import WorkerServer

    model = VIDEO_CATALOG_BY_ID[model_id]
    height, width = frames[0].shape[:2]
    total = len(frames)
    probe = VideoProbe(
        width=width,
        height=height,
        fps=25.0,
        frame_count=total,
        codec="rawvideo",
        duration_seconds=total / 25.0,
        has_audio=False,
    )
    timed = [
        TimedVideoFrame(
            index=idx,
            rgb=frame,
            timestamp=Fraction(idx, 25),
            duration=Fraction(1, 25),
            time_base=Fraction(1, 25),
        )
        for idx, frame in enumerate(frames)
    ]

    calls: list[dict[str, object]] = []
    meta: dict[str, object] = {}
    outputs: list[np.ndarray] = []
    base_factory = resolve_video_engine("seedvr2")
    assert base_factory is not None

    def recording_factory(bundle, dev, precision, **options):
        t_build = time.perf_counter()
        engine = base_factory(
            bundle,
            dev,
            precision,
            low_memory=True,
            model_id=model_id,
            **options,
        )
        meta["build_s"] = round(time.perf_counter() - t_build, 3)
        meta["window"] = int(getattr(engine, "max_temporal_window", model.temporal_window))
        meta["overlap"] = int(model.temporal_overlap)
        meta["memory_plan"] = repr(getattr(engine, "memory_plan", None))
        real_process = engine.process_frames

        def spy_process(input_frames, **kwargs):
            t_call = time.perf_counter()
            result = real_process(input_frames, **kwargs)
            calls.append(
                {
                    "input_frames": len(input_frames),
                    "temporal_overlap": int(kwargs.get("temporal_overlap", 0)),
                    "new_frames": len(input_frames) - int(kwargs.get("temporal_overlap", 0)),
                    "batch_size": int(kwargs.get("batch_size", 0)),
                    "s": round(time.perf_counter() - t_call, 3),
                }
            )
            return result

        engine.process_frames = spy_process
        return engine

    real_probe = video_io.probe_video
    real_decode = video_io.decode_timed_frames
    real_encode = video_io.encode_video
    real_alpha = video_io.source_has_alpha
    real_send = server_module.send_message
    real_room = server_module.require_video_room

    def fake_decode(*_args, **_kwargs):
        yield from timed

    def capture_encode(frame_iter, output_path, **_kwargs):
        for frame in frame_iter:
            outputs.append(_to_uint8(frame.rgb))
        return str(output_path)

    video_io.probe_video = lambda *_a, **_k: probe
    video_io.decode_timed_frames = fake_decode
    video_io.encode_video = capture_encode
    video_io.source_has_alpha = lambda *_a, **_k: False
    server_module.send_message = lambda _msg: None
    server_module.require_video_room = lambda *_a, **_k: None
    try:

        class _MemoryStub:
            def __init__(self) -> None:
                self.latest = SimpleNamespace(
                    output_width=0,
                    output_height=0,
                    clip_frames=int(model.temporal_window or 9),
                )

            def phase(self, _stage: str) -> None:
                pass

            def configure(self, out_w: int, out_h: int, clip_frames: int) -> None:
                self.latest.output_width = out_w
                self.latest.output_height = out_h
                self.latest.clip_frames = clip_frames

            def use_seed_plan(self, _plan: object) -> None:
                pass

            def sample(self) -> None:
                pass

        worker = SimpleNamespace(
            cancel_event=threading.Event(),
            _emit_live_preview=lambda _: None,
            _keep_partial_for_job=lambda _job: False,
        )
        WorkerServer._run_temporal_video_job_impl(
            worker,
            "tail-bench",
            {
                "video_path": str(out_dir / "virtual-input.mp4"),
                "output_video_path": str(out_dir / "virtual-output.mp4"),
                "device": device,
                "precision": "auto",
                "model_kind": "seedvr2",
                "video_model_id": model_id,
                "bundle_dir": str(bundle_dir),
                "target_resolution": resolution,
                "temporal_window": model.temporal_window,
                "temporal_overlap": model.temporal_overlap,
                "preview_enabled": False,
                "video_low_memory": True,
            },
            recording_factory,
            _MemoryStub(),
        )
    finally:
        video_io.probe_video = real_probe
        video_io.decode_timed_frames = real_decode
        video_io.encode_video = real_encode
        video_io.source_has_alpha = real_alpha
        server_module.send_message = real_send
        server_module.require_video_room = real_room

    meta["calls"] = calls
    return outputs, meta


def _run_unbackfilled_before(
    *,
    frames: list[np.ndarray],
    model_id: str,
    bundle_dir: Path,
    device: str,
    resolution: int,
) -> tuple[list[np.ndarray], dict[str, object]]:
    """Pre-fix item 1 loop (short final window: 2 context + remaining new frames)."""
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
    from localsr.core.video_engines import resolve_video_engine

    model = VIDEO_CATALOG_BY_ID[model_id]
    height, width = frames[0].shape[:2]
    total = len(frames)
    target_w = max(2, int(width * resolution / min(width, height)) // 2 * 2)
    target_h = max(2, int(height * resolution / min(width, height)) // 2 * 2)

    factory = resolve_video_engine("seedvr2")
    assert factory is not None
    build = partial(factory, low_memory=True, model_id=model_id)
    t_build = time.perf_counter()
    engine = build(
        str(bundle_dir),
        device,
        "auto",
        output_size=(target_w, target_h),
        total_frames=total,
    )
    build_s = round(time.perf_counter() - t_build, 3)
    try:
        window = max(1, int(model.temporal_window or 9))
        engine_window = max(1, int(getattr(engine, "max_temporal_window", window)))
        if bool(getattr(engine, "adaptive_temporal_window", False)):
            window = engine_window
        else:
            window = min(window, engine_window)
        overlap = max(0, min(int(model.temporal_overlap), window - 1))
        overlap = min(overlap, max(0, int(getattr(engine, "max_temporal_overlap", overlap))))
        prepared = [engine.prepare_frame(frame, resolution) for frame in frames]
        cancel = threading.Event()
        calls: list[dict[str, object]] = []
        outputs: list[np.ndarray] = []

        def run_one(chunk: list[np.ndarray], context: list[np.ndarray]) -> list[np.ndarray]:
            t_call = time.perf_counter()
            raw = engine.process_frames(
                context + chunk,
                resolution=resolution,
                batch_size=window,
                temporal_overlap=overlap,
                seed=42,
                cancel_event=cancel,
                progress_callback=lambda *_a, **_k: None,
                tile_callback=None,
            )
            calls.append(
                {
                    "input_frames": len(context) + len(chunk),
                    "temporal_overlap": overlap,
                    "context_frames": len(context),
                    "new_frames": len(chunk),
                    "batch_size": window,
                    "s": round(time.perf_counter() - t_call, 3),
                }
            )
            return [_to_uint8(frame) for frame in raw[len(raw) - len(chunk) :]]

        first = prepared[:window]
        outputs.extend(run_one(first, []))
        tail = first[-overlap:] if overlap > 0 else []
        idx = len(first)
        while idx < total:
            chunk = prepared[idx : idx + window - len(tail)]
            if not chunk:
                break
            outputs.extend(run_one(chunk, list(tail)))
            tail = chunk[-overlap:] if overlap > 0 else []
            idx += len(chunk)
        meta = {
            "build_s": build_s,
            "window": window,
            "overlap": overlap,
            "memory_plan": repr(getattr(engine, "memory_plan", None)),
            "calls": calls,
        }
    finally:
        engine.close()
    return outputs, meta


def _run_single_mode(args: argparse.Namespace, lr_dir: Path) -> None:
    import torch

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA is required to run this measurement.")

    frames = _load_png_dir(lr_dir, args.count)
    sim_gib = args.sim_free_gib if args.mode != "full" else 0.0
    if sim_gib > 0.0:
        _apply_sim_free_cap(sim_gib, args.device)

    dev = torch.device(args.device)
    # The full mode reaches this line before anything touched CUDA (the sim modes initialise it in
    # _apply_sim_free_cap); reset_peak_memory_stats then fails with "Invalid device argument".
    torch.cuda.init()
    torch.cuda.reset_peak_memory_stats(dev)
    t0 = time.perf_counter()
    if args.mode == "sim16_before":
        outputs, meta = _run_unbackfilled_before(
            frames=frames,
            model_id=args.model,
            bundle_dir=Path(args.bundle),
            device=args.device,
            resolution=args.resolution,
        )
    else:
        outputs, meta = _run_worker_path(
            frames=frames,
            model_id=args.model,
            bundle_dir=Path(args.bundle),
            device=args.device,
            resolution=args.resolution,
            out_dir=Path(args.out_dir),
        )
    torch.cuda.synchronize(dev)
    elapsed_s = round(time.perf_counter() - t0, 3)

    arr = np.stack(outputs)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    np.save(out_dir / f"{args.mode}.npy", arr)
    report = {
        "mode": args.mode,
        "model": args.model,
        "gpu": torch.cuda.get_device_name(dev),
        "capability": list(torch.cuda.get_device_capability(dev)),
        "sim_free_gib": sim_gib or None,
        "frames": len(outputs),
        "out_shape": list(arr.shape),
        "job_s": elapsed_s,
        "peak_alloc_gib": round(torch.cuda.max_memory_allocated(dev) / (2**30), 3),
        "peak_reserved_gib": round(torch.cuda.max_memory_reserved(dev) / (2**30), 3),
        **meta,
    }
    (out_dir / f"{args.mode}.json").write_text(
        json.dumps(report, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(report), flush=True)


def _format_table(summary: dict[str, object]) -> str:
    metrics = summary["metrics"]
    assert isinstance(metrics, dict)
    lines = [
        "Comparison            | Clip dB | 0-24 mean | 25-32 mean | Frame 28 | Worst (idx)",
        "----------------------+---------+-----------+------------+----------+------------",
    ]
    for key in (
        "full_vs_gt",
        "sim16_before_vs_gt",
        "sim16_after_vs_gt",
        "sim16_before_vs_full",
        "sim16_after_vs_full",
    ):
        row = metrics.get(key)
        if not isinstance(row, dict):
            continue
        lines.append(
            f"{key:<21} | {row['psnr_db']:>7} | {row['head_mean_psnr_db']:>9} | "
            f"{row['tail_mean_psnr_db']:>10} | {row['frame_28_psnr_db']:>8} | "
            f"{row['worst_frame_psnr_db']} (f{row['worst_frame']})"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", default="seedvr2_3b_fp8")
    parser.add_argument("--bundle", default="", help="SeedVR2 bundle directory.")
    parser.add_argument(
        "--cache",
        default="",
        help="Weight cache directory (used via scripts.cuda_kit.weights if --bundle is omitted).",
    )
    parser.add_argument(
        "--source-video", default="", help="720p source clip (e.g. newfane720_c10.mkv)."
    )
    parser.add_argument("--gt-frames", default="", help="Directory of 720p GT PNG frames.")
    parser.add_argument("--lr-frames", default="", help="Directory of 360p LR PNG frames.")
    parser.add_argument("--count", type=int, default=33)
    parser.add_argument("--resolution", type=int, default=720)
    parser.add_argument("--sim-free-gib", type=float, default=15.0)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument(
        "--mode",
        choices=("all", "full", "sim16_before", "sim16_after"),
        default="all",
    )
    args = parser.parse_args(argv)

    out_dir = Path(args.out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    bundle = args.bundle
    if not bundle:
        if not args.cache:
            raise SystemExit("Pass --bundle DIR or --cache DIR to locate SeedVR2 weights.")
        from scripts.cuda_kit import weights

        bundle = str(weights.install(Path(args.cache), "seedvr2", args.model, timeout=2400))
        args.bundle = bundle

    gt_dir, lr_dir = _prepare_clip_dirs(
        source_video=Path(args.source_video) if args.source_video else None,
        gt_dir=Path(args.gt_frames) if args.gt_frames else None,
        lr_dir=Path(args.lr_frames) if args.lr_frames else None,
        out_dir=out_dir,
        count=args.count,
    )

    if args.mode != "all":
        _run_single_mode(args, lr_dir)
        return 0

    env = dict(os.environ, PYTHONPATH=str(SRC_ROOT))
    for submode in ("full", "sim16_before", "sim16_after"):
        subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--mode",
                submode,
                "--model",
                args.model,
                "--bundle",
                bundle,
                "--gt-frames",
                str(gt_dir),
                "--lr-frames",
                str(lr_dir),
                "--count",
                str(args.count),
                "--resolution",
                str(args.resolution),
                "--sim-free-gib",
                str(args.sim_free_gib),
                "--device",
                args.device,
                "--out-dir",
                str(out_dir),
            ],
            check=True,
            env=env,
        )

    gt = np.stack(_load_png_dir(gt_dir, args.count))
    runs = {
        name: np.load(out_dir / f"{name}.npy") for name in ("full", "sim16_before", "sim16_after")
    }
    reports = {
        name: json.loads((out_dir / f"{name}.json").read_text(encoding="utf-8"))
        for name in ("full", "sim16_before", "sim16_after")
    }
    tail_start = int(reports["sim16_after"].get("window", 25))
    summary = {
        "model": args.model,
        "count": args.count,
        "resolution": args.resolution,
        "sim_free_gib": args.sim_free_gib,
        "tail_start": tail_start,
        "runs": reports,
        "metrics": {
            "full_vs_gt": compare_clips(runs["full"], gt, tail_start=tail_start),
            "sim16_before_vs_gt": compare_clips(runs["sim16_before"], gt, tail_start=tail_start),
            "sim16_after_vs_gt": compare_clips(runs["sim16_after"], gt, tail_start=tail_start),
            "sim16_before_vs_full": compare_clips(
                runs["sim16_before"], runs["full"], tail_start=tail_start
            ),
            "sim16_after_vs_full": compare_clips(
                runs["sim16_after"], runs["full"], tail_start=tail_start
            ),
        },
    }
    (out_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    print("\n" + _format_table(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
