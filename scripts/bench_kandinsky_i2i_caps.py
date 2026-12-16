#!/usr/bin/env python3
"""Run a Kandinsky I2I edit under a process memory cap and write a JSONL measurement."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
import psutil
import torch
from PIL import Image

import localsr
from localsr.core.edit_memory import is_kandinsky_i2i
from localsr.core.image_edit import _kandinsky_worker_files, edit_catalog, edit_dimensions
from localsr.core.kandinsky_i2i_memory import GIB, plan_ladder
from localsr.image_models.kandinsky_i2i.engine import DIT_CONFIG, VAE_CONFIG, run_two_phase_edit
from localsr.image_models.kandinsky_i2i.text_encoders import (
    CLIPTextConfig,
    CLIPTextEncoder,
    Qwen2_5_VLConfig,
    Qwen2_5_VLTextEncoder,
    bytes_to_unicode,
)


def _random_bundle(folder: Path) -> tuple[dict, dict]:
    """Use the same module types and loader with a smaller parameter inventory on shared Macs."""
    from diffusers.models import AutoencoderKL
    from diffusers.models.transformers import Kandinsky5Transformer3DModel
    from safetensors.torch import save_file

    symbols = bytes_to_unicode().values()
    qwen_vocab = {
        token: index
        for index, token in enumerate(
            [
                "<|endoftext|>",
                "<|im_start|>",
                "<|im_end|>",
                "<|vision_start|>",
                "<|vision_end|>",
                "<|image_pad|>",
                *symbols,
            ]
        )
    }
    clip_vocab = {
        token: index
        for index, token in enumerate(
            ["<|startoftext|>", "<|endoftext|>", *symbols, *(f"{s}</w>" for s in symbols)]
        )
    }
    q_cfg = Qwen2_5_VLConfig(
        vocab_size=len(qwen_vocab),
        hidden_size=64,
        intermediate_size=128,
        num_hidden_layers=3,
        num_attention_heads=4,
        num_key_value_heads=2,
        vision_depth=2,
        vision_hidden_size=32,
        vision_intermediate_size=64,
        vision_num_heads=4,
        vision_out_hidden_size=64,
        vision_fullatt_block_indexes=(1,),
        image_token_id=5,
        vision_start_token_id=3,
        vision_end_token_id=4,
        eos_token_id=2,
        pad_token_id=0,
    )
    c_cfg = CLIPTextConfig(
        vocab_size=len(clip_vocab),
        hidden_size=32,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        bos_token_id=0,
        eos_token_id=1,
        pad_token_id=1,
    )
    dit_cfg = {
        **DIT_CONFIG,
        "in_visual_dim": 4,
        "out_visual_dim": 4,
        "time_dim": 32,
        "model_dim": 64,
        "ff_dim": 128,
        "num_text_blocks": 2,
        "num_visual_blocks": 4,
        "axes_dims": [8, 12, 12],
        "in_text_dim": 64,
        "in_text_dim2": 32,
    }
    vae_cfg = {
        **VAE_CONFIG,
        "block_out_channels": [16] * 4,
        "latent_channels": 4,
        "norm_num_groups": 8,
        "layers_per_block": 1,
    }
    torch.manual_seed(132)
    files = {
        role: folder / f"{role}.safetensors"
        for role in ("qwen", "clip_text_encoder", "diffusion", "vae")
    }
    save_file(Qwen2_5_VLTextEncoder(q_cfg).state_dict(), files["qwen"])
    save_file(
        {f"text_model.{k}": v for k, v in CLIPTextEncoder(c_cfg).state_dict().items()},
        files["clip_text_encoder"],
    )
    save_file(Kandinsky5Transformer3DModel(**dit_cfg).state_dict(), files["diffusion"])
    save_file(AutoencoderKL(**vae_cfg).state_dict(), files["vae"])
    files["text_encoder_shards"] = [files.pop("qwen")]
    for prefix, vocab in (("qwen", qwen_vocab), ("clip", clip_vocab)):
        files[f"{prefix}_vocab"] = folder / f"{prefix}.json"
        files[f"{prefix}_vocab"].write_text(json.dumps(vocab), encoding="utf-8")
        files[f"{prefix}_merges"] = folder / f"{prefix}.txt"
        files[f"{prefix}_merges"].write_text("#version: 0.2\n", encoding="utf-8")
    return files, {
        "qwen_config": q_cfg,
        "clip_config": c_cfg,
        "dit_config": dit_cfg,
        "vae_config": vae_cfg,
    }


class PeakMemory:
    def __init__(self, device: torch.device) -> None:
        self.device = device
        self.proc = psutil.Process()
        self.host_rss = self.proc.memory_info().rss
        self.mps_allocated = 0
        self.mps_driver = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._poll)

    def _sample(self) -> None:
        self.host_rss = max(self.host_rss, self.proc.memory_info().rss)
        if self.device.type == "mps":
            self.mps_allocated = max(self.mps_allocated, torch.mps.current_allocated_memory())
            self.mps_driver = max(self.mps_driver, torch.mps.driver_allocated_memory())

    def _poll(self) -> None:
        while not self.stop.wait(0.02):
            self._sample()

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.stop.set()
        self.thread.join()
        self._sample()
        if sys.platform != "win32":
            import resource

            high_water = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            self.host_rss = max(
                self.host_rss, high_water * (1 if sys.platform == "darwin" else 1024)
            )

    def gib(self) -> dict[str, float | None]:
        allocated = reserved = None
        if self.device.type == "cuda":
            allocated = torch.cuda.max_memory_allocated(self.device)
            reserved = torch.cuda.max_memory_reserved(self.device)
        elif self.device.type == "mps":
            allocated, reserved = self.mps_allocated, self.mps_driver
        return {
            "peak_allocated_gib": None if allocated is None else allocated / GIB,
            "peak_reserved_gib": None if reserved is None else reserved / GIB,
            "peak_host_rss_gib": self.host_rss / GIB,
        }


def _configure_cap(device: torch.device, cap: float | None) -> int:
    if device.type == "cuda":
        free, total = torch.cuda.mem_get_info(device)
        if cap is not None:
            torch.cuda.set_per_process_memory_fraction(min(1.0, cap * GIB / total), device)
    elif device.type == "mps":
        free = total = torch.mps.recommended_max_memory()
        if cap is not None:
            torch.mps.set_per_process_memory_fraction(min(1.0, cap * GIB / total))
    elif cap is not None:
        raise ValueError("A process cap requires CUDA, ROCm or MPS.")
    else:
        return 0
    return min(free, int(cap * GIB)) if cap is not None else free


def _validate_output_image(rgb: np.ndarray, label: str = "Output") -> None:
    """Reject non-finite or constant images (such as all-black FP16 overflow outputs)."""
    if rgb.size == 0 or not np.isfinite(rgb).all():
        raise ValueError(f"{label} image contains non-finite values.")
    if bool(np.all(rgb == rgb[0, 0])):
        sample = tuple(int(v) for v in rgb[0, 0])
        raise ValueError(f"{label} image is constant ({sample}); refusing to report a valid run.")


def _pixel_metrics(output: Path, reference: Path | None) -> tuple[str, float | str | None]:
    with Image.open(output) as image:
        rgb = np.asarray(image.convert("RGB"))
    _validate_output_image(rgb, "Output")
    digest = hashlib.sha256(rgb.tobytes()).hexdigest()
    if reference is None:
        return digest, None
    with Image.open(reference) as image:
        target = np.asarray(image.convert("RGB"))
    _validate_output_image(target, "Reference")
    if target.shape != rgb.shape:
        raise ValueError(f"Reference has shape {target.shape}, expected {rgb.shape}.")
    mse = np.mean(np.square(rgb.astype(np.float32) - target))
    return digest, "inf" if mse == 0 else 10 * math.log10(255**2 / float(mse))


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--weights", required=True, help="random or the local edit bundle directory"
    )
    parser.add_argument("--cap-gib", type=float)
    parser.add_argument(
        "--plan", choices=["auto", *(plan.name for plan in plan_ladder())], default="auto"
    )
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--dimension", type=int, default=1024, choices=(512, 768, 1024))
    parser.add_argument("--steps", type=int, default=2)
    parser.add_argument("--seed", type=int, default=1137)
    parser.add_argument("--prompt", default="Add warm evening light")
    parser.add_argument("--input", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--reference", type=Path, help="Same-input resident PNG for real weights")
    parser.add_argument("--jsonl", type=Path)
    parser.add_argument(
        "--scratch-dir", type=Path, help="Directory on a disk-backed volume for the block spill"
    )
    args = parser.parse_args()
    if args.cap_gib is not None and (not math.isfinite(args.cap_gib) or args.cap_gib <= 0):
        parser.error("--cap-gib must be positive and finite")
    if args.steps < 1:
        parser.error("--steps must be positive")
    if args.weights != "random" and args.plan != "resident" and args.reference is None:
        parser.error("real-weight candidate runs require --reference from a resident run")
    if args.reference and args.output and args.reference.resolve() == args.output.resolve():
        parser.error("--reference and --output must be different files")
    return args


def _prepare_bench_input(source: Path, dimension: int, work: Path) -> tuple[Path, int, int]:
    """Resize ``source`` with ``edit_dimensions`` like ``image_edit.py`` before invoking the engine."""
    with Image.open(source) as image:
        width, height = edit_dimensions(image.width, image.height, dimension)
        if image.size == (width, height):
            return source, width, height
        resized = image.convert("RGB").resize((width, height), Image.Resampling.LANCZOS)
        try:
            target = work / "input_resized.png"
            resized.save(target, format="PNG")
        finally:
            resized.close()
    return target, width, height


def main() -> int:
    args = _arguments()
    repo_src = Path(__file__).resolve().parents[1] / "src"
    module = Path(localsr.__file__).resolve()
    assert module.is_relative_to(repo_src), f"Set PYTHONPATH={repo_src}, imported {module}"
    device = torch.device(args.device)
    available = _configure_cap(device, args.cap_gib)
    entry = next(model for model in edit_catalog() if is_kandinsky_i2i(model))
    row = {
        "localsr_file": str(module),
        "device": str(device),
        "device_name": torch.cuda.get_device_name(device) if device.type == "cuda" else device.type,
        "torch_version": torch.__version__,
        "rocm_version": torch.version.hip,
        "cap_gib": args.cap_gib,
        "available_gib": available / GIB,
        "requested_plan": args.plan,
        "plan": args.plan if args.plan != "auto" else None,
        "weights": args.weights,
        "weight_shapes": "small random" if args.weights == "random" else "released",
        "steps": args.steps,
        "seed": args.seed,
        "prompt": args.prompt,
        "output_hash": None,
        "psnr_db": None,
    }
    peak = PeakMemory(device)
    start = time.monotonic()

    def on_log(line: str) -> None:
        if line.startswith("Kandinsky I2I memory plan: "):
            row["plan"] = line.split(": ", 1)[1]

    with tempfile.TemporaryDirectory(prefix="ki2i-caps-", dir=args.scratch_dir) as directory:
        work = Path(directory)
        output = args.output or work / "output.png"
        source = args.input or work / "input.png"
        if source.resolve() == output.resolve():
            raise ValueError("--input and --output must be different files.")
        try:
            with peak:
                if args.input is None:
                    grid = np.indices((args.dimension, args.dimension), dtype=np.uint16)
                    rgb = np.stack(
                        (grid[0] % 256, grid[1] % 256, (grid[0] + grid[1]) % 256), axis=-1
                    )
                    Image.fromarray(rgb.astype(np.uint8)).save(source)
                prepared_input, width, height = _prepare_bench_input(source, args.dimension, work)
                row.update(width=width, height=height)
                if args.weights == "random":
                    files, configs = _random_bundle(work)
                else:
                    roles = {f["role"]: Path(args.weights) / f["filename"] for f in entry["files"]}
                    files, configs = _kandinsky_worker_files(roles), {}
                stats = run_two_phase_edit(
                    image_path=prepared_input,
                    output_path=output,
                    files=files,
                    device=str(device),
                    prompt=args.prompt,
                    width=width,
                    height=height,
                    steps=args.steps,
                    seed=args.seed,
                    cfg_scale=entry["cfg_scale"],
                    use_flash_attention=entry["use_flash_attention"],
                    memory_plan=args.plan,
                    allocator_budget_bytes=(
                        int(args.cap_gib * GIB)
                        if args.cap_gib
                        else available
                        if device.type == "mps"
                        else 0
                    ),
                    scratch_dir=work,
                    on_log=on_log,
                    **configs,
                )
                reference = args.reference
                if (
                    reference is None
                    and args.weights != "random"
                    and stats["memory_plan"] == "resident"
                ):
                    reference = output
                row["output_hash"], row["psnr_db"] = _pixel_metrics(output, reference)
                row.update(
                    stats,
                    plan=stats["memory_plan"],
                    seconds_per_window=stats["total_seconds"],
                    ok=True,
                )
        except (MemoryError, OSError, RuntimeError, ValueError) as error:
            row.update(ok=False, error=f"{type(error).__name__}: {error}", seconds_per_window=None)
    row.update(peak.gib(), wall_seconds=time.monotonic() - start)
    encoded = json.dumps(row, sort_keys=True, allow_nan=False)
    print(encoded)
    if args.jsonl:
        with args.jsonl.open("a", encoding="utf-8") as handle:
            handle.write(encoded + "\n")
    return 0 if row["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
