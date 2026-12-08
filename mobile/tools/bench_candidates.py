#!/usr/bin/env python
"""Mac-side measurements for the XS / S / M candidates and today's Best / Fast.

Needs the exports from `export_models.py --set candidates` (and the committed Models/ios, Models/android).
Run with the model-library Python (torch, coremltools, spandrel), like export_models.py:

    bench_candidates.py prepare  WORK   make the photo tile and the PyTorch FP32 references in WORK
    bench_candidates.py sizes    WORK   .mlmodelc / gzip / .tflite sizes          -> WORK/sizes.json
    bench_candidates.py tflite   WORK   op list and GPU-risk scan of each .tflite -> WORK/tflite_ops.json
    bench_candidates.py mil      WORK   Core ML op counts (pixel_shuffle)         -> WORK/mil_ops.json
    bench_candidates.py report   WORK   markdown tables from WORK/*.json

The Core ML timings come from the Swift runner (tools/mac_bench/main.swift), see
docs/model-candidates-2026-11.md for the commands. Reads the model files only.
"""
import gzip
import io
import json
import re
import subprocess
import sys
import tarfile
from collections import Counter
from pathlib import Path

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import export_models as em  # noqa: E402

MOBILE = TOOLS.parent
TILE_PNG = MOBILE / "Darwin" / "BenchTests" / "bench_tile.png"
SOURCE_WEBP = MOBILE.parent / "docs" / "assets" / "marseille-detail-output.webp"

# key -> (label, mlmodelc, tflite)
FILES = {
    "best": ("Best (PULSE-48 v1)", em.MODELS_DIR / "ios" / "localsr_best.mlmodelc", em.MODELS_DIR / "android" / "localsr_best.tflite"),
    "fast": ("Fast (SPAN-28 v1)", em.MODELS_DIR / "ios" / "localsr_fast.mlmodelc", em.MODELS_DIR / "android" / "localsr_fast.tflite"),
    "xs": ("XS (PULSE 48x8)", em.CANDIDATE_IOS / "localsr_xs.mlmodelc", em.CANDIDATE_ANDROID / "localsr_xs.tflite"),
    "s": ("S (PULSE 64x8)", em.CANDIDATE_IOS / "localsr_s.mlmodelc", em.CANDIDATE_ANDROID / "localsr_s.tflite"),
    "m": ("M (PULSE 96x12)", em.CANDIDATE_IOS / "localsr_m.mlmodelc", em.CANDIDATE_ANDROID / "localsr_m.tflite"),
}


def make_tile() -> None:
    """384x384 photo tile: centre 320x320 of the repo's Marseille detail (a real photograph), Lanczos to 384."""
    from PIL import Image

    im = Image.open(SOURCE_WEBP).convert("RGB")
    w, h = im.size
    x0 = (w - h) // 2
    im.crop((x0, 0, x0 + h, h)).resize((em.SIDE, em.SIDE), Image.LANCZOS).save(TILE_PNG, optimize=True)


def prepare(work: Path) -> None:
    import numpy as np

    make_tile()
    for name, png in (("photo", TILE_PNG), ("probe", em.MODELS_DIR / "probe.png")):
        (work / name).mkdir(parents=True, exist_ok=True)
        (work / name / "input.png").write_bytes(png.read_bytes())
        tile = em.load_probe(png)
        for key in FILES:
            print(f"[{key}] FP32 reference for {name} ...", flush=True)
            ref = em.torch_reference(key, tile)[0].astype("<f4")  # [3,1536,1536]
            (work / name / f"ref_{key}.f32").write_bytes(ref.tobytes())
            del ref
    print("done", work)


def dir_size(p: Path) -> int:
    return sum(q.stat().st_size for q in p.rglob("*") if q.is_file())


def gz_size(p: Path) -> int:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", compresslevel=9, mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tar:
            tar.add(p, arcname=p.name)
    return len(buf.getvalue())


def sizes(work: Path) -> None:
    out = {k: {"mlmodelc_bytes": dir_size(ml), "mlmodelc_tar_gz_bytes": gz_size(ml), "tflite_bytes": tfl.stat().st_size}
           for k, (_, ml, tfl) in FILES.items()}
    (work / "sizes.json").write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


def mil_ops(work: Path) -> None:
    out = {}
    for k, (_, ml, _) in FILES.items():
        text = (ml / "model.mil").read_text()
        out[k] = dict(Counter(re.findall(r"= ([a-z_0-9]+)\(", text)))
    (work / "mil_ops.json").write_text(json.dumps(out, indent=1))
    print(json.dumps({k: {o: v[o] for o in v if o != "const"} for k, v in out.items()}))


# --- LiteRT: runs inside .venv-litert -------------------------------------------------------------

