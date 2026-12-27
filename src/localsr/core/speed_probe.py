"""Speed probe: time installed models on this computer, for the app's time estimates.

It reuses the benchmark's way of loading and timing (``benchmark_v3``) without the CPU reference
check, which is the leaderboard's job. It never downloads anything: a model that is not
installed answers "missing".

Per item: the cold load (timed), one warm pass, then timed passes over a scene of 2 x 2 tiles
until there are at least ``MIN_PASSES`` of them and ``MIN_SECONDS`` have gone by, and never more
than ``CAP_SECONDS`` of timed passes. A fixed-size model (DDColor, BiRefNet) times one run. A
Kandinsky bundle runs exactly one 1024 px output tile (too slow for more) after its load.
"""

from __future__ import annotations

import math
import statistics
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import numpy as np
import torch

from .benchmark_v2 import (
    PROGRESS_INTERVAL_SECONDS,
    SceneSpec,
    _scene_tensor,
    _synchronize,
    coefficient_of_variation,
)
from .model_catalog import file_stamp
from .tiling import generate_tiles

MIN_PASSES = 3
MIN_SECONDS = 2.0
CAP_SECONDS = 8.0
DEFAULT_TILE = 256
DEFAULT_HALO = 16
# Output pixels of a fixed-size model's one pass are its input: the side it works at.
FIXED_SIDE = {"DDColor": 512, "BiRefNet": 1024}
KANDINSKY_TILE = 1024

OK = "ok"
MISSING = "missing"
ROUTE_REJECTED = "route_rejected"
FAILED = "failed"

ProbePreview = Callable[[SceneSpec, torch.Tensor, np.ndarray], None]


@dataclass(frozen=True)
class CheckpointIdentity:
    model_sha256: str
    catalog_revision: str
    files: tuple[tuple[Path, tuple[int, int, int, int, int]], ...]

    @classmethod
    def capture(
        cls, digest: str | None, revision: str, paths: Iterable[Path]
    ) -> CheckpointIdentity | None:
        if not digest:
            return None
        try:
            files = tuple((path, file_stamp(path.stat())) for path in paths)
        except OSError:
            return None
        return cls(digest, revision, files) if files else None

    def unchanged(self) -> bool:
        try:
            return all(file_stamp(path.stat()) == stamp for path, stamp in self.files)
        except OSError:
            return False


@dataclass(frozen=True)
class ProbeItem:
    """One model to time, as the request names it."""

    model_id: str
    kind: str  # "tiled", "fixed" or "kandinsky"
    device: str
    precision: str
    path: str = ""
    bundle: str = ""
    tile: int = DEFAULT_TILE
    halo: int = DEFAULT_HALO
    neural_engine: bool = False
    factor: int = 4
    # Set by benchmark planning, never by a speed probe request.
    checkpoint: CheckpointIdentity | None = None

    @classmethod
    def from_request(cls, data: dict[str, Any]) -> ProbeItem:
        return cls(
            model_id=str(data["model_id"]),
            kind=str(data["kind"]),
            device=str(data["device"]),
            precision=str(data["precision"]),
            path=str(data.get("path") or ""),
            bundle=str(data.get("bundle") or ""),
            tile=int(data.get("tile") or DEFAULT_TILE),
            halo=int(data["halo"]) if "halo" in data else DEFAULT_HALO,
            neural_engine=bool(data.get("neural_engine", False)),
            factor=int(data.get("factor") or 4),
        )


class KandinskyRunner(Protocol):
    """The generative bundle's side of a probe (kept apart so no test needs the real one)."""

    def load(self, item: ProbeItem, directory: str) -> Any: ...

    def run_one_tile(
        self, handle: Any, item: ProbeItem
    ) -> tuple[torch.Tensor, np.ndarray] | None: ...

    def resolved(self, handle: Any) -> tuple[str, str]: ...


class NotTimed(Exception):
    """A model this probe will not time; the text is shown as the row's reason."""


