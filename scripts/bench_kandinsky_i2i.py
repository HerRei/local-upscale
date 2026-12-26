#!/usr/bin/env python3
"""Headless benchmark comparing Kandinsky 5.0 I2I Lite INT8 against Qwen Image Edit 2511 Q4_K_M
and FLUX.2 klein 4B Q8_0 on three fixed photos and prompts, with JSON output.

Designed for the coordinator lane to run on 16 GB AMD/NVIDIA GPUs without GUI or network.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import localsr  # noqa: E402
from localsr.core import image_edit  # noqa: E402
from localsr.core.edit_memory import EditMemory, read_edit_memory  # noqa: E402


@dataclass(frozen=True)
class BenchCase:
    case_id: str
    relative_photo: str
    prompt: str


# Three fixed prompt edits on three fixed 1024x1024 photos from guide/results/.
FIXED_CASES: tuple[BenchCase, ...] = (
    BenchCase(
        case_id="e0_arch_snow",
        relative_photo="architecture/arch_conjunto/gt.png",
        prompt="Transform the scene into a snowy winter evening with snow on the ledges and warm lit windows.",
    ),
    BenchCase(
        case_id="e1_face_glasses",
        relative_photo="faces/face_kim/gt.png",
        prompt="Add round black-framed glasses on the person's face, keeping everything else unchanged.",
    ),
    BenchCase(
        case_id="e2_cat_beach",
        relative_photo="fur/fur_cat/gt.png",
        prompt="Place the cat on a sunny sandy beach with calm ocean water in the background, keeping the cat unchanged.",
    ),
)

BENCH_MODELS: dict[str, dict[str, Any]] = {
    "kandinsky_5_i2i_lite_int8": {
        "model_id": "kandinsky_5_i2i_lite_int8",
        "family": "kandinsky-5-i2i-lite",
        "default_steps": 28,
    },
    "kandinsky_5_i2i_lite_int8_fast": {
        "model_id": "kandinsky_5_i2i_lite_int8",
        "family": "kandinsky-5-i2i-lite",
        "default_steps": 20,
    },
    "qwen_edit_2511_q4_k_m": {
        "model_id": "qwen_edit_2511_q4_k_m",
        "family": "qwen-image-edit-2511",
        "default_steps": 40,
    },
    "flux2_klein_4b_q8_0": {
        "model_id": "flux2_klein_4b_q8_0",
        "family": "flux2-klein-4b",
        "default_steps": 4,
    },
}


def _child_max_rss_bytes() -> int:
    """Peak RSS of finished child processes in bytes (macOS returns bytes, Linux KiB)."""
    if sys.platform == "win32":
        return 0
    try:
        import resource
    except ImportError:
        return 0
    usage = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return int(usage if sys.platform == "darwin" else usage * 1024)


def _gpu_used_bytes(device: str) -> int | None:
    if not device.startswith("cuda"):
        return None
    try:
        import torch

        free, total = torch.cuda.mem_get_info(device)
        return int(total - free)
    except (ImportError, RuntimeError):
        return None


class _MemorySampler:
    """Poll host tree RSS and GPU used memory while a disposable edit child runs."""

    def __init__(self, device: str, interval: float = 0.25) -> None:
        self.device = device
        self.interval = interval
        self.peak_ram_bytes = 0
        self.peak_vram_bytes = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._proc = psutil.Process(os.getpid())

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=2.0)
        self.peak_ram_bytes = max(self.peak_ram_bytes, _child_max_rss_bytes())

    def _run(self) -> None:
        while not self._stop.wait(self.interval):
            try:
                rss = self._proc.memory_info().rss
                for child in self._proc.children(recursive=True):
                    try:
                        rss += child.memory_info().rss
                    except psutil.NoSuchProcess:
                        pass
                self.peak_ram_bytes = max(self.peak_ram_bytes, rss)
            except psutil.Error:
                pass
            vram = _gpu_used_bytes(self.device)
            if vram is not None:
                self.peak_vram_bytes = max(self.peak_vram_bytes, vram)


def _catalog_by_id() -> dict[str, dict[str, Any]]:
    return {entry["model_id"]: entry for entry in image_edit.edit_catalog()}


def _kandinsky_files_from_bundle(entry: dict[str, Any], bundle_dir: Path) -> dict[str, Any]:
    by_role = {f["role"]: bundle_dir / f["filename"] for f in entry["files"]}
    shards = [
        str(by_role[role]) for role in sorted(k for k in by_role if k.startswith("text_encoder_"))
    ]
    return {
        "diffusion": str(by_role["diffusion"]),
        "text_encoder_shards": shards,
        "qwen_vocab": str(by_role["qwen_vocab"]),
        "qwen_merges": str(by_role["qwen_merges"]),
        "clip_text_encoder": str(by_role["clip_text_encoder"]),
        "clip_vocab": str(by_role["clip_vocab"]),
        "clip_merges": str(by_role["clip_merges"]),
        "vae": str(by_role["vae"]),
    }


def _run_one_edit_in_process(
    *,
    bench_key: str,
    entry: dict[str, Any],
    case: BenchCase,
    photo_path: Path,
    out_path: Path,
    bundle_dir: Path,
    device: str,
    max_dimension: int,
    steps: int,
    seed: int,
    use_flash_attention: bool | None,
) -> dict[str, Any]:
    from PIL import Image

    from localsr.core.image_edit import edit_dimensions
    from localsr.image_models.kandinsky_i2i.engine import run_two_phase_edit

    spec = BENCH_MODELS[bench_key]
    model_id = spec["model_id"]
    if out_path.exists():
        out_path.unlink()

    with Image.open(photo_path) as img:
        width, height = edit_dimensions(img.width, img.height, max_dimension)

    sampler = _MemorySampler(device)
    sampler.start()
    started = time.monotonic()
    error_text = ""
    engine_result: dict[str, Any] = {}
    try:
        engine_result = run_two_phase_edit(
            image_path=photo_path,
            output_path=out_path,
            prompt=case.prompt,
            negative_prompt="",
            files=_kandinsky_files_from_bundle(entry, bundle_dir),
            device=device,
            steps=steps,
            cfg_scale=float(entry.get("cfg_scale", 3.5)),
            seed=seed,
            width=int(width),
            height=int(height),
            quantize_dit_int8=True,
            stream_text_encoder=False,
            stream_dit_blocks=False,
            vae_tiling=False,
            use_flash_attention=use_flash_attention,
        )
    except BaseException as exc:
        error_text = f"{type(exc).__name__}: {exc}"
    finally:
        elapsed = time.monotonic() - started
        sampler.stop()

    peak_vram = max(sampler.peak_vram_bytes, int(engine_result.get("peak_vram_bytes") or 0))
    return {
        "bench_model": bench_key,
        "model_id": model_id,
        "case_id": case.case_id,
        "in_process": True,
        "photo": str(photo_path),
        "prompt": case.prompt,
        "output_path": str(out_path) if out_path.is_file() else None,
        "steps": steps,
        "seed": seed,
        "max_dimension": max_dimension,
        "use_flash_attention": engine_result.get("used_flash_attention", use_flash_attention),
        "attention_kernel": engine_result.get("attention_kernel"),
        "flash_fallback_reason": engine_result.get("flash_fallback_reason"),
        "vae_tiled": engine_result.get("vae_tiled"),
        "seconds": round(elapsed, 3),
        "median_step_seconds": engine_result.get("median_step_seconds"),
        "peak_vram_bytes": peak_vram,
        "peak_allocated_vram_bytes": engine_result.get("peak_vram_bytes"),
        "peak_reserved_vram_bytes": engine_result.get("peak_reserved_vram_bytes"),
        "memory_allocated_before_vae_bytes": engine_result.get("memory_allocated_before_vae_bytes"),
        "memory_reserved_before_vae_bytes": engine_result.get("memory_reserved_before_vae_bytes"),
        "memory_free_before_vae_bytes": engine_result.get("memory_free_before_vae_bytes"),
        "memory_allocated_after_bytes": engine_result.get("memory_allocated_after_bytes"),
        "memory_reserved_after_bytes": engine_result.get("memory_reserved_after_bytes"),
        "peak_ram_bytes": sampler.peak_ram_bytes,
        "ok": not error_text and out_path.is_file(),
        "error": error_text or None,
    }


def _run_one_edit(
    *,
    bench_key: str,
    case: BenchCase,
    photo_path: Path,
    out_path: Path,
    bundle_dir: Path,
    runtime_path: str,
    device: str,
    max_dimension: int,
    steps: int,
    seed: int,
    use_flash_attention: bool | None,
) -> dict[str, Any]:
    spec = BENCH_MODELS[bench_key]
    model_id = spec["model_id"]
    if out_path.exists():
        out_path.unlink()

    # Temporarily override catalog flash flag if explicitly pinned on the command line.
    orig_catalog = image_edit.edit_catalog
    if model_id == "kandinsky_5_i2i_lite_int8" and use_flash_attention is not None:
        entries = [
            {**e, "use_flash_attention": bool(use_flash_attention)}
            if e["model_id"] == model_id
            else e
            for e in orig_catalog()
        ]
        image_edit.edit_catalog = lambda: entries  # type: ignore[assignment]

    engine_result: dict[str, Any] = {}

    def _capture_msg(msg: Any) -> None:
        text = getattr(msg, "message", "")
        if isinstance(text, str) and text.startswith("kandinsky_i2i_result:"):
            try:
                engine_result.update(json.loads(text.split(":", 1)[1].strip()))
            except json.JSONDecodeError:
                pass

    sampler = _MemorySampler(device)
    sampler.start()
    started = time.monotonic()
    error_text = ""
    try:
        request = {
            "job_id": f"bench-{bench_key}-{case.case_id}",
            "image_path": str(photo_path),
            "output_path": str(out_path),
            "model_id": model_id,
            "bundle_dir": str(bundle_dir),
            "runtime_path": runtime_path or "kandinsky5_i2i",
            "prompt": case.prompt,
            "device": device,
            "max_dimension": max_dimension,
            "steps": steps,
            "seed": seed,
            "accepted_terms": True,
        }
        image_edit.run_edit_job(request, threading.Event(), _capture_msg)
    except BaseException as exc:
        error_text = f"{type(exc).__name__}: {exc}"
    finally:
        elapsed = time.monotonic() - started
        sampler.stop()
        image_edit.edit_catalog = orig_catalog  # type: ignore[assignment]

    is_ki2i = model_id == "kandinsky_5_i2i_lite_int8"
    return {
        "bench_model": bench_key,
        "model_id": model_id,
        "case_id": case.case_id,
        "in_process": False,
        "photo": str(photo_path),
        "prompt": case.prompt,
        "output_path": str(out_path) if out_path.is_file() else None,
        "steps": steps,
        "seed": seed,
        "max_dimension": max_dimension,
        "use_flash_attention": engine_result.get("used_flash_attention", use_flash_attention)
        if is_ki2i
        else None,
        "attention_kernel": engine_result.get("attention_kernel") if is_ki2i else None,
        "flash_fallback_reason": engine_result.get("flash_fallback_reason") if is_ki2i else None,
        "vae_tiled": engine_result.get("vae_tiled") if is_ki2i else None,
        "seconds": round(elapsed, 3),
        "peak_vram_bytes": max(
            sampler.peak_vram_bytes, int(engine_result.get("peak_vram_bytes") or 0)
        ),
        "peak_allocated_vram_bytes": engine_result.get("peak_vram_bytes") if is_ki2i else None,
        "peak_reserved_vram_bytes": engine_result.get("peak_reserved_vram_bytes")
        if is_ki2i
        else None,
        "memory_allocated_before_vae_bytes": engine_result.get("memory_allocated_before_vae_bytes")
        if is_ki2i
        else None,
        "memory_reserved_before_vae_bytes": engine_result.get("memory_reserved_before_vae_bytes")
        if is_ki2i
        else None,
        "memory_free_before_vae_bytes": engine_result.get("memory_free_before_vae_bytes")
        if is_ki2i
        else None,
        "memory_allocated_after_bytes": engine_result.get("memory_allocated_after_bytes")
        if is_ki2i
        else None,
        "memory_reserved_after_bytes": engine_result.get("memory_reserved_after_bytes")
        if is_ki2i
        else None,
        "peak_ram_bytes": sampler.peak_ram_bytes,
        "ok": not error_text and out_path.is_file(),
        "error": error_text or None,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--models",
        nargs="+",
        choices=list(BENCH_MODELS),
        default=[
            "kandinsky_5_i2i_lite_int8",
            "kandinsky_5_i2i_lite_int8_fast",
            "qwen_edit_2511_q4_k_m",
            "flux2_klein_4b_q8_0",
        ],
        help="Models to benchmark.",
    )
    parser.add_argument("--device", default="cuda:0", help="PyTorch device (e.g. cuda:0).")
    parser.add_argument(
        "--models-root", type=Path, required=True, help="Root folder holding per-family model dirs."
    )
    parser.add_argument(
        "--sd-cli", default="", help="Path to native sd-cli runtime (for Qwen / FLUX.2)."
    )
    parser.add_argument(
        "--guide-results",
        type=Path,
        required=True,
        help="Folder with the upscaler guide's result photos (the benchmark inputs).",
    )
    parser.add_argument("--out-dir", type=Path, default=Path("bench_kandinsky_i2i_out"))
    parser.add_argument(
        "--output-json", type=Path, default=None, help="Write JSON report here (also printed)."
    )
    parser.add_argument("--max-dimension", type=int, default=1024, choices=(512, 768, 1024))
    parser.add_argument("--steps", type=int, default=28, help="Steps for Kandinsky Standard.")
    parser.add_argument("--fast-steps", type=int, default=20, help="Steps for Kandinsky Fast.")
    parser.add_argument("--seed", type=int, default=1137)
    parser.add_argument(
        "--cases",
        nargs="+",
        choices=[c.case_id for c in FIXED_CASES],
        default=None,
        help="Subset of fixed cases to run (default: all three).",
    )
    flash_group = parser.add_mutually_exclusive_group()
    flash_group.add_argument(
        "--use-flash-attention",
        dest="use_flash_attention",
        action="store_true",
        default=None,
        help="Explicitly allow ROCm AOTriton flash attention (already the ROCm AOTriton default).",
    )
    flash_group.add_argument(
        "--no-flash-attention",
        dest="use_flash_attention",
        action="store_false",
        help="Force deterministic math SDPA for Kandinsky (e.g. for flash-vs-math comparison).",
    )
    parser.add_argument(
        "--in-process",
        action="store_true",
        help=(
            "Run Kandinsky I2I cases sequentially in one Python process via run_two_phase_edit "
            "to verify per-edit memory release across multiple edits."
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Emit planned cases and hardware info without running.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    catalog = _catalog_by_id()
    args.out_dir.mkdir(parents=True, exist_ok=True)

    mem_info: dict[str, Any] = {}
    try:
        mem: EditMemory = read_edit_memory(args.device)
        mem_info = {
            "total_ram_bytes": mem.total_ram,
            "available_ram_bytes": mem.available_ram,
            "gpu_total_bytes": mem.gpu_total,
            "gpu_free_bytes": mem.gpu_free,
            "unified": mem.unified,
        }
    except (AssertionError, ValueError, RuntimeError) as exc:
        mem_info = {"error": str(exc)}

    selected_cases = (
        tuple(c for c in FIXED_CASES if c.case_id in set(args.cases)) if args.cases else FIXED_CASES
    )
    runs: list[dict[str, Any]] = []
    for bench_key in args.models:
        spec = BENCH_MODELS[bench_key]
        entry = catalog[spec["model_id"]]
        bundle_dir = args.models_root / entry["family"]
        steps = (
            args.steps
            if bench_key == "kandinsky_5_i2i_lite_int8"
            else args.fast_steps
            if bench_key == "kandinsky_5_i2i_lite_int8_fast"
            else int(entry["default_steps"])
        )
        for case in selected_cases:
            photo = args.guide_results / case.relative_photo
            out_path = args.out_dir / f"{bench_key}__{case.case_id}.png"
            if args.dry_run:
                runs.append(
                    {
                        "bench_model": bench_key,
                        "model_id": spec["model_id"],
                        "case_id": case.case_id,
                        "in_process": bool(
                            args.in_process and spec["model_id"] == "kandinsky_5_i2i_lite_int8"
                        ),
                        "photo": str(photo),
                        "photo_exists": photo.is_file(),
                        "bundle_dir": str(bundle_dir),
                        "prompt": case.prompt,
                        "steps": steps,
                        "seed": args.seed,
                        "max_dimension": args.max_dimension,
                        "use_flash_attention": args.use_flash_attention
                        if spec["model_id"] == "kandinsky_5_i2i_lite_int8"
                        else None,
                        "vae_tiled": None,
                    }
                )
                continue
            if args.in_process and spec["model_id"] == "kandinsky_5_i2i_lite_int8":
                runs.append(
                    _run_one_edit_in_process(
                        bench_key=bench_key,
                        entry=entry,
                        case=case,
                        photo_path=photo,
                        out_path=out_path,
                        bundle_dir=bundle_dir,
                        device=args.device,
                        max_dimension=args.max_dimension,
                        steps=steps,
                        seed=args.seed,
                        use_flash_attention=args.use_flash_attention,
                    )
                )
            else:
                runs.append(
                    _run_one_edit(
                        bench_key=bench_key,
                        case=case,
                        photo_path=photo,
                        out_path=out_path,
                        bundle_dir=bundle_dir,
                        runtime_path=args.sd_cli,
                        device=args.device,
                        max_dimension=args.max_dimension,
                        steps=steps,
                        seed=args.seed,
                        use_flash_attention=args.use_flash_attention,
                    )
                )

    summary_by_model: dict[str, dict[str, Any]] = {}
    if not args.dry_run:
        for bench_key in args.models:
            subset = [r for r in runs if r["bench_model"] == bench_key and r["ok"]]
            if subset:
                secs = [r["seconds"] for r in subset]
                summary_by_model[bench_key] = {
                    "completed": len(subset),
                    "total_cases": len(selected_cases),
                    "mean_seconds_per_edit": round(sum(secs) / len(secs), 3),
                    "peak_vram_bytes": max(r["peak_vram_bytes"] for r in subset),
                    "peak_ram_bytes": max(r["peak_ram_bytes"] for r in subset),
                    "vae_tiled_any": any(bool(r.get("vae_tiled")) for r in subset),
                }

    report = {
        "localsr_file": str(localsr.__file__),
        "device": args.device,
        "memory": mem_info,
        "dry_run": bool(args.dry_run),
        "in_process": bool(args.in_process),
        "cases": [
            {"case_id": c.case_id, "relative_photo": c.relative_photo, "prompt": c.prompt}
            for c in selected_cases
        ],
        "summary_by_model": summary_by_model,
        "runs": runs,
    }
    encoded = json.dumps(report, indent=2) + "\n"
    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(encoded, encoding="utf-8")
    sys.stdout.write(encoded)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
