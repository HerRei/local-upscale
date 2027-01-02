#!/usr/bin/env python3
"""Benchmark FlashVSR v1.1 Tiny variants on CUDA / ROCm (or CPU smoke) and emit JSONL.

Usage examples:
  PYTHONPATH=src .venv/bin/python scripts/bench_flashvsr_perf.py \\
      --variant all --weights /path/to/FlashVSR-v1.1 --frames 29 --size 224x128 --cap-gib 16

  PYTHONPATH=src .venv/bin/python scripts/bench_flashvsr_perf.py \\
      --variant baseline,dit_ops,attn_gather_bucket,attn_flex_dynamic,tcd_chunk2,fp16,combined_bf16 \\
      --weights /path/to/FlashVSR-v1.1 --frames 29 --size 960x540 --resolution 1080 --device cuda:0
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import statistics
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

import numpy as np  # noqa: E402
import torch  # noqa: E402
from PIL import Image  # noqa: E402

import localsr  # noqa: E402
from localsr.video_models.flashvsr import engine as flashvsr_engine  # noqa: E402
from localsr.video_models.flashvsr.engine import (  # noqa: E402
    DISCRETE_BUDGET_FRACTION,
    model_size,
    output_size,
    padded_frame_count,
    plan_tiles,
    upscale_and_pad_tile,
)
from localsr.video_models.flashvsr.torch_flashvsr.lq_proj import (  # noqa: E402
    Causal_LQ4x_Proj,
    CausalConv3d,
    RMS_norm,
)
from localsr.video_models.flashvsr.torch_flashvsr.pipeline import (  # noqa: E402
    FlashVSRTinyPipeline,
)
from localsr.video_models.flashvsr.torch_flashvsr.rocm_attention import (  # noqa: E402
    reset_auto_backend_cache,
)
from localsr.video_models.flashvsr.torch_flashvsr.tcdecoder import (  # noqa: E402
    MemBlock,
    build_tcdecoder,
)
from localsr.video_models.flashvsr.torch_flashvsr.wan_video_dit import (  # noqa: E402
    WAN_1_3B_CONFIG,
    WanModel,
)

GIB = 2**30

VARIANTS: tuple[str, ...] = (
    "baseline",
    "dit_ops",
    "fused_qkv",
    "attn_gather_bucket",
    "attn_triton",
    "attn_flex",
    "attn_flex_dynamic",
    "attn_sage_rdna4",
    "lq_batched",
    "lq_conv2d",
    "tcd_no_empty_cache",
    "tcd_chunk1",
    "tcd_chunk2",
    "tcd_chunk4",
    "tcd_serial_channels_last",
    "tcd_fp16",
    "channels_last",
    "gpu_io",
    "compile_dit",
    "compile_tcd",
    "fp16",
    "combined_bf16",
    "combined_flex_bf16",
    "combined_cuda_best",
    "combined_rocm_best",
    "combined_fp16",
)


def _parse_size(spec: str) -> tuple[int, int]:
    parts = spec.lower().split("x")
    if len(parts) != 2:
        raise ValueError(f"Expected WxH size, got {spec!r}")
    w, h = int(parts[0]), int(parts[1])
    if w <= 0 or h <= 0:
        raise ValueError(f"Size must be positive, got {spec!r}")
    return w, h


def _synthetic_frames(count: int, width: int, height: int) -> list[np.ndarray]:
    yy, xx = np.mgrid[0:height, 0:width]
    frames: list[np.ndarray] = []
    for idx in range(count):
        r = ((np.sin((xx + 3 * idx) / 7.0) + 1.0) * 127.0).astype(np.uint8)
        g = ((np.cos((yy - 2 * idx) / 5.0) + 1.0) * 127.0).astype(np.uint8)
        b = (((xx + yy + 5 * idx) // 16 % 2) * 200).astype(np.uint8)
        frame = np.stack([r, g, b], axis=-1)
        x0 = (idx * 4) % max(1, width - 16)
        y0 = (idx * 2) % max(1, height - 16)
        frame[y0 : y0 + 16, x0 : x0 + 16] = (240, 220, 40)
        frames.append(np.ascontiguousarray(frame))
    return frames


def _psnr_u8(a: np.ndarray, b: np.ndarray) -> float:
    diff = a.astype(np.float64) - b.astype(np.float64)
    mse = float(np.mean(diff * diff))
    if mse == 0.0:
        return float("inf")
    return 10.0 * math.log10((255.0 * 255.0) / mse)


def _hash_frames(frames: list[np.ndarray]) -> str:
    h = hashlib.sha256()
    for frame in frames:
        h.update(np.ascontiguousarray(frame).tobytes())
    return h.hexdigest()[:16]


def _gpu_info(device: torch.device) -> tuple[str, str, str]:
    if device.type != "cuda" or not torch.cuda.is_available():
        return "cpu", "cpu", "cpu"
    props = torch.cuda.get_device_properties(device)
    arch = getattr(props, "gcnArchName", None) or f"sm_{props.major}{props.minor}"
    backend = f"rocm-{torch.version.hip}" if torch.version.hip else f"cuda-{torch.version.cuda}"
    return props.name, str(arch), backend


def _build_random_pipeline(
    device: torch.device,
    dtype: torch.dtype,
    *,
    tiny: bool = False,
    seed: int = 0,
) -> FlashVSRTinyPipeline:
    torch.manual_seed(seed)
    if tiny:
        cfg = {
            "dim": 48,
            "in_dim": 16,
            "ffn_dim": 96,
            "out_dim": 16,
            "text_dim": 32,
            "freq_dim": 16,
            "eps": 1e-6,
            "patch_size": (1, 2, 2),
            "num_heads": 2,
            "num_layers": 2,
        }
        dit = WanModel(**cfg).to(device=device, dtype=dtype).eval()
        with torch.device("meta"):
            lq_proj = Causal_LQ4x_Proj(in_dim=3, out_dim=cfg["dim"], layer_num=1)
        in_ch = 3 * lq_proj.ff * lq_proj.hh * lq_proj.ww
        lq_proj.hidden_dim1 = 16
        lq_proj.hidden_dim2 = 24
        lq_proj.conv1 = CausalConv3d(in_ch, 16, (4, 3, 3), stride=(2, 1, 1), padding=(1, 1, 1))
        lq_proj.norm1 = RMS_norm(16, images=False)
        lq_proj.conv2 = CausalConv3d(16, 24, (4, 3, 3), stride=(2, 1, 1), padding=(1, 1, 1))
        lq_proj.norm2 = RMS_norm(24, images=False)
        lq_proj.linear_layers = torch.nn.ModuleList([torch.nn.Linear(24, cfg["dim"])])
        lq_proj.to(device=device, dtype=dtype).eval()
        dit.LQ_proj_in = lq_proj
        tcd = build_tcdecoder(
            new_channels=(16, 16, 8, 8),
            device=device,
            dtype=dtype,
            new_latent_channels=16 + 768,
        ).eval()
        ctx = torch.randn(1, 6, cfg["text_dim"], device=device, dtype=dtype) * 0.02
    else:
        # Construct real-shape WanModel directly in target dtype on device to avoid CPU fp32 spike.
        prev_dtype = torch.get_default_dtype()
        try:
            torch.set_default_dtype(dtype)
            with torch.device(device):
                dit = WanModel(**WAN_1_3B_CONFIG).eval()
                lq_proj = Causal_LQ4x_Proj(
                    in_dim=3, out_dim=WAN_1_3B_CONFIG["dim"], layer_num=1
                ).eval()
                dit.LQ_proj_in = lq_proj
                tcd = build_tcdecoder(
                    new_channels=(512, 256, 128, 128),
                    device=device,
                    dtype=dtype,
                    new_latent_channels=16 + 768,
                ).eval()
            ctx = (
                torch.randn(1, 512, WAN_1_3B_CONFIG["text_dim"], device=device, dtype=dtype) * 0.02
            )
        finally:
            torch.set_default_dtype(prev_dtype)

    if device.type == "cuda" and torch.version.hip:
        tcd.set_rocm_cache_release(True)

    pipe = FlashVSRTinyPipeline(dit=dit, tcdecoder=tcd, device=device, torch_dtype=dtype)
    pipe.init_cross_kv(context_tensor=ctx)
    return pipe


def _load_pipeline(
    weights: str,
    device: torch.device,
    dtype: torch.dtype,
    *,
    tiny: bool = False,
) -> FlashVSRTinyPipeline:
    if weights == "random":
        return _build_random_pipeline(device, dtype, tiny=tiny)
    pipe = FlashVSRTinyPipeline.from_pretrained(
        weights,
        device=device,
        dtype=dtype,
        rocm_cache_release=True,
    )
    if pipe.dit is not None:
        pipe.dit.eval()
    if pipe.TCDecoder is not None:
        pipe.TCDecoder.eval()
    return pipe


def _configure_variant(
    variant: str,
    pipe: FlashVSRTinyPipeline,
    device: torch.device,
) -> tuple[str, bool]:
    """Apply variant configuration to ``pipe`` and return ``(attention_backend, gpu_io)``."""
    attn_backend = "gather"
    gpu_io = False

    if variant == "baseline":
        return attn_backend, gpu_io

    if variant in (
        "dit_ops",
        "fused_qkv",
        "compile_dit",
        "combined_bf16",
        "combined_flex_bf16",
    ):
        assert pipe.dit is not None
        pipe.dit.set_fast_options(
            rope_fp32=True,
            fast_rmsnorm=True,
            fast_draft_mask=True,
            pretranspose_cross_kv=True,
        )

    if variant in ("fused_qkv", "combined_bf16", "combined_flex_bf16"):
        assert pipe.dit is not None
        pipe.dit.fuse_qkv_projections()

    if variant in ("attn_gather_bucket", "combined_bf16", "combined_fp16"):
        attn_backend = "gather_bucket"
    elif variant in ("attn_triton", "combined_cuda_best", "combined_rocm_best"):
        attn_backend = "triton"
    elif variant == "attn_flex":
        attn_backend = "flex"
    elif variant in ("attn_flex_dynamic", "combined_flex_bf16"):
        attn_backend = "flex_dynamic"
    elif variant == "attn_sage_rdna4":
        attn_backend = "sage_rdna4"

    if variant in (
        "lq_batched",
        "combined_bf16",
        "combined_flex_bf16",
        "combined_cuda_best",
        "combined_rocm_best",
        "combined_fp16",
    ):
        pipe.batched_lq_proj = True

    if variant == "lq_conv2d":
        assert pipe.dit is not None
        pipe.dit.LQ_proj_in.set_conv2d()

    if variant in (
        "tcd_no_empty_cache",
        "tcd_chunk1",
        "tcd_chunk2",
        "tcd_chunk4",
        "tcd_serial_channels_last",
        "tcd_fp16",
        "channels_last",
        "compile_tcd",
        "combined_bf16",
        "combined_flex_bf16",
        "combined_cuda_best",
        "combined_rocm_best",
        "combined_fp16",
    ):
        assert pipe.TCDecoder is not None
        pipe.TCDecoder.set_rocm_cache_release(False)

    if variant == "tcd_chunk1":
        pipe.tcd_parallel_chunk_size = 1
    elif variant in (
        "tcd_chunk2",
        "channels_last",
        "compile_tcd",
        "combined_bf16",
        "combined_flex_bf16",
    ):
        pipe.tcd_parallel_chunk_size = 2
    elif variant == "tcd_chunk4":
        pipe.tcd_parallel_chunk_size = 4

    if variant in ("tcd_fp16", "combined_rocm_best"):
        assert pipe.TCDecoder is not None
        if device.type == "cuda":
            pipe.TCDecoder.to(dtype=torch.float16)

    if variant in ("tcd_serial_channels_last", "combined_cuda_best"):
        assert pipe.TCDecoder is not None
        pipe.TCDecoder.decoder.to(memory_format=torch.channels_last)
        pipe.tcd_channels_last = True

    if variant == "channels_last":
        assert pipe.TCDecoder is not None and pipe.dit is not None
        pipe.TCDecoder.decoder.to(memory_format=torch.channels_last)
        pipe.tcd_channels_last = True
        if pipe.dit.LQ_proj_in is not None:
            pipe.dit.LQ_proj_in.conv1.to(memory_format=torch.channels_last_3d)
            pipe.dit.LQ_proj_in.conv2.to(memory_format=torch.channels_last_3d)

    if variant in (
        "gpu_io",
        "combined_bf16",
        "combined_flex_bf16",
        "combined_cuda_best",
        "combined_rocm_best",
        "combined_fp16",
    ):
        gpu_io = True

    if variant == "compile_dit":
        assert pipe.dit is not None
        for idx, blk in enumerate(pipe.dit.blocks):
            pipe.dit.blocks[idx] = torch.compile(blk, dynamic=False)  # type: ignore[assignment]

    if variant == "compile_tcd":
        assert pipe.TCDecoder is not None
        for idx, layer in enumerate(pipe.TCDecoder.decoder):
            if isinstance(layer, MemBlock):
                pipe.TCDecoder.decoder[idx] = torch.compile(layer, dynamic=False)  # type: ignore[assignment]

    del device
    return attn_backend, gpu_io


def _run_once(
    pipe: FlashVSRTinyPipeline,
    frames: list[np.ndarray],
    *,
    device: torch.device,
    resolution: int,
    tile_size_override: tuple[int, int] | None,
    budget_bytes: int | None,
    gpu_io: bool,
    seed: int = 42,
) -> tuple[list[np.ndarray], dict[str, float], bool, tuple[int, int], int]:
    in_h, in_w = frames[0].shape[:2]
    n_in = len(frames)
    n_pad = padded_frame_count(n_in)
    final_w, final_h = output_size(in_w, in_h, resolution)
    out_w, out_h = model_size(in_w, in_h, final_w, final_h)
    backend_kind = "rocm" if torch.version.hip else "cuda"
    plan = plan_tiles(
        out_w,
        out_h,
        n_frames=n_in,
        backend=backend_kind,
        device=str(device),
        budget_bytes=budget_bytes,
        tile_size_override=tile_size_override,
    )

    stages: dict[str, float] = {
        "upscale_pad": 0.0,
        "h2d": 0.0,
        "lq_proj": 0.0,
        "dit": 0.0,
        "tcdecoder": 0.0,
        "color_fix": 0.0,
        "d2h_post": 0.0,
        "blend_finish": 0.0,
    }
    all_finite = True

    def sync() -> None:
        if device.type == "cuda" and torch.cuda.is_available():
            torch.cuda.synchronize(device)

    def run_tile(tile: Any, single_tile: bool) -> np.ndarray:
        nonlocal all_finite
        t0 = time.perf_counter()
        lq_u8 = upscale_and_pad_tile(frames, out_w, out_h, tile, resample=Image.Resampling.BICUBIC)
        if n_pad > n_in:
            pad_tail = np.repeat(lq_u8[-1:], n_pad - n_in, axis=0)
            tile_frames = np.concatenate([lq_u8, pad_tail], axis=0)
            del pad_tail
        else:
            tile_frames = lq_u8
        del lq_u8
        stages["upscale_pad"] += time.perf_counter() - t0

        sync()
        t0 = time.perf_counter()
        if gpu_io:
            u8_t = torch.from_numpy(np.ascontiguousarray(tile_frames)).to(
                device=device, non_blocking=(device.type == "cuda")
            )
            lq_arr = (
                u8_t.permute(3, 0, 1, 2)
                .unsqueeze(0)
                .float()
                .div_(127.5)
                .sub_(1.0)
                .to(dtype=pipe.torch_dtype)
                .contiguous()
            )
            del u8_t, tile_frames
        else:
            lq_np = np.transpose(tile_frames, (3, 0, 1, 2)).astype(np.float32)
            del tile_frames
            lq_np /= 127.5
            lq_np -= 1.0
            lq_np = lq_np[None, ...]
            lq_arr = torch.from_numpy(lq_np).to(device=device, dtype=pipe.torch_dtype)
            del lq_np
        sync()
        stages["h2d"] += time.perf_counter() - t0

        topk_ratio = 2.0 * 768.0 * 1280.0 / float(tile.height * tile.width)
        out_tensor = pipe(
            height=tile.height,
            width=tile.width,
            num_frames=n_pad,
            seed=seed,
            LQ_video=lq_arr,
            is_full_block=False,
            if_buffer=True,
            topk_ratio=topk_ratio,
            kv_ratio=3.0,
            local_range=11,
            color_fix=True,
            stage_timings=stages,
        )

        sync()
        t0 = time.perf_counter()
        sliced = out_tensor[:, :n_in, :, :]
        if not bool(torch.isfinite(sliced).all().item()):
            all_finite = False
        if gpu_io:
            # Transpose + rescale on GPU before D2H copy (uint8 when single tile -> 4x smaller copy).
            res_hwc = sliced.permute(1, 2, 3, 0).float().add_(1.0).mul_(127.5).clamp_(0.0, 255.0)
            if single_tile:
                arr = res_hwc.round_().to(torch.uint8).cpu().numpy()
            else:
                arr = res_hwc.cpu().numpy()
            del res_hwc
        else:
            arr_chw = sliced.detach().to(device="cpu", dtype=torch.float32).numpy()
            arr = np.array(np.transpose(arr_chw, (1, 2, 3, 0)), dtype=np.float32, copy=True)
            arr += 1.0
            arr *= 127.5
            np.clip(arr, 0.0, 255.0, out=arr)
        del out_tensor, sliced, lq_arr
        if device.type == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()
        sync()
        stages["d2h_post"] += time.perf_counter() - t0
        return arr

    if len(plan.tiles) == 1:
        tile_out = run_tile(plan.tiles[0], single_tile=True)
        t0 = time.perf_counter()
        if tile_out.dtype == np.uint8:
            cropped = tile_out[:, :out_h, :out_w, :]
        else:
            cropped = np.rint(tile_out[:, :out_h, :out_w, :]).astype(np.uint8)
        result = [flashvsr_engine._to_output(cropped[i], final_w, final_h) for i in range(n_in)]
        stages["blend_finish"] += time.perf_counter() - t0
    else:
        canvas = np.zeros((n_in, out_h, out_w, 3), dtype=np.float32)
        weight_sum = np.zeros((out_h, out_w), dtype=np.float32)
        for tile in plan.tiles:
            tile_out = run_tile(tile, single_tile=False)
            t0 = time.perf_counter()
            vis_w = min(tile.width, out_w - tile.x)
            vis_h = min(tile.height, out_h - tile.y)
            w_crop = tile.weights[:vis_h, :vis_w]
            w_3d = w_crop[:, :, None]
            for f_idx in range(n_in):
                canvas[f_idx, tile.y : tile.y + vis_h, tile.x : tile.x + vis_w, :] += (
                    tile_out[f_idx, :vis_h, :vis_w, :] * w_3d
                )
            weight_sum[tile.y : tile.y + vis_h, tile.x : tile.x + vis_w] += w_crop
            del tile_out
            stages["blend_finish"] += time.perf_counter() - t0
        t0 = time.perf_counter()
        weights_3d = weight_sum[:, :, None]
        result = [
            flashvsr_engine._to_output(
                np.rint(np.clip(canvas[i] / weights_3d, 0.0, 255.0)).astype(np.uint8),
                final_w,
                final_h,
            )
            for i in range(n_in)
        ]
        stages["blend_finish"] += time.perf_counter() - t0

    return result, stages, all_finite, (plan.tile_width, plan.tile_height), len(plan.tiles)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--variant",
        default="baseline",
        help=f"baseline | <name> | comma-list | all. Choices: {', '.join(VARIANTS)}",
    )
    parser.add_argument(
        "--weights",
        default="random",
        help="'random' for real-shape random weights, or path to FlashVSR-v1.1 directory",
    )
    parser.add_argument("--frames", type=int, default=29)
    parser.add_argument("--size", default="224x128", help="Input WxH (e.g. 224x128, 960x540)")
    parser.add_argument(
        "--resolution",
        type=int,
        default=0,
        help="Target output shorter edge in px (0 = model native 4x)",
    )
    parser.add_argument("--tile-size", default=None, help="Optional tile size override WxH")
    parser.add_argument(
        "--cap-gib",
        type=float,
        default=None,
        help="Optional VRAM cap in GiB for tile planning and per-process memory fraction",
    )
    parser.add_argument("--device", default="cuda")
    parser.add_argument(
        "--runs", type=int, default=3, help="Timed runs per variant (after 1 warmup)"
    )
    parser.add_argument("--out", type=Path, default=None, help="Optional JSONL output file")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--tiny", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    # Verify localsr comes from this worktree.
    assert Path(localsr.__file__).resolve().is_relative_to(ROOT / "src"), localsr.__file__

    if args.variant == "all":
        selected = list(VARIANTS)
    else:
        selected = [v.strip() for v in args.variant.split(",") if v.strip()]
        for v in selected:
            if v not in VARIANTS:
                raise SystemExit(f"Unknown variant {v!r}; expected one of {', '.join(VARIANTS)}")

    in_w, in_h = _parse_size(args.size)
    tile_override = _parse_size(args.tile_size) if args.tile_size else None
    device = torch.device(args.device)
    if device.type == "cuda" and args.cap_gib is not None and torch.cuda.is_available():
        _free, total = torch.cuda.mem_get_info(device)
        frac = min(1.0, (args.cap_gib * GIB) / float(total))
        if frac < 0.99:
            torch.cuda.set_per_process_memory_fraction(frac, device=device)

    budget_bytes = (
        int(args.cap_gib * GIB * DISCRETE_BUDGET_FRACTION)
        if args.cap_gib is not None
        else (10_800_000_000 if device.type == "cpu" else None)
    )

    device_name, gpu_arch, backend = _gpu_info(device)
    frames = _synthetic_frames(args.frames, in_w, in_h)
    baseline_output: np.ndarray | None = None

    out_handle = args.out.open("w", encoding="utf-8") if args.out is not None else None
    try:
        for variant in selected:
            use_fp16 = variant in ("fp16", "combined_fp16")
            dtype = (
                torch.float32
                if device.type == "cpu"
                else (torch.float16 if use_fp16 else torch.bfloat16)
            )
            prev_attn_env = os.environ.get("FLASHVSR_ATTENTION")
            pipe: FlashVSRTinyPipeline | None = None
            try:
                gc.collect()
                if device.type == "cuda" and torch.cuda.is_available():
                    torch.cuda.empty_cache()
                    torch.cuda.reset_peak_memory_stats(device)

                pipe = _load_pipeline(args.weights, device, dtype, tiny=args.tiny)
                attn_backend, gpu_io = _configure_variant(variant, pipe, device)
                os.environ["FLASHVSR_ATTENTION"] = attn_backend

                # 1 warmup run (especially important for torch.compile / MIOpen / FlexAttention).
                _run_once(
                    pipe,
                    frames,
                    device=device,
                    resolution=args.resolution,
                    tile_size_override=tile_override,
                    budget_bytes=budget_bytes,
                    gpu_io=gpu_io,
                )

                if device.type == "cuda" and torch.cuda.is_available():
                    torch.cuda.synchronize(device)
                    torch.cuda.reset_peak_memory_stats(device)

                run_totals: list[float] = []
                run_stages: list[dict[str, float]] = []
                last_out: list[np.ndarray] = []
                all_finite = True
                tile_dims = (0, 0)
                num_tiles = 0

                for _ in range(max(1, args.runs)):
                    if device.type == "cuda" and torch.cuda.is_available():
                        torch.cuda.synchronize(device)
                    t0 = time.perf_counter()
                    out_frames, st, finite, tile_dims, num_tiles = _run_once(
                        pipe,
                        frames,
                        device=device,
                        resolution=args.resolution,
                        tile_size_override=tile_override,
                        budget_bytes=budget_bytes,
                        gpu_io=gpu_io,
                    )
                    if device.type == "cuda" and torch.cuda.is_available():
                        torch.cuda.synchronize(device)
                    run_totals.append(time.perf_counter() - t0)
                    run_stages.append(st)
                    last_out = out_frames
                    all_finite = all_finite and finite

                peak_alloc = (
                    torch.cuda.max_memory_allocated(device) / GIB
                    if device.type == "cuda" and torch.cuda.is_available()
                    else 0.0
                )
                peak_reserved = (
                    torch.cuda.max_memory_reserved(device) / GIB
                    if device.type == "cuda" and torch.cuda.is_available()
                    else 0.0
                )

                med_total = statistics.median(run_totals)
                n_out = len(last_out)
                stage_spf = {
                    k: round(statistics.median(r[k] for r in run_stages) / n_out, 6)
                    for k in run_stages[0]
                }
                stacked = np.stack(last_out, axis=0)
                if variant == "baseline":
                    baseline_output = stacked
                    psnr_db: float | None = float("inf")
                    max_diff_u8: int | None = 0
                elif baseline_output is not None and baseline_output.shape == stacked.shape:
                    psnr_db = _psnr_u8(stacked, baseline_output)
                    max_diff_u8 = int(
                        np.max(np.abs(stacked.astype(np.int16) - baseline_output.astype(np.int16)))
                    )
                else:
                    psnr_db = None
                    max_diff_u8 = None

                rec: dict[str, Any] = {
                    "variant": variant,
                    "status": "ok",
                    "device": str(device),
                    "device_name": device_name,
                    "gpu_arch": gpu_arch,
                    "torch_version": torch.__version__,
                    "backend": backend,
                    "weights": "random" if args.weights == "random" else "real",
                    "dtype": str(dtype).replace("torch.", ""),
                    "input_size": f"{in_w}x{in_h}",
                    "output_size": f"{last_out[0].shape[1]}x{last_out[0].shape[0]}",
                    "tile_size": f"{tile_dims[0]}x{tile_dims[1]}",
                    "num_tiles": num_tiles,
                    "frames": n_out,
                    "n_pad": padded_frame_count(n_out),
                    "runs": len(run_totals),
                    "total_s": round(med_total, 4),
                    "s_per_frame": round(med_total / n_out, 5),
                    "fps": round(n_out / med_total, 3),
                    "stage_s_per_frame": stage_spf,
                    "peak_allocated_gib": round(peak_alloc, 3),
                    "peak_reserved_gib": round(peak_reserved, 3),
                    "output_hash": _hash_frames(last_out),
                    "all_finite": all_finite,
                    "psnr_vs_baseline_db": (
                        "inf"
                        if psnr_db is not None and math.isinf(psnr_db)
                        else (round(psnr_db, 2) if psnr_db is not None else None)
                    ),
                    "max_abs_diff_u8": max_diff_u8,
                }
            except Exception as exc:  # noqa: BLE001
                err_text = f"{type(exc).__name__}: {exc}"
                err_l = str(exc).lower()
                is_unavail = variant in ("attn_sage_rdna4", "attn_triton") and (
                    "not installed" in err_l or "requires the optional" in err_l
                )
                rec = {
                    "variant": variant,
                    "status": "unavailable" if is_unavail else "error",
                    "device": str(device),
                    "device_name": device_name,
                    "gpu_arch": gpu_arch,
                    "error": err_text,
                }
                if args.fail_fast:
                    line = json.dumps(rec)
                    print(line, flush=True)
                    if out_handle is not None:
                        out_handle.write(line + "\n")
                        out_handle.flush()
                    raise
            finally:
                if prev_attn_env is None:
                    os.environ.pop("FLASHVSR_ATTENTION", None)
                else:
                    os.environ["FLASHVSR_ATTENTION"] = prev_attn_env
                reset_auto_backend_cache()
                if pipe is not None:
                    if pipe.TCDecoder is not None:
                        pipe.TCDecoder.set_rocm_cache_release(False)
                        pipe.TCDecoder.clean_mem()
                    if pipe.dit is not None:
                        pipe.dit.clear_cross_kv()
                        lq = getattr(pipe.dit, "LQ_proj_in", None)
                        if lq is not None:
                            lq.clear_cache()
                    del pipe
                gc.collect()
                if device.type == "cuda" and torch.cuda.is_available():
                    torch.cuda.empty_cache()

            line = json.dumps(rec)
            print(line, flush=True)
            if out_handle is not None:
                out_handle.write(line + "\n")
                out_handle.flush()
    finally:
        if out_handle is not None:
            out_handle.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