class EngineKandinsky:
    """The real generative bundle: admission and load as a job does them, then one 1024 px
    output tile of a flat test picture."""

    def __init__(self, engine: Any, cancel_event: threading.Event, status: Any = None) -> None:
        self.engine = engine
        self.cancel_event = cancel_event
        self.status = status
        self.admission: Any = None

    def load(self, item: ProbeItem, directory: str) -> Any:
        from . import kandinsky_sr

        model = kandinsky_sr.photo_model(item.model_id)
        if model is None:
            raise NotTimed("This is not a Kandinsky model of the library.")
        loaded = self.engine.loaded_entry(str(directory))
        if loaded is not None and item.checkpoint is not None:
            # Kandinsky's cache is keyed by directory. This timing must use the verified files.
            self.engine.release_model(str(directory))
            loaded = None
        self.admission = kandinsky_sr.admit(
            model,
            item.device,
            item.precision,
            loaded_on=loaded[1] if loaded is not None else None,
        )
        return kandinsky_sr.load(
            self.engine,
            model,
            Path(directory),
            self.admission,
            cancel_event=self.cancel_event,
            status=self.status,
        )

    def run_one_tile(self, handle: Any, item: ProbeItem) -> tuple[torch.Tensor, np.ndarray]:
        from localsr.image_models.kandinsky_sr import DEFAULT_CREATIVITY

        from . import kandinsky_sr

        scene = _kandinsky_scene(item)
        picture = _scene_tensor(scene)
        side = scene.width
        target = np.zeros((3, side * item.factor, side * item.factor), dtype=np.uint8)
        kandinsky_sr.run_into(
            handle,
            picture,
            item.factor,
            DEFAULT_CREATIVITY,
            target,
            cancel_event=self.cancel_event,
        )
        return picture, target

    def resolved(self, handle: Any) -> tuple[str, str]:
        admission = self.admission
        if admission is None:
            return "", ""
        return admission.backend_id, str(admission.compute_dtype).removeprefix("torch.")


def _unit_of(item: ProbeItem) -> str:
    return {"tiled": "out_mp", "fixed": "run", "kandinsky": "tile1024"}[item.kind]


def _row(
    item: ProbeItem,
    job_id: str,
    status: str,
    reason: str = "",
    *,
    backend: str = "",
    precision: str = "",
    seconds: float | None = None,
    samples: int = 0,
    cv_percent: float | None = None,
    load_seconds: float | None = None,
) -> dict[str, Any]:
    return {
        "job_id": job_id,
        "model_id": item.model_id,
        "device": item.device,
        "backend": backend,
        "precision": precision or item.precision,
        "tile": item.tile if item.kind == "tiled" else 0,
        "halo": item.halo if item.kind == "tiled" else 0,
        "unit": _unit_of(item),
        "seconds": seconds,
        "samples": samples,
        "cv_percent": cv_percent,
        "load_seconds": load_seconds,
        "status": status,
        "reason": reason,
        "neural_engine": item.neural_engine,
    }


def _is_route_rejection(error: BaseException) -> bool:
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        if type(current).__name__ in {"GpuRouteRejected", "KandinskyRefused"}:
            return True
        seen.add(id(current))
        current = current.__cause__ or current.__context__
    return False


def _reject_text(error: BaseException) -> str:
    if type(error).__name__ == "KandinskyRefused":
        return str(error)
    return "This graphics device did not give the same result as the CPU, so LocalSR does not use it for this model."


def timed_passes(
    run_pass: Callable[[], None],
    *,
    clock: Callable[[], float],
    cancel_event: threading.Event,
    sync: Callable[[], None] = lambda: None,
    minimum_passes: int = MIN_PASSES,
    minimum_seconds: float = MIN_SECONDS,
    cap_seconds: float = CAP_SECONDS,
) -> list[float]:
    """Seconds of each timed pass: at least one, then until ``minimum_passes`` and
    ``minimum_seconds`` are reached, and no new pass once ``cap_seconds`` have gone by."""
    timings: list[float] = []
    started = clock()
    while True:
        if cancel_event.is_set():
            raise InterruptedError("speed probe cancelled")
        sync()
        t0 = clock()
        run_pass()
        sync()
        timings.append(max(1e-9, clock() - t0))
        elapsed = clock() - started
        if elapsed >= cap_seconds:
            break
        if len(timings) >= minimum_passes and elapsed >= minimum_seconds:
            break
    return timings


