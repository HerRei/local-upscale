#!/usr/bin/env python3
"""One FLUX.2 klein 4B edit on the CPU route with real weights, measured.

For a Linux x86_64 computer with enough disk (5.3 GB for Q4_0, 8.9 GB for Q8_0)
and RAM (the engine admits Q4_0 at 512 px with about 9.0 GB free). The edit runs the way the app
runs it on a PC with no GPU that can edit: ``image_edit.run_edit_job`` with device ``cpu``, so
the engine's own memory plan, guard, command line and thread setting are what is measured. No
GPU is used: the runtime gets ``--backend cpu``, and CUDA, ROCm and Vulkan devices are hidden.

    PYTHONPATH=src .venv/bin/python scripts/klein_cpu_check.py \\
        --runtime .cache/edit-runtime-cpu/sd-cli --models ~/klein-cpu-models

``--runtime``: an editing runtime built for this computer, for example
``scripts/build_edit_runtime.py --backend CPU --destination .cache/edit-runtime-cpu`` (on Linux
this builds the pinned stable-diffusion.cpp from source; it needs git, cmake and a C++ compiler).
The weights are downloaded into ``--models`` once and checked against the catalog's SHA-256.
``--expand-probe`` also runs sd-cli once with the Expand add-on (the fal outpaint LoRA) on the
CPU backend, to see whether the runtime applies it there. It prints one JSON report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# Hide every GPU before anything can open one: the CPU route must not touch a card.
for name in ("CUDA_VISIBLE_DEVICES", "HIP_VISIBLE_DEVICES", "ROCR_VISIBLE_DEVICES"):
    os.environ[name] = ""
os.environ["GGML_VK_VISIBLE_DEVICES"] = ""

import psutil  # noqa: E402
from PIL import Image  # noqa: E402

from localsr.core import image_edit  # noqa: E402
from localsr.core.edit_memory import (  # noqa: E402
    GIB,
    on_device,
    plan_edit,
    read_edit_memory,
)


def fetch(entry: dict, directory: Path) -> Path:
    """The bundle file, downloaded once and checked against the catalog's checksum."""
    path = directory / entry["filename"]
    if path.is_file() and path.stat().st_size == entry["size_bytes"]:
        return path
    partial = path.with_suffix(path.suffix + ".part")
    digest = hashlib.sha256()
    print(f"downloading {entry['filename']} ({entry['size_bytes'] / GIB:.2f} GiB)", file=sys.stderr)
    request = urllib.request.Request(entry["download_url"], headers={"User-Agent": "localsr-check"})
    with urllib.request.urlopen(request, timeout=120) as source, partial.open("wb") as target:
        while chunk := source.read(8 * 1024**2):
            digest.update(chunk)
            target.write(chunk)
    if digest.hexdigest() != entry["sha256"]:
        partial.unlink()
        raise SystemExit(f"checksum mismatch: {entry['filename']}")
    partial.replace(path)
    return path


