#!/usr/bin/env python3
"""Run VOSR under an allocator cap and emit one JSONL record per run."""

from __future__ import annotations

import argparse
import json
import math
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import numpy as np
import psutil
import torch
from PIL import Image, ImageOps

import localsr
from localsr.core.kandinsky_sr import memory_reading
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.core.vosr_sr import (
    GIB,
    MODEL_ID,
    PLAN_NAMES,
    backend_for,
    choose_plan,
    configure_device,
    plan_ladder,
)
from localsr.image_models.kandinsky_sr.engine import _assign
from localsr.image_models.vosr.dino import DinoVisionTransformer
from localsr.image_models.vosr.dit import LightningDiT, rotary_angles
from localsr.image_models.vosr.engine import Vosr, load_bundle, output_shape
from localsr.image_models.vosr.vae import QwenVAE

ROOT = Path(__file__).resolve().parents[1]


class Peaks:
    """Use allocator high-water marks on CUDA and sampling on MPS."""

    def __init__(self, device: torch.device):
        self.device = device
        self.cuda = device.type == "cuda"
        self.allocated = 0
        self.reserved = 0
        self.stages: dict[str, dict[str, float]] = {}
        self.stop = threading.Event()
        self.thread = None
        if self.cuda:
            torch.cuda.reset_peak_memory_stats(device)
        else:
            self.thread = threading.Thread(target=self._poll, daemon=True)
            self.thread.start()

    def sync(self) -> None:
        if self.cuda:
            torch.cuda.synchronize(self.device)
        else:
            torch.mps.synchronize()

    def _reading(self) -> tuple[int, int]:
        if self.cuda:
            return (
                torch.cuda.max_memory_allocated(self.device),
                torch.cuda.max_memory_reserved(self.device),
            )
        return torch.mps.current_allocated_memory(), torch.mps.driver_allocated_memory()

    def _sample(self) -> None:
        allocated, reserved = self._reading()
        self.allocated = max(self.allocated, allocated)
        self.reserved = max(self.reserved, reserved)

    def _poll(self) -> None:
        while not self.stop.is_set():
            self._sample()
            self.stop.wait(0.005)

    def close(self) -> dict:
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
        self._sample()
        return {
            "peak_allocated_gib": self.allocated / GIB,
            "peak_reserved_gib": self.reserved / GIB,
        }

    @contextmanager
    def profile(self, stage: str) -> Iterator[None]:
        self.sync()
        self._sample()
        torch.cuda.reset_peak_memory_stats(self.device)
        started = time.perf_counter()
        yield
        self.sync()
        elapsed = time.perf_counter() - started
        allocated, reserved = self._reading()
        stats = self.stages.setdefault(
            stage, {"seconds": 0.0, "peak_allocated_gib": 0.0, "peak_reserved_gib": 0.0}
        )
        stats["seconds"] += elapsed
        stats["peak_allocated_gib"] = max(stats["peak_allocated_gib"], allocated / GIB)
        stats["peak_reserved_gib"] = max(stats["peak_reserved_gib"], reserved / GIB)


def cap_memory(device: torch.device, requested: float) -> float:
    budget = int(requested * GIB)
    if device.type == "cuda":
        total = torch.cuda.get_device_properties(device).total_memory
        limit = min(budget, total)
        torch.cuda.set_per_process_memory_fraction(limit / total, device)
    elif device.type == "mps" and torch.backends.mps.is_available():
        recommended = torch.mps.recommended_max_memory()
        limit = min(budget, recommended)
        torch.mps.set_per_process_memory_fraction(limit / recommended)
    else:
        raise ValueError("Choose an available CUDA, ROCm or MPS device.")
    return limit / GIB


@torch.no_grad()
def random_bundle(device, dtype, plan, math_sdpa) -> Vosr:
    """Materialize each real-shape tensor once, using the same CPU RNG for every plan."""
    with torch.device("meta"):
        dit, encoder, vae = LightningDiT(), DinoVisionTransformer(), QwenVAE()
    generator = torch.Generator().manual_seed(38)
    store_on = "cpu" if plan.offload else device
    cos, sin = rotary_angles(dit.train_side, dit.half_head, dit.train_side, device="cpu")
    rotary = {"feat_rope.freqs_cos": cos, "feat_rope.freqs_sin": sin}
    for module, precision in ((dit, dtype), (encoder, dtype), (vae, torch.float32)):
        for name, tensor in module.state_dict().items():
            value = rotary.get(name)
            if value is None:
                value = torch.empty(tensor.shape, dtype=precision, device="cpu")
                if name.endswith("gamma") or (tensor.ndim == 1 and name.endswith("weight")):
                    value.fill_(1)
                else:
                    value.normal_(std=0.02, generator=generator)
            _assign(module, name, value.to(device=store_on, dtype=precision))
    return Vosr(
        dit,
        encoder,
        vae,
        device,
        dtype,
        vae_tile=plan.vae_tile,
        offload=plan.offload,
        stream_blocks=plan.stream_blocks,
        math_sdpa=math_sdpa,
    ).eval()


def input_photo(path: Path | None, edge: int) -> torch.Tensor:
    if path is None:
        return torch.rand(3, edge, edge, generator=torch.Generator().manual_seed(7))
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        dimensions = tuple(max(1, round(side * edge / max(image.size))) for side in image.size)
        image = image.resize(dimensions, Image.Resampling.LANCZOS)
    return torch.from_numpy(np.array(image)).permute(2, 0, 1).float().div_(255)


def psnr(pixels: np.ndarray, reference: np.ndarray) -> float | str:
    if pixels.shape != reference.shape:
        raise ValueError(f"Reference shape {reference.shape} differs from output {pixels.shape}.")
    mse = float(np.square(pixels - reference).mean(dtype=np.float64))
    return -10 * math.log10(mse) if mse else "inf"


