"""Bounded LocalSR workload runner, cache/path isolation, and synthetic generators."""

from __future__ import annotations

import contextlib
import functools
import math
import os
import shutil
import statistics
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
_AUDIT_EVENTS = {
    "open",
    "os.listdir",
    "os.scandir",
    "os.mkdir",
    "os.rename",
    "os.replace",
    "os.remove",
    "os.rmdir",
    "os.chmod",
    "os.utime",
    "os.truncate",
    "shutil.rmtree",
    "shutil.move",
    "shutil.copyfile",
    "os.symlink",
    "os.link",
    "glob.glob",
}
_NET_EVENTS = {
    "socket.connect",
    "socket.connect_ex",
    "socket.sendto",
    "socket.getaddrinfo",
}
_AUDIT_INSTALLED = False


class TraceComplete(Exception):
    """Raised cleanly once the requested active tile window finishes."""


def _forbidden_user_roots() -> tuple[Path, ...]:
    home = Path.home().resolve()
    roots = [
        home / "Library" / "Application Support" / "LocalSR",
        home / "Library" / "Caches" / "LocalSR",
        home / "Pictures",
        home / ".local" / "share" / "LocalSR",
    ]
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        roots.append(Path(local_app).resolve() / "LocalSR")
    return tuple(roots)


def is_forbidden_path(
    candidate: str | bytes | os.PathLike[str], *, for_out_dir: bool = False
) -> bool:
    """Return True if ``candidate`` touches LocalSR user data, Pictures, or (for --out) repo/Library."""
    if isinstance(candidate, bytes):
        raw = candidate.decode("utf-8", errors="replace")
    else:
        raw = os.fspath(candidate)
    if not raw:
        return False
    norm = Path(os.path.normpath(raw if os.path.isabs(raw) else os.path.join(os.getcwd(), raw)))
    home = Path.home().resolve()
    if for_out_dir:
        out_forbidden = [
            REPO_ROOT.resolve(),
            home / "Library",
            home / "Pictures",
        ]
        for root in out_forbidden:
            if norm == root or norm.is_relative_to(root):
                return True
        return False

    for root in _forbidden_user_roots():
        root_str = str(root)
        norm_str = str(norm)
        if norm_str == root_str or norm_str.startswith(root_str):
            return True
    return False


def validate_out_dir(out_dir: Path, *, repo_root: Path = REPO_ROOT) -> Path:
    """Resolve and validate ``--out``, refusing repo, ~/Library, and ~/Pictures."""
    resolved = out_dir.expanduser().resolve()
    home = Path.home().resolve()
    forbidden = (repo_root.resolve(), home / "Library", home / "Pictures")
    for root in forbidden:
        if resolved == root or resolved.is_relative_to(root):
            raise ValueError(f"Refusing --out inside forbidden directory {root}: {resolved}")
    resolved.mkdir(parents=True, exist_ok=True)
    (resolved / "cache").mkdir(parents=True, exist_ok=True)
    (resolved / "raw").mkdir(parents=True, exist_ok=True)
    return resolved


def redirect_cache_env(out_dir: Path) -> dict[str, Path]:
    """Redirect all LocalSR cache and work env vars inside ``out_dir``."""
    cache_root = out_dir / "cache"
    mapping = {
        "LOCALSR_COREML_CACHE": cache_root / "coreml",
        "LOCALSR_ONNX_GATE_CACHE": cache_root / "onnx_gate",
        "LOCALSR_WORK_DIR": cache_root / "work",
        "LOCALSR_SPEED_TABLE": cache_root / "speeds.json",
        "LOCALSR_MODEL_DIR": cache_root / "models",
    }
    for key, path in mapping.items():
        if key != "LOCALSR_SPEED_TABLE":
            path.mkdir(parents=True, exist_ok=True)
        os.environ[key] = str(path)
    return mapping


