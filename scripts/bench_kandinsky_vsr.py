#!/usr/bin/env python3
"""Benchmark Kandinsky VSR 2.0 headless: speed, peak memory, window plan and seam quality.

Runs LocalSR's engine on a short clip and prints one JSON object: seconds per output frame,
the peak memory the device and the process reached, the memory plan and its windows, and,
with --compare-whole, the PSNR between the windowed result and the same frames run as one
window (on the overlap frames and on all frames).

Works on CUDA, ROCm (PyTorch's cuda device) and Apple GPUs (mps). Examples:

  python scripts/bench_kandinsky_vsr.py --bundle ~/models/kandinsky_vsr_2 --device cuda \\
      --input clip.mp4 --frames 33 --size 320x180 --scale 2 --compare-whole
  python scripts/bench_kandinsky_vsr.py --bundle DIR --device cuda:1 --plan short --frames 65
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import threading
import time
from dataclasses import asdict, replace
from pathlib import Path

# The worker's Metal allocator limits, set before torch loads (worker/server.py).
os.environ.setdefault("PYTORCH_MPS_HIGH_WATERMARK_RATIO", "0.62")
os.environ.setdefault("PYTORCH_MPS_LOW_WATERMARK_RATIO", "0.52")

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import torch  # noqa: E402
from PIL import Image  # noqa: E402

import localsr  # noqa: E402
from localsr.core.memory_errors import is_out_of_memory  # noqa: E402
from localsr.core.video_engines import TemporalEngineUnavailable  # noqa: E402
from localsr.video_models.kandinsky_vsr import plans  # noqa: E402
from localsr.video_models.kandinsky_vsr.engine import (  # noqa: E402
    KandinskyVSREngine,
    bundle_paths,
    output_size,
    resolution_scale_for,
    resolve_device,
)
from localsr.video_models.kandinsky_vsr.windows import model_frame_count, plan_windows  # noqa: E402

GIB = 2**30


def benchmark_bundle_paths(bundle: Path) -> dict[str, Path]:
    """Find weight files in the LocalSR bundle or in the publisher's snapshot layout."""
    if (bundle / "vae").is_dir():
        return {
            "transformer": bundle / "Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf",
            "vae": bundle / "vae/diffusion_pytorch_model.safetensors",
            "latent_upscaler": bundle / "latent_upscaler/diffusion_pytorch_model.safetensors",
        }
    return bundle_paths(bundle, "kandinsky_vsr_2_q8")


def read_frames(path: Path, count: int, start: int, size: tuple[int, int] | None) -> list:
    """``count`` RGB frames from a video file or a folder of pictures, optionally resized."""
    frames = []
    if path.is_dir():
        files = sorted(p for p in path.iterdir() if p.suffix.lower() in {".png", ".jpg", ".jpeg"})
        for file in files[start : start + count]:
            frames.append(np.asarray(Image.open(file).convert("RGB")))
    else:
        import av

        with av.open(str(path)) as container:
            for index, frame in enumerate(container.decode(video=0)):
                if index < start:
                    continue
                frames.append(frame.to_ndarray(format="rgb24"))
                if len(frames) == count:
                    break
    if len(frames) < count:
        raise SystemExit(f"{path} gave {len(frames)} frames, {count} were asked for.")
    if size is not None:
        frames = [
            np.asarray(Image.fromarray(f).resize(size, Image.Resampling.LANCZOS)) for f in frames
        ]
    return frames


