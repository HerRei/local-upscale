#!/usr/bin/env python3
"""Make the synthetic-weight manifests the benchmark times.

``workloads`` writes src/localsr/core/benchmark_v4_workloads.json, the two frozen score
networks of localsr-benchmark-v4 (it was run once, on 18 Dec 2026; rerunning it must
reproduce the file byte for byte, which tests/test_benchmark_v4_frozen.py checks through the
digests). ``profiles`` writes src/localsr/core/benchmark_profiles.json.gz, the unscored
architecture sweep, from the real catalog checkpoints given on the command line, and
``profile-memory`` then adds each profile's measured memory peak (macOS, Apple GPU).

A manifest lists every tensor of the real checkpoint as name, shape, scale and offset; the
values come from localsr.core.synthetic_weights. Weights with two or more dimensions get
LeCun-uniform scale sqrt(3 / fan_in); 1-D weights of norms get 1 + 0.01 u; other 1-D
tensors 0.01 u. The output layer (the last layer with parameters that runs) is calibrated on
the s1 scene so the network's own contribution has a standard deviation of
``OUTPUT_STD`` and keeps the scene's mean, which keeps the outputs out of saturation.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from localsr.core import synthetic_weights as sw  # noqa: E402

OUTPUT_STD = 0.05
# A stand-in whose output the engine's own guard would refuse is retried and then reported as
# failed, never timed. NAFNet's guard (inference._nafnet_unstable) refuses a denoiser that adds
# more than 4/255 of a two-pixel pattern, so its stand-in only adds a faint residual.
PROFILE_OUTPUT_STD = {"NAFNet": 0.002}
NORM_WEIGHT_SUFFIXES = ("norm.weight", "norm1.weight", "norm2.weight", "norm3.weight", "ln.weight")


def load_real(path: Path) -> dict:
    import torch

    if path.suffix == ".safetensors":
        from safetensors.torch import load_file

        state = load_file(str(path))
    else:
        state = torch.load(str(path), map_location="cpu", weights_only=True)
    for key in ("params_ema", "params", "state_dict", "model"):
        if isinstance(state, dict) and key in state and isinstance(state[key], dict):
            state = state[key]
    return {name: value for name, value in state.items() if hasattr(value, "shape")}


# A buffer up to this many values keeps its real values in a profile: DAT reads its window
# layout from a buffer's values, not its shape. Larger buffers (attention masks) are generated,
# and so are learned statistics: a profile carries no values trained into a checkpoint.
MAX_KEPT_BUFFER_VALUES = 65536
LEARNED_BUFFER_SUFFIXES = (".running_mean", ".running_var", ".num_batches_tracked")


def canonical_entries(path: Path) -> list[dict]:
    """Uncalibrated entries for the state dict under the names spandrel's model uses (old ESRGAN
    files name their layers differently, so the output layer found by running the model would
    not be in the manifest); small buffers keep their real values."""
    import spandrel

    from localsr.core.model_adapter import MODEL_REGISTRY

    descriptor = spandrel.ModelLoader(registry=MODEL_REGISTRY).load_from_state_dict(load_real(path))
    state = dict(descriptor.model.state_dict())
    buffers = {name for name, _ in descriptor.model.named_buffers()}
    entries = base_entries(state)
    for entry in entries:
        tensor = state[entry["name"]]
        if (
            entry["name"] in buffers
            and not entry["name"].endswith(LEARNED_BUFFER_SUFFIXES)
            and tensor.numel() <= MAX_KEPT_BUFFER_VALUES
        ):
            entry["dtype"] = str(tensor.dtype).removeprefix("torch.")
            entry["values"] = tensor.flatten().tolist()
    return entries


def base_entries(state: dict) -> list[dict]:
    """Uncalibrated entries for a real state dict (names sorted)."""
    entries = []
    for name in sorted(state):
        tensor = state[name]
        shape = [int(d) for d in tensor.shape]
        entry: dict = {"name": name, "shape": shape}
        if not tensor.is_floating_point():
            entry.update(scale=0.0, offset=0.0, dtype=str(tensor.dtype).removeprefix("torch."))
        elif len(shape) >= 2:
            entry.update(scale=sw.lecun_scale(shape), offset=0.0)
        elif len(shape) == 1 and (
            name.endswith(NORM_WEIGHT_SUFFIXES)
            or name.endswith((".gamma", ".scale", ".running_var"))
        ):
            entry.update(scale=0.01, offset=1.0)
        else:
            entry.update(scale=0.01, offset=0.0 if shape else 1.0)
        entries.append(entry)
    return entries


def _tensors(entries: list[dict]) -> dict:
    import torch

    state = {}
    for entry in entries:
        dtype = entry.get("dtype")
        if "values" in entry:
            state[entry["name"]] = torch.from_numpy(sw.build_state([entry])[entry["name"]])
        elif dtype:
            state[entry["name"]] = torch.zeros(entry["shape"], dtype=getattr(torch, dtype))
        else:
            state[entry["name"]] = torch.from_numpy(
                sw.tensor_values(entry["name"], entry["shape"], entry["scale"], entry["offset"])
            )
    return state


def _model(entries: list[dict]):
    import spandrel

    from localsr.core.model_adapter import MODEL_REGISTRY

    descriptor = spandrel.ModelLoader(registry=MODEL_REGISTRY).load_from_state_dict(
        _tensors(entries)
    )
    model = descriptor.model.eval().float()
    return descriptor, model


def output_layer(model, image) -> str:
    """The qualified name of the last module with parameters that runs on ``image``."""
    import torch

    order: list[str] = []
    hooks = []
    for name, module in model.named_modules():
        if any(True for _ in module.parameters(recurse=False)):
            hooks.append(
                module.register_forward_hook(lambda m, i, o, name=name: order.append(name))
            )
    try:
        with torch.inference_mode():
            model(image)
    finally:
        for hook in hooks:
            hook.remove()
    return order[-1]


def calibrate(
    entries: list[dict], *, in_channels: int = 3, side: int = 256, output_std: float = OUTPUT_STD
) -> dict:
    """Scale the output layer to ``output_std`` and shift its bias to the input's mean.

    Returns {"layer", "gain", "shift", "clipped"}; ``entries`` are updated in place."""
    import torch

    from localsr.core.benchmark_v4_spec import Scene, scene_tensor

    image = scene_tensor(Scene("cal", side, side, side))
    if in_channels != 3:
        image = image[:1].repeat(in_channels, 1, 1)
    image = image.unsqueeze(0)
    _, model = _model(entries)
    layer = output_layer(model, image)
    by_name = {entry["name"]: entry for entry in entries}
    weight = by_name.get(f"{layer}.weight")
    bias = by_name.get(f"{layer}.bias")
    if weight is None:
        raise RuntimeError(f"output layer {layer} has no weight in the manifest")

    def run(weight_scale: float, bias_offset: float, bias_scale: float) -> np.ndarray:
        saved = (weight["scale"], bias and bias["offset"], bias and bias["scale"])
        weight["scale"] = weight_scale
        if bias is not None:
            bias["offset"], bias["scale"] = bias_offset, bias_scale
        try:
            _, m = _model(entries)
            with torch.inference_mode():
                output = m(image)
            if isinstance(output, (tuple, list)):
                output = output[0]
            return output.float().numpy()
        finally:
            weight["scale"] = saved[0]
            if bias is not None:
                bias["offset"], bias["scale"] = saved[1], saved[2]

    lecun = weight["scale"]
    base = run(0.0, 0.0, 0.0)
    full = run(lecun, 0.0, 0.0) - base
    std = float(full.std())
    gain = output_std / std if std > 0 else 1.0
    target_mean = float(image.float().mean())
    shift = target_mean - float((base + gain * full).mean())
    weight["scale"] = float(lecun * gain)
    if bias is not None:
        bias["offset"] = float(shift)
        bias["scale"] = float(0.01 * output_std)
    out = run(weight["scale"], shift, 0.01 * output_std if bias is not None else 0.0)
    clipped = float(((out < 0.0) | (out > 1.0)).mean())
    return {"layer": layer, "gain": float(gain), "shift": float(shift), "clipped": clipped}


def manifest(path: Path) -> tuple[list[dict], dict]:
    entries = base_entries(load_real(path))
    calibration = calibrate(entries)
    return entries, calibration


def file_sha256(path: Path) -> str:
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def cpu_s2(path: Path) -> list[float]:
    """Block means of the CPU FP32 output of s2, through the engine path the benchmark uses."""
    import threading

    import torch

    from localsr.core import benchmark_v4_spec as spec
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    info = adapter.inspect(str(path))
    device, _ = engine.load_model(str(path), "cpu", spec.SCORE_PRECISION, info)
    scene = spec.SCENES[1]
    output = engine.process_frame(
        img_tensor=spec.scene_tensor(scene).contiguous(),
        model_info=info,
        tile_size=scene.tile_size,
        halo=spec.HALO,
        cancel_event=threading.Event(),
        progress_callback=lambda *_args: None,
        safe_memory=False,
        device=device,
    )
    engine.release_model(str(path))
    del torch
    return [round(v, 3) for v in spec.block_means(output)]


WORKLOAD_SOURCES = {
    "bench_v4_pulse_64x8": ("quick", "localsr_quick_x4_v1"),
    "bench_v4_realplksr_64x28": ("best", "realplksr_nomoswebphoto_x4"),
}


def workloads(quick: Path, best: Path, out: Path) -> None:
    import tempfile

    import localsr
    from localsr.core import benchmark_v4
    from localsr.core import benchmark_v4_spec as spec
    from localsr.core.model_catalog import CATALOG_BY_ID

    assert Path(localsr.__file__).resolve().is_relative_to(SRC), localsr.__file__
    checkpoints = {"quick": quick, "best": best}
    document: dict = {
        "version": spec.VERSION,
        "generator": {"base_seed": sw.BASE_SEED, "output_std": OUTPUT_STD},
        "workloads": {},
        "cleanup": {},
    }
    with tempfile.TemporaryDirectory() as folder:
        for workload_id, (part, model_id) in WORKLOAD_SOURCES.items():
            path = checkpoints[part]
            sha = file_sha256(path)
            if sha != CATALOG_BY_ID[model_id].sha256.lower():
                raise SystemExit(f"{path} is not the catalog's {model_id}")
            entries, calibration = manifest(path)
            if any(e.get("dtype") for e in entries):
                raise SystemExit(f"{model_id} has non-float tensors; a score network may not")
            state = sw.build_state(entries)
            digest = sw.content_digest(state)
            target = Path(folder) / f"{workload_id}.safetensors"
            sw.write_safetensors(state, target)
            document["workloads"][workload_id] = {
                "part": part,
                "architecture": str(_model(entries)[0].architecture.name),
                "scale": 4,
                "source": {"model_id": model_id, "sha256": sha},
                "calibration": calibration,
                "digest": digest,
                "entries": entries,
                "golden_s2": cpu_s2(target),
            }
        output = benchmark_v4.cleanup_pass(spec.scene_tensor(spec.CLEANUP_SCENE))
        pixels = np.clip(np.rint(output.numpy() * 255.0), 0, 255).astype(np.uint8)
        document["cleanup"]["golden"] = [round(v, 3) for v in spec.block_means(pixels)]
    out.write_text(json.dumps(document, indent=1, sort_keys=True) + "\n", encoding="utf-8")


SWEEP_STAGES = {"upscale", "deblock", "restore", "background"}
# Fixed-size models of 450-910 MB: a later sweep revision (their synthetic files are too big to
# write during a benchmark on an 8 GB computer).
SWEEP_SKIP_ARCHITECTURES = {"DDColor", "BiRefNet"}
MAX_DOWNLOAD_BYTES = 500 * 1000 * 1000
PROFILE_CALIBRATION_SIDE = 64


def find_checkpoint(model, search: list[Path], downloads: Path) -> Path:
    """The catalog file from a search folder, or downloaded into ``downloads``; sha256 checked."""
    import urllib.request

    for folder in search:
        candidate = folder / model.filename
        if candidate.is_symlink():  # never follow a link out of the search folder
            continue
        if candidate.is_file():
            if file_sha256(candidate) == model.sha256.lower():
                return candidate
    if model.size_bytes > MAX_DOWNLOAD_BYTES:
        raise SystemExit(f"{model.model_id} is over 500 MB; put the file in a search folder")
    target = downloads / model.filename
    request = urllib.request.Request(model.download_url, headers={"User-Agent": "localsr-tools"})
    with urllib.request.urlopen(request, timeout=60) as response, target.open("wb") as handle:
        while block := response.read(1 << 20):
            handle.write(block)
    if file_sha256(target) != model.sha256.lower():
        target.unlink()
        raise SystemExit(f"{model.model_id}: download does not match the catalog sha256")
    return target


def shape_digest(entries: list[dict]) -> str:
    import hashlib

    blob = json.dumps([[e["name"], e["shape"], e.get("dtype", "float32")] for e in entries])
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def sweep_profiles(search: list[Path], downloads: Path, out: Path) -> None:
    import re

    import localsr
    from localsr.core.benchmark_sweep import SWEEP_REVISION
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.model_catalog import MODEL_CATALOG

    assert Path(localsr.__file__).resolve().is_relative_to(SRC), localsr.__file__
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    found: dict[str, dict] = {}
    for model in MODEL_CATALOG:
        if (
            model.stage not in SWEEP_STAGES
            or model.filename.endswith(".onnx")
            or model.architecture in SWEEP_SKIP_ARCHITECTURES
        ):
            continue
        path = find_checkpoint(model, search, downloads)
        entries = canonical_entries(path)
        key = shape_digest(entries)
        info = adapter.inspect(str(path))
        if key not in found:
            # A 64 px crop: HAT-S on a 256 px image needs over 7 GB on the CPU.
            architecture = str(info.architecture)
            calibration = calibrate(
                entries,
                side=PROFILE_CALIBRATION_SIDE,
                output_std=PROFILE_OUTPUT_STD.get(architecture, OUTPUT_STD),
            )
            tensors = sw.build_state(entries)
            found[key] = {
                "architecture": architecture,
                "scale": int(info.scale),
                "halo": int(model.recommended_halo),
                "relative_time": float(model.relative_time),
                "shared_tile_statistics": bool(model.shared_tile_statistics),
                "calibration": calibration,
                "digest": sw.content_digest(tensors),
                "entries": entries,
                "models": [],
                "id": re.sub(r"[^a-z0-9_]", "", f"{architecture.lower()}_{key[:8]}"),
            }
            print(f"{found[key]['id']}: {model.model_id} {calibration}", file=sys.stderr)
        profile = found[key]
        profile["models"].append(model.model_id)
        profile["halo"] = max(profile["halo"], int(model.recommended_halo))
        if model.relative_time > 0:
            current = profile["relative_time"]
            profile["relative_time"] = (
                min(current, model.relative_time) if current else model.relative_time
            )
        profile["shared_tile_statistics"] |= bool(model.shared_tile_statistics)
        if path.parent == downloads:
            path.unlink()
    document = {
        "sweep_revision": SWEEP_REVISION,
        "profiles": {p.pop("id"): p for p in found.values()},
    }
    blob = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    out.write_bytes(gzip.compress(blob, mtime=0))


# A child that would pass this footprint stops and reports it as its peak: a lower bound that
# already keeps the profile off any machine with less than 4x this much memory.
PEAK_ABORT_BYTES = int(6.9 * 1024**3)


def _footprint() -> int:
    """This process's phys_footprint (Metal buffers included), from proc_pid_rusage."""
    import ctypes

    buffer = ctypes.create_string_buffer(512)
    libproc = ctypes.CDLL("/usr/lib/libproc.dylib")
    if libproc.proc_pid_rusage(os.getpid(), 2, buffer) != 0:  # RUSAGE_INFO_V2
        raise OSError("proc_pid_rusage failed")
    offset = 16 + 7 * 8  # ri_uuid[16], then ri_phys_footprint is the 8th uint64
    return int.from_bytes(buffer.raw[offset : offset + 8], "little")