def _summary(timings: list[float], units: float) -> tuple[float, float | None]:
    """Seconds per unit (median of the passes) and the spread as a percentage, if known."""
    per_unit = statistics.median(timings) / units
    cv = coefficient_of_variation(timings)
    return per_unit, (round(cv * 100.0, 2) if math.isfinite(cv) else None)


def _resolved(engine: Any, path: str) -> tuple[str, str]:
    backend_of = getattr(engine, "backend_of", None)
    found = backend_of(path) if callable(backend_of) else None
    if isinstance(found, tuple) and len(found) == 2 and all(isinstance(v, str) for v in found):
        return found[0].split(":", 1)[0], found[1]
    return "", ""


def _show_single_tile(
    callback: Callable[..., None],
    scene: SceneSpec,
    scale: int,
    pixels: np.ndarray | None = None,
) -> None:
    tile = next(generate_tiles(scene.width, scene.height, scene.tile_size, 0, scale))
    done = int(pixels is not None)
    callback(
        scene,
        scale,
        "completed" if done else "started",
        tile,
        pixels,
        done,
        1,
        tile.out_w,
        tile.out_h,
        scene.tile_size,
    )


def _probe_loaded_model(
    item: ProbeItem,
    job_id: str,
    path: str,
    *,
    engine: Any,
    model_adapter: Any,
    cancel_event: threading.Event,
    clock: Callable[[], float],
    minimum_seconds: float,
    cap_seconds: float,
    tile_callback: Callable[..., None] | None,
    preview_callback: ProbePreview | None,
    progress_callback: Callable[[int, float], None] | None = None,
) -> dict[str, Any]:
    info = model_adapter.inspect(path)
    scale = int(getattr(info, "scale", 1) or 1)
    started = clock()
    engine.neural_engine_enabled = item.neural_engine
    torch_device, dtype = engine.load_model(path, item.device, item.precision, info)
    load_seconds = clock() - started
    backend, precision = _resolved(engine, path)

    def sync() -> None:
        _synchronize(torch_device)

    architecture = str(getattr(info, "architecture", ""))
    fixed = item.kind == "fixed"
    if fixed:
        side = FIXED_SIDE.get(architecture)
        if side is None:
            return _row(
                item, job_id, FAILED, f"{architecture or 'This model'} is not a fixed-size model."
            )
        scene = SceneSpec("probe-fixed", side, side, side, "probe")
        scale = 1
        units = 1.0
    else:
        side = 2 * item.tile
        scene = SceneSpec("probe-2x2", side, side, item.tile, "probe")
        units = (side * scale) ** 2 / 1e6
    source = _scene_tensor(scene)

    def run_pass(
        tile_events: Callable[..., None] | None = None,
        tile_progress: Callable[[int, int, int], None] | None = None,
    ) -> Any:
        if fixed and architecture == "BiRefNet":
            rgb = source.unsqueeze(0).to(device=torch_device, dtype=dtype)
            with torch.inference_mode():
                out = engine.active_model(rgb)
            if tile_progress is not None:
                tile_progress(1, 1, scene.tile_size)
            return out
        return engine.process_frame(
            img_tensor=source,
            model_info=info,
            tile_size=scene.tile_size,
            halo=0 if fixed else item.halo,
            cancel_event=cancel_event,
            progress_callback=tile_progress or (lambda *_args: None),
            safe_memory=False,
            device=torch_device,
            **({"tile_callback": tile_events} if tile_events is not None else {}),
        )

    render_seconds = 0.0
    last_progress_at = time.monotonic()
    high_water = 0.0

    def emit_progress(completed: int, fraction: float) -> None:
        nonlocal last_progress_at, high_water
        if progress_callback is None:
            return
        now = time.monotonic()
        if now - last_progress_at < PROGRESS_INTERVAL_SECONDS:
            return
        last_progress_at = now
        high_water = max(high_water, min(0.99, fraction))
        progress_callback(completed, high_water)

    def render_tile(*args) -> None:
        assert tile_callback is not None
        nonlocal render_seconds
        started = clock()
        tile_callback(scene, scale, *args)
        render_seconds += clock() - started

    # One warm pass (compiling, caches), not timed. A pass that alone fills the cap is the
    # sample: another would double a wait of minutes. Keep rendering out of that sample too.
    if cancel_event.is_set():
        raise InterruptedError("speed probe cancelled")
    if fixed and tile_callback is not None:
        _show_single_tile(tile_callback, scene, scale)
    sync()
    warm_started = clock()
    output = run_pass(
        render_tile if tile_callback is not None and not fixed else None,
        (
            lambda done, total, *_rest: (
                emit_progress(0, 0.25 * (done / max(1, total)))
                if progress_callback is not None
                else None
            )
        )
        if progress_callback is not None
        else None,
    )
    sync()
    warm = max(1e-9, clock() - warm_started - render_seconds)
    if fixed and architecture == "BiRefNet" and (tile_callback or preview_callback):
        mask = output.sigmoid().squeeze().mul(255).round().byte().cpu().numpy()
        output = np.stack([mask] * 3)
    if fixed and tile_callback is not None:
        _show_single_tile(tile_callback, scene, scale, output)
    if preview_callback is not None:
        preview_callback(scene, source, output)
    del output
    last_progress_at = time.monotonic()
    if warm >= cap_seconds and not fixed:
        timings = [warm]
    elif fixed:
        timings = timed_passes(
            run_pass,
            clock=clock,
            cancel_event=cancel_event,
            sync=sync,
            minimum_passes=1,
            minimum_seconds=0.0,
        )
    else:
        timed_started = clock()
        passes_done = 0

        def run_timed_pass() -> None:
            nonlocal passes_done

            def on_tile(done: int, total: int, *_rest: object) -> None:
                elapsed = max(0.0, clock() - timed_started)
                tile_frac = done / max(1, total)
                frac = max(
                    min(1.0, elapsed / max(1e-9, cap_seconds)),
                    min(
                        elapsed / max(1e-9, minimum_seconds),
                        (passes_done + tile_frac) / max(1, MIN_PASSES),
                    ),
                )
                emit_progress(passes_done, 0.25 + 0.74 * min(1.0, frac))

            run_pass(tile_progress=on_tile if progress_callback is not None else None)
            passes_done += 1

        timings = timed_passes(
            run_timed_pass,
            clock=clock,
            cancel_event=cancel_event,
            sync=sync,
            minimum_seconds=minimum_seconds,
            cap_seconds=cap_seconds,
        )
    seconds, cv_percent = _summary(timings, units)
    return _row(
        item,
        job_id,
        OK,
        backend=backend,
        precision=precision,
        seconds=round(seconds, 6),
        samples=len(timings),
        cv_percent=cv_percent,
        load_seconds=round(load_seconds, 3),
    )


