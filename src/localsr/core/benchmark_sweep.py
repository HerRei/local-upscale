"""The architecture sweep: how fast this computer runs each kind of model LocalSR ships.

Not part of the score, and revisioned on its own (``SWEEP_REVISION``; docs/benchmark.md). It
runs after the score, on copies of the score's rows, so it can never change a score.

Each profile in ``benchmark_profiles.json.gz`` is the shape manifest of one or more catalog
checkpoints (made by scripts/make_benchmark_workloads.py from the real files), filled with
generated weights (`synthetic_weights`). The sweep writes one profile at a time to a temporary
file, times it with the speed probe on the device and route an Auto job would use (Auto
precision, the live gates), sends the row, and deletes the file. A catalog model whose
checkpoint has that shape then gets an estimate from this computer, downloaded or not
(desktop estimate.rs, source "arch").

Rows are ``model_id = "arch-<profile id>"`` with ``model_sha256`` = the profile's content
digest, which the catalog carries as ``bench_profile_digest``.
"""

from __future__ import annotations

import dataclasses
import gc
import gzip
import json
import shutil
import tempfile
import time
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

import psutil
import torch

from . import speed_probe
from .inference import _clear_device_cache
from .output_writer import default_work_directory, is_unsafe_work_directory
from .synthetic_weights import build_state, write_safetensors

SWEEP_REVISION = 1
PROFILES_FILE = Path(__file__).with_name("benchmark_profiles.json.gz")
ID_PREFIX = "arch-"
SWEEP_DIR_PREFIX = "localsr-sweep-"
# The whole benchmark should stay within about ten minutes: the sweep gets what the score
# left of TOTAL_SECONDS, at most BUDGET_SECONDS.
BUDGET_SECONDS = 240.0
TOTAL_SECONDS = 600.0
# Timed passes per profile (the benchmark's model-speed rules).
MINIMUM_SECONDS = 2.0
CAP_SECONDS = 4.0
# A profile is timed only if about this much memory stays free beside it.
RESERVE_BYTES = 1536 * 1024 * 1024
# Tiles a profile may be timed at, largest first; each has its measured memory peak.
PROBE_TILES = (256, 128)
# Programs for the Neural Engine are converted on first use and kept; keep that to small nets.
NEURAL_ENGINE_MAX_BYTES = 80 * 1024 * 1024


@lru_cache(maxsize=1)
def profiles() -> dict:
    with gzip.open(PROFILES_FILE, "rt", encoding="utf-8") as handle:
        return json.load(handle)


def profile_bytes(profile: dict) -> int:
    total = 0
    for entry in profile["entries"]:
        count = 1
        for dim in entry["shape"]:
            count *= int(dim)
        total += 4 * count
    return total


def probe_tile(profile: dict, device: str) -> int | None:
    """The largest of PROBE_TILES whose measured peak fits (``fits_memory``), or None."""
    peaks = profile.get("peak_bytes") or {}
    for tile in PROBE_TILES:
        peak = int(peaks.get(str(tile)) or 0)
        if peak > 0 and fits_memory(profile, device, peak):
            return tile
    return None