def measure(args: argparse.Namespace, record: dict) -> Iterator[dict]:
    device = torch.device(args.device)
    dtype, math_sdpa = configure_device(device)
    record["effective_cap_gib"] = cap_memory(device, args.cap_gib)
    record["gpu"] = torch.cuda.get_device_name(device) if device.type == "cuda" else "Apple MPS"
    record["peak_basis"] = (
        "CUDA allocator high-water marks"
        if device.type == "cuda"
        else "sampled tensor and Metal driver allocations"
    )
    if args.stages and device.type != "cuda":
        raise ValueError("Exact stage high-water marks require CUDA or ROCm.")
    photo = input_photo(args.image, args.output_edge // args.scale)
    shape = output_shape(*photo.shape[-2:], args.scale)
    ram = psutil.virtual_memory()
    free, _ = memory_reading(str(device))
    backend = backend_for(str(device))
    if args.plan == "auto":
        budget = min(free, int(record["effective_cap_gib"] * GIB)) if free is not None else None
        plan = choose_plan(
            str(device), budget, ram.available, output_shape=shape, total_ram=ram.total
        )
    else:
        plan = next(
            item
            for item in plan_ladder(output_shape=shape, backend=backend)
            if item.name == args.plan
        )
    record.update(
        backend=backend,
        plan=plan.name,
        predicted_need_gib=plan.need_bytes / GIB,
        vae_tile=plan.vae_tile,
        free_before_load_gib=None if free is None else free / GIB,
        dtype=str(dtype).removeprefix("torch."),
        math_sdpa=math_sdpa,
        instrumented=args.stages,
    )
    random = args.weights == "random"
    if (not random and plan.offload and args.reference is None) or (
        args.save_reference is not None and plan.offload
    ):
        raise ValueError(
            "Create a resident output with --save-reference and pass it via --reference."
        )
    reference = np.load(args.reference, allow_pickle=False) if args.reference else None
    load_peaks = Peaks(device)
    start = time.perf_counter()
    try:
        if random:
            pipeline = random_bundle(device, dtype, plan, math_sdpa)
        else:
            paths = {
                f.role: Path(args.weights) / f.filename for f in PHOTO_CATALOG_BY_ID[MODEL_ID].files
            }
            pipeline = load_bundle(
                paths,
                device,
                dtype,
                vae_tile=plan.vae_tile,
                offload=plan.offload,
                stream_blocks=plan.stream_blocks,
                math_sdpa=math_sdpa,
            )
        load_peaks.sync()
    finally:
        record["load_peaks"] = load_peaks.close()
    record["load_seconds"] = time.perf_counter() - start
    for run in range(1, args.runs + 1):
        record["run"] = run
        peaks = Peaks(device)
        start = time.perf_counter()
        try:
            pixels, grid = pipeline.run(
                photo, args.scale, profile=peaks.profile if args.stages else None
            )
            peaks.sync()
            seconds = time.perf_counter() - start
        finally:
            record.update(peaks.close())
        array = pixels.contiguous().numpy()
        if args.save_reference is not None and run == 1:
            with args.save_reference.open("wb") as file:
                np.save(file, array, allow_pickle=False)
        yield {
            **record,
            "height": array.shape[-2],
            "width": array.shape[-1],
            "tiles": grid.count,
            "seconds": seconds,
            "seconds_per_tile": seconds / grid.count,
            "output_sha256": sha256(array).hexdigest(),
            "psnr_db": psnr(array, reference)
            if reference is not None
            else None
            if random
            else "inf",
            "stages": peaks.stages,
        }
        del array, pixels


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cap-gib", type=float, required=True)
    parser.add_argument("--plan", default="auto", choices=("auto", *PLAN_NAMES))
    parser.add_argument(
        "--weights", required=True, help="'random' or a local VOSR bundle directory."
    )
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--image", type=Path, help="Optional photo. The default is a seeded input.")
    parser.add_argument("--scale", type=int, choices=(2, 4), default=4)
    parser.add_argument("--output-edge", type=int, default=1024, help="Long output edge in pixels.")
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument(
        "--stages", action="store_true", help="Synchronize and record CUDA stage peaks."
    )
    parser.add_argument("--jsonl", type=Path, help="Append JSONL to this path instead of stdout.")
    parser.add_argument(
        "--save-reference", type=Path, help="Save resident float32 output as NumPy."
    )
    parser.add_argument(
        "--reference", type=Path, help="Resident float32 output from the same input."
    )
    args = parser.parse_args()
    if not math.isfinite(args.cap_gib) or args.cap_gib <= 0:
        parser.error("--cap-gib must be finite and positive.")
    if args.runs < 1 or args.output_edge < args.scale or args.output_edge % args.scale:
        parser.error(
            "--runs must be positive and --output-edge must be a positive multiple of --scale."
        )
    module_path = Path(localsr.__file__).resolve()
    assert module_path.is_relative_to(ROOT / "src"), module_path
    record = {
        "localsr_file": str(module_path),
        "device": args.device,
        "cap_gib": args.cap_gib,
        "requested_plan": args.plan,
        "weights": args.weights,
        "scale": args.scale,
        "output_edge": args.output_edge,
        "image": str(args.image) if args.image else None,
        "torch": torch.__version__,
        "hip": torch.version.hip,
        "cuda": torch.version.cuda,
    }

    def write(row: dict) -> None:
        line = json.dumps(row, allow_nan=False)
        if args.jsonl:
            with args.jsonl.open("a") as file:
                file.write(line + "\n")
        else:
            print(line, flush=True)

    try:
        for row in measure(args, record):
            write(row)
    except (OSError, RuntimeError, ValueError) as error:
        write({**record, "error": str(error)})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