def _kandinsky_scene(item: ProbeItem) -> SceneSpec:
    side = KANDINSKY_TILE // item.factor
    return SceneSpec("probe-kandinsky", side, side, side, "probe")


def _probe_kandinsky(
    item: ProbeItem,
    job_id: str,
    directory: str,
    *,
    runner: KandinskyRunner,
    clock: Callable[[], float],
    tile_callback: Callable[..., None] | None,
    preview_callback: ProbePreview | None,
    progress_callback: Callable[[int, float], None] | None = None,
) -> dict[str, Any]:
    started = clock()
    handle = runner.load(item, directory)
    load_seconds = clock() - started
    scene = _kandinsky_scene(item)
    if tile_callback is not None:
        _show_single_tile(tile_callback, scene, item.factor)
    t0 = clock()
    render = runner.run_one_tile(handle, item)
    seconds = max(1e-9, clock() - t0)
    if render is not None:
        source, output = render
        if tile_callback is not None:
            _show_single_tile(tile_callback, scene, item.factor, output)
        if preview_callback is not None:
            preview_callback(scene, source, output)
    backend, precision = runner.resolved(handle)
    return _row(
        item,
        job_id,
        OK,
        backend=backend,
        precision=precision,
        seconds=round(seconds, 6),
        samples=1,
        load_seconds=round(load_seconds, 3),
    )