def check_free_disk_gb(path: Path, min_gb: float = 6.0) -> float:
    """Check free disk space at ``path`` and refuse when below ``min_gb`` GiB."""
    probe = path.expanduser().resolve()
    while not probe.exists() and probe.parent != probe:
        probe = probe.parent
    free_gb = shutil.disk_usage(probe).free / (1024**3)
    if free_gb < min_gb:
        raise RuntimeError(
            f"Refusing trace: only {free_gb:.2f} GiB free at {probe} (require >= {min_gb:.1f} GiB)"
        )
    return round(free_gb, 2)


def peak_host_rss_mb() -> float | None:
    """Peak resident memory of this process in MiB: ``VmHWM`` on Linux (post-exec, independent of
    parent ``ru_maxrss``), ``ru_maxrss`` on macOS/other POSIX, the peak working set on Windows
    (which has no ``resource`` module), else None."""
    try:
        import resource
    except ImportError:
        try:
            import psutil

            peak = getattr(psutil.Process().memory_info(), "peak_wset", None)
        except Exception:  # noqa: BLE001 - psutil missing or refused: no number, no guess
            return None
        return None if peak is None else round(peak / (1024 * 1024), 1)
    if sys.platform == "linux":
        try:
            with open("/proc/self/status", encoding="utf-8") as status:
                for line in status:
                    if line.startswith("VmHWM:"):
                        return round(int(line.split()[1]) / 1024, 1)
        except (OSError, ValueError, IndexError):
            pass
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # ru_maxrss is in bytes on macOS and in KiB on Linux.
    return round(peak / (1024 * 1024 if sys.platform == "darwin" else 1024), 1)


def install_audit_hook(*, block_network: bool = True) -> None:
    """Install a process-wide sys.addaudithook blocking user LocalSR dirs, Pictures, and network."""
    global _AUDIT_INSTALLED
    if _AUDIT_INSTALLED:
        return

    def _hook(event: str, args: tuple[Any, ...]) -> None:
        if block_network and event in _NET_EVENTS:
            raise PermissionError(f"trace kit network guard blocked {event}")
        if event not in _AUDIT_EVENTS:
            return
        for val in args[:2]:
            if isinstance(val, (str, bytes, os.PathLike)) and is_forbidden_path(val):
                raise PermissionError(f"trace kit path guard blocked {event} on {val!r}")

    sys.addaudithook(_hook)
    _AUDIT_INSTALLED = True