def fits_memory(profile: dict, device: str, peak: int) -> bool:
    """A measured peak (``peak_bytes``: timing the profile on one tile size, on an Apple GPU,
    scripts/make_benchmark_workloads.py profile-memory) with a quarter more, and at least the
    weights three times over (file, model, a converted copy) and 512 MB, must leave
    RESERVE_BYTES free, use at most a quarter of RAM, and fit the GPU's free memory."""
    need = max(peak + peak // 4, 3 * profile_bytes(profile) + 512 * 1024 * 1024)
    memory = psutil.virtual_memory()
    if need > min(memory.total // 4, memory.available - RESERVE_BYTES):
        return False
    if device.startswith("cuda") and torch.cuda.is_available():
        try:
            free, _total = torch.cuda.mem_get_info(torch.device(device))
        except (RuntimeError, ValueError):
            return False
        return need <= free - RESERVE_BYTES // 2
    return True


def _empty_cache(device: str) -> None:
    try:
        target = torch.device(device)
    except (RuntimeError, ValueError):
        return  # an ONNX route (DirectML, OpenVINO) has no PyTorch cache to empty
    _clear_device_cache(target)


def predicted_seconds(profile: dict, rows: list[dict], device: str) -> float | None:
    """One pass of the probe scene on ``device``, from the score's heavy part on it and the
    catalog's relative times (Real-ESRGAN x4 = 1; RealPLKSR, the heavy part, is 0.6)."""
    relative = float(profile.get("relative_time") or 0.0)
    heavy = next((r for r in rows if r.get("preset") == "best" and r.get("device") == device), None)
    if relative <= 0 or heavy is None or not heavy.get("seconds_per_input_mp"):
        return None
    per_output_mp = float(heavy["seconds_per_input_mp"]) / 16.0 * relative / 0.6
    side = 2 * speed_probe.DEFAULT_TILE * int(profile["scale"])
    return per_output_mp * side * side / 1e6


def plan(rows: list[dict], devices: list[dict]) -> list[speed_probe.ProbeItem]:
    """Profiles cheapest first on the device the score recommends (its GPU when that is the
    Neural Engine), plus the Neural Engine for the small nets Core ML takes there."""
    from .coreml_runtime import COMPUTE_UNITS, NEURAL_ENGINE

    recommended = next((r["device"] for r in rows if r.get("recommended")), None)
    entry = next((d for d in devices if d["id"] == recommended), None)
    if entry is None:
        entry = next((d for d in devices if d["type"] != "cpu"), None) or devices[0]
    base = str(entry["base_device_id"])
    neural = next((d for d in devices if d.get("neural_engine")), None)
    items = []
    ordered = sorted(
        profiles()["profiles"].items(),
        key=lambda kv: (float(kv[1].get("relative_time") or 99.0), kv[0]),
    )
    for profile_id, profile in ordered:
        common = {
            "model_id": ID_PREFIX + profile_id,
            "kind": "tiled",
            "precision": "auto",
            "tile": speed_probe.DEFAULT_TILE,
            "halo": int(profile["halo"]),
        }
        items.append(speed_probe.ProbeItem(device=base, neural_engine=False, **common))
        if (
            neural is not None
            and NEURAL_ENGINE in COMPUTE_UNITS.get(str(profile["architecture"]), ())
            and not profile.get("shared_tile_statistics")
            and profile_bytes(profile) <= NEURAL_ENGINE_MAX_BYTES
        ):
            items.append(speed_probe.ProbeItem(device=base, neural_engine=True, **common))
    return items


def after_score(
    devices: list[dict],
    *,
    model_speed_callback: Callable[[dict], None] | None = None,
    work_directory: Path | None = None,
) -> tuple[Callable, int]:
    """The ``after_score`` step for run_benchmark_v4 and the number of stages it adds."""
    count = len(plan([], devices))

    def sweep(ctx, rows: list[dict]) -> dict:
        return run_sweep(
            ctx,
            rows,
            devices,
            model_speed_callback=model_speed_callback,
            work_directory=work_directory,
        )

    return sweep, count


def _cleanup_stale_sweep_dirs(work_directory: Path) -> int:
    """Remove leftover ``localsr-sweep-*`` folders older than this process inside ``work_directory``."""
    try:
        resolved = work_directory.resolve(strict=True)
    except OSError:
        return 0
    if is_unsafe_work_directory(resolved):
        return 0
    cutoff = psutil.Process().create_time()
    removed = 0
    for candidate in resolved.glob(f"{SWEEP_DIR_PREFIX}*"):
        try:
            if (
                candidate.is_symlink()
                or not candidate.is_dir()
                or candidate.lstat().st_mtime >= cutoff
            ):
                continue
            shutil.rmtree(candidate)
            removed += 1
        except OSError:
            continue
    return removed


def _unlink_tolerantly(path: Path) -> None:
    """Remove a temporary weights file; on Windows a mapped file can reject unlink briefly."""
    for attempt in range(3):
        try:
            path.unlink(missing_ok=True)
            return
        except PermissionError:
            if attempt == 2:
                return
            gc.collect()
            time.sleep(0.05)
        except OSError:
            return


def run_sweep(
    ctx,
    rows: list[dict],
    devices: list[dict],
    *,
    model_speed_callback: Callable[[dict], None] | None = None,
    work_directory: Path | None = None,
) -> dict:
    """Time every profile that fits the budget and memory; returns the result's fields."""
    started = ctx.clock()
    budget = max(0.0, min(BUDGET_SECONDS, TOTAL_SECONDS - (started - ctx.started_at)))
    by_id = profiles()["profiles"]
    sent: list[dict] = []
    base_index = ctx.stage_index
    root = Path(work_directory) if work_directory is not None else default_work_directory()
    root.mkdir(parents=True, exist_ok=True)
    _cleanup_stale_sweep_dirs(root)
    folder = Path(tempfile.mkdtemp(prefix=SWEEP_DIR_PREFIX, dir=root))
    previous_neural_engine = getattr(ctx.engine, "neural_engine_enabled", True)
    items = plan(rows, devices)
    # The score's models and caches go first: the memory check below reads what is free.
    free_all = getattr(ctx.engine, "release_under_memory_pressure", None)
    if callable(free_all):
        free_all()
    if items:
        _empty_cache(items[0].device)
    try:
        for index, item in enumerate(items):
            if ctx.cancel_event.is_set():
                raise InterruptedError("benchmark cancelled")
            profile_id = item.model_id.removeprefix(ID_PREFIX)
            profile = by_id[profile_id]
            ctx.stage_index = base_index + index
            route = "neural-engine" if item.neural_engine else item.device
            stage = f"models:{route}:{item.model_id}"
            remaining = budget - (ctx.clock() - started)
            guess = predicted_seconds(profile, rows, item.device)
            # One warm pass, then passes until CAP_SECONDS (or the warm pass alone if longer).
            cost = None if guess is None else guess + max(guess, CAP_SECONDS)
            tile = probe_tile(profile, item.device)
            if remaining <= 0 or (cost is not None and cost > remaining) or tile is None:
                continue
            item = dataclasses.replace(item, tile=tile)
            ctx.emit("started", stage)
            path = folder / f"{profile_id}.safetensors"
            if not path.exists():
                write_safetensors(build_state(profile["entries"]), path)
            row = speed_probe.probe_item(
                item,
                "benchmark-sweep",
                engine=ctx.engine,
                model_adapter=ctx.model_adapter,
                resolve=lambda _item, path=path: str(path),
                kandinsky=None,
                cancel_event=ctx.cancel_event,
                clock=ctx.clock,
                minimum_seconds=MINIMUM_SECONDS,
                cap_seconds=CAP_SECONDS,
                progress_callback=lambda done, frac, stage=stage: ctx.emit(
                    "progress", stage, completed=done, fraction=frac
                ),
            )
            if item.neural_engine:
                from .coreml_runtime import NEURAL_ENGINE

                model = getattr(ctx.engine, "active_model", None)
                if getattr(getattr(model, "model", None), "active_unit", None) != NEURAL_ENGINE:
                    row.update(status=speed_probe.FAILED, seconds=None, samples=0)
                    row["reason"] = "The Neural Engine was not used for this kind of model."
            row = {key: value for key, value in row.items() if key != "job_id"}
            row["measured_at"] = int(time.time())
            row["requested_precision"] = item.precision
            if row["status"] == speed_probe.OK:
                row["model_sha256"] = profile["digest"]
            sent.append(row)
            if model_speed_callback is not None:
                model_speed_callback(row)
            ctx.emit("completed", stage, fraction=1.0)
            # The Neural Engine item of the same profile comes next and reuses the file.
            following = items[index + 1].model_id if index + 1 < len(items) else None
            if following != item.model_id:
                ctx.engine.release_model(str(path))
                _empty_cache(item.device)
                _unlink_tolerantly(path)
    finally:
        ctx.engine.neural_engine_enabled = previous_neural_engine
        shutil.rmtree(folder, ignore_errors=True)
    return {"model_speeds": sent, "sweep_revision": SWEEP_REVISION}


__all__ = ["SWEEP_REVISION", "after_score", "plan", "probe_tile", "profiles", "run_sweep"]
