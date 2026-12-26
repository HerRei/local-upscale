"""Compare shipped MLX FP32 and opt-in Core ML FP32 on a real RIFE checkpoint."""

import argparse
import gc
import json
import os
import statistics
import sys
import tempfile
import time
from pathlib import Path

import numpy as np
import torch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from localsr.video_models.rife.engine import RifeSynthesizer  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--pairs", type=int, default=12)
    parser.add_argument("--long-pairs", type=int, default=400)
    parser.add_argument("--size", default="1280x720,1920x1080")
    args = parser.parse_args()
    print("torch", torch.__version__, flush=True)
    torch.set_num_threads(4)
    with tempfile.TemporaryDirectory(prefix="lsr-g363-rife-") as cache:
        os.environ["LOCALSR_COREML_CACHE"] = cache
        measure(args)


def measure(args):
    for size in args.size.split(","):
        w, h = map(int, size.split("x"))
        photo = np.asarray(
            Image.open("tests/fixtures/photo_check/arch_speyer_clean.jpg")
            .convert("RGB")
            .resize((w, h))
        )
        frames = [np.roll(photo, i * 5, axis=1) for i in range(args.pairs + 1)]
        synth = {}
        for name, flag in (("mlx", "0"), ("mlx-fp16", "0"), ("coreml", "1")):
            os.environ["LOCALSR_RIFE_MLX_FP16"] = "1" if name == "mlx-fp16" else "0"
            os.environ["LOCALSR_RIFE_COREML"] = flag
            synth[name] = RifeSynthesizer(args.checkpoint, "mps")
        for steps in ([0.5], [0.25, 0.5, 0.75]):
            times = {name: [] for name in synth}
            cold = {}
            max_error = {"coreml": 0, "mlx-fp16": 0}
            psnr = {"coreml": [], "mlx-fp16": []}
            for i in range(args.pairs):
                out = {}
                order = tuple(synth) if i % 2 == 0 else tuple(reversed(synth))
                for name in order:
                    os.environ["LOCALSR_RIFE_COREML"] = "1" if name == "coreml" else "0"
                    os.environ["LOCALSR_RIFE_MLX_FP16"] = "1" if name == "mlx-fp16" else "0"
                    start = time.perf_counter()
                    out[name] = synth[name].synthesize(frames[i], frames[i + 1], steps)
                    elapsed = time.perf_counter() - start
                    if name == "coreml":
                        assert synth[name]._coreml_runner is not None
                        assert synth[name]._coreml_runner._compiled
                    else:
                        assert synth[name]._mlx_model is not None
                    if i == 0:
                        cold[name] = elapsed
                    else:
                        times[name].append(elapsed / len(steps))
                for name in max_error:
                    for a, b in zip(out["mlx"], out[name], strict=True):
                        diff = a.astype(np.float32) - b
                        max_error[name] = max(max_error[name], int(np.max(np.abs(diff))))
                        mse = np.mean(diff**2)
                        psnr[name].append(float(10 * np.log10(255**2 / mse)) if mse else 999.0)
            rng = np.random.default_rng(381)
            ci = {}
            for name in max_error:
                ratios = np.array(times["mlx"]) / np.array(times[name])
                ci[name] = np.percentile(
                    np.median(rng.choice(ratios, (10000, len(ratios))), axis=1), [2.5, 97.5]
                ).tolist()
            print(
                json.dumps(
                    {
                        "size": size,
                        "steps": steps,
                        "cold_s": cold,
                        "medians_s": {
                            name: statistics.median(values) for name, values in times.items()
                        },
                        "paired_speedup_ci95": ci,
                        "min_psnr_db": {name: min(values) for name, values in psnr.items()},
                        "max_u8_error": max_error,
                        "times_s": times,
                    }
                ),
                flush=True,
            )
        os.environ["LOCALSR_RIFE_MLX_FP16"] = "0"
        synth.pop("mlx-fp16")._clear_pair_cache()
        if args.long_pairs:
            for name, flag in (("mlx", "0"), ("coreml", "auto")):
                os.environ["LOCALSR_RIFE_COREML"] = flag
                synth[name].configure_for_job(args.long_pairs)
                synth[name]._clear_pair_cache()
                start = time.perf_counter()
                for i in range(args.long_pairs):
                    k = i % args.pairs
                    synth[name].synthesize(frames[k], frames[k + 1], [0.5])
                    if i == 0:
                        first_s = time.perf_counter() - start
                        if name == "coreml":
                            assert synth[name]._coreml_runner is not None
                            assert synth[name]._coreml_runner._compiled, "auto selected fallback"
                            assert list(
                                Path(os.environ["LOCALSR_COREML_CACHE"]).glob("rife/*.mlmodelc")
                            )
                total = time.perf_counter() - start
                synth[name]._clear_pair_cache()
                print(
                    json.dumps(
                        {
                            "size": size,
                            "route": name,
                            "long_pairs": args.long_pairs,
                            "first_s": first_s,
                            "total_s_including_reload": total,
                        }
                    ),
                    flush=True,
                )
        del synth, frames
        gc.collect()
        import mlx.core as mx

        mx.clear_cache()
        torch.mps.empty_cache()


if __name__ == "__main__":
    main()
