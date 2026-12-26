"""Cross-backend benchmark harness for LocalSR restoration steps (lane 149-perf-restore).

Supports Apple Silicon (MPS), AMD ROCm / NVIDIA CUDA (``cuda:0``), and CPU, with either
seeded exact-shape random weights (``--weights random``) or real catalog checkpoints in a
directory (``--weights /path/to/models``).

Emits one JSONL record per (model, variant) run with:
  variant, model, device, seconds_total, stages_s, peak_allocated_gib,
  peak_reserved_gib, output_hash, psnr_vs_baseline_db, max_abs_diff_vs_baseline, finite
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import statistics
import time
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn as nn

from localsr.core import dereflect, lowlight, raw_denoise, raw_develop, restore_kernels
from localsr.core.model_adapter import ModelAdapter
from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.image_models.birefnet import BiRefNetDescriptor, load_birefnet_descriptor
from localsr.image_models.birefnet.model import BiRefNet
from localsr.image_models.ddcolor import (
    DDColor,
    colorize_rgb_array,
    load_ddcolor_checkpoint,
)
from localsr.image_models.ddcolor.engine import _bake_spectral_norms

ALL_MODELS = (
    "realplksr_1x",
    "scunet",
    "nafnet_sidd",
    "nafnet_gopro",
    "nafnet_faces",
    "fbcnn",
    "ddcolor",
    "cidnet_full",
    "cidnet_small",
    "birefnet",
    "raw_denoise",
    "dereflect_py",
)

ALL_VARIANTS = (
    "baseline",
    "accel",
    "fp16",
    "bf16",
    "channels_last",
    "compile",
)

CATALOG_IDS: dict[str, str] = {
    "realplksr_1x": "denoise_realplksr_1x",
    "scunet": "scunet_color_real_psnr",
    "nafnet_sidd": "nafnet_sidd_width64",
    "nafnet_gopro": "nafnet_gopro_deblur",
    "nafnet_faces": "localsr_faces_x1",
    "fbcnn": "fbcnn_color",
    "ddcolor": "ddcolor_modelscope",
    "cidnet_full": "cidnet_lowlight",
    "cidnet_small": "cidnet_lowlight",
    "birefnet": "birefnet_general",
    "raw_denoise": "rawdenoise_treenet",
}


def _sync(device: torch.device) -> None:
    if device.type == "mps":
        torch.mps.synchronize()
    elif device.type == "cuda":
        torch.cuda.synchronize()


def _reset_peak(device: torch.device) -> None:
    gc.collect()
    if device.type == "cuda":
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats(device)
    elif device.type == "mps":
        torch.mps.empty_cache()


def _peak_mem_gib(device: torch.device) -> tuple[float, float]:
    if device.type == "cuda":
        alloc = torch.cuda.max_memory_allocated(device) / (1024**3)
        res = torch.cuda.max_memory_reserved(device) / (1024**3)
        return round(alloc, 4), round(res, 4)
    if device.type == "mps":
        alloc = torch.mps.current_allocated_memory() / (1024**3)
        res = torch.mps.driver_allocated_memory() / (1024**3)
        return round(alloc, 4), round(res, 4)
    return 0.0, 0.0


def _init_small(model: nn.Module, seed: int = 42) -> None:
    torch.manual_seed(seed)
    with torch.no_grad():
        for name, p in model.named_parameters():
            if p.ndim >= 2:
                nn.init.normal_(p, 0.0, 0.02)
            elif "bias" in name:
                nn.init.zeros_(p)
            elif "weight" in name:
                nn.init.ones_(p)
            else:
                nn.init.constant_(p, 0.1)


def _output_hash(arr: np.ndarray) -> str:
    clipped = np.clip(np.nan_to_num(arr, nan=0.0), 0.0, 1.0)
    quant = np.rint(clipped * 255.0).astype(np.uint8)
    return hashlib.sha256(np.ascontiguousarray(quant).tobytes()).hexdigest()[:16]


def _psnr_and_diff(ref: np.ndarray, got: np.ndarray) -> tuple[float | None, float]:
    if not (np.isfinite(ref).all() and np.isfinite(got).all()):
        return None, float("inf")
    diff = np.abs(ref.astype(np.float64) - got.astype(np.float64))
    max_diff = float(diff.max()) if diff.size else 0.0
    mse = float(np.mean(diff * diff))
    if mse == 0.0:
        return float("inf"), 0.0
    return round(10.0 * math.log10(1.0 / mse), 3), round(max_diff, 6)


def _find_checkpoint(model_key: str, weights_arg: str) -> Path | None:
    if weights_arg == "random":
        return None
    root = Path(weights_arg)
    cid = CATALOG_IDS.get(model_key)
    if cid is None or cid not in CATALOG_BY_ID:
        return None
    candidate = root / CATALOG_BY_ID[cid].filename
    if candidate.is_file():
        return candidate
    for match in root.rglob(CATALOG_BY_ID[cid].filename):
        if match.is_file():
            return match
    raise FileNotFoundError(
        f"Real weight not found for {model_key} ({CATALOG_BY_ID[cid].filename}) in {root}"
    )


def _build_torch_model(model_key: str, weights_arg: str) -> tuple[nn.Module, str]:
    ckpt = _find_checkpoint(model_key, weights_arg)
    if ckpt is not None:
        if model_key == "ddcolor":
            desc = load_ddcolor_checkpoint(ckpt)
            return desc.model.eval(), "DDColor"
        if model_key == "birefnet":
            state = torch.load(ckpt, map_location="cpu", weights_only=True)
            desc_b: BiRefNetDescriptor = load_birefnet_descriptor(state)
            return desc_b.model.eval(), "BiRefNet"
        adapter = ModelAdapter()
        loaded, parsed = adapter.load(str(ckpt), torch.device("cpu"), torch.float32)
        raw = loaded if isinstance(loaded, nn.Module) else getattr(loaded, "model", loaded)
        arch = parsed.architecture
        arch_name = arch if isinstance(arch, str) else arch.name
        return raw.eval(), arch_name

    # Exact-shape seeded random models
    if model_key == "realplksr_1x":
        from spandrel.architectures.PLKSR.__arch.RealPLKSR import RealPLKSR

        m = RealPLKSR(
            dim=64, n_blocks=28, upscaling_factor=1, kernel_size=17, split_ratio=0.25, use_ea=True
        )
        arch = "RealPLKSR"
    elif model_key == "scunet":
        from spandrel.architectures.SCUNet.__arch.SCUNet import SCUNet

        m = SCUNet(in_nc=3, config=[4] * 7, dim=64)
        arch = "SCUNet"
    elif model_key == "nafnet_sidd":
        from spandrel.architectures.NAFNet.__arch.NAFNet_arch import NAFNet

        m = NAFNet(
            width=64, enc_blk_nums=[2, 2, 4, 8], middle_blk_num=12, dec_blk_nums=[2, 2, 2, 2]
        )
        arch = "NAFNet"
    elif model_key == "nafnet_gopro":
        from spandrel.architectures.NAFNet.__arch.NAFNet_arch import NAFNet

        m = NAFNet(
            width=64, enc_blk_nums=[1, 1, 1, 28], middle_blk_num=1, dec_blk_nums=[1, 1, 1, 1]
        )
        arch = "NAFNet"
    elif model_key == "nafnet_faces":
        from spandrel.architectures.NAFNet.__arch.NAFNet_arch import NAFNet

        m = NAFNet(
            width=32, enc_blk_nums=[1, 1, 1, 28], middle_blk_num=1, dec_blk_nums=[1, 1, 1, 1]
        )
        arch = "NAFNet"
    elif model_key == "fbcnn":
        from spandrel.architectures.FBCNN.__arch.FBCNN import FBCNN

        m = FBCNN(in_nc=3, out_nc=3, nc=[64, 128, 256, 512], nb=4)
        arch = "FBCNN"
    elif model_key == "ddcolor":
        m = DDColor(
            encoder_name="convnext-l", nf=512, num_queries=100, dec_layers=9, input_size=(512, 512)
        )
        _bake_spectral_norms(m)
        arch = "DDColor"
    elif model_key in {"cidnet_full", "cidnet_small"}:
        from spandrel.architectures.HVICIDNet.__arch.cidnet import CIDNet

        m = CIDNet(channels=[36, 36, 72, 144], heads=[1, 2, 4, 8], norm=False)
        arch = "HVI-CIDNet"
    elif model_key == "birefnet":
        m = BiRefNet(embed_dim=192, depths=(2, 2, 18, 2), heads=(6, 12, 24, 48), window_size=12)
        arch = "BiRefNet"
    else:
        raise ValueError(f"Unknown torch model key: {model_key}")
    _init_small(m)
    return m.eval(), arch


def _set_variant_env(variant: str) -> None:
    if variant == "baseline":
        os.environ[restore_kernels.DISABLE_KERNELS_ENV] = "1"
        os.environ[restore_kernels.DISABLE_FFT_CONV_ENV] = "1"
        os.environ[restore_kernels.DISABLE_ACCEL_ENV] = "1"
    else:
        os.environ.pop(restore_kernels.DISABLE_KERNELS_ENV, None)
        os.environ.pop(restore_kernels.DISABLE_FFT_CONV_ENV, None)
        os.environ.pop(restore_kernels.DISABLE_ACCEL_ENV, None)


def _run_torch_model_bench(
    model_key: str,
    variant: str,
    weights_arg: str,
    device: torch.device,
    repeats: int,
) -> tuple[float, dict[str, float], np.ndarray]:
    _set_variant_env(variant)
    model, arch = _build_torch_model(model_key, weights_arg)
    if variant != "baseline":
        restore_kernels.accelerate_restoration_model(model, arch)

    if model_key == "birefnet":
        default_dtype = torch.float16 if device.type in {"mps", "cuda"} else torch.float32
    else:
        default_dtype = torch.float32
    if variant == "fp16":
        dtype = torch.float16
    elif variant == "bf16":
        dtype = torch.bfloat16
    else:
        dtype = default_dtype

    model = model.to(device=device, dtype=dtype)
    use_cl = variant == "channels_last"
    if use_cl:
        model = model.to(memory_format=torch.channels_last)
    if variant == "compile" and hasattr(torch, "compile"):
        model = torch.compile(model)  # type: ignore[assignment]

    torch.manual_seed(123)
    np.random.seed(123)

    with torch.inference_mode():
        if model_key == "ddcolor":
            rgb = np.random.rand(1500, 2000, 3).astype(np.float32)
            compute_out_chroma = variant == "baseline"

            def step():
                res = colorize_rgb_array(
                    model,
                    rgb,
                    device=device,
                    compute_output_chroma=compute_out_chroma,
                )
                return res.rgb

            # Warmup + timed runs
            out = step()
            _sync(device)
            times = []
            for _ in range(repeats):
                _sync(device)
                t0 = time.perf_counter()
                out = step()
                _sync(device)
                times.append(time.perf_counter() - t0)
            med = statistics.median(times)
            return med, {"e2e": round(med, 4)}, out

        if model_key in {"cidnet_full", "cidnet_small"}:
            pixels = (
                lowlight.ANALYSIS_PIXELS
                if model_key == "cidnet_full"
                else lowlight.SMALL_ANALYSIS_PIXELS
            )
            pic = torch.rand(3, 1500, 2000, dtype=torch.float32)

            def step_ll():
                an = lowlight.analyse(pic, model, device, pixels)
                res, _ = lowlight.render(pic, an, device, strength=1.0)
                return res

            out_t = step_ll()
            _sync(device)
            times = []
            for _ in range(repeats):
                _sync(device)
                t0 = time.perf_counter()
                out_t = step_ll()
                _sync(device)
                times.append(time.perf_counter() - t0)
            med = statistics.median(times)
            return med, {"e2e": round(med, 4)}, out_t.cpu().numpy()

        # Tile / fixed-shape image forward
        shape_map = {
            "realplksr_1x": (1, 3, 528, 528),
            "scunet": (1, 3, 544, 544),
            "nafnet_sidd": (1, 3, 576, 576),
            "nafnet_gopro": (1, 3, 576, 576),
            "nafnet_faces": (1, 3, 512, 512),
            "fbcnn": (1, 3, 576, 576),
            "birefnet": (1, 3, 1024, 1024),
        }
        x = torch.rand(*shape_map[model_key], device=device, dtype=dtype)
        if use_cl:
            x = x.to(memory_format=torch.channels_last)

        def step_fwd():
            y = model(x)
            return y[0] if isinstance(y, tuple) else y

        out_t = step_fwd()
        _sync(device)
        times = []
        for _ in range(repeats):
            _sync(device)
            t0 = time.perf_counter()
            out_t = step_fwd()
            _sync(device)
            times.append(time.perf_counter() - t0)
        med = statistics.median(times)
        return med, {"forward": round(med, 4)}, out_t.detach().float().cpu().numpy()


def _run_dereflect_py(repeats: int) -> tuple[float, dict[str, float], np.ndarray]:
    np.random.seed(123)
    pic = np.random.rand(1500, 2000, 3).astype(np.float32)
    grid = dereflect.tile_grid(2000, 1500)
    work = dereflect.working_picture(pic, grid)
    inputs = [(i, dereflect.tile_input(work, t)) for i, t in enumerate(grid.tiles)]
    given = dict(inputs)
    outputs = {i: np.clip(arr.astype(np.int16) - 5, 0, 255).astype(np.uint8) for i, arr in inputs}
    out = dereflect.compose(grid, work, given, outputs, 2000, 1500)
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        out = dereflect.compose(grid, work, given, outputs, 2000, 1500)
        times.append(time.perf_counter() - t0)
    med = statistics.median(times)
    return med, {"compose": round(med, 4)}, out


def _run_raw_denoise_bench(
    variant: str, weights_arg: str, repeats: int
) -> tuple[float, dict[str, float], np.ndarray]:
    os.environ[raw_denoise.EP_ENV] = "cpu" if variant == "baseline" else "auto"
    np.random.seed(123)
    h, w = 2000, 3000
    mosaic = np.random.randint(512, 16000, size=(h, w), dtype=np.uint16)
    colours = np.zeros((h, w), dtype=np.uint8)
    colours[0::2, 1::2] = 1
    colours[1::2, 0::2] = 3
    colours[1::2, 1::2] = 2
    xyz = ((0.65, -0.15, -0.05), (-0.4, 1.2, 0.2), (-0.05, 0.15, 0.7))
    to_srgb = tuple(
        tuple(float(v) for v in r) for r in raw_develop.camera_to_srgb_matrix(np.asarray(xyz))
    )
    meta = raw_develop.RawMeta(
        cfa="bayer",
        pattern=((0, 1), (3, 2)),
        black=(512.0,) * 4,
        white=16383.0,
        camera_wb=(2.0, 1.0, 1.5),
        camera_to_srgb=to_srgb,
        xyz_to_camera=xyz,
        flip=0,
        width=w,
        height=h,
        bayer_offset=(0, 0),
    )
    data = raw_develop.RawData(meta=meta, mosaic=mosaic, colours=colours)
    ckpt = _find_checkpoint("raw_denoise", weights_arg)
    net = raw_denoise._Network(str(ckpt), 3200, conditioned=True) if ckpt is not None else None

    def step():
        pic, origin = raw_denoise.bayer_input(data)
        if net is not None:
            # Time 8 representative 256px windows for bounded benchmark duration
            win = pic[:256, :256]
            for _ in range(8):
                out_w = net(win)
            pic[:256, :256] = out_w
        linear = raw_denoise.camera_from_output(pic, np.asarray(xyz), (h, w), origin)
        return raw_develop.develop_linear(linear, meta, output_bps=16)

    out = step()
    times = []
    for _ in range(repeats):
        t0 = time.perf_counter()
        out = step()
        times.append(time.perf_counter() - t0)
    med = statistics.median(times)
    return med, {"raw_pipeline": round(med, 4)}, out.astype(np.float32) / 65535.0


def main() -> None:
    parser = argparse.ArgumentParser(description="Benchmark LocalSR restoration steps.")
    parser.add_argument("--model", default="all", choices=[*ALL_MODELS, "all"])
    parser.add_argument("--variant", default="baseline", choices=[*ALL_VARIANTS, "all"])
    parser.add_argument(
        "--weights", default="random", help="'random' or directory with real checkpoints"
    )
    parser.add_argument(
        "--device",
        default="mps"
        if torch.backends.mps.is_available()
        else ("cuda:0" if torch.cuda.is_available() else "cpu"),
    )
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--baseline-npz", default="")
    parser.add_argument("--out", default="")
    args = parser.parse_args()

    models = list(ALL_MODELS) if args.model == "all" else [args.model]
    variants = list(ALL_VARIANTS) if args.variant == "all" else [args.variant]
    device = torch.device(args.device)

    baseline_cache: dict[str, np.ndarray] = {}
    if args.baseline_npz and Path(args.baseline_npz).is_file():
        with np.load(args.baseline_npz) as loaded:
            for k in loaded.files:
                baseline_cache[k] = loaded[k]

    for mkey in models:
        for var in variants:
            _reset_peak(device)
            record: dict[str, Any] = {
                "model": mkey,
                "variant": var,
                "device": str(device),
                "weights": args.weights,
            }
            try:
                if mkey == "dereflect_py":
                    med, stages, out_arr = _run_dereflect_py(args.repeats)
                elif mkey == "raw_denoise":
                    med, stages, out_arr = _run_raw_denoise_bench(var, args.weights, args.repeats)
                else:
                    med, stages, out_arr = _run_torch_model_bench(
                        mkey, var, args.weights, device, args.repeats
                    )
                peak_alloc, peak_res = _peak_mem_gib(device)
                finite = bool(np.isfinite(out_arr).all())
                h_hex = _output_hash(out_arr)
                if var == "baseline":
                    baseline_cache[mkey] = out_arr
                    if args.baseline_npz:
                        np.savez(args.baseline_npz, **baseline_cache)
                    psnr, max_d = float("inf"), 0.0
                elif mkey in baseline_cache:
                    psnr, max_d = _psnr_and_diff(baseline_cache[mkey], out_arr)
                else:
                    psnr, max_d = None, 0.0
                record.update(
                    {
                        "seconds_total": round(med, 4),
                        "stages_s": stages,
                        "peak_allocated_gib": peak_alloc,
                        "peak_reserved_gib": peak_res,
                        "output_hash": h_hex,
                        "psnr_vs_baseline_db": psnr,
                        "max_abs_diff_vs_baseline": max_d,
                        "finite": finite,
                    }
                )
            except Exception as exc:  # noqa: BLE001
                record["error"] = f"{type(exc).__name__}: {exc}"
            line = json.dumps(record)
            print(line, flush=True)
            if args.out:
                with open(args.out, "a", encoding="utf-8") as fh:
                    fh.write(line + "\n")
            _reset_peak(device)


if __name__ == "__main__":
    main()
