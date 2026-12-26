"""Real-weight Mac route A/B. Reuse application loaders, keep outputs in memory."""

import argparse
import gc
import hashlib
import json
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

import numpy as np
import torch
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))


def photo(width, height):
    return np.asarray(
        Image.open("tests/fixtures/photo_check/arch_speyer_clean.jpg")
        .convert("RGB")
        .resize((width, height))
    ).copy()


def quality(a, b):
    worst = 0
    lowest = 999.0
    for aa, bb in zip(a, b, strict=True):
        # Chunk each frame to keep the comparison footprint small.
        squares, count = 0.0, 0
        for x, y in zip(
            np.array_split(aa, min(16, aa.shape[0])),
            np.array_split(bb, min(16, bb.shape[0])),
            strict=True,
        ):
            diff = x.astype(np.float32) - y
            worst = max(worst, float(np.max(np.abs(diff))))
            squares += float(np.sum(diff**2, dtype=np.float64))
            count += diff.size
        if squares:
            lowest = min(lowest, float(10 * np.log10(255**2 * count / squares)))
    return lowest, worst


def summarize(base, candidate, qualities):
    ratios = np.asarray(base) / candidate
    rng = np.random.default_rng(363)
    ci = np.percentile(np.median(rng.choice(ratios, (10000, len(ratios))), axis=1), [2.5, 97.5])
    print(
        json.dumps(
            {
                "baseline_s": base,
                "candidate_s": candidate,
                "median_s": [statistics.median(base), statistics.median(candidate)],
                "speedup_ci95": ci.tolist(),
                "min_psnr_db": min(x[0] for x in qualities),
                "max_u8_error": max(x[1] for x in qualities),
            }
        ),
        flush=True,
    )


def cnn(args):
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    adapter = ModelAdapter()
    info = adapter.inspect(str(args.weights))
    print("architecture", info.architecture, flush=True)
    width, height = args.size
    frames = [
        torch.from_numpy(np.roll(photo(width, height), i * 4, axis=1).copy())
        .permute(2, 0, 1)
        .float()
        .div_(255)
        for i in range(args.repeats + 1)
    ]
    flag = {
        "compact": "LOCALSR_COREML_COMPACT",
        "pulse-cpu": "LOCALSR_CPU_PULSE_WHOLE",
        "pulse-ane": "LOCALSR_COREML_PULSE_WHOLE",
        "coreml-fp16-io": "LOCALSR_COREML_FP16_IO",
    }[args.variant]
    candidate_setting = "auto" if args.auto else "1"
    with (
        tempfile.TemporaryDirectory(prefix="lsr-g363-coreml-") as cache,
        patch.dict(os.environ, {"LOCALSR_COREML_CACHE": cache}),
    ):
        engines = {}
        for route in ("base", "candidate"):
            engine = InferenceEngine(ModelAdapter())
            engine.neural_engine_enabled = args.variant in ("pulse-ane", "coreml-fp16-io") or (
                args.variant == "compact" and route == "candidate"
            )
            with patch.dict(os.environ, {flag: candidate_setting if route == "candidate" else "0"}):
                engine.load_model(str(args.weights), args.device, "fp32", info, safe_memory=False)
            engines[route] = engine
        times = {"base": [], "candidate": []}
        qualities = []
        for i, frame in enumerate(frames):
            outputs = {}
            order = ("base", "candidate") if i % 2 == 0 else ("candidate", "base")
            for route in order:
                whole = args.variant in ("pulse-ane", "pulse-cpu") and route == "candidate"
                tile_counts = []
                start = time.perf_counter()
                with patch.dict(
                    os.environ, {flag: candidate_setting if route == "candidate" else "0"}
                ):
                    outputs[route] = engines[route].process_frame(
                        frame,
                        info,
                        256,
                        32,
                        threading.Event(),
                        lambda done, total, size, counts=tile_counts: counts.append(total),
                        safe_memory=False,
                        whole_frame=whole,
                        expected_video_frames=args.expected_frames,
                    )
                elapsed = time.perf_counter() - start
                active = engines[route].active_model
                coreml = getattr(active, "checked_tile_runner", lambda: None)()
                print(
                    route,
                    i,
                    elapsed,
                    "tiles",
                    tile_counts[-1],
                    "unit",
                    getattr(coreml, "unit", None),
                    "shape",
                    getattr(active, "fixed_input_shape", None),
                    "io",
                    getattr(getattr(coreml, "input", None), "dtype", None),
                    flush=True,
                )
                if i:
                    times[route].append(elapsed)
            qualities.append(quality([outputs["base"]], [outputs["candidate"]]))
        summarize(times["base"], times["candidate"], qualities)
        for engine in engines.values():
            engine.release_all()