def profile_peak(profiles_path: Path, profile_id: str, tile: int) -> int:
    """Footprint added by timing one profile the way the sweep does (child process)."""
    import torch

    from localsr.core import benchmark_sweep, speed_probe
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    profile = json.loads(gzip.decompress(profiles_path.read_bytes()))["profiles"][profile_id]
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    peak = {"value": 0, "stop": False}
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / f"{profile_id}.safetensors"
        sw.write_safetensors(sw.build_state(profile["entries"]), path)
        base = _footprint()

        def watch() -> None:
            while not peak["stop"]:
                now = _footprint()
                peak["value"] = max(peak["value"], now)
                if now > PEAK_ABORT_BYTES:
                    print(PEAK_ABORT_BYTES - base, flush=True)
                    os._exit(0)
                time.sleep(0.02)

        threading.Thread(target=watch, daemon=True).start()
        item = speed_probe.ProbeItem(
            device=device,
            neural_engine=False,
            model_id=benchmark_sweep.ID_PREFIX + profile_id,
            kind="tiled",
            precision="auto",
            tile=tile,
            halo=int(profile["halo"]),
        )
        speed_probe.probe_item(
            item,
            "profile-memory",
            engine=engine,
            model_adapter=adapter,
            resolve=lambda _item: str(path),
            kandinsky=None,
            cancel_event=threading.Event(),
            minimum_seconds=benchmark_sweep.MINIMUM_SECONDS,
            cap_seconds=benchmark_sweep.CAP_SECONDS,
        )
        peak["stop"] = True
    return max(0, peak["value"] - base)