def generate_synthetic_image(
    out_dir: Path,
    *,
    width: int = 1024,
    height: int = 1024,
) -> Path:
    """Generate a deterministic, high-detail PNG image inside ``out_dir/cache``."""
    import numpy as np
    from PIL import Image

    media_dir = out_dir / "cache" / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    png_path = media_dir / f"synthetic_{width}x{height}.png"
    if png_path.is_file():
        return png_path

    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    nx = xx / max(1, width - 1)
    ny = yy / max(1, height - 1)
    wave1 = np.sin(2.0 * math.pi * 11.0 * nx) * np.cos(2.0 * math.pi * 9.0 * ny)
    checker = (((xx // 8) + (yy // 8)) % 2).astype(np.float32) * 0.25
    rng = np.random.default_rng(20261212)
    grain = rng.normal(0.0, 0.04, size=(height, width)).astype(np.float32)
    r = np.clip(0.5 + 0.25 * wave1 + checker - 0.12 + grain, 0.0, 1.0)
    g = np.clip(
        0.5 + 0.25 * np.cos(2.0 * math.pi * 7.0 * (nx + ny)) + checker - 0.12 + grain, 0.0, 1.0
    )
    b = np.clip(
        0.5 + 0.25 * np.sin(2.0 * math.pi * 13.0 * (nx - ny)) + checker - 0.12 + grain, 0.0, 1.0
    )
    rgb = (np.stack([r, g, b], axis=-1) * 255.0).round().astype(np.uint8)
    Image.fromarray(rgb, mode="RGB").save(png_path)
    return png_path


def resolve_model(model_arg: str, out_dir: Path) -> tuple[Path, str]:
    """Resolve a checkpoint path or build a deterministic synthetic tiny model inside ``out_dir``."""
    candidate = Path(model_arg).expanduser()
    if candidate.is_file():
        return candidate.resolve(), candidate.stem

    import torch

    models_dir = out_dir / "cache" / "models"
    models_dir.mkdir(parents=True, exist_ok=True)
    key = model_arg.strip().lower()
    if key in ("synthetic-span", "span-tiny", "synthetic"):
        from safetensors.torch import save_model
        from spandrel.architectures.SPAN import SPAN

        path = models_dir / "synthetic_span_x4.safetensors"
        if not path.is_file():
            torch.manual_seed(0)
            net = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=4).eval()
            with torch.no_grad():
                for p in net.parameters():
                    p.mul_(0.3)
            save_model(net, str(path))
        return path, "synthetic_span_x4"
    if key in ("synthetic-esrgan", "esrgan-tiny"):
        from safetensors.torch import save_model
        from spandrel.architectures.ESRGAN import ESRGAN

        path = models_dir / "synthetic_esrgan_x4.safetensors"
        if not path.is_file():
            torch.manual_seed(0)
            net = ESRGAN(in_nc=3, out_nc=3, num_filters=8, num_blocks=1, scale=4).eval()
            with torch.no_grad():
                for p in net.parameters():
                    p.mul_(0.2)
            save_model(net, str(path))
        return path, "synthetic_esrgan_x4"

    raise FileNotFoundError(
        f"Model path not found: {model_arg!r}. Pass a local .pth/.safetensors path "
        "or 'synthetic-span' / 'synthetic-esrgan'."
    )


@dataclass
class PhaseHooks:
    """Optional phase callbacks invoked around tile execution inside the bounded loop."""

    on_job_begin: Callable[[], None] = lambda: None
    on_job_end: Callable[[], None] = lambda: None
    on_warmup_complete: Callable[[], None] = lambda: None
    on_tile_begin: Callable[[int, str], None] = lambda _idx, _detail: None
    on_tile_end: Callable[[int], None] = lambda _idx: None
    on_phase_begin: Callable[[str, str], None] = lambda _phase, _detail: None
    on_phase_end: Callable[[str], None] = lambda _phase: None
    on_step: Callable[[], None] = lambda: None


@dataclass
class TransferStats:
    """Lightweight host<->device tensor transfer counters from wrapped torch.Tensor.to/.cpu."""

    h2d_calls: int = 0
    h2d_bytes: int = 0
    d2h_calls: int = 0
    d2h_bytes: int = 0

    def summary_str(self, tiles: int) -> str:
        n = max(1, tiles)
        total_calls = self.h2d_calls + self.d2h_calls
        if total_calls == 0:
            return "unmeasured"
        h2d_mb = self.h2d_bytes / 1e6 / n
        d2h_mb = self.d2h_bytes / 1e6 / n
        return f"{total_calls / n:.1f} ({h2d_mb:.2f} H2D + {d2h_mb:.2f} D2H MB)"


@contextlib.contextmanager
def track_tensor_transfers(enabled: bool = True):
    """Count host<->device tensor copies without affecting CUDA/ROCm Kineto paths."""
    stats = TransferStats()
    if not enabled:
        yield stats
        return

    import torch

    orig_to = torch.Tensor.to
    orig_cpu = torch.Tensor.cpu

    @functools.wraps(orig_to)
    def wrapped_to(self, *args, **kwargs):
        src_type = self.device.type
        out = orig_to(self, *args, **kwargs)
        dst_type = out.device.type
        if src_type == "cpu" and dst_type != "cpu":
            stats.h2d_calls += 1
            stats.h2d_bytes += out.numel() * out.element_size()
        elif src_type != "cpu" and dst_type == "cpu":
            stats.d2h_calls += 1
            stats.d2h_bytes += out.numel() * out.element_size()
        return out

    @functools.wraps(orig_cpu)
    def wrapped_cpu(self, *args, **kwargs):
        src_type = self.device.type
        out = orig_cpu(self, *args, **kwargs)
        if src_type != "cpu":
            stats.d2h_calls += 1
            stats.d2h_bytes += out.numel() * out.element_size()
        return out

    torch.Tensor.to = wrapped_to  # type: ignore[method-assign]
    torch.Tensor.cpu = wrapped_cpu  # type: ignore[method-assign]
    try:
        yield stats
    finally:
        torch.Tensor.to = orig_to  # type: ignore[method-assign]
        torch.Tensor.cpu = orig_cpu  # type: ignore[method-assign]


@dataclass
class WorkloadResult:
    """Outputs and timings collected from a bounded LocalSR tile run."""

    model_name: str
    architecture: str
    device_used: str
    precision_used: str
    total_tiles_run: int
    active_tiles: int
    tile_wall_ms: dict[str, float] = field(default_factory=dict)
    active_window_ms: float = 0.0
    transfers: TransferStats = field(default_factory=TransferStats)
    extra: dict[str, Any] = field(default_factory=dict)


def _patch_method(owner: Any, attr: str, wrapper_fn: Callable[..., Any]) -> Callable[[], None]:
    orig = getattr(owner, attr)

    @functools.wraps(orig)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        return wrapper_fn(orig, *args, **kwargs)

    setattr(owner, attr, wrapped)
    return lambda: setattr(owner, attr, orig)


def run_bounded_workload(
    *,
    out_dir: Path,
    model_arg: str,
    device_str: str,
    precision_str: str = "auto",
    tile_size: int = 256,
    halo: int = 16,
    wait_tiles: int = 2,
    warmup_tiles: int = 0,
    active_tiles: int = 8,
    image_path: Path | None = None,
    neural_engine_enabled: bool = False,
    coreml_unit: str | None = None,
    hooks: PhaseHooks | None = None,
    count_transfers: bool = False,
    configure_engine: Callable[[Any, Any], None] | None = None,
) -> WorkloadResult:
    """Run LocalSR's InferenceEngine for ``wait + warmup + active`` tiles and stop cleanly."""
    src_path = str(REPO_ROOT / "src")
    if src_path not in sys.path:
        sys.path.insert(0, src_path)

    from localsr.core import coreml_runtime, inference, output_writer
    from localsr.core.image_io import ImageManager
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    phase_hooks = hooks or PhaseHooks()
    model_path, model_label = resolve_model(model_arg, out_dir)
    pre_active = wait_tiles + warmup_tiles
    total_target = pre_active + active_tiles

    if image_path is not None:
        img_file = image_path.expanduser().resolve()
    else:
        grid_side = max(2, int(math.ceil(math.sqrt(total_target))))
        dim = grid_side * tile_size
        img_file = generate_synthetic_image(out_dir, width=dim, height=dim)

    loaded = ImageManager().load(str(img_file), bit_depth=8)
    adapter = ModelAdapter()
    if model_path.suffix.lower() in (".pth", ".pt", ".ckpt"):
        import hashlib

        digest = hashlib.sha256(model_path.read_bytes()).hexdigest()
        adapter.approved_checkpoint = (str(model_path), digest)
    info = adapter.inspect(str(model_path))
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = neural_engine_enabled

    prev_override = coreml_runtime.COREML_UNITS_OVERRIDE
    if coreml_unit is not None:
        coreml_runtime.COREML_UNITS_OVERRIDE = {info.architecture: (coreml_unit,)}

    if configure_engine is not None:
        configure_engine(engine, info)

    # Load and warm model outside the active window.
    device, precision = engine.load_model(
        str(model_path), device_str, precision_str, info, safe_memory=False
    )

    state = {
        "completed": 0,
        "target": total_target,
        "pre_active": pre_active,
        "warmup_fired": False,
        "window_t0": 0.0,
        "window_t1": 0.0,
        "active_durations_ms": [],
        "tile_t0": 0.0,
    }

    restorers: list[Callable[[], None]] = []

    def wrap_infer(orig, self, *args, **kwargs):
        idx = state["completed"]
        phase_hooks.on_phase_begin("forward", f"tile={idx}")
        try:
            return orig(self, *args, **kwargs)
        finally:
            phase_hooks.on_phase_end("forward")

    def wrap_write(orig, self, *args, **kwargs):
        idx = state["completed"]
        phase_hooks.on_phase_begin("write", f"tile={idx}")
        try:
            return orig(self, *args, **kwargs)
        finally:
            phase_hooks.on_phase_end("write")

    restorers.append(_patch_method(InferenceEngine, "_infer_tile", wrap_infer))
    restorers.append(_patch_method(output_writer.OutputWriter, "write_tile", wrap_write))

    # Optional O3 async hooks if present on this branch.
    for async_cls_name in ("_GpuAhead", "_NeuralEngineAhead"):
        async_cls = getattr(inference, async_cls_name, None)
        if async_cls is not None and hasattr(async_cls, "predict"):
            restorers.append(
                _patch_method(
                    async_cls,
                    "predict",
                    lambda orig, self, *a, **kw: orig(self, *a, **kw),
                )
            )

    def tile_cb(event: str, *_cb_args: Any) -> None:
        if event == "started":
            idx = state["completed"]
            state["tile_t0"] = time.perf_counter()
            if idx == pre_active and not state["warmup_fired"]:
                state["warmup_fired"] = True
                phase_hooks.on_warmup_complete()
                state["window_t0"] = time.perf_counter()
            if idx >= pre_active:
                phase_hooks.on_tile_begin(idx, f"tile={idx}")
        elif event == "completed":
            idx = state["completed"]
            dt_ms = (time.perf_counter() - state["tile_t0"]) * 1000.0
            if idx >= pre_active:
                phase_hooks.on_tile_end(idx)
                state["active_durations_ms"].append(dt_ms)
                state["window_t1"] = time.perf_counter()
            state["completed"] += 1
            phase_hooks.on_step()
            if state["completed"] >= state["target"]:
                raise TraceComplete()

    tmp_work = out_dir / "cache" / "work" / f"run-{os.getpid()}"
    tmp_work.mkdir(parents=True, exist_ok=True)
    phase_hooks.on_job_begin()
    try:
        with track_tensor_transfers(enabled=count_transfers) as transfers:
            try:
                while state["completed"] < state["target"]:
                    writer = engine.process_image(
                        loaded,
                        info,
                        str(model_path),
                        device_str,
                        precision_str,
                        tile_size=tile_size,
                        halo=halo,
                        cancel_event=threading.Event(),
                        progress_callback=lambda *_a: None,
                        safe_memory=False,
                        tile_callback=tile_cb,
                        temporary_directory=str(tmp_work),
                    )
                    writer.cleanup()
            except TraceComplete:
                pass
    finally:
        phase_hooks.on_job_end()
        for restore in reversed(restorers):
            restore()
        coreml_runtime.COREML_UNITS_OVERRIDE = prev_override

    active_count = len(state["active_durations_ms"])
    ordered = sorted(state["active_durations_ms"])
    wall_stats: dict[str, float] = {}
    if ordered:
        idx90 = min(len(ordered) - 1, max(0, int(0.9 * (len(ordered) - 1))))
        wall_stats = {
            "median": round(statistics.median(ordered), 2),
            "p90": round(ordered[idx90], 2),
            "min": round(ordered[0], 2),
            "max": round(ordered[-1], 2),
            "mean": round(statistics.fmean(ordered), 2),
        }

    window_ms = (
        (state["window_t1"] - state["window_t0"]) * 1000.0
        if state["window_t1"] > state["window_t0"]
        else sum(ordered)
    )

    return WorkloadResult(
        model_name=model_label,
        architecture=info.architecture,
        device_used=str(device),
        precision_used=str(precision),
        total_tiles_run=state["completed"],
        active_tiles=active_count,
        tile_wall_ms=wall_stats,
        active_window_ms=round(window_ms, 2),
        transfers=transfers,
    )