def probe_item(
    item: ProbeItem,
    job_id: str,
    *,
    engine: Any,
    model_adapter: Any,
    resolve: Callable[[ProbeItem], str],
    kandinsky: KandinskyRunner | None,
    cancel_event: threading.Event,
    clock: Callable[[], float] = time.perf_counter,
    fatal: Callable[[BaseException], bool] = lambda _error: False,
    minimum_seconds: float = MIN_SECONDS,
    cap_seconds: float = CAP_SECONDS,
    tile_callback: Callable[..., None] | None = None,
    preview_callback: ProbePreview | None = None,
    progress_callback: Callable[[int, float], None] | None = None,
) -> dict[str, Any]:
    """The message data for one item. Cancelling raises InterruptedError; a failure that
    ``fatal`` names (the device was lost) is raised too, every other one is a row."""
    try:
        try:
            location = resolve(item)
        except FileNotFoundError:
            return _row(item, job_id, MISSING, "This model is not installed, so it was not timed.")
        if cancel_event.is_set():
            raise InterruptedError("speed probe cancelled")
        if item.kind == "kandinsky":
            if kandinsky is None:
                return _row(item, job_id, FAILED, "Kandinsky cannot be timed by this engine.")
            return _probe_kandinsky(
                item,
                job_id,
                location,
                runner=kandinsky,
                clock=clock,
                tile_callback=tile_callback,
                preview_callback=preview_callback,
            )
        return _probe_loaded_model(
            item,
            job_id,
            location,
            engine=engine,
            model_adapter=model_adapter,
            cancel_event=cancel_event,
            clock=clock,
            minimum_seconds=minimum_seconds,
            cap_seconds=cap_seconds,
            tile_callback=tile_callback,
            preview_callback=preview_callback,
            progress_callback=progress_callback,
        )
    except InterruptedError:
        raise
    except Exception as error:  # noqa: BLE001 - one model failing must not end the probe
        if fatal(error):
            raise
        if _is_route_rejection(error):
            return _row(item, job_id, ROUTE_REJECTED, _reject_text(error))
        if isinstance(error, NotTimed):
            return _row(item, job_id, FAILED, str(error))
        return _row(item, job_id, FAILED, f"Timing failed: {error}")


def run_speed_probe(
    items: Iterable[ProbeItem],
    job_id: str,
    *,
    engine: Any,
    model_adapter: Any,
    resolve: Callable[[ProbeItem], str],
    kandinsky: KandinskyRunner | None,
    cancel_event: threading.Event,
    send_item: Callable[[dict[str, Any]], None],
    clock: Callable[[], float] = time.perf_counter,
    fatal: Callable[[BaseException], bool] = lambda _error: False,
    minimum_seconds: float = MIN_SECONDS,
    cap_seconds: float = CAP_SECONDS,
    on_start: Callable[[ProbeItem], None] | None = None,
    tile_callback: Callable[..., None] | None = None,
    preview_callback: ProbePreview | None = None,
) -> tuple[int, bool]:
    """Time each item in order and hand its row to ``send_item`` as soon as it is done, so a
    cancel keeps what is finished. Returns (items sent, cancelled)."""
    sent = 0
    previous_neural_engine = getattr(engine, "neural_engine_enabled", True)
    try:
        for item in items:
            if cancel_event.is_set():
                return sent, True
            if on_start is not None:
                on_start(item)
            try:
                row = probe_item(
                    item,
                    job_id,
                    engine=engine,
                    model_adapter=model_adapter,
                    resolve=resolve,
                    kandinsky=kandinsky,
                    cancel_event=cancel_event,
                    clock=clock,
                    fatal=fatal,
                    minimum_seconds=minimum_seconds,
                    cap_seconds=cap_seconds,
                    tile_callback=tile_callback,
                    preview_callback=preview_callback,
                )
            except InterruptedError:
                return sent, True
            except Exception as error:
                error.items_sent = sent  # type: ignore[attr-defined]
                raise
            send_item(row)
            sent += 1
    finally:
        engine.neural_engine_enabled = previous_neural_engine
    return sent, False
