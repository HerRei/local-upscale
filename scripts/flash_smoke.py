#!/usr/bin/env python3
"""Real-weight smoke run of Kandinsky ImageSR 2.0 Flash Q8 against the 4B Q8.

For every image in ``--inputs`` it runs Flash Q8 at x2 and x4 and the 4B Q8 at the same scales,
each in its own process (scripts/bench_kandinsky_sr.py), and records the load and inference
time, the device's peak memory (CUDA/ROCm allocated and reserved), the process's peak RSS, and
what LocalSR's memory planner charges the job. A run the planner refuses is recorded as refused,
not run. Results go to ``--out`` as PNGs, one log per run and ``results.jsonl``; a table is
printed at the end.

    PYTHONPATH=src python scripts/flash_smoke.py --model-dir /data/localsr-models \
        --inputs /data/photos --out /tmp/flash-smoke --backend cuda --download
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BENCH = ROOT / "scripts" / "bench_kandinsky_sr.py"
MODELS = {"flash": "kandinsky_imagesr_2_flash_q8", "4b": "kandinsky_imagesr_2_q8"}
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".tif", ".tiff", ".webp"}
GIB = 1024**3


def download(model_dir: Path, taef1: bool) -> None:
    """Fetch missing bundle files into ``model_dir`` with the catalog's size and hash checks."""
    sys.path.insert(0, str(ROOT / "src"))
    from localsr.core.model_catalog import (
        KANDINSKY_TAEF1,
        PHOTO_CATALOG_BY_ID,
        ModelStore,
        download_model,
    )

    store = ModelStore(model_dir)
    for model_id in MODELS.values():
        model = PHOTO_CATALOG_BY_ID[model_id]
        for file in model.files:
            if not store.is_bundle_file_installed(model, file):
                print(f"Downloading {file.filename} ...", flush=True)
                download_model(file, store.bundle_file_path(model, file))
    if taef1 and not store.is_installed(KANDINSKY_TAEF1):
        download_model(KANDINSKY_TAEF1, store.path_for(KANDINSKY_TAEF1))


def run_one(cmd: list[str], log: Path, env: dict[str, str]) -> tuple[int, float, int, str]:
    """Run ``cmd``; return its exit code, wall time, peak RSS in bytes and its last JSON line."""
    started = time.monotonic()
    with log.open("w") as handle:
        process = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env)
        assert process.stdout is not None
        last_json = ""
        for raw in process.stdout:
            line = raw.decode(errors="replace")
            handle.write(line)
            if line.lstrip().startswith("{"):
                last_json = line.strip()
        _, status, usage = os.wait4(process.pid, 0)
    wall = time.monotonic() - started
    # ru_maxrss is in kilobytes on Linux and in bytes on macOS.
    rss = usage.ru_maxrss if sys.platform == "darwin" else usage.ru_maxrss * 1024
    return os.waitstatus_to_exitcode(status), wall, int(rss), last_json


def gib(value) -> str:
    return "-" if value in (None, "") else f"{value / GIB:.2f}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--model-dir", type=Path, required=True, help="LocalSR model folder")
    parser.add_argument("--inputs", type=Path, required=True, help="folder of input photos")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--backend", choices=("cuda", "mps", "mlx", "cpu"), default="cuda")
    parser.add_argument("--scales", default="2,4")
    parser.add_argument("--models", default="flash,4b")
    parser.add_argument("--decoders", default="flux", help="flux, taef1 or flux,taef1")
    parser.add_argument("--long-edge", type=int, default=1024)
    parser.add_argument("--creativity", type=int, default=4)
    parser.add_argument("--download", action="store_true", help="fetch missing weights first")
    args = parser.parse_args()

    models = [name.strip() for name in args.models.split(",") if name.strip()]
    scales = [int(value) for value in args.scales.split(",")]
    decoders = [name.strip() for name in args.decoders.split(",") if name.strip()]
    if args.download:
        download(args.model_dir, "taef1" in decoders)
    images = sorted(path for path in args.inputs.iterdir() if path.suffix.lower() in IMAGE_SUFFIXES)
    if not images:
        print(f"No images in {args.inputs}", file=sys.stderr)
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        filter(None, [str(ROOT / "src"), env.get("PYTHONPATH", "")])
    )
    results = []
    jsonl = (args.out / "results.jsonl").open("a")
    for image in images:
        for model in models:
            for decoder in decoders:
                for scale in scales:
                    name = f"{image.stem}-{model}-{decoder}-x{scale}"
                    cmd = [
                        sys.executable,
                        str(BENCH),
                        str(image),
                        str(args.out / f"{name}.png"),
                        "--model",
                        model,
                        "--decoder",
                        decoder,
                        "--scale",
                        str(scale),
                        "--backend",
                        args.backend,
                        "--model-dir",
                        str(args.model_dir),
                        "--long-edge",
                        str(args.long_edge),
                        "--creativity",
                        str(args.creativity),
                    ]
                    print(f"== {name}", flush=True)
                    code, wall, rss, line = run_one(cmd, args.out / f"{name}.log", env)
                    try:
                        bench = json.loads(line) if line else {}
                    except json.JSONDecodeError:
                        bench = {}
                    row = {
                        "run": name,
                        "image": image.name,
                        "model": MODELS[model],
                        "decoder": decoder,
                        "scale": scale,
                        "backend": args.backend,
                        "exit_code": code,
                        "status": "ok" if code == 0 else "refused" if code == 3 else "failed",
                        "wall_seconds": round(wall, 2),
                        "peak_rss_bytes": rss,
                        **bench,
                    }
                    results.append(row)
                    jsonl.write(json.dumps(row) + "\n")
                    jsonl.flush()
    jsonl.close()
    # Peak CPU RSS is the whole process (Python, PyTorch, the image buffers).
    header = (
        f"{'run':44} {'status':8} {'load s':>7} {'infer s':>8} {'alloc GiB':>9} "
        f"{'resv GiB':>8} {'plan GiB':>8} {'RSS GiB':>8}"
    )
    print(header)
    for row in results:
        load = row.get("load_seconds")
        infer = row.get("inference_seconds")
        print(
            f"{row['run']:44} {row['status']:8} "
            f"{'-' if load is None else f'{load:.1f}':>7} "
            f"{'-' if infer is None else f'{infer:.1f}':>8} "
            f"{gib(row.get('peak_cuda_bytes')):>9} {gib(row.get('peak_cuda_reserved_bytes')):>8} "
            f"{gib(row.get('planned_need_bytes')):>8} {gib(row['peak_rss_bytes']):>8}"
        )
    return 0 if all(row["status"] != "failed" for row in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