def test_photo(path: Path) -> None:
    """A deterministic 1024 x 768 photo-like picture: gradients and shapes, no download."""
    from PIL import ImageDraw

    image = Image.new("RGB", (1024, 768))
    pixels = image.load()
    for y in range(768):
        for x in range(1024):
            pixels[x, y] = (x * 255 // 1023, y * 255 // 767, 128)
    draw = ImageDraw.Draw(image)
    draw.ellipse((300, 200, 700, 600), fill=(200, 60, 40))
    draw.rectangle((80, 520, 320, 740), fill=(40, 120, 200))
    image.save(path)


class TreePeak:
    """Peak resident memory of this process's children together, sampled twice a second."""

    def __init__(self) -> None:
        self.peak = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def _run(self) -> None:
        me = psutil.Process()
        while not self._stop.wait(0.5):
            total = 0
            for child in me.children(recursive=True):
                try:
                    total += child.memory_info().rss
                except psutil.Error:
                    pass
            self.peak = max(self.peak, total)

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        self._thread.join()


def child_max_rss() -> int:
    """The largest peak RSS of any child waited for (the guard or sd-cli), in bytes."""
    if sys.platform == "win32":
        return 0  # no getrusage; the psutil sampler still measures the children
    import resource

    value = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return value if sys.platform == "darwin" else value * 1024


def run_edit(args, model: dict, bundle: Path, work: Path) -> dict:
    source = work / "source.png"
    test_photo(source)
    output = work / "edited.png"
    request = {
        "job_id": "klein-cpu-check",
        "model_id": model["model_id"],
        "prompt": args.prompt,
        "device": "cpu",
        "max_dimension": args.size,
        "edit_exact_size": True,
        "steps": model["default_steps"],
        "seed": 42,
        "runtime_path": str(args.runtime),
        "bundle_dir": str(bundle),
        "image_path": str(source),
        "output_path": str(output),
        "scratch_directory": str(work),
    }
    messages = []
    memory = read_edit_memory("cpu")
    plan = plan_edit(on_device(model, "cpu"), memory, args.size, exact_size=True)
    started = time.monotonic()
    with TreePeak() as tree:
        image_edit.run_edit_job(request, threading.Event(), messages.append)
    seconds = time.monotonic() - started
    done = json.loads(messages[-1].to_json())
    if done["type"] != "job_completed":
        raise SystemExit(f"the edit did not complete: {done}")
    with Image.open(output) as result:
        width, height = result.size
    return {
        "seconds_total": round(seconds, 1),
        "peak_rss_largest_child_bytes": child_max_rss(),
        "peak_rss_children_together_bytes": tree.peak,
        "planned_required_ram_bytes": plan.required_ram,
        "planned_reserve_bytes": plan.reserve_ram,
        "free_ram_before_bytes": memory.free_ram,
        "output_width": width,
        "output_height": height,
        "output_bytes": output.stat().st_size,
        "notes": done["data"].get("notes", ""),
        "output_path": str(output),
    }


def expand_probe(args, model: dict, bundle: Path, work: Path) -> dict:
    """sd-cli once with the Expand add-on on the CPU backend: does the runtime apply the LoRA?"""
    addon = image_edit.expand_addon(model["family"])
    lora = fetch(addon["files"][0], bundle)
    files = {entry["role"]: bundle / entry["filename"] for entry in model["files"]}
    files["lora"] = lora
    source = work / "source.png"
    output = work / "expand-probe.png"
    on_cpu = on_device(model, "cpu")
    plan = plan_edit(on_cpu, read_edit_memory("cpu"), 512, exact_size=True)
    command = image_edit.build_edit_command(
        args.runtime,
        on_cpu,
        files,
        source,
        output,
        "Fill the new area so it matches the photo.",
        plan,
        "cpu",
        addon["default_steps"],
        42,
        (512, 384),
        cfg_scale=addon["cfg_scale"],
    )
    import subprocess

    started = time.monotonic()
    completed = subprocess.run(command, capture_output=True, text=True)
    return {
        "returncode": completed.returncode,
        "seconds": round(time.monotonic() - started, 1),
        "output_bytes": output.stat().st_size if output.is_file() else 0,
        "lora_lines": [line for line in completed.stdout.splitlines() if "lora" in line.lower()][
            -8:
        ],
        "stderr_tail": completed.stderr.splitlines()[-8:],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--quant", choices=("Q4_0", "Q8_0"), default="Q4_0")
    parser.add_argument("--size", type=int, choices=(512, 768, 1024), default=512)
    parser.add_argument("--prompt", default="Make it a snowy winter scene.")
    parser.add_argument("--expand-probe", action="store_true")
    args = parser.parse_args()
    model = next(
        m
        for m in image_edit.edit_catalog()
        if m["family"] == "flux2-klein-4b" and m["quantization"] == args.quant
    )
    bundle = args.models.expanduser() / model["family"]
    bundle.mkdir(parents=True, exist_ok=True)
    for entry in model["files"]:
        fetch(entry, bundle)
    runtime_info = args.runtime.parent / "runtime.json"
    work = Path(tempfile.mkdtemp(prefix="klein-cpu-"))
    report = {
        "model_id": model["model_id"],
        "size": args.size,
        "host": platform.platform(),
        "cpu": platform.processor() or platform.machine(),
        "physical_cores": psutil.cpu_count(logical=False),
        "logical_cores": psutil.cpu_count(logical=True),
        "total_ram_bytes": psutil.virtual_memory().total,
        "threads_env": os.environ.get(image_edit.CPU_EDIT_THREADS_ENV, ""),
        "runtime": json.loads(runtime_info.read_text()) if runtime_info.is_file() else None,
    }
    report["edit"] = run_edit(args, model, bundle, work)
    if args.expand_probe:
        report["expand_probe"] = expand_probe(args, model, bundle, work)
    report["work"] = str(work)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