def flash(args):
    # Each dtype gets a fresh process so MLX's allocator and compiled kernels
    # from the first variant cannot force the second into a different memory plan.
    if args.flash_dtype is None:
        with tempfile.TemporaryDirectory(prefix="lsr-g363-flash-") as scratch:
            rows = {}
            outputs = {}
            for dtype in ("bfloat16", "float16"):
                output = Path(scratch) / dtype
                subprocess.run(
                    [
                        sys.executable,
                        __file__,
                        "flash",
                        str(args.weights),
                        "--size",
                        *map(str, args.size),
                        "--frames",
                        str(args.frames),
                        "--repeats",
                        str(args.repeats),
                        "--flash-dtype",
                        dtype,
                        "--flash-output",
                        str(output),
                        "--flash-plan",
                        args.flash_plan,
                    ],
                    check=True,
                )
                rows[dtype] = json.loads(output.with_suffix(".json").read_text())
                outputs[dtype] = np.load(output.with_suffix(".npy"))
            assert rows["bfloat16"]["quantization_bits"] == rows["float16"]["quantization_bits"], (
                rows
            )
            summarize(
                rows["bfloat16"]["times"],
                rows["float16"]["times"],
                [
                    quality(a, b)
                    for a, b in zip(outputs["bfloat16"], outputs["float16"], strict=True)
                ],
            )
        return

    import mlx.core as mx

    from localsr.video_models.flashvsr import engine as flash_engine

    width, height = args.size
    image = photo(width, height)
    frames = [np.roll(image, i * 2, axis=1) for i in range(args.frames)]
    saturated = image.copy()
    saturated[:, : width // 4] = (255, 0, 0)
    saturated[:, width // 4 : width // 2] = (0, 255, 255)
    stress = [np.roll(saturated, i * 2, axis=1) for i in range(args.frames)]
    dtype = args.flash_dtype
    os.environ["LOCALSR_FLASHVSR_MLX_DTYPE"] = dtype
    snapshot = flash_engine.mac_memory_snapshot

    def compact_snapshot():
        available, working_set = snapshot()
        return min(available, 6 * 1024**3), working_set

    if args.flash_plan == "compact":
        with patch.object(flash_engine, "mac_memory_snapshot", compact_snapshot):
            engine = flash_engine.FlashVSREngine(str(args.weights), "mps")
    else:
        engine = flash_engine.FlashVSREngine(str(args.weights), "mps")
    print(dtype, engine._mac_plan, flush=True)
    if args.flash_plan == "dense":
        assert engine._mac_plan.quantization_bits is None, "Dense plan requires more free memory"
    if args.flash_plan == "compact":
        assert engine._mac_plan.quantization_bits == 4
    assert args.frames <= engine._mac_plan.max_temporal_window
    runs, out = [], []
    for i in range(args.repeats + 1):
        start = time.perf_counter()
        result = engine.process_frames(frames if i % 2 == 0 else stress)
        elapsed = time.perf_counter() - start
        print(dtype, i, elapsed, flush=True)
        if i:
            runs.append(elapsed)
            out.append(result)
    args.flash_output.with_suffix(".json").write_text(
        json.dumps({"times": runs, "quantization_bits": engine._mac_plan.quantization_bits})
    )
    np.save(args.flash_output.with_suffix(".npy"), np.asarray(out))
    engine.release()
    gc.collect()
    mx.clear_cache()


@torch.inference_mode()
def seed_group(args):
    from bench_kernel_lab_perf import run_seedvr2vae, setup_seedvr2vae

    device = torch.device(args.device)
    dtype = torch.bfloat16
    setup = argparse.Namespace(weights=str(args.weights), frames=args.frames, size=args.size[1])
    vae, _ = setup_seedvr2vae(setup, device, dtype)
    image = photo(*args.size)
    video = (
        torch.from_numpy(np.stack([np.roll(image, i * 2, axis=1) for i in range(args.frames)]))
        .permute(3, 0, 1, 2)[None]
        .to(device, dtype)
        .div_(127.5)
        .sub_(1)
    )
    times = [[], []]
    qualities = []
    for sample in range(args.repeats + 1):
        outputs = {}
        for flag in (0, 1) if sample % 2 == 0 else (1, 0):
            with patch.dict(os.environ, {"LOCALSR_ENABLE_SEEDVR2_METAL_GROUP": str(flag)}):
                start = time.perf_counter()
                stages = {}
                output = run_seedvr2vae(vae, video, device, stages)
                elapsed = time.perf_counter() - start
                assert output.isfinite().all()
                outputs[flag] = output.float().cpu().add(1).mul(127.5).round().byte().numpy()
                print(flag, sample, elapsed, stages, flush=True)
                if sample:
                    times[flag].append(elapsed)
        qualities.append(
            quality(outputs[0][0].transpose(1, 0, 2, 3), outputs[1][0].transpose(1, 0, 2, 3))
        )
    summarize(*times, qualities)


def real_gguf_samples(path):
    import gguf

    reader = gguf.GGUFReader(str(path))
    samples = {}
    counts = {}
    for tensor in reader.tensors:
        if tensor.tensor_type.name in ("F32", "F16"):
            continue
        key = (tensor.tensor_type.name, tuple(int(v) for v in tensor.shape))
        samples.setdefault(key, tensor)
        counts[key] = counts.get(key, 0) + 1
    return reader, [
        ({"type": key[0], "shape": key[1], "count": counts[key], "name": tensor.name}, tensor.data)
        for key, tensor in samples.items()
    ]


def save_gguf_samples(args):
    _, samples = real_gguf_samples(args.weights)
    with args.weights.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    metadata = {"sha256": digest, "tensors": [entry for entry, _ in samples]}
    arrays = {f"tensor_{i}": raw for i, (_, raw) in enumerate(samples)}
    np.savez(args.sample_output, metadata=json.dumps(metadata), **arrays)
    print(metadata, flush=True)


@torch.inference_mode()
def gguf_dequant(args):
    import gguf

    from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant as gd

    device = torch.device(args.device)
    if args.weights.suffix == ".npz":
        with np.load(args.weights, allow_pickle=False) as sample_file:
            info = json.loads(str(sample_file["metadata"]))
            print("source checkpoint", info["sha256"], flush=True)
            samples = [
                (entry, sample_file[f"tensor_{i}"]) for i, entry in enumerate(info["tensors"])
            ]
    else:
        reader, samples = real_gguf_samples(args.weights)
    times = [[0.0] * args.repeats for _ in range(2)]
    for entry, data in samples:
        qtype = gguf.GGMLQuantizationType[entry["type"]]
        if qtype not in gd.dequantize_functions:
            raise ValueError(f"Unsupported quantization type {qtype}")
        shape = entry["shape"]
        raw = torch.from_numpy(data.copy()).to(device)
        for sample in range(args.repeats + 1):
            out = {}
            for flag in (0, 1) if sample % 2 == 0 else (1, 0):
                with patch.object(gd, "FAST_GGUF_DEQUANT", bool(flag)):
                    start = time.perf_counter()
                    out[flag] = gd.dequantize(
                        raw, qtype, tuple(reversed(shape)), dtype=torch.float16
                    )
                    if device.type == "mps":
                        torch.mps.synchronize()
                    elif device.type == "cuda":
                        torch.cuda.synchronize(device)
                    elapsed = time.perf_counter() - start
                    if sample:
                        times[flag][sample - 1] += elapsed * entry["count"]
            assert torch.equal(out[0], out[1]), (qtype, shape)
        del raw, out
        print(qtype, shape, "bit-identical", "tensor count", entry["count"], flush=True)
    assert samples
    summarize(*times, [(999.0, 0)])


def gguf_e2e(args):
    from localsr.video_models.seedvr2.engine import SeedVR2Engine
    from localsr.video_models.seedvr2.vendor.optimization import gguf_dequant as gd

    width, height = args.size
    image = photo(width, height)
    frames = [np.roll(image, i * 2, axis=1) for i in range(args.frames)]
    resolution = height * 2
    times = [[], []]
    qualities = []
    calls = [0]
    dequantize = gd.dequantize

    def counted(*args, **kwargs):
        calls[0] += 1
        return dequantize(*args, **kwargs)

    # Only Torch DiT invokes the dequantizer. The rest of the release plan stays intact.
    with patch.dict(os.environ, {"LSR_SEEDVR2_MLX": "0"}):
        engine = SeedVR2Engine(
            str(args.weights),
            args.device,
            "fp16",
            model_id="seedvr2_3b_q4",
            output_size=(width * 2, resolution),
            total_frames=args.frames,
        )
        try:
            for sample in range(args.repeats + 1):
                outputs = {}
                for flag in (0, 1) if sample % 2 == 0 else (1, 0):
                    calls[0] = 0
                    with (
                        patch.object(gd, "FAST_GGUF_DEQUANT", bool(flag)),
                        patch.object(gd, "dequantize", counted),
                    ):
                        start = time.perf_counter()
                        outputs[flag] = engine.process_frames(
                            frames, resolution=resolution, batch_size=args.frames
                        )
                        elapsed = time.perf_counter() - start
                    print(
                        flag, sample, elapsed, "mlx dit", engine.ctx.get("use_mlx_dit"), flush=True
                    )
                    assert not engine.ctx.get("use_mlx_dit")
                    print("dequant calls", calls[0], flush=True)
                    assert calls[0] > 0, "No real GGUF dequantization ran"
                    if sample:
                        times[flag].append(elapsed)
                qualities.append(quality(outputs[0], outputs[1]))
            summarize(*times, qualities)
        finally:
            engine.close()


@torch.inference_mode()
def vosr(args):
    import mlx.core as mx

    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
    from localsr.image_models.vosr.engine import load_bundle

    paths = {f.role: args.weights / f.filename for f in PHOTO_CATALOG_BY_ID["vosr_2"].files}
    image = torch.from_numpy(photo(*args.size)).permute(2, 0, 1).float().div_(255)
    stress = image.clone()
    stress[:, : stress.shape[1] // 3] = 1
    times, outputs = {}, {}
    for dtype in ("bf16", "fp16"):
        with patch.dict(os.environ, {"LOCALSR_VOSR_MLX_DTYPE": dtype, "LOCALSR_VOSR_MLX": "1"}):
            pipe = load_bundle(
                paths,
                torch.device("mps"),
                torch.bfloat16,
                vae_tile=512,
                offload=False,
                math_sdpa=False,
            )
            assert pipe._mlx is not None
            runs, out = [], []
            for sample in range(args.repeats + 1):
                start = time.perf_counter()
                pixels = pipe.run(image if sample % 2 == 0 else stress, 2)[0]
                elapsed = time.perf_counter() - start
                assert pixels.isfinite().all()
                print(dtype, sample, elapsed, flush=True)
                if sample:
                    runs.append(elapsed)
                    out.append(pixels.mul(255).round().byte().numpy())
            times[dtype], outputs[dtype] = runs, out
            del pipe
            gc.collect()
            mx.clear_cache()
            torch.mps.empty_cache()
    summarize(
        times["bf16"],
        times["fp16"],
        [quality([a], [b]) for a, b in zip(outputs["bf16"], outputs["fp16"], strict=True)],
    )


@torch.inference_mode()
def kvae(args):
    from localsr.video_models.kandinsky_vsr import pipeline as kp

    dispatch = kp._kvae_rms_dispatch
    fused_calls = [0, 0]

    def counted(*args, **kwargs):
        result = dispatch(*args, **kwargs)
        fused_calls[result is None] += 1
        return result

    with patch.object(kp, "_kvae_rms_dispatch", counted):
        measure_kvae(args, kp)
    print("KVAE fused calls / fallback calls", fused_calls, flush=True)


def measure_kvae(args, kp):

    device = torch.device(args.device)
    dtype = torch.bfloat16
    image = photo(*args.size)
    video = (
        torch.from_numpy(np.stack([np.roll(image, i * 2, axis=1) for i in range(args.frames)]))
        .permute(3, 0, 1, 2)[None]
        .float()
        .div_(127.5)
        .sub_(1)
    )
    times = [[], []]
    latent = {}

    def load_part(part, destination):
        if not args.stage_host_copy:
            return kp.load_vae(args.weights, destination, dtype, parts=(part,))
        # For checkpoints on a remote mount, copy into ordinary host storage before
        # handing pointers to Metal. Model preparation is outside the timed stages.
        print("Staging", part, "in host memory", flush=True)
        staged = kp.load_vae(args.weights, torch.device("cpu"), dtype, parts=(part,))
        module = getattr(staged, part)
        for parameter in module.parameters():
            parameter.data = parameter.detach().clone()
        for buffer in module.buffers():
            buffer.data = buffer.detach().clone()
        module.to(destination)
        print("Prepared", part, flush=True)
        return staged

    metadata = {
        "variant": args.variant,
        "size": list(args.size),
        "frames": args.frames,
        "device": args.device,
        "repeats": args.repeats,
    }
    if args.kvae_phase == "decode":
        with np.load(args.kvae_state, allow_pickle=False) as saved:
            assert json.loads(str(saved["metadata"])) == metadata
            times = saved["times"].tolist()
            latent = {flag: torch.from_numpy(saved[f"latent{flag}"]) for flag in (0, 1)}
    else:
        vae = load_part("encoder", device)

        def torch_encode(flag, vae=vae):
            with (
                patch.dict(os.environ, {"LOCALSR_ENABLE_FUSED_KVAE_NORMS": str(flag)}),
                kp.fused_kvae_norms(vae.encoder, device),
                kp.conv3d_by_taps(vae.encoder, device),
            ):
                return kp.encode_latents(vae, video.to(device), 4).float().cpu()

        def record_encode(flag, sample, encode):
            start = time.perf_counter()
            latent[flag] = encode()
            elapsed = time.perf_counter() - start
            assert latent[flag].isfinite().all()
            print(flag, sample, elapsed, flush=True)
            if sample:
                times[flag].append(elapsed)

        for sample in range(args.repeats + 1):
            order = (
                ((0, 1) if sample % 2 == 0 else (1, 0)) if args.variant == "kvae-norms" else (0,)
            )
            for flag in order:
                record_encode(flag, sample, lambda value=flag, fn=torch_encode: fn(value))
        del vae, torch_encode
        gc.collect()
        if device.type == "mps":
            torch.mps.empty_cache()
        elif device.type == "cuda":
            torch.cuda.empty_cache()

        if args.variant == "kvae-mlx":
            import mlx.core as mx

            from localsr.video_models.kandinsky_vsr.mlx_kvae import (
                MLXKVAEEncoder,
                load_mlx_kvae_encoder,
            )

            cache_limit = mx.set_cache_limit(256 * 2**20)
            if cache_limit < 256 * 2**20:
                mx.set_cache_limit(cache_limit)
            if args.stage_host_copy:
                host = load_part("encoder", torch.device("cpu"))
                encoder = MLXKVAEEncoder.from_torch(host, mx.bfloat16)
                del host
                gc.collect()
            else:
                encoder = load_mlx_kvae_encoder(args.weights, mx.bfloat16)

            def mlx_encode():
                out = encoder.encode_video(mx.array(video.numpy()), 4).astype(mx.float32)
                mx.eval(out)
                result = torch.from_numpy(np.array(out))
                mx.clear_cache()
                return result

            with mx.stream(mx.gpu):
                for sample in range(args.repeats + 1):
                    record_encode(1, sample, mlx_encode)
            del encoder, mlx_encode
            gc.collect()
            mx.clear_cache()
            mx.set_cache_limit(cache_limit)
            torch.mps.empty_cache()
        if args.kvae_phase == "encode":
            np.savez(
                args.kvae_state,
                metadata=json.dumps(metadata),
                times=np.array(times),
                latent0=latent[0].numpy(),
                latent1=latent[1].numpy(),
            )
            print(
                "Encoder times",
                times,
                "max latent difference",
                float((latent[0] - latent[1]).abs().max()),
                flush=True,
            )
            return
    decoder = load_part("decoder", device)
    out = {}
    decode_times = [[], []]
    for sample in range(args.repeats + 1 if args.variant == "kvae-norms" else 1):
        for flag in (0, 1) if sample % 2 == 0 else (1, 0):
            start = time.perf_counter()
            with patch.dict(
                os.environ,
                {
                    "LOCALSR_ENABLE_FUSED_KVAE_NORMS": str(
                        flag if args.variant == "kvae-norms" else 0
                    )
                },
            ):
                with (
                    kp.lean_decoder(decoder.decoder),
                    kp.fused_kvae_norms(decoder.decoder, device),
                    kp.conv3d_by_taps(decoder.decoder, device),
                ):
                    decoded = kp.decode_latents(decoder, latent[flag].to(device, dtype), 4)
            elapsed = time.perf_counter() - start
            assert decoded.isfinite().all()
            out[flag] = decoded.float().cpu().clamp(-1, 1).add(1).mul(127.5).round().byte().numpy()
            del decoded
            print("decode", flag, sample, elapsed, flush=True)
            if sample:
                decode_times[flag].append(elapsed)
    print("decode seconds", decode_times, flush=True)
    if args.variant == "kvae-norms":
        times = [list(np.asarray(a) + b) for a, b in zip(times, decode_times, strict=True)]
    summarize(*times, [quality(out[0][0].transpose(1, 0, 2, 3), out[1][0].transpose(1, 0, 2, 3))])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "variant",
        choices=(
            "compact",
            "pulse-cpu",
            "pulse-ane",
            "coreml-fp16-io",
            "flash",
            "seed-group",
            "gguf-dequant",
            "gguf-samples",
            "gguf-e2e",
            "vosr",
            "kvae-mlx",
            "kvae-norms",
        ),
    )
    parser.add_argument("weights", type=Path)
    parser.add_argument("--device", default="mps")
    parser.add_argument("--size", nargs=2, type=int, default=(640, 360))
    parser.add_argument("--frames", type=int, default=17)
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--auto", action="store_true", help="Exercise candidate automatic policy.")
    parser.add_argument("--expected-frames", type=int, default=100)
    parser.add_argument("--threads", type=int, default=4)
    parser.add_argument(
        "--stage-host-copy",
        action="store_true",
        help="Stage remote KVAE weights in anonymous host memory before GPU upload.",
    )
    parser.add_argument("--flash-plan", choices=("auto", "dense", "compact"), default="auto")
    parser.add_argument("--flash-dtype", choices=("bfloat16", "float16"))
    parser.add_argument("--flash-output", type=Path)
    parser.add_argument("--sample-output", type=Path)
    parser.add_argument("--kvae-phase", choices=("both", "encode", "decode"), default="both")
    parser.add_argument("--kvae-state", type=Path)
    args = parser.parse_args()
    if args.kvae_phase != "both" and args.kvae_state is None:
        parser.error("Separated KVAE phases require --kvae-state")
    if args.variant == "gguf-samples" and args.sample_output is None:
        parser.error("gguf-samples needs --sample-output")
    if args.flash_dtype and args.flash_output is None:
        parser.error("--flash-dtype needs --flash-output")
    if args.repeats < 2 or min(args.size) < 1 or args.frames < 1 or args.threads < 1:
        parser.error("At least two repeats and positive frame dimensions/count required.")
    print("torch", torch.__version__, flush=True)
    torch.set_num_threads(args.threads)
    runner = {
        "flash": flash,
        "seed-group": seed_group,
        "gguf-dequant": gguf_dequant,
        "gguf-samples": save_gguf_samples,
        "gguf-e2e": gguf_e2e,
        "vosr": vosr,
        "kvae-mlx": kvae,
        "kvae-norms": kvae,
    }.get(args.variant, cnn)
    runner(args)


if __name__ == "__main__":
    main()
