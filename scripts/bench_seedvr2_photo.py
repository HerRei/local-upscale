"""Bench SeedVR2 Recover on single photos: time per 2 MP, peak memory, and tile seams.

  bench_seedvr2_photo.py --bundle DIR --device cuda:0 --out DIR --inputs a.jpg b.jpg
      [--model-id seedvr2_3b_q4] [--runs 3] [--scale 4] [--out-mp 2.0]
      [--tile-mp 0.6] [--overlap 128] [--sweep 0.5,1,2,4,8] [--no-seams]

Each input is reduced (area) so that scale x its size is about --out-mp megapixels: Recover
restores a small copy, as in phase A. Writes results.jsonl, the untiled and tiled PNGs and a
seam crop sheet per input into --out.
"""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image

from localsr.core import seedvr2_photo as sp
from localsr.video_models.seedvr2.engine import SeedVR2Engine


def small_copy(path: Path, out_pixels: float, scale: int) -> np.ndarray:
    img = Image.open(path).convert("RGB")
    lr_pixels = out_pixels / scale**2
    ratio = math.sqrt(lr_pixels / (img.width * img.height))
    w, h = (max(16, int(img.width * ratio) // 2 * 2), max(16, int(img.height * ratio) // 2 * 2))
    return np.asarray(img.resize((w, h), Image.Resampling.BOX))


def peak_gib() -> dict:
    if not torch.cuda.is_available():
        return {}
    return {
        "alloc_gib": round(torch.cuda.max_memory_allocated() / 2**30, 3),
        "reserved_gib": round(torch.cuda.max_memory_reserved() / 2**30, 3),
    }


def reset_peak() -> None:
    if torch.cuda.is_available():
        torch.cuda.synchronize()
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats()


def sync() -> None:
    if torch.cuda.is_available():
        torch.cuda.synchronize()
    elif torch.backends.mps.is_available():
        torch.mps.synchronize()


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return 99.0 if mse == 0 else 10 * math.log10(255.0**2 / mse)


def band_masks(shape, xs, ys, scale):
    """Masks of the overlap bands (where tiles blend) and their centre lines (output px)."""
    h, w = shape[:2]
    band = np.zeros((h, w), bool)
    cx, cy = [], []
    for (_a0, a1), (b0, _b1) in zip(xs, xs[1:], strict=False):
        band[:, b0 * scale : a1 * scale] = True
        cx.append((b0 + a1) * scale // 2)
    for (_a0, a1), (b0, _b1) in zip(ys, ys[1:], strict=False):
        band[b0 * scale : a1 * scale, :] = True
        cy.append((b0 + a1) * scale // 2)
    return band, cx, cy


def detail(img: np.ndarray) -> np.ndarray:
    g = img.astype(np.float32).mean(axis=2)
    lap = np.abs(4 * g[1:-1, 1:-1] - g[:-2, 1:-1] - g[2:, 1:-1] - g[1:-1, :-2] - g[1:-1, 2:])
    return np.pad(lap, 1)


def seam_metrics(whole, tiled, band, cx, cy, xs, ys, scale):
    edges_x = sorted(
        {e * scale for pair in xs[1:] for e in (pair[0],)} | {a1 * scale for _, a1 in xs[:-1]}
    )
    edges_y = sorted({pair[0] * scale for pair in ys[1:]} | {a1 * scale for _, a1 in ys[:-1]})
    d_whole, d_tiled = detail(whole), detail(tiled)
    out = {
        "psnr_tiled_vs_whole": round(psnr(tiled, whole), 2),
        "psnr_in_bands": round(psnr(tiled[band], whole[band]), 2) if band.any() else None,
        "psnr_outside_bands": round(psnr(tiled[~band], whole[~band]), 2),
        # < 1: the overlap blend averaged two different drawings and lost fine detail there.
        "detail_ratio_in_bands": round(
            float(d_tiled[band].mean() / max(d_whole[band].mean(), 1e-6)), 3
        )
        if band.any()
        else None,
        "detail_ratio_outside": round(
            float(d_tiled[~band].mean() / max(d_whole[~band].mean(), 1e-6)), 3
        ),
        # Step across tile edges and band centres vs the steps beside them (1 = no seam).
        "seam_score_tiled": round(
            max(
                sp.seam_score(tiled, edges_x + cx, axis=1),
                sp.seam_score(tiled, edges_y + cy, axis=0),
            ),
            3,
        ),
        "seam_score_whole_same_lines": round(
            max(
                sp.seam_score(whole, edges_x + cx, axis=1),
                sp.seam_score(whole, edges_y + cy, axis=0),
            ),
            3,
        ),
    }
    return out


def crop_sheet(whole, tiled, cx, cy, path: Path, size: int = 256) -> None:
    points = (
        [(x, y) for x in cx for y in cy]
        or [(x, whole.shape[0] // 2) for x in cx]
        or [(whole.shape[1] // 2, y) for y in cy]
    )
    rows = []
    for x, y in points[:4]:
        x0 = int(np.clip(x - size // 2, 0, whole.shape[1] - size))
        y0 = int(np.clip(y - size // 2, 0, whole.shape[0] - size))
        a = whole[y0 : y0 + size, x0 : x0 + size]
        b = tiled[y0 : y0 + size, x0 : x0 + size]
        diff = np.clip(np.abs(a.astype(np.int16) - b.astype(np.int16)) * 4, 0, 255).astype(np.uint8)
        rows.append(
            np.concatenate(
                [
                    a,
                    np.full((size, 8, 3), 255, np.uint8),
                    b,
                    np.full((size, 8, 3), 255, np.uint8),
                    diff,
                ],
                axis=1,
            )
        )
    if rows:
        Image.fromarray(np.concatenate(rows, axis=0)).save(path)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle", required=True)
    ap.add_argument("--model-id", default=sp.MODEL_ID)
    ap.add_argument("--device", default="cuda:0")
    ap.add_argument("--inputs", nargs="+", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--scale", type=int, default=4)
    ap.add_argument("--out-mp", type=float, default=2.0)
    ap.add_argument("--tile-mp", type=float, default=0.6)
    ap.add_argument("--overlap", type=int, default=sp.DEFAULT_OVERLAP)
    ap.add_argument("--sweep", default="")
    ap.add_argument("--no-seams", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    log = (out / "results.jsonl").open("a")

    def emit(rec):
        rec["model_id"] = a.model_id
        rec["device_name"] = (
            torch.cuda.get_device_name(0) if a.device.startswith("cuda") else a.device
        )
        print(json.dumps(rec), flush=True)
        log.write(json.dumps(rec) + "\n")
        log.flush()

    target = int(math.sqrt(a.out_mp * 1e6 * 4 / 3)) // 16 * 16
    t0 = time.perf_counter()
    engine = SeedVR2Engine(
        a.bundle,
        a.device,
        "bf16",
        model_id=a.model_id,
        output_size=(target, target * 3 // 4),
        total_frames=1,
    )
    emit(
        {
            "kind": "load",
            "load_s": round(time.perf_counter() - t0, 2),
            "plan": str(engine.memory_plan),
            "dit": engine.dit_model,
            **peak_gib(),
        }
    )

    for path in map(Path, a.inputs):
        lr = small_copy(path, a.out_mp * 1e6, a.scale)
        name = path.stem[:40]
        run = sp.engine_runner(engine, a.scale)
        times, whole = [], None
        for i in range(a.runs + 1):
            reset_peak()
            t = time.perf_counter()
            res = sp.recover(lr, a.scale, run, tile_pixels=10**9)
            sync()
            dt = time.perf_counter() - t
            mp = res.shape[0] * res.shape[1] / 1e6
            emit(
                {
                    "kind": "whole",
                    "input": name,
                    "warm": i > 0,
                    "lr": list(lr.shape[:2]),
                    "out": list(res.shape[:2]),
                    "out_mp": round(mp, 3),
                    "s": round(dt, 2),
                    "s_per_2mp": round(dt * 2 / mp, 2),
                    **peak_gib(),
                }
            )
            if i > 0:
                times.append(dt * 2 / mp)
            whole = res
        Image.fromarray(whole).save(out / f"{name}_whole.png")
        Image.fromarray(
            np.asarray(Image.fromarray(lr).resize(whole.shape[1::-1], Image.Resampling.BICUBIC))
        ).save(out / f"{name}_bicubic.png")
        emit(
            {
                "kind": "whole_summary",
                "input": name,
                "s_per_2mp_median": round(float(np.median(times)), 2),
                "s_per_2mp_all": [round(x, 2) for x in times],
            }
        )
        if a.no_seams:
            continue
        tile_pixels = int(a.tile_mp * 1e6)
        reset_peak()
        t = time.perf_counter()
        tiled = sp.recover(lr, a.scale, run, tile_pixels=tile_pixels, overlap=a.overlap)
        sync()
        dt = time.perf_counter() - t
        Image.fromarray(tiled).save(out / f"{name}_tiled.png")
        h, w = lr.shape[:2]
        align = max(2, 16 // a.scale)
        side = max(align, int(math.isqrt(tile_pixels) // a.scale))
        lap = max(align, -(-a.overlap // a.scale))
        xs, ys = sp._spans(w, side, lap, align), sp._spans(h, side, lap, align)
        band, cx, cy = band_masks(tiled.shape, xs, ys, a.scale)
        crop_sheet(whole, tiled, cx, cy, out / f"{name}_seams.png")
        emit(
            {
                "kind": "tiled",
                "input": name,
                "tiles": len(xs) * len(ys),
                "tile_mp": a.tile_mp,
                "overlap": a.overlap,
                "s": round(dt, 2),
                **peak_gib(),
                **seam_metrics(whole, tiled, band, cx, cy, xs, ys, a.scale),
            }
        )

    if a.sweep:
        lr_src = Path(a.inputs[0])
        for mp in [float(x) for x in a.sweep.split(",")]:
            lr = small_copy(lr_src, mp * 1e6, a.scale)
            reset_peak()
            t = time.perf_counter()
            try:
                res = sp.recover(lr, a.scale, sp.engine_runner(engine, a.scale), tile_pixels=10**9)
                sync()
                rec = {
                    "kind": "sweep",
                    "out": list(res.shape[:2]),
                    "out_mp": round(res.shape[0] * res.shape[1] / 1e6, 3),
                    "s": round(time.perf_counter() - t, 2),
                }
            except torch.OutOfMemoryError as exc:
                rec = {"kind": "sweep", "target_mp": mp, "oom": str(exc)[:160]}
            except RuntimeError as exc:
                rec = {"kind": "sweep", "target_mp": mp, "error": str(exc)[:200]}
            emit({**rec, **peak_gib()})
            if "oom" in rec or "error" in rec:
                break
    engine.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
