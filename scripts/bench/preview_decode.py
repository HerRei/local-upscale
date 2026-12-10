#!/usr/bin/env python3
"""Time what a preview patch spends on the photo's pixels, with and without the pixel cache.

Run with PYTHONPATH=src and a source image. The image is resized to 6000 x 4000 (24 MP)
and saved as a JPEG and as a PNG in the scratch directory. One timed operation is what a patch
does for its first step: get the source and cut the padded square as uint8. The baseline is
the release candidate's way (decode the whole photo, convert the slice); the changed way goes
through ``PatchRunner._load`` with the cache warm. The two are alternated, and the squares
must be equal.
"""

from __future__ import annotations

import argparse
import json
import statistics
import threading
import time
from pathlib import Path

import numpy as np
from PIL import Image

from localsr.worker import patch_preview
from localsr.worker.patch_preview import PatchCache, PatchRunner, _to_uint8, load_source


def summary(values: list[float]) -> dict:
    return {
        "median_ms": round(statistics.median(values) * 1000, 2),
        "min_ms": round(min(values) * 1000, 2),
        "max_ms": round(max(values) * 1000, 2),
        "n": len(values),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("--pairs", type=int, default=7)
    args = parser.parse_args()
    args.scratch.mkdir(parents=True, exist_ok=True)
    with Image.open(args.image) as image:
        big = image.convert("RGB").resize((6000, 4000), Image.Resampling.LANCZOS)
    jpeg, png = args.scratch / "preview-24mp.jpg", args.scratch / "preview-24mp.png"
    big.save(jpeg, quality=92)
    big.save(png)
    stop = threading.Event()
    result = {}
    for path in (jpeg, png):
        runner = object.__new__(PatchRunner)
        runner.cache = PatchCache()
        runner.cancel_event = stop
        runner.bit_depth = 8
        runner.source = None
        samples: dict[str, list[float]] = {"baseline": [], "cold": [], "warm": []}
        for _ in range(args.pairs):
            start = time.perf_counter()
            source = load_source(str(path), -1, stop)
            baseline = _to_uint8(source.tensor[:, 500:756, 500:756])
            samples["baseline"].append(time.perf_counter() - start)
            del source
            runner.cache.source = None
            runner.source = None
            start = time.perf_counter()
            runner._load(str(path), -1)
            cold = runner.source.crop_uint8(500, 500, 756, 756)
            samples["cold"].append(time.perf_counter() - start)
            runner.source = None
            start = time.perf_counter()
            runner._load(str(path), -1)
            changed = runner.source.crop_uint8(500, 500, 756, 756)
            samples["warm"].append(time.perf_counter() - start)
            runner.source = None
            if not (np.array_equal(baseline, changed) and np.array_equal(baseline, cold)):
                raise AssertionError("pixel mismatch")
        # What a step that needs the whole tensor (Colour, Low light) pays on a warm source.
        tensor_times = []
        for _ in range(3):
            runner._load(str(path), -1)
            start = time.perf_counter()
            _ = runner.source.tensor
            tensor_times.append(time.perf_counter() - start)
            runner.source = None
        result[path.name] = {
            "seconds": {name: summary(values) for name, values in samples.items()},
            "warm_tensor_rebuild": summary(tensor_times),
        }
    print(json.dumps({"input": str(args.image), "size": [6000, 4000], **result}, indent=2))
    assert patch_preview.PATCH_SOURCE_BYTES > 72_000_000


if __name__ == "__main__":
    main()