def profile_memory(profiles_path: Path, tiles: list[int]) -> None:
    """Add ``peak_bytes`` {tile: bytes} to every profile, each measured in a fresh process."""
    document = json.loads(gzip.decompress(profiles_path.read_bytes()))
    for profile_id in sorted(document["profiles"]):
        profile = document["profiles"][profile_id]
        peaks = profile.get("peak_bytes")
        peaks = dict(peaks) if isinstance(peaks, dict) else {}
        for tile in tiles:
            child = subprocess.run(
                [
                    sys.executable,
                    __file__,
                    "profile-peak",
                    str(profiles_path),
                    profile_id,
                    str(tile),
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            peaks[str(tile)] = int(child.stdout.strip().splitlines()[-1])
            print(
                f"{profile_id} tile {tile}: {peaks[str(tile)] / 1024**3:.2f} GB",
                file=sys.stderr,
                flush=True,
            )
        profile["peak_bytes"] = dict(sorted(peaks.items(), key=lambda kv: -int(kv[0])))
    blob = json.dumps(document, sort_keys=True, separators=(",", ":")).encode("utf-8")
    profiles_path.write_bytes(gzip.compress(blob, mtime=0))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    one = sub.add_parser("manifest", help="print one checkpoint's calibrated manifest as JSON")
    one.add_argument("checkpoint", type=Path)
    frozen = sub.add_parser("workloads", help="write benchmark_v4_workloads.json")
    frozen.add_argument("--quick", type=Path, required=True, help="localsr_quick_x4_v1 file")
    frozen.add_argument("--best", type=Path, required=True, help="realplksr_nomoswebphoto_x4 file")
    frozen.add_argument(
        "--out", type=Path, default=SRC / "localsr" / "core" / "benchmark_v4_workloads.json"
    )
    sweep = sub.add_parser("profiles", help="write benchmark_profiles.json.gz")
    sweep.add_argument("--search", type=Path, action="append", default=[])
    sweep.add_argument("--downloads", type=Path, required=True)
    sweep.add_argument(
        "--out", type=Path, default=SRC / "localsr" / "core" / "benchmark_profiles.json.gz"
    )
    memory = sub.add_parser("profile-memory", help="add each profile's measured peak (macOS)")
    memory.add_argument(
        "--out", type=Path, default=SRC / "localsr" / "core" / "benchmark_profiles.json.gz"
    )
    memory.add_argument("--tiles", type=int, nargs="+", default=[256, 128])
    child = sub.add_parser("profile-peak", help=argparse.SUPPRESS)
    child.add_argument("profiles", type=Path)
    child.add_argument("profile_id")
    child.add_argument("tile", type=int)
    args = parser.parse_args()
    if args.command == "profile-memory":
        profile_memory(args.out, args.tiles)
        return 0
    if args.command == "profile-peak":
        print(profile_peak(args.profiles, args.profile_id, args.tile), flush=True)
        return 0
    if args.command == "profiles":
        args.downloads.mkdir(parents=True, exist_ok=True)
        sweep_profiles(args.search, args.downloads, args.out)
        return 0
    if args.command == "workloads":
        workloads(args.quick, args.best, args.out)
        return 0
    if args.command == "manifest":
        entries, calibration = manifest(args.checkpoint)
        state = sw.build_state(e for e in entries if not e.get("dtype"))
        json.dump(
            {
                "entries": entries,
                "calibration": calibration,
                "digest": sw.content_digest(state),
            },
            sys.stdout,
        )
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