# Operators the TFLite/LiteRT GPU delegates are not known to take (from the delegate's supported-op list as I
# know it; the delegate partition counts of the Android instrumented test are the real answer): GATHER_ND, any
# tensor of rank above 4 (the GPU path is BHWC, 4-D), and, as a heuristic only, any dimension above 16384
# (typical maximum texture size on mobile GPUs). Such ops can split the graph and run on the CPU.
GPU_UNSUPPORTED_OPS = {"GATHER_ND"}
GPU_MAX_DIM = 16384


def tflite_worker(path: str) -> dict:
    from ai_edge_litert.interpreter import Interpreter

    it = Interpreter(model_path=path)
    tensors = {t["index"]: t for t in it.get_tensor_details()}
    ops = it._get_ops_details()
    names = [o["op_name"] for o in ops]
    risky = []
    for i, o in enumerate(ops):
        shapes = [list(map(int, tensors[j]["shape"])) for j in list(o["inputs"]) + list(o["outputs"]) if j >= 0 and j in tensors]
        why = []
        if o["op_name"] in GPU_UNSUPPORTED_OPS:
            why.append("op not in the GPU delegate list")
        if shapes and max(len(x) for x in shapes) > 4:
            why.append("rank > 4")
        if shapes and max(max(x, default=0) for x in shapes) > GPU_MAX_DIM:
            why.append(f"dimension > {GPU_MAX_DIM}")
        if why:
            risky.append({"op_index": i, "op": o["op_name"], "why": why,
                          "out_shape": [list(map(int, tensors[j]["shape"])) for j in o["outputs"] if j in tensors]})
    return {"op_count": len(ops), "ops": dict(Counter(names)), "has_depth_to_space": "DEPTH_TO_SPACE" in names,
            "gpu_risky": risky}


def tflite(work: Path) -> None:
    out = {}
    for k, (_, _, tfl) in FILES.items():
        r = subprocess.run([str(em.LITERT_PYTHON), str(Path(__file__).resolve()), "--tflite-worker", str(tfl)],
                           check=True, capture_output=True, text=True)
        out[k] = json.loads(r.stdout.strip().splitlines()[-1])
    (work / "tflite_ops.json").write_text(json.dumps(out, indent=1))
    for k, v in out.items():
        print(k, v["ops"], "DEPTH_TO_SPACE:", v["has_depth_to_space"], "risky:", len(v["gpu_risky"]))


# --- report ---------------------------------------------------------------------------------------

def report(work: Path) -> None:
    sz = json.loads((work / "sizes.json").read_text())
    print("| model | .mlmodelc KB | .mlmodelc tar.gz KB | .tflite KB |\n|---|---|---|---|")
    for k, (label, _, _) in FILES.items():
        s = sz[k]
        print(f"| {label} | {s['mlmodelc_bytes'] / 1024:.0f} | {s['mlmodelc_tar_gz_bytes'] / 1024:.0f} | {s['tflite_bytes'] / 1024:.0f} |")
    for name in ("photo", "probe"):
        f = work / f"result_{name}.json"
        if not f.exists():
            continue
        rows = json.loads(f.read_text())
        print(f"\n{name} input\n")
        print("| model | units | ms/tile (median) | min | p90 | ms/MP | PSNR vs FP32 ref (dB) | PSNR vs CPU (dB) | peak footprint MB | load ms |\n|---|---|---|---|---|---|---|---|---|---|")
        for r in rows:
            if r.get("error"):
                print(f"| {r['model']} | {r['units']} | error {r['error']} |")
                continue
            p, c = r.get("psnrVsReference"), r.get("psnrVsCPU")
            print(f"| {r['model']} | {r['units']} | {r['tileMsMedian']:.2f} | {r['tileMsMin']:.2f} | {r['tileMsP90']:.2f} | {r['msPerMegapixel']:.1f} | "
                  f"{'-' if p is None else format(p, '.2f')} | {'-' if c is None else format(c, '.2f')} | {r['footprintPeakMB']:.0f} | {r['loadMs']:.0f} |")
        print("\n| model | ops with a device | ANE ops | GPU ops | CPU ops | ANE cost share | off-ANE ops | pixel_shuffle on |\n|---|---|---|---|---|---|---|---|")
        for r in rows:
            pl = r.get("placement")
            if pl:
                n, cs = pl["counts"], pl.get("costShares", {})
                print(f"| {r['model']} | {pl['opsWithUsage']} | {n.get('ane', 0)} | {n.get('gpu', 0)} | {n.get('cpu', 0)} | "
                      f"{cs.get('ane', 0) * 100:.1f} % | {pl['offAneOps'] or '-'} | {','.join(pl['pixelShuffle'])} |")


def main() -> None:
    if sys.argv[1] == "--tflite-worker":
        print(json.dumps(tflite_worker(sys.argv[2])))
        return
    cmd, work = sys.argv[1], Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    {"prepare": prepare, "sizes": sizes, "tflite": tflite, "mil": mil_ops, "report": report}[cmd](work)


if __name__ == "__main__":
    main()
