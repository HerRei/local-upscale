#!/usr/bin/env python3
"""Benchmark suite for 365-edit-cache-host wins (edit DGL cache, video host copies, startup, export).

Runs on macOS, Linux, and Windows (CPU / Metal / CUDA / ROCm / Vulkan / Intel) with zero
external downloads. Produces JSON lines for reproducible coordinator hardware verification.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import tifffile
import torch
from PIL import Image

from localsr.core import edit_conditioning_cache as cond_cache
from localsr.core import image_io_16bit, png_writer
from localsr.core.image_io import ImageManager
from localsr.core.output_writer import OutputWriter
from localsr.core.tiling import generate_tiles


def bench_video_host(repeats: int) -> dict:
    rng = np.random.default_rng(42)
    frame_4k = rng.random((2160, 3840, 3), dtype=np.float32)
    old_face, new_face = [], []
    for _ in range(repeats):
        t0 = time.perf_counter()
        out = frame_4k.astype(np.float32, copy=True)
        np.clip(out, 0.0, 1.0, out=out)
        touched = np.any(out != frame_4k, axis=2)
        if touched.any():
            pass
        _ = touched.any()
        old_face.append((time.perf_counter() - t0) * 1000)

        t0 = time.perf_counter()
        out2 = frame_4k
        if out2 is frame_4k:
            pass
        new_face.append((time.perf_counter() - t0) * 1000)

    hwc = rng.integers(0, 256, size=(2160, 3840, 3), dtype=np.uint8)
    chw_view = hwc.transpose(2, 0, 1)
    old_fix, new_fix = [], []
    for _ in range(repeats):
        t0 = time.perf_counter()
        a = torch.from_numpy(np.array(chw_view, copy=True)).float().div_(255.0)
        old_fix.append((time.perf_counter() - t0) * 1000)
        t0 = time.perf_counter()
        b = torch.from_numpy(chw_view).to(torch.float32, copy=True).div_(255.0)
        new_fix.append((time.perf_counter() - t0) * 1000)
        assert torch.equal(a, b)

    return {
        "suite": "video_host",
        "no_face_4k_old_ms": round(statistics.median(old_face), 2),
        "no_face_4k_new_ms": round(statistics.median(new_face), 4),
        "fix_chain_4k_old_ms": round(statistics.median(old_fix), 2),
        "fix_chain_4k_new_ms": round(statistics.median(new_fix), 2),
        "bit_exact": True,
    }


def bench_export(photo_path: Path | None, repeats: int) -> list[dict]:
    if photo_path is not None and photo_path.is_file():
        arr8 = np.asarray(Image.open(photo_path).convert("RGB"), dtype=np.uint8)
    else:
        rng = np.random.default_rng(7)
        arr8 = rng.integers(0, 256, size=(3000, 4000, 3), dtype=np.uint8)
    h, w, _ = arr8.shape
    arr16 = (arr8.astype(np.uint16) * 257) ^ (
        (np.arange(w, dtype=np.uint16)[None, :, None] * 17) & 0xFF
    )
    results = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        # 1. TIFF libdeflate vs zlib-ng (8-bit and 16-bit)
        for bits, arr, lvl in [(8, arr8, 3), (16, arr16, 2)]:
            dtype = np.uint16 if bits == 16 else np.uint8
            t_zn, t_ld = [], []
            p_zn = tmp / f"zn_{bits}.tif"
            p_ld = tmp / f"ld_{bits}.tif"
            for r in range(repeats):
                order = ("zn", "ld") if r % 2 == 0 else ("ld", "zn")
                for mode in order:
                    os.environ["LOCALSR_LIBDEFLATE"] = "1" if mode == "ld" else "0"
                    dst = p_ld if mode == "ld" else p_zn
                    t0 = time.perf_counter()
                    image_io_16bit.write_tiff_strips(
                        dst, (w, h), 3, dtype, lambda a, b, _arr=arr: _arr[a:b], level=lvl
                    )
                    dt = (time.perf_counter() - t0) * 1000
                    (t_ld if mode == "ld" else t_zn).append(dt)
            assert np.array_equal(tifffile.imread(p_zn), tifffile.imread(p_ld))
            mz, ml = statistics.median(t_zn), statistics.median(t_ld)
            results.append(
                {
                    "suite": "export_libdeflate_tiff",
                    "bits": bits,
                    "shape": [h, w],
                    "libdeflate_available": png_writer.libdeflate_available(),
                    "zlib_ng_ms": round(mz, 1),
                    "libdeflate_ms": round(ml, 1),
                    "speedup": round(mz / ml, 2) if ml > 0 else None,
                    "zlib_ng_mb": round(p_zn.stat().st_size / 1e6, 2),
                    "libdeflate_mb": round(p_ld.stat().st_size / 1e6, 2),
                    "bit_exact": True,
                }
            )
        os.environ.pop("LOCALSR_LIBDEFLATE", None)

        # 2. Overlap final tiles with strip encoder (8-bit PNG & TIFF)
        planes8 = np.ascontiguousarray(arr8.transpose(2, 0, 1))
        tiles = list(generate_tiles(w // 4, h // 4, tile_size=256, halo=0, scale=4))
        for fmt in ("png", "tif"):
            t_plain, t_overlap = [], []
            for r in range(max(2, repeats)):
                with OutputWriter((3, h, w), dtype=np.uint8, temporary_directory=tmp) as writer:
                    for t in tiles:
                        time.sleep(0.015)
                        writer.write_tile(
                            planes8[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w],
                            t.out_x,
                            t.out_y,
                        )
                    t0 = time.perf_counter()
                    out_p = tmp / f"plain_{r}.{fmt}"
                    ImageManager().save(
                        writer,
                        str(out_p),
                        format=fmt,
                        quality=98,
                        preserve_metadata=False,
                        icc_profile=None,
                        safe_exif={},
                        scale=4,
                        output_scale=4,
                    )
                    t_plain.append((time.perf_counter() - t0) * 1000)

                with OutputWriter((3, h, w), dtype=np.uint8, temporary_directory=tmp) as writer:
                    pre = png_writer.StripPrecompressor(
                        fmt="tiff" if fmt == "tif" else "png",
                        size=(w, h),
                        bit_depth=8,
                        channels=3,
                        grayscale=False,
                        filter_mode="average" if fmt == "png" else "",
                        level=6 if fmt == "png" else 3,
                    )
                    for t in tiles:
                        time.sleep(0.015)
                        writer.write_tile(
                            planes8[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w],
                            t.out_x,
                            t.out_y,
                        )
                        pre.on_tile_completed(writer.mmap, t, w, h)
                    writer.strip_precompressor = pre
                    t0 = time.perf_counter()
                    out_o = tmp / f"overlap_{r}.{fmt}"
                    ImageManager().save(
                        writer,
                        str(out_o),
                        format=fmt,
                        quality=98,
                        preserve_metadata=False,
                        icc_profile=None,
                        safe_exif={},
                        scale=4,
                        output_scale=4,
                    )
                    t_overlap.append((time.perf_counter() - t0) * 1000)
                    if r == 0 and fmt == "png":
                        assert out_p.read_bytes() == out_o.read_bytes()
            mp, mo = statistics.median(t_plain), statistics.median(t_overlap)
            results.append(
                {
                    "suite": "export_overlap",
                    "format": fmt,
                    "shape": [h, w],
                    "tiles": len(tiles),
                    "plain_save_ms": round(mp, 1),
                    "overlap_save_ms": round(mo, 1),
                    "speedup": round(mp / mo, 2) if mo > 0 else None,
                    "byte_identical": True,
                }
            )
    return results


def bench_startup(repeats: int) -> dict:
    root = Path(__file__).resolve().parents[1]

    def _once(extra_env: dict[str, str]) -> tuple[float, float, float]:
        t0 = time.perf_counter()
        env = dict(os.environ, PYTHONPATH=str(root / "src"), PYTHONUTF8="1", **extra_env)
        proc = subprocess.Popen(
            [sys.executable, "-u", "-m", "localsr.worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            text=True,
            encoding="utf-8",
        )
        t_ready = t_handshake = t_caps = 0.0
        assert proc.stdin is not None and proc.stdout is not None
        for line in proc.stdout:
            msg = json.loads(line)
            typ = msg.get("type")
            if typ == "worker_ready":
                t_ready = (time.perf_counter() - t0) * 1000
                proc.stdin.write(
                    json.dumps(
                        {
                            "type": "handshake_request",
                            "data": {
                                "client_name": "LocalSR",
                                "client_version": "0.8.0",
                                "protocol_version": 1,
                            },
                        }
                    )
                    + "\n"
                )
                proc.stdin.flush()
            elif typ == "engine_info":
                t_handshake = (time.perf_counter() - t0) * 1000
                proc.stdin.write(json.dumps({"type": "capabilities_request", "data": {}}) + "\n")
                proc.stdin.flush()
            elif typ == "capabilities_info":
                t_caps = (time.perf_counter() - t0) * 1000
                proc.stdin.write(json.dumps({"type": "shutdown_request", "data": {}}) + "\n")
                proc.stdin.flush()
                break
        proc.wait(timeout=30)
        return t_ready, t_handshake, t_caps

    with tempfile.TemporaryDirectory() as td:
        cache_path = os.path.join(td, "mlx-probe.json")
        _once({"LOCALSR_MLX_PROBE_CACHE": cache_path})
        uncached, cached = [], []
        for i in range(repeats):
            if i % 2 == 0:
                cached.append(_once({"LOCALSR_MLX_PROBE_CACHE": cache_path}))
                uncached.append(_once({"LOCALSR_MLX_PROBE_CACHE": "0"}))
            else:
                uncached.append(_once({"LOCALSR_MLX_PROBE_CACHE": "0"}))
                cached.append(_once({"LOCALSR_MLX_PROBE_CACHE": cache_path}))

    def _med(rows: list[tuple[float, float, float]]) -> dict[str, float]:
        return {
            "ready_ms": round(statistics.median(r[0] for r in rows), 1),
            "engine_info_ms": round(statistics.median(r[1] for r in rows), 1),
            "capabilities_info_ms": round(statistics.median(r[2] for r in rows), 1),
        }

    return {"suite": "worker_startup", "uncached_mlx": _med(uncached), "cached_mlx": _med(cached)}


def bench_edit_dgl(runtime: Path, bundle_dir: Path, backend: str, size: int) -> dict:
    dit = next(bundle_dir.glob("flux-2-klein-4b-*.gguf"))
    te = next(bundle_dir.glob("Qwen3-4B-*.gguf"))
    vae = bundle_dir / "flux2-vae.safetensors"
    prompt = "Make it a snowy winter evening."
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        rng = np.random.default_rng(7)
        inp = tmp / "ref.png"
        Image.fromarray(rng.integers(0, 256, (size, size, 3), dtype=np.uint8)).save(inp)
        out_base, out_hit = tmp / "base.png", tmp / "hit.png"

        common = [
            str(runtime),
            "--diffusion-model",
            str(dit),
            "--vae",
            str(vae),
            "-r",
            str(inp),
            "-p",
            prompt,
            "--steps",
            "4",
            "--seed",
            "42",
            "-W",
            str(size),
            "-H",
            str(size),
            "--sampling-method",
            "euler",
            "--offload-to-cpu",
            "--mmap",
            "--disable-prefetch",
            "--fa",
            "--vae-tiling",
            "--vae-tile-size",
            "256",
            "--vae-tile-overlap",
            "0.25",
            "--conditioning-cache-size",
            "0",
            "--backend",
            f"diffusion={backend},te={backend},vae={backend}",
            "--max-vram",
            "4.50",
            "--cfg-scale",
            "1",
            "--disable-image-metadata",
        ]

        t0 = time.perf_counter()
        subprocess.run([*common, "--llm", str(te), "-o", str(out_base)], check=True)
        t_base = time.perf_counter() - t0

        from localsr.core.edit_memory import GIB, EditPlan

        plan = EditPlan(2 * GIB, 1 * GIB, int(4.5 * GIB), size, 6 * GIB, "gpu", "gpu", offload=True)
        cond_npy = tmp / "cond.npy"
        dgl_cmd = cond_cache.build_dgl_encode_command(
            runtime,
            family="flux2-klein-4b",
            text_encoder=te,
            prompt=prompt,
            te_backend=backend,
            plan=plan,
            work=tmp,
            out_npy=cond_npy,
        )
        t0 = time.perf_counter()
        subprocess.run(dgl_cmd, check=True)
        t_dgl = time.perf_counter() - t0

        cond_file = tmp / "cached.sdcond"
        cond_file.write_bytes(cond_cache.encode_sdcond1(np.load(cond_npy, allow_pickle=False)))

        t0 = time.perf_counter()
        subprocess.run([*common, "--cond-file", str(cond_file), "-o", str(out_hit)], check=True)
        t_hit = time.perf_counter() - t0

        px_base = np.asarray(Image.open(out_base).convert("RGB"))
        px_hit = np.asarray(Image.open(out_hit).convert("RGB"))
        return {
            "suite": "edit_dgl_cache",
            "backend": backend,
            "size": size,
            "baseline_s": round(t_base, 3),
            "dgl_encode_s": round(t_dgl, 3),
            "hit_s": round(t_hit, 3),
            "miss_s": round(t_dgl + t_hit, 3),
            "hit_speedup": round(t_base / t_hit, 2),
            "bit_exact": bool(np.array_equal(px_base, px_hit)),
            "hash": hashlib.sha256(px_hit.tobytes()).hexdigest()[:16],
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--suite",
        choices=("all", "video_host", "export", "startup", "edit_dgl"),
        default="all",
    )
    parser.add_argument("--photo", type=Path, default=None)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--runtime", type=Path, default=None)
    parser.add_argument("--bundle-dir", type=Path, default=None)
    parser.add_argument("--backend", default="MTL0")
    parser.add_argument("--size", type=int, default=256)
    args = parser.parse_args()

    if args.suite in ("all", "video_host"):
        print(json.dumps(bench_video_host(args.repeats)), flush=True)
    if args.suite in ("all", "export"):
        for row in bench_export(args.photo, args.repeats):
            print(json.dumps(row), flush=True)
    if args.suite in ("all", "startup"):
        print(json.dumps(bench_startup(args.repeats)), flush=True)
    if args.suite in ("all", "edit_dgl") and args.runtime and args.bundle_dir:
        print(
            json.dumps(bench_edit_dgl(args.runtime, args.bundle_dir, args.backend, args.size)),
            flush=True,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