def synthetic_frames(count: int, width: int, height: int) -> list:
    """A moving pattern with edges and a sliding square, for runs without a clip."""
    yy, xx = np.mgrid[0:height, 0:width]
    frames = []
    for index in range(count):
        r = ((np.sin((xx + 3 * index) / 7.0) + 1) * 127).astype(np.uint8)
        g = ((np.cos((yy - 2 * index) / 5.0) + 1) * 127).astype(np.uint8)
        b = (((xx + yy + 5 * index) // 16 % 2) * 200).astype(np.uint8)
        frame = np.stack([r, g, b], axis=-1)
        x0, y0 = (index * 4) % max(1, width - 24), (index * 2) % max(1, height - 24)
        frame[y0 : y0 + 24, x0 : x0 + 24] = (250, 230, 40)
        frames.append(np.ascontiguousarray(frame))
    return frames


class PeakSampler:
    """The device's peak allocation (CUDA's own counters, or Metal's sampled every 10 ms)
    and, on macOS, the process's peak physical footprint, which is what Activity Monitor
    and ``/usr/bin/time -l`` report and what the Mac's memory budget is about."""

    def __init__(self, device: torch.device) -> None:
        self.device = device
        self.peak_allocated = 0
        self.peak_driver = 0
        self.peak_footprint = 0
        self.stage: str | None = None
        self.stage_footprints: dict[str, int] = {}
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        while not self._stop.wait(0.01):
            if self.device.type == "mps":
                self.peak_allocated = max(self.peak_allocated, torch.mps.current_allocated_memory())
                self.peak_driver = max(self.peak_driver, torch.mps.driver_allocated_memory())
            stage = self.stage
            footprint = footprint_bytes()
            self.peak_footprint = max(self.peak_footprint, footprint)
            if stage is not None and footprint:
                self.stage_footprints[stage] = max(self.stage_footprints.get(stage, 0), footprint)

    def __enter__(self) -> PeakSampler:
        if self.device.type == "cuda":
            torch.cuda.reset_peak_memory_stats(self.device)
        self._thread.start()
        return self

    def __exit__(self, *_exc) -> None:
        if self.device.type == "cuda":
            torch.cuda.synchronize(self.device)
            self.peak_allocated = torch.cuda.max_memory_allocated(self.device)
            self.peak_driver = torch.cuda.max_memory_reserved(self.device)
        elif self.device.type == "mps":
            torch.mps.synchronize()
        self._stop.set()
        self._thread.join()

    def result(self) -> dict:
        label = "reserved" if self.device.type == "cuda" else "driver"
        result = {
            "peak_allocated_gib": round(self.peak_allocated / GIB, 3),
            f"peak_{label}_gib": round(self.peak_driver / GIB, 3),
        }
        if self.peak_footprint:
            result["peak_footprint_gb"] = round(self.peak_footprint / 1e9, 3)
        return result


def footprint_bytes() -> int:
    """This process's physical footprint on macOS (0 elsewhere)."""
    if sys.platform != "darwin":
        return 0
    import psutil

    from localsr.worker.edit_guard import process_memory

    return process_memory(psutil.Process())


def psnr(a: list[np.ndarray], b: list[np.ndarray]) -> float | str:
    mse = float(
        np.mean([np.mean((x.astype(np.float32) - y) ** 2) for x, y in zip(a, b, strict=True)])
    )
    return "Infinity" if mse == 0 else round(10 * math.log10(255.0**2 / mse), 2)


def process_peak_bytes() -> int:
    if sys.platform == "win32":
        import psutil

        return psutil.Process().memory_info().peak_wset
    import resource

    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def run(engine, frames, resolution, seed, window, overlap, *, reference_scale=None):
    """One pass over ``frames`` with the given window, timed and measured."""
    plan = replace(engine.plan, window=window, overlap=overlap)
    engine._attach(engine.models, plan)
    engine._tail.clear()
    if reference_scale is not None:
        engine._admit(reference_scale)
        if engine.plan.window < window:
            raise TemporalEngineUnavailable(
                "Available memory could not fit a whole-clip reference."
            )
    stages: dict[str, float] = {}
    last = {"stage": None, "at": time.perf_counter()}

    def progress(stage, _done, _total):
        now = time.perf_counter()
        if last["stage"] is not None:
            stages[last["stage"]] = stages.get(last["stage"], 0.0) + now - last["at"]
        last.update(stage=stage, at=now)
        sampler.stage = stage

    with PeakSampler(engine.device) as sampler:
        started = time.perf_counter()
        outputs = engine.process_frames(
            frames, resolution=resolution, seed=seed, progress_callback=progress
        )
        if engine.device.type == "mps":
            torch.mps.synchronize()
        elif engine.device.type == "cuda":
            torch.cuda.synchronize(engine.device)
        seconds = time.perf_counter() - started
    progress("end", 0, 0)
    phase_metrics = {
        stage: {
            "seconds": round(duration, 2),
            "peak_footprint_gb": round(sampler.stage_footprints[stage] / 1e9, 3)
            if stage in sampler.stage_footprints
            else None,
        }
        for stage, duration in stages.items()
    }
    return outputs, seconds, sampler.result(), phase_metrics


def compare_whole(engine, frames, resolution, seed, windowed, plan, save, scale):
    whole_window = model_frame_count(len(frames))
    whole, seconds, memory, stages = run(
        engine, frames, resolution, seed, whole_window, 0, reference_scale=scale
    )
    if engine.plan.window < whole_window:
        raise TemporalEngineUnavailable("Available memory could not fit a whole-clip reference.")
    windows = plan_windows(len(frames), plan.window, plan.overlap)
    overlap = sorted(
        {f for a, b in zip(windows, windows[1:], strict=False) for f in range(b.start, a.stop)}
    )
    if save:
        folder = save / "whole"
        folder.mkdir(parents=True, exist_ok=True)
        for index, frame in enumerate(whole):
            Image.fromarray(frame).save(folder / f"{index:04d}.png")
    return {
        "window": whole_window,
        "seconds": round(seconds, 2),
        "stages": stages,
        **memory,
        "psnr_windowed_vs_whole_overlap_db": (
            psnr([windowed[f] for f in overlap], [whole[f] for f in overlap]) if overlap else None
        ),
        "psnr_windowed_vs_whole_all_db": psnr(windowed, whole),
        "overlap_frames": overlap,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    parser.add_argument("--bundle", type=Path, help="LocalSR bundle or Hugging Face snapshot.")
    parser.add_argument("--transformer", type=Path)
    parser.add_argument("--vae", type=Path)
    parser.add_argument("--upscaler", type=Path, help="Latent upscaler file (or its x2/x4 part).")
    parser.add_argument("--device", default="cuda" if torch.cuda.is_available() else "mps")
    parser.add_argument("--precision", default="bf16", choices=("bf16", "fp16"))
    parser.add_argument("--input", type=Path, help="Video file or folder of pictures.")
    parser.add_argument("--start", type=int, default=0)
    parser.add_argument("--frames", type=int, default=33)
    parser.add_argument("--size", help="Resize the input frames first, e.g. 320x180.")
    parser.add_argument("--scale", type=float, default=2, choices=(2, 2.25, 4))
    parser.add_argument("--plan", default="auto", help="auto, or a plan name from plans.py.")
    parser.add_argument("--window", type=int)
    parser.add_argument("--overlap", type=int)
    parser.add_argument("--segment", type=int, help="KVAE frames per causal segment.")
    parser.add_argument("--attention-chunk", type=int)
    parser.add_argument("--decode-tile", type=int, help="Decoder pieces, latent px a side.")
    parser.add_argument("--chunk-windows", type=int, help="Windows per engine call.")
    parser.add_argument("--offload", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--staged", action=argparse.BooleanOptionalAction, default=None)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--compare-whole", action="store_true")
    parser.add_argument("--save", type=Path, help="Write the output frames here as PNG.")
    parser.add_argument("--json", type=Path, help="Write the result here as well as to stdout.")
    args = parser.parse_args()
    if args.frames < 1 or args.start < 0:
        parser.error("--frames must be positive and --start must be nonnegative.")

    source = Path(localsr.__file__).resolve()
    assert source.is_relative_to(ROOT / "src"), source
    print(f"localsr {source}", file=sys.stderr, flush=True)
    files = benchmark_bundle_paths(args.bundle) if args.bundle else {}
    for role, value in (
        ("transformer", args.transformer),
        ("vae", args.vae),
        ("latent_upscaler", args.upscaler),
    ):
        if value is not None:
            files[role] = value
    if set(files) != {"transformer", "vae", "latent_upscaler"}:
        parser.error("Give --bundle, or --transformer, --vae and --upscaler.")
    for file in files.values():
        if not file.is_file():
            parser.error(f"Model weights are missing: {file}")

    if args.input:
        size = tuple(int(v) for v in args.size.lower().split("x")) if args.size else None
        frames = read_frames(args.input, args.frames, args.start, size)
    else:
        width, height = (int(v) for v in (args.size or "320x180").lower().split("x"))
        frames = synthetic_frames(args.frames, width, height)
    in_height, in_width = frames[0].shape[:2]
    resolution = round(min(in_width, in_height) * args.scale)
    out_width, out_height = output_size(in_width, in_height, resolution)
    model_scale = resolution_scale_for(in_width, in_height, out_width, out_height)

    device = resolve_device(args.device)
    ladder = plans.LADDERS[device.type]
    named = plans.NAMED_PLANS[device.type]
    plan = None
    if args.plan != "auto":
        plan = next((p for p in named if p.name == args.plan), None)
        if plan is None:
            parser.error(f"Unknown plan {args.plan!r}; choose from {[p.name for p in named]}.")
    overrides = {
        key: value
        for key, value in (
            ("window", args.window),
            ("overlap", args.overlap),
            ("vae_segment", args.segment),
            ("attention_chunk", args.attention_chunk),
            ("decode_tile", args.decode_tile),
            ("chunk_windows", args.chunk_windows),
            ("offload", args.offload),
            ("staged", args.staged),
        )
        if value is not None
    }
    if overrides:
        plan = replace(plan or ladder[0], **overrides)

    footprint_before = footprint_bytes()
    with PeakSampler(device) as load_sampler:
        started = time.perf_counter()
        engine = KandinskyVSREngine(
            "", str(device), args.precision, files=files, plan=plan, model_scale=model_scale
        )
        load_seconds = time.perf_counter() - started
    windowed, seconds, memory, stages = run(
        engine, frames, resolution, args.seed, engine.plan.window, engine.plan.overlap
    )
    memory = {name: max(value, memory[name]) for name, value in load_sampler.result().items()}
    chosen = engine.plan
    result = {
        "localsr": str(source),
        "device": str(engine.device),
        "dtype": str(engine.dtype).removeprefix("torch."),
        "torch": torch.__version__,
        "attention": "sdpa",
        "input": str(args.input) if args.input else "synthetic",
        "frames": len(frames),
        "input_size": [in_width, in_height],
        "output_size": [out_width, out_height],
        "resolution_scale": model_scale,
        "plan": asdict(chosen),
        "plan_text": chosen.describe(),
        "step_downs": list(engine.step_downs),
        "stage_disk_bytes_read": engine.models.stage_disk_bytes_read,
        "stage_host_cache_hits": engine.models.stage_host_cache_hits,
        "windows": [
            {"start": w.start, "frames": w.frames, "padded": w.padded}
            for w in plan_windows(len(frames), chosen.window, chosen.overlap)
        ],
        "load_seconds": round(load_seconds, 2),
        "seconds": round(seconds, 2),
        "seconds_per_output_frame": round(seconds / len(frames), 3),
        "total_seconds_per_output_frame": round((load_seconds + seconds) / len(frames), 3),
        "stages": stages,
        **memory,
        "footprint_before_load_gb": round(footprint_before / 1e9, 3),
        "process_peak_rss_gib": round(process_peak_bytes() / GIB, 3),
    }
    if args.save:
        args.save.mkdir(parents=True, exist_ok=True)
        for index, frame in enumerate(windowed):
            Image.fromarray(frame).save(args.save / f"{index:04d}.png")
    status = 0
    try:
        if args.compare_whole:
            if args.json:
                args.json.write_text(json.dumps(result, indent=2, allow_nan=False) + "\n", "utf-8")
            result["whole_clip"] = compare_whole(
                engine, frames, resolution, args.seed, windowed, chosen, args.save, model_scale
            )
    except (TemporalEngineUnavailable, RuntimeError) as error:
        if not isinstance(error, TemporalEngineUnavailable) and not is_out_of_memory(error):
            raise
        result["whole_clip"] = {"error": str(error)}
        status = 1
    finally:
        engine.close()
    text = json.dumps(result, indent=2, allow_nan=False)
    print(text)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8")
    return status


if __name__ == "__main__":
    raise SystemExit(main())
