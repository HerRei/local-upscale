import functools
import gc
import json
import logging
import math
import os
import threading
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

import numpy as np
import torch
import torch.nn.functional as F

from .memory_errors import DeviceOutOfMemoryError
from .model_catalog import file_stamp
from .output_writer import OutputWriter
from .tile_statistics import TileStatistics, has_group_norm, sample_tiles
from .tiling import TileCoordinates, generate_tiles, make_tile


def _tile_compute_pixels(tile: TileCoordinates, model_info: Any, model: Any) -> int:
    """Padded input pixels the model actually runs for one tile."""
    fixed_shape = getattr(model, "fixed_input_shape", None)
    if fixed_shape:
        fh, fw = int(fixed_shape[0]), int(fixed_shape[1])
        if fh > 0 and fw > 0:
            return fh * fw
    tw = int(tile.halo_w) + int(tile.pad_left) + int(tile.pad_right)
    th = int(tile.halo_h) + int(tile.pad_top) + int(tile.pad_bottom)
    mult = max(1, int(getattr(model_info, "size_requirements_mult", 1) or 1))
    min_size = max(1, int(getattr(model_info, "size_requirements_min", 1) or 1))
    square = bool(getattr(model_info, "size_requirements_square", False))
    target_w = ((max(tw, min_size) + mult - 1) // mult) * mult
    target_h = ((max(th, min_size) + mult - 1) // mult) * mult
    if square:
        target_w = target_h = max(target_w, target_h)
    return max(1, target_w * target_h)


def _assign_tile_work(tiles: list[TileCoordinates], model_info: Any, model: Any) -> None:
    """Annotate each tile with its padded compute pixels and the grid's total compute pixels."""
    works = [_tile_compute_pixels(tile, model_info, model) for tile in tiles]
    total = sum(works)
    for tile, work in zip(tiles, works, strict=True):
        tile.compute_pixels = work
        tile.stage_compute_pixels = total


def _path_stamp(path: str) -> tuple[int, int, int, int, int] | None:
    try:
        return file_stamp(os.stat(path))
    except OSError:
        return None


class UnstableRestorationError(ValueError):
    """Raw restoration values are invalid before descriptor range clipping."""


def _span_output_is_unstable(output: torch.Tensor) -> bool:
    # The normalized RGB contract is [0, 1]. Allow ordinary ringing/overshoot,
    # but reject the extreme values reproduced on high-contrast periodic crops.
    # Clamping these hides the failure as saturated coloured blocks.
    return bool(not torch.isfinite(output).all() or output.amin() < -4 or output.amax() > 5)


def _introduced_periodic_signal(output: torch.Tensor, source: torch.Tensor) -> torch.Tensor:
    """Measure new coherent two-pixel patterns, apart from existing texture.

    Some NAFNet failures create faint coloured checks while staying in range.
    Average the three alternating phases over 16×16 regions so isolated noise
    and ordinary edges do not dominate the check. Compare with the source;
    an existing periodic texture is not itself a restoration failure.
    """
    height, width = (output.shape[-2] // 16 * 16, output.shape[-1] // 16 * 16)
    if not height or not width:
        return output.new_zeros(())

    def phases(value):
        value = value[..., :height, :width]
        a, b = value[..., ::2, ::2], value[..., ::2, 1::2]
        c, d = value[..., 1::2, ::2], value[..., 1::2, 1::2]
        return torch.stack(
            [
                F.avg_pool2d(band * 0.25, 8, 8).abs()
                for band in (a - b + c - d, a + b - c - d, a - b - c + d)
            ]
        )

    return (phases(output) - phases(source)).amax()


def _clear_device_cache(device: torch.device) -> None:
    # Only a backend that is really there: emptying the cache of an unusable Metal device
    # crashes the process.
    if device.type == "mps" and torch.backends.mps.is_available():
        torch.mps.empty_cache()
    elif device.type == "cuda" and torch.cuda.is_available():
        torch.cuda.empty_cache()
    elif device.type == "xpu" and hasattr(torch, "xpu") and torch.xpu.is_available():
        torch.xpu.empty_cache()


def _resolve_torch_device(device_str: str) -> torch.device:
    if device_str.startswith("directml:"):
        try:
            import torch_directml
        except ImportError as error:
            raise RuntimeError(
                "DirectML was selected, but this engine pack does not include torch-directml."
            ) from error
        except (OSError, RuntimeError) as error:
            raise RuntimeError(
                "The DirectML runtime could not load. Check the installed DirectML engine "
                "and graphics driver, or select CPU processing."
            ) from error
        _, _, raw_index = device_str.partition(":")
        try:
            index = int(raw_index)
        except ValueError as error:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}") from error
        if index < 0:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}")
        if not bool(getattr(torch_directml, "is_available", lambda: True)()):
            raise RuntimeError("DirectML was selected, but no compatible adapter is available.")
        count = int(torch_directml.device_count())
        if index >= count:
            raise RuntimeError(
                f"DirectML adapter {index} is no longer available. "
                "Refresh Hardware and select an available GPU or CPU."
            )
        return torch_directml.device(index)
    if device_str.startswith("qnn"):
        raise RuntimeError("QNN devices run through ONNX Runtime, not PyTorch.")
    return torch.device(device_str)


def _fixed_window(
    img_tensor: torch.Tensor, tile, shape: tuple[int, int], phase: int = 1
) -> tuple[torch.Tensor, int, int] | None:
    """Cut a fixed (height, width) input around a tile's core from real image pixels.

    Fixed-shape backends (Core ML) would otherwise pad a smaller edge tile with
    replicated pixels, which large receptive fields notice. The window keeps
    LocalSR's reflected halo at image borders and fills the rest of the shape
    with neighbouring pixels; only an image smaller than the window is padded.
    Returns the window and the core's offset inside it.
    """
    halo = tile.core_x - (tile.halo_x - tile.pad_left)
    _, height, width = img_tensor.shape
    if tile.core_h + 2 * halo > shape[0] or tile.core_w + 2 * halo > shape[1]:
        return None

    def axis(length: int, core_start: int, core_size: int, side: int):
        virtual = length + 2 * halo
        start = core_start + halo - (side - core_size) // 2
        start = max(0, min(start, virtual - side))
        # Pixel-unshuffle networks depend on the input origin modulo their
        # shuffle factor. Keep an edge window on the regular tile's grid.
        if core_start + core_size == length:
            aligned = start + (core_start - start) % phase
            if aligned <= core_start:
                start = aligned
        low, high = start - halo, start - halo + side
        reflect_before = max(0, -low)
        reflect_after = max(0, min(high, length + halo) - length)
        replicate_after = max(0, high - (length + halo))
        return (
            max(low, 0),
            min(high, length),
            reflect_before,
            reflect_after,
            replicate_after,
            core_start + halo - start,
        )

    y0, y1, top, bottom, extra_bottom, core_top = axis(height, tile.core_y, tile.core_h, shape[0])
    x0, x1, left, right, extra_right, core_left = axis(width, tile.core_x, tile.core_w, shape[1])
    window = img_tensor[:, y0:y1, x0:x1]
    if top or bottom or left or right:
        mode = (
            "replicate"
            if max(left, right) >= window.shape[2] or max(top, bottom) >= window.shape[1]
            else "reflect"
        )
        window = F.pad(window, (left, right, top, bottom), mode=mode)
    if extra_bottom or extra_right:
        window = F.pad(window, (0, extra_right, 0, extra_bottom), mode="replicate")
    return window, core_top, core_left


def _integrated_gpu(backend, device: torch.device) -> bool:
    """Whether the device shares system memory; unknown counts as discrete, as before."""
    try:
        properties = backend.get_device_properties(device)
    except (AttributeError, AssertionError, RuntimeError):
        return False
    return bool(getattr(properties, "is_integrated", False)) or bool(
        getattr(properties, "is_integrated_gpu", False)
    )


def mps_memory_fraction(safe_memory: bool) -> float:
    """The share of the Apple GPU's recommended working set LocalSR's allocator may use."""
    return 0.52 if safe_memory else 0.62


def gpu_memory_headroom(safe_memory: bool) -> float:
    """The share of a CUDA, ROCm or XPU GPU's memory LocalSR's allocator may use at most."""
    return 0.80 if safe_memory else 0.90


def _apply_gpu_memory_limit(device: torch.device, safe_memory: bool) -> float | None:
    """Apply a hard allocator ceiling and return its fraction of device capacity."""
    if device.type in {"cuda", "xpu"}:
        backend = torch.cuda if device.type == "cuda" else torch.xpu
        if _integrated_gpu(backend, device):
            # An integrated GPU (an AMD APU under ROCm, say) reports only its BIOS
            # carve-out here, often 512 MiB, while it really allocates from shared
            # system memory. A cap against the carve-out would fail every job.
            return None
        free_memory, total_memory = backend.mem_get_info(device)
        if total_memory <= 0:
            return None
        # Cap against memory that was free immediately before model loading, while
        # also ensuring LocalSR never owns more than 90% of total visible VRAM. Blocks
        # LocalSR's allocator still holds count as used for the driver, but they are
        # LocalSR's own: without them the cap shrinks after every emptied model cache.
        reserved = getattr(backend, "memory_reserved", lambda _device: 0)(device)
        free_share = min(1.0, (free_memory + reserved) / total_memory)
        headroom = gpu_memory_headroom(safe_memory)
        fraction = max(0.01, min(0.90, free_share * headroom))
        backend.set_per_process_memory_fraction(fraction, device)
        return fraction

    if device.type == "mps":
        # MPS uses unified memory, but Metal allocations still receive a hard
        # ceiling. Non-GPU macOS memory pressure remains advisory in preflight.
        fraction = mps_memory_fraction(safe_memory)
        setter = getattr(torch.mps, "set_per_process_memory_fraction", None)
        if callable(setter):
            setter(fraction)
        return fraction

    return None


def _clear_gpu_memory_limit(device: torch.device) -> None:
    """Restore PyTorch's default allocator ceiling on ``device``."""
    if device.type == "mps":
        setter = getattr(torch.mps, "set_per_process_memory_fraction", None)
        if callable(setter):
            setter(0.0)
    elif device.type in {"cuda", "xpu"}:
        backend = torch.cuda if device.type == "cuda" else getattr(torch, "xpu", None)
        if backend is None or _integrated_gpu(backend, device):
            return
        setter = getattr(backend, "set_per_process_memory_fraction", None)
        if callable(setter):
            setter(1.0, device)


def _onnx_route(device_str: str):
    """The ONNX Runtime route for a DirectML, OpenVINO or QNN device id, or None for PyTorch."""
    kind, _, key = device_str.partition(":")
    if kind == "directml":
        from .onnx_runtime import OnnxRoute, directml_available

        if not directml_available():
            # Without ONNX Runtime DirectML the legacy torch-directml path decides.
            return None
        try:
            index = int(key)
        except ValueError as error:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}") from error
        if index < 0:
            raise RuntimeError(f"Invalid DirectML device identifier: {device_str}")
        from .hardware import display_name
        from .windows_adapters import directml_adapters

        try:
            adapters = directml_adapters()
        except (OSError, RuntimeError):
            adapters = []
        adapter = next((a for a in adapters if a["index"] == index), None)
        if adapter is None:
            return OnnxRoute(
                "DmlExecutionProvider",
                index,
                identity=device_str,
                label=device_str,
                persist=False,
                device=device_str,
            )

        def describe(entry: dict) -> str:
            return "|".join(
                (
                    entry["name"],
                    f"{entry['vendor_id']:04x}:{entry.get('device_id', 0):04x}"
                    f":{entry.get('subsystem_id', 0):08x}",
                    str(entry.get("driver_version")),
                )
            )

        identity = describe(adapter)
        # Two identical cards cannot be told apart across restarts, so their verdicts
        # last only for this process.
        twins = sum(1 for entry in adapters if describe(entry) == identity)
        return OnnxRoute(
            "DmlExecutionProvider",
            index,
            identity=identity,
            label=f"{display_name(adapter['name'])} (DirectML)",
            persist=adapter.get("driver_version") is not None and twins == 1,
            device=device_str,
        )
    if kind == "openvino":
        from .hardware import display_name
        from .onnx_runtime import OnnxRoute
        from .openvino_devices import device_for

        device = device_for(key)
        if device is None:
            raise RuntimeError(
                "The selected Intel GPU or NPU is no longer available through OpenVINO. "
                "Choose another device in the Hardware settings."
            )
        kind = device.get("kind", "GPU")
        identity = "|".join(
            (
                device["key"],
                device["name"],
                device["device_id"],
                device["architecture"],
                device["plugin_version"],
                str(device.get("driver")),
            )
        )
        return OnnxRoute(
            "OpenVINOExecutionProvider",
            ep_device=device["ep_device"],
            identity=identity,
            label=f"{display_name(device['name'])} ({'NPU' if kind == 'NPU' else 'OpenVINO'})",
            persist=device.get("driver") is not None,
            device=device_str,
            kind=kind,
        )
    if kind == "qnn":
        from .hardware import display_name
        from .onnx_runtime import OnnxRoute
        from .qnn_devices import device_for

        try:
            index = int(key)
        except ValueError as error:
            raise RuntimeError(f"Invalid QNN device identifier: {device_str}") from error
        if index < 0:
            raise RuntimeError(f"Invalid QNN device identifier: {device_str}")
        device = device_for(key)
        if device is None:
            raise RuntimeError(
                "The selected Snapdragon NPU is no longer available through QNN. "
                "Choose another device in the Hardware settings."
            )
        driver = device.get("driver")
        return OnnxRoute(
            "QNNExecutionProvider",
            device_index=index,
            ep_device=device.get("ep_device"),
            identity=str(driver or ""),
            label=f"{display_name(device['name'])} (QNN)",
            persist=bool(driver),
            device=device_str,
            kind="NPU",
            backend_path=str(device.get("backend_path") or ""),
        )
    return None


_ACCELERATORS = frozenset({"mps", "cuda", "xpu"})
AUTO_FP16_NOTE = "Ran in FP16 on the Apple GPU (verified for this model)."
AUTO_FP16_NOTE_GPU = "Ran in FP16 on the GPU (verified for this model on this backend)."
# Models that run whole in PyTorch and have no ONNX, DirectML or OpenVINO path: on those
# devices they run on the CPU (DDColor, BiRefNet, and HVI-CIDNet for Low light).
CPU_ONLY_ON_OTHER_BACKENDS = frozenset({"DDColor", "BiRefNet", "HVI-CIDNet"})
_GATE_ARCH_ALIASES = {"RealESRGAN": "ESRGAN", "RealPLKSR": "PLKSR"}

# The FP16 gate's pass bar (scripts/fp16_gate.py measures it per backend).
FP16_PASS_PSNR_DB = 45.0
# PSNR averages a few badly wrong pixels away; no output value may move further than this.
FP16_PASS_MAX_ABS_ERROR = 16
FP16_PASS_SPEEDUP = 1.15
APPLE_FP16_BACKEND = "mps-apple"
# RealESRGAN-style models are off by up to 54 levels in FP16 on the GPUs measured after
# Apple, so Auto keeps them FP32 on every backend but the Apple one (whose committed
# decision predates this rule and stays as measured).
_FP32_OFF_APPLE = frozenset({"ESRGAN", "RealESRGAN"})


def fp16_backend_key(device_type: str, device_index: int | None = None) -> str | None:
    """Name the GPU backend an FP16 gate entry belongs to, or None when it has no gate.

    ``mps-apple`` for Metal, ``rocm-<gfx arch>`` (for example ``rocm-gfx1200``) for AMD
    ROCm and ``cuda-sm<major><minor>`` (for example ``cuda-sm89``) for NVIDIA. ROCm reports
    as ``cuda`` in torch and is told apart by ``torch.version.hip``. The gate script writes
    its results under this name and the engine reads them back under it.
    """
    if device_type == "mps":
        return APPLE_FP16_BACKEND
    if device_type != "cuda":
        return None
    try:
        index = torch.cuda.current_device() if device_index is None else device_index
        properties = torch.cuda.get_device_properties(index)
    except (RuntimeError, AssertionError):
        return None
    if getattr(torch.version, "hip", None):
        # gcnArchName looks like "gfx1200" or "gfx90a:sramecc+:xnack-".
        arch = str(getattr(properties, "gcnArchName", "")).split(":")[0].strip().lower()
        return f"rocm-{arch}" if arch.startswith("gfx") else None
    return f"cuda-sm{properties.major}{properties.minor}"


@functools.cache
def load_fp16_gate() -> dict[str, dict[str, dict[str, Any]]]:
    """Load the committed FP16 gate table shipped with localsr.core.

    The table is keyed by backend name (``fp16_backend_key``), then by architecture.
    """
    path = Path(__file__).with_name("fp16_gate.json")
    if not path.is_file():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def _entry_allows_fp16(entry: object, backend: str) -> bool:
    if not isinstance(entry, Mapping) or entry.get("passed") is not True:
        return False
    if backend == APPLE_FP16_BACKEND:
        return True
    # Any other backend must also show the numbers: a bare "passed" is not enough.
    psnr = entry.get("min_psnr")
    max_error = entry.get("max_abs_error")
    speedup = entry.get("speedup")
    return (
        entry.get("nan_inf") is False
        and isinstance(psnr, int | float)
        and psnr >= FP16_PASS_PSNR_DB
        and isinstance(max_error, int | float)
        and max_error <= FP16_PASS_MAX_ABS_ERROR
        and isinstance(speedup, int | float)
        and speedup >= FP16_PASS_SPEEDUP
    )


def resolve_precision(
    precision_str: str,
    device_type: str,
    architecture: str,
    half_supported: bool,
    *,
    coreml_active: bool = False,
    gate: Mapping[str, Mapping[str, Mapping[str, Any]]] | None = None,
    device_index: int | None = None,
    backend: str | None = None,
) -> tuple[torch.dtype, bool]:
    """Resolve requested precision to a torch dtype and whether auto chose GPU FP16.

    The CPU runs FP32 whatever precision was asked for: PyTorch has no fast FP16 path
    on the CPU, and a 4x photo in FP16 there ran on one core for many minutes a tile.
    ``auto`` selects FP16 only when the architecture passed the committed gate entry of
    this very backend (``fp16_backend_key``) and ``half_supported`` is true, and not on
    MPS with Core ML. A backend with no entry, or none of its own, keeps FP32.
    """
    if device_type == "cpu":
        return torch.float32, False
    if precision_str == "fp16":
        return (torch.float16 if half_supported else torch.float32), False
    if precision_str == "auto":
        if device_type in {"mps", "cuda"} and not coreml_active and half_supported:
            if backend is None:
                backend = fp16_backend_key(device_type, device_index)
            table = load_fp16_gate() if gate is None else gate
            backend_table = table.get(backend) if backend else None
            if isinstance(backend_table, Mapping):
                canonical = _GATE_ARCH_ALIASES.get(architecture, architecture)
                if backend != APPLE_FP16_BACKEND and canonical in _FP32_OFF_APPLE:
                    return torch.float32, False
                entry = backend_table.get(architecture) or backend_table.get(canonical)
                if _entry_allows_fp16(entry, backend):
                    return torch.float16, True
        return torch.float32, False
    return torch.float32, False


def _auto_fp16_note(device: torch.device) -> str:
    return AUTO_FP16_NOTE if device.type == "mps" else AUTO_FP16_NOTE_GPU


def _model_modules(model) -> list[torch.nn.Module]:
    """The torch modules behind a cached model: Spandrel, Core ML and DDColor wrappers
    all keep theirs in ``model`` (a Core ML wrapper's holds its PyTorch fallback)."""
    module = model if isinstance(model, torch.nn.Module) else getattr(model, "model", None)
    return [module] if isinstance(module, torch.nn.Module) else []


def _park_tensors(model, target: torch.device) -> list[tuple]:
    """Move a model's accelerator weights and buffers to ``target``; returns how to undo it.

    Each parameter keeps its identity (only its data moves), so wrappers that hold the
    module keep working once the data is back. Copies are exact in both directions.
    """
    moved: list[tuple] = []
    for module in _model_modules(model):
        for owner in module.modules():
            for name, parameter in owner._parameters.items():
                if parameter is not None and parameter.device.type in _ACCELERATORS:
                    moved.append((owner, "parameter", name, parameter.device))
                    parameter.data = parameter.data.to(target)
            for name, buffer in owner._buffers.items():
                if buffer is not None and buffer.device.type in _ACCELERATORS:
                    moved.append((owner, "buffer", name, buffer.device))
                    owner._buffers[name] = buffer.to(target)
    return moved


def _restore_tensors(moved: list[tuple]) -> None:
    for owner, kind, name, device in moved:
        if kind == "parameter":
            parameter = owner._parameters[name]
            parameter.data = parameter.data.to(device)
        else:
            owner._buffers[name] = owner._buffers[name].to(device)


def _stop(writer, finished, total: int, keep_partial) -> InterruptedError:
    """The exception a stop raises in the tile loop: TilesStopped with the finished tiles
    when the stop keeps them and there are some, else a plain InterruptedError."""
    from localsr.core.partial_image import TilesStopped

    if finished and keep_partial is not None and keep_partial():
        return TilesStopped(writer, list(finished), total)
    return InterruptedError("Cancelled")


class InferenceEngine:
    def __init__(self, model_adapter):
        self.model_adapter = model_adapter
        # Multi-model cache: path -> (model, device, precision).
        # The active model is the one used by process_frame / process_image.
        # Switching between cached models is instant (no torch reload).
        self._loaded_models: dict[str, tuple[object, torch.device, torch.dtype]] = {}
        self._memory_cap_safe: dict[str, bool] = {}
        self._loaded_backend_ids: dict[str, str] = {}
        self._loaded_stamps: dict[str, tuple[int, int, int, int, int] | None] = {}
        self._prepared_backends: dict[
            tuple[str, str, torch.dtype], tuple[tuple[int, int, int, int, int] | None, dict]
        ] = {}
        self._active_path: str | None = None
        self._loaded_device: torch.device | None = None
        self._loaded_precision: torch.dtype | None = None
        # On Apple silicon, supported architectures run through Core ML on the
        # Neural Engine. Jobs set this from the user's setting; benchmarks
        # measure PyTorch and turn it off.
        self.neural_engine_enabled = True
        # Whether the model the last load_model call set up runs as a PyTorch model.
        self._torch_route = True
        self.status_callback: Callable[[str], None] | None = None
        # Sentences a backend wants on the finished result (a route it gave up).
        self.notes: list[str] = []
        # Weights moved to system memory while frame interpolation needs the GPU memory.
        self._parked: dict[str, list[tuple]] = {}
        self._park_lock = threading.RLock()

    def park_models(self) -> bool:
        """Move every cached model's GPU weights to system memory and free the GPU cache.

        Video frame interpolation calls this when a frame pair does not fit next to the
        models. The next model call brings them back first, with the same values, so
        only speed changes. Returns whether anything was moved.
        """
        with self._park_lock:
            moved_any = False
            devices: set[torch.device] = set()
            for path, (model, _device, _precision) in self._loaded_models.items():
                moved = _park_tensors(model, torch.device("cpu"))
                if moved:
                    self._parked.setdefault(path, []).extend(moved)
                    devices.update(device for *_, device in moved)
                    moved_any = True
            gc.collect()
            for device in devices:
                _clear_device_cache(device)
            return moved_any

    def _unpark(self) -> None:
        """Return parked weights to their devices before a model runs."""
        if not self._parked:
            return
        with self._park_lock:
            for moved in self._parked.values():
                _restore_tensors(moved)
            self._parked.clear()

    def add_note(self, message: str) -> None:
        if message not in self.notes:
            self.notes.append(message)

    def take_notes(self) -> list[str]:
        notes, self.notes = self.notes, []
        return notes

    @property
    def active_model(self):
        """The currently active model, or None if nothing is loaded."""
        if self._active_path is None:
            return None
        entry = self._loaded_models.get(self._active_path)
        return entry[0] if entry is not None else None

    def loaded_model(self, path: str):
        """The cached model of ``path`` with the device and precision it was loaded for."""
        if path not in self._loaded_models:
            raise RuntimeError(f"Model {path} is not cached. Call load_model first.")
        return self._loaded_models[path]

    def load_model(
        self,
        model_path: str,
        device_str: str,
        precision_str: str,
        model_info,
        safe_memory: bool | None = None,
    ) -> tuple[torch.device, torch.dtype]:
        """Load a model and cache it. Switching to an already-cached model
        is instant — no torch reload, no VRAM spike.

        Video pipelines call this once per model before the frame loop
        and then switch between them by calling load_model with the
        desired path. Image pipelines still use process_image(), which
        calls this internally.
        """
        self._unpark()
        onnx_route = _onnx_route(device_str)
        architecture = str(getattr(model_info, "architecture", ""))
        if onnx_route is not None and (
            architecture in CPU_ONLY_ON_OTHER_BACKENDS or onnx_route.kind == "NPU"
        ):
            from .onnx_runtime import NPU_ARCHITECTURES

            if architecture in CPU_ONLY_ON_OTHER_BACKENDS or architecture not in NPU_ARCHITECTURES:
                if self.status_callback is not None:
                    self.status_callback(
                        f"{architecture} does not run on {onnx_route.label}, so it runs on the CPU."
                    )
                onnx_route = None
                device_str = "cpu"
                # The CPU runs FP32 whatever the accelerator route was asked for.
                precision_str = "fp32"
        if (
            architecture in CPU_ONLY_ON_OTHER_BACKENDS
            and onnx_route is None
            and device_str.startswith(("directml:", "openvino:", "qnn"))
        ):
            if self.status_callback is not None:
                self.status_callback(
                    f"{architecture} does not run on {device_str}, so it runs on the CPU."
                )
            device_str = "cpu"
            precision_str = "fp32"
        # ONNX owns the GPU tensors. PyTorch stages tiles and validates returned
        # pixels on CPU; the selected execution backend is tracked separately.
        device = (
            torch.device("cpu") if onnx_route is not None else _resolve_torch_device(device_str)
        )
        coreml_units: tuple[str, ...] = ()
        if onnx_route is None and device.type == "mps" and self.neural_engine_enabled:
            from .coreml_runtime import coreml_units_for_checkpoint
            from .model_catalog import CATALOG_BY_FILENAME

            # A model that shares the photo's statistics runs on PyTorch: a compiled program
            # cannot take them.
            catalog_entry = CATALOG_BY_FILENAME.get(os.path.basename(model_path))
            coreml_units = (
                ()
                if getattr(model_info, "shared_tile_statistics", False)
                else coreml_units_for_checkpoint(
                    getattr(catalog_entry, "model_id", None), architecture
                )
            )
            if not coreml_units and architecture == "DDColor" and self.status_callback is not None:
                self.status_callback(
                    "DDColor does not run on the Neural Engine, so it runs on the Apple GPU."
                )
        # Only a PyTorch model's group norms can be steered (not an ONNX or Core ML program).
        self._torch_route = onnx_route is None and not coreml_units
        precision, auto_fp16 = resolve_precision(
            precision_str,
            "cpu" if onnx_route is not None else device.type,
            architecture,
            bool(model_info.half_supported),
            coreml_active=bool(coreml_units),
            device_index=getattr(device, "index", None),
        )
        backend_id = f"{device_str}+coreml" if coreml_units else device_str

        # Apply the memory cap once per device, shared by its cached models, and again
        # when the safe-memory choice changes, also for a model that is already cached.
        # Video passes the choice inside model_info.
        safe = getattr(model_info, "safe_memory", True) if safe_memory is None else safe_memory
        if (
            not any(d == device for _, d, _ in self._loaded_models.values())
            or self._memory_cap_safe.get(str(device)) != safe
        ):
            _apply_gpu_memory_limit(device, safe)
            self._memory_cap_safe[str(device)] = safe

        normalized_path = os.path.abspath(model_path)
        stamp = _path_stamp(normalized_path)
        if model_path in self._loaded_models:
            cached_model, cached_device, cached_precision = self._loaded_models[model_path]
            stamp_matches = (
                model_path not in self._loaded_stamps or self._loaded_stamps[model_path] == stamp
            )
            if (
                stamp_matches
                and cached_device == device
                and cached_precision == precision
                and self._loaded_backend_ids.get(model_path) == backend_id
            ):
                self._active_path = model_path
                self._sync_legacy_fields()
                self._attach_status(cached_model)
                if auto_fp16:
                    self.add_note(_auto_fp16_note(device))
                return device, precision
            if not stamp_matches:
                self._drop_prepared_backends(normalized_path)
            del self._loaded_models[model_path]
            self._loaded_stamps.pop(model_path, None)
            gc.collect()

        if onnx_route is not None:
            model, _ = self.model_adapter.load(model_path, device, precision, onnx_route=onnx_route)
        elif coreml_units:
            model, _ = self.model_adapter.load(
                model_path, device, precision, coreml_units=coreml_units
            )
        else:
            model, _ = self.model_adapter.load(model_path, device, precision)

        backend_key = (normalized_path, backend_id, precision)
        cached_backend = self._prepared_backends.get(backend_key)
        if cached_backend is not None:
            cached_stamp, backend_state = cached_backend
            if cached_stamp == stamp:
                restorer = getattr(model, "restore_backend_state", None)
                if callable(restorer):
                    restorer(backend_state)
            else:
                self._drop_prepared_backends(normalized_path)
        exporter = getattr(model, "export_backend_state", None)
        if callable(exporter):
            self._prepared_backends[backend_key] = (stamp, exporter())

        self._loaded_models[model_path] = (model, device, precision)
        self._loaded_backend_ids[model_path] = backend_id
        self._loaded_stamps[model_path] = stamp
        self._active_path = model_path
        self._sync_legacy_fields()
        self._attach_status(model)
        if auto_fp16:
            self.add_note(_auto_fp16_note(device))
        return device, precision

    def keep_loaded(
        self, path: str, model, device: torch.device, precision: torch.dtype, backend_id: str
    ) -> None:
        """Cache a model LocalSR loaded itself (a bundle such as Kandinsky ImageSR's) under
        ``path`` as the active one, so the cache's release rules cover it as a checkpoint's."""
        self._loaded_models[path] = (model, device, precision)
        self._loaded_backend_ids[path] = backend_id
        self._loaded_stamps[path] = None
        self._active_path = path
        self._sync_legacy_fields()

    def loaded_entry(self, path: str) -> tuple[object, torch.device, torch.dtype] | None:
        """The cached (model, device, precision) under ``path``, or None."""
        return self._loaded_models.get(path)

    def release_gpu_memory_limit(self, device: torch.device) -> None:
        """Lift a Spandrel allocator ceiling set for ``device`` before a self-admitted model
        runs; the next ``load_model`` call applies it again."""
        key = str(device)
        if key not in self._memory_cap_safe:
            return
        _clear_gpu_memory_limit(device)
        self._memory_cap_safe.pop(key, None)

    def _attach_status(self, model) -> None:
        setter = getattr(model, "set_status_callback", None)
        if callable(setter):
            setter(self.status_callback)
        note_setter = getattr(model, "set_note_callback", None)
        if callable(note_setter):
            note_setter(self.add_note)

    def prepare_tiles(
        self,
        tile_size: int,
        halo: int,
        path: str | None = None,
        frame: tuple[int, int] | None = None,
    ) -> None:
        """Tell a fixed-shape backend the largest tile (or whole frame) it will receive."""
        entry = self._loaded_models.get(path or self._active_path or "")
        prepare = getattr(entry[0], "prepare_tiles", None) if entry is not None else None
        if callable(prepare):
            prepare(tile_size, halo, frame)

    def backend_of(self, path: str) -> tuple[str, str] | None:
        """The backend and precision a loaded model runs on, for the speed table."""
        entry = self._loaded_models.get(path)
        backend = self._loaded_backend_ids.get(path)
        if entry is None or backend is None:
            return None
        return backend, str(entry[2]).removeprefix("torch.")

    @property
    def active_backend_id(self):
        return self._loaded_backend_ids.get(self._active_path)

    def _sync_legacy_fields(self) -> None:
        """Synchronize active-model fields with the cache."""
        if self._active_path is not None:
            entry = self._loaded_models.get(self._active_path)
            if entry is not None:
                self._loaded_device = entry[1]
                self._loaded_precision = entry[2]
        else:
            self._loaded_device = None
            self._loaded_precision = None

    def _drop_prepared_backends(self, path: str) -> None:
        normalized = os.path.abspath(path)
        for key in [k for k in self._prepared_backends if k[0] == normalized or k[0] == path]:
            self._prepared_backends.pop(key, None)

    def release_model(self, path: str | None = None, *, memory_pressure: bool = False) -> None:
        """Release one cached model, or all of them when path is None.

        When ``path`` is None and ``memory_pressure`` is False, prepared backend
        states (such as loaded Core ML runners) remain cached for the next job
        with the same checkpoint, shape, and precision. Passing ``memory_pressure=True``
        or naming a specific ``path`` drops prepared backends too.
        """
        if path is not None:
            self._parked.pop(path, None)
            entry = self._loaded_models.pop(path, None)
            devices = [] if entry is None else [entry[1]]
            self._loaded_backend_ids.pop(path, None)
            self._loaded_stamps.pop(path, None)
            self._drop_prepared_backends(path)
            del entry
            # The adapter's parsed descriptor is the loaded module itself (moved in place).
            self._release_parsed(path)
            if self._active_path == path:
                self._active_path = next(iter(self._loaded_models), None)
            self._sync_legacy_fields()
            gc.collect()
            self._clear_device_caches(devices)
        else:
            self._parked.clear()
            devices = [device for _, device, _ in self._loaded_models.values()]
            self._loaded_models.clear()
            self._release_parsed()
            self._loaded_backend_ids.clear()
            self._loaded_stamps.clear()
            if memory_pressure:
                self._prepared_backends.clear()
            self._active_path = None
            self._sync_legacy_fields()
            gc.collect()
            self._clear_device_caches(devices)

    def _release_parsed(self, path: str | None = None) -> None:
        release = getattr(self.model_adapter, "release_parsed", None)
        if release is not None:
            release(path)

    @staticmethod
    def _clear_device_caches(devices) -> None:
        """Hand the freed weights back to the driver, once per kind of device."""
        for kind in {device.type: device for device in devices}.values():
            try:
                _clear_device_cache(kind)
            except Exception:  # noqa: BLE001
                logging.getLogger(__name__).debug(
                    "Could not empty the %s cache", kind.type, exc_info=True
                )

    def release_under_memory_pressure(self) -> None:
        """Release all loaded models and prepared backend caches under memory pressure."""
        self.release_model(memory_pressure=True)

    def release_models_except(self, keep: Collection[str]) -> None:
        """Release every cached model whose path is not in keep."""
        keep_set = set(keep)
        keep_normalized = {os.path.abspath(path) for path in keep_set} | keep_set
        for path in [path for path in self._loaded_models if path not in keep_set]:
            self.release_model(path)
        for key in [k for k in self._prepared_backends if k[0] not in keep_normalized]:
            self._prepared_backends.pop(key, None)

    def release_all(self) -> None:
        """Release every cached model. Alias for release_model(path=None)."""
        self.release_model(path=None)

    def switch_model(self, path: str) -> None:
        """Switch the active model to an already-cached one. No reload.

        This is the fast path for per-tile model selection in the
        face-aware pipeline: call load_model once per model at start,
        then switch_model per tile.
        """
        if path not in self._loaded_models:
            raise RuntimeError(f"Model {path} is not cached. Call load_model first.")
        self._active_path = path
        self._sync_legacy_fields()

    def run_tile(
        self,
        tile,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        model,
        *,
        float_output: bool = False,
        bit_depth: int = 8,
        cancel_event: threading.Event | None = None,
        tile_size: int | None = None,
    ) -> np.ndarray:
        """Render a tile, recovering unstable regions with more real context.

        NAFNet and SPAN can produce extreme finite values on some small crops. The
        descriptor clips those into colourful blocks. Retry only that region
        on a larger aligned crop, with the same weights, precision and device.
        If more context does not help, retry it mirrored left-right, then rotated
        180 degrees: the failure can sit on a few pixels and depend on orientation.
        Never publish the damaged tile or substitute an unprocessed source.
        """

        architecture = getattr(model_info, "architecture", "Model")
        self._unpark()

        def run(region, image=img_tensor):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("Cancelled")
            set_cancel = getattr(model, "set_cancel_event", None)
            if callable(set_cancel):
                set_cancel(cancel_event)
            return self._run_tile_once(
                region,
                image,
                model_info,
                device,
                precision,
                halo,
                model,
                float_output=float_output,
                bit_depth=bit_depth,
                tile_size=tile_size,
            )

        try:
            return run(tile)
        except UnstableRestorationError:
            pass
        _, height, width = img_tensor.shape
        attempted = {(tile.core_x, tile.core_y, tile.core_w, tile.core_h)}
        for size, fill_edges in ((512, False), (512, True), (1024, False), (1024, True)):
            if size <= max(tile.core_w, tile.core_h):
                continue
            # Preserve alignment, including a partial region at the image's
            # right/bottom edges. Non-power-of-two user tile sizes also fit.
            x = max(tile.core_x // size * size, tile.core_x + tile.core_w - size)
            y = max(tile.core_y // size * size, tile.core_y + tile.core_h - size)
            if fill_edges:
                # A partial border crop may still be almost entirely flat
                # paper/black. Fill the context window inward with real pixels.
                x, y = min(x, max(0, width - size)), min(y, max(0, height - size))
            region = make_tile(
                width,
                height,
                x,
                y,
                min(size, width - x),
                min(size, height - y),
                halo,
                model_info.scale,
            )
            key = (region.core_x, region.core_y, region.core_w, region.core_h)
            if key in attempted:
                continue
            attempted.add(key)
            try:
                output = run(region)
            except UnstableRestorationError:
                continue
            except RuntimeError as error:
                if any(
                    word in str(error).lower()
                    for word in ("out of memory", "not enough memory", "allocate")
                ):
                    # The outer OOM loop must not shrink this region back to
                    # the known-bad crop and keep retrying indefinitely.
                    raise UnstableRestorationError(
                        f"{architecture} needs more image context for this region, but the device has "
                        "insufficient memory. No damaged output was saved. Try CPU or another model."
                    ) from error
                raise
            scale = model_info.scale
            ox, oy = (tile.core_x - x) * scale, (tile.core_y - y) * scale
            logging.getLogger(__name__).warning(
                "Recovered %s region (%s, %s) using %s-pixel context on %s.",
                architecture,
                tile.core_x,
                tile.core_y,
                size,
                device,
            )
            return output[:, oy : oy + tile.out_h, ox : ox + tile.out_w].copy()
        # Cut out the tile's real pixels (core and halo, clamped to the image) and mirror
        # them. A tile at the image edge keeps the padding it had, mirrored with the rest,
        # so the output is the same region at the same coordinates.
        window = img_tensor[
            :, tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
        ]
        for name, flip_rows in (("mirrored left-right", False), ("rotated 180 degrees", True)):
            axes = (-2, -1) if flip_rows else (-1,)
            mirrored = make_tile(
                tile.halo_w,
                tile.halo_h,
                tile.halo_w - (tile.core_x - tile.halo_x) - tile.core_w,
                (tile.halo_h - (tile.core_y - tile.halo_y) - tile.core_h)
                if flip_rows
                else tile.core_y - tile.halo_y,
                tile.core_w,
                tile.core_h,
                halo,
                model_info.scale,
            )
            try:
                output = run(mirrored, window.flip(axes).contiguous())
            except UnstableRestorationError:
                continue
            logging.getLogger(__name__).warning(
                "Recovered %s region (%s, %s) %s on %s.",
                architecture,
                tile.core_x,
                tile.core_y,
                name,
                device,
            )
            return np.ascontiguousarray(np.flip(output, axis=axes))
        raise UnstableRestorationError(
            f"{architecture} produced unstable values in this image region even with more context. "
            "No damaged output was saved. Try another model."
        )

    def _run_tile_once(
        self,
        tile,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        model,
        *,
        float_output: bool = False,
        bit_depth: int = 8,
        tile_size: int | None = None,
    ) -> np.ndarray:
        """Run inference on a single tile and return the core output as uint8 or uint16 (C, H, W).

        This is the shared per-tile logic used by process_frame, process_image,
        and the face-aware pipeline. It handles halo extraction, padding,
        divisibility, inference, and halo/padding stripping.
        """
        fixed_shape = getattr(model, "fixed_input_shape", None)
        phase = getattr(model, "window_phase", 1)
        # Match the better-context fixed window on PyTorch's partial ESRGAN
        # edges too, without changing any full tiles.
        if (
            not fixed_shape
            and tile_size is not None
            and getattr(model_info, "architecture", "") in {"ESRGAN", "RealESRGAN"}
            and (tile.core_w < tile_size or tile.core_h < tile_size)
        ):
            from .coreml_runtime import (
                MAXIMUM_PIXELS,
                MAXIMUM_PIXELS_BY_ARCHITECTURE,
                SIDE_ALIGNMENT,
            )

            multiple = math.lcm(SIDE_ALIGNMENT, max(1, model_info.size_requirements_mult))
            side = max(tile_size + 2 * halo, model_info.size_requirements_min, 1)
            side = ((side + multiple - 1) // multiple) * multiple
            limit = MAXIMUM_PIXELS_BY_ARCHITECTURE.get(model_info.architecture, MAXIMUM_PIXELS)
            if side * side <= limit:
                fixed_shape = (side, side)
                factor = getattr(getattr(model, "model", model), "shuffle_factor", phase)
                phase = factor if isinstance(factor, int) and factor > 0 else 1
        if fixed_shape:
            window = _fixed_window(img_tensor, tile, fixed_shape, phase)
            if window is not None:
                tile_input, core_top, core_left = window
                return self._infer_tile(
                    tile_input,
                    tile,
                    model_info,
                    device,
                    precision,
                    model,
                    core_top,
                    core_left,
                    float_output=float_output,
                    bit_depth=bit_depth,
                )

        tile_input = img_tensor[
            :, tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
        ]

        if tile.pad_left > 0 or tile.pad_right > 0 or tile.pad_top > 0 or tile.pad_bottom > 0:
            if (
                tile.pad_left >= tile_input.shape[2]
                or tile.pad_right >= tile_input.shape[2]
                or tile.pad_top >= tile_input.shape[1]
                or tile.pad_bottom >= tile_input.shape[1]
            ):
                tile_input = F.pad(
                    tile_input,
                    (tile.pad_left, tile.pad_right, tile.pad_top, tile.pad_bottom),
                    mode="replicate",
                )
            else:
                tile_input = F.pad(
                    tile_input,
                    (tile.pad_left, tile.pad_right, tile.pad_top, tile.pad_bottom),
                    mode="reflect",
                )

        return self._infer_tile(
            tile_input,
            tile,
            model_info,
            device,
            precision,
            model,
            halo,
            halo,
            float_output=float_output,
            bit_depth=bit_depth,
        )

    def _infer_tile(
        self,
        tile_input: torch.Tensor,
        tile,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        model,
        core_top: int,
        core_left: int,
        *,
        float_output: bool = False,
        bit_depth: int = 8,
    ) -> np.ndarray:
        """Run one prepared tile input and return its core output.

        ``core_top``/``core_left`` locate the tile's core inside the input; the
        halo on the regular grid, or a larger offset inside a fixed window.
        """
        mult = model_info.size_requirements_mult
        min_size = model_info.size_requirements_min
        square = getattr(model_info, "size_requirements_square", False)

        th, tw = tile_input.shape[1], tile_input.shape[2]
        target_w = max(tw, min_size)
        target_h = max(th, min_size)
        target_w = ((target_w + mult - 1) // mult) * mult
        target_h = ((target_h + mult - 1) // mult) * mult
        if square:
            target_w = target_h = max(target_w, target_h)
        pad_w = target_w - tw
        pad_h = target_h - th

        if pad_w > 0 or pad_h > 0:
            tile_input = F.pad(tile_input, (0, pad_w, 0, pad_h), mode="replicate")

        staging = getattr(model, "input_device", None)
        if staging is not None:
            # Core ML reads CPU memory; skip the round trip through the GPU.
            tile_input_device = tile_input.unsqueeze(0).to(staging, torch.float32)
        else:
            tile_input_device = tile_input.unsqueeze(0).to(device).to(precision)

        hook = None
        architecture = getattr(model_info, "architecture", "").lower()
        if architecture in {"nafnet", "span"}:
            # Check the network output before Spandrel clamps it. NAFNet and
            # SPAN use separate limits so normal sharpening overshoot is allowed.
            raw_model = getattr(model, "model", model)

            def validate_raw(_module, _args, output):
                scale = model_info.scale
                core = output[
                    ...,
                    core_top * scale : (core_top + tile.core_h) * scale,
                    core_left * scale : (core_left + tile.core_w) * scale,
                ]
                if architecture == "span":
                    if _span_output_is_unstable(core):
                        raise UnstableRestorationError("SPAN produced extreme pixel values.")
                    return
                source_core = _args[0][
                    ...,
                    core_top : core_top + tile.core_h,
                    core_left : core_left + tile.core_w,
                ]
                # Some unstable crops remain inside the nominal range but
                # introduce large coloured checker patterns on neutral scans.
                # Range checks alone miss them. A denoiser should not invent
                # this much colour or replace half the SDR signal in a pixel.
                added_chroma = (core.amax(dim=1) - core.amin(dim=1)) - (
                    source_core.amax(dim=1) - source_core.amin(dim=1)
                )
                if (
                    not torch.isfinite(core).all()
                    or core.amin() < -0.25
                    or core.amax() > 1.25
                    or (core - source_core).abs().amax() > 0.5
                    or added_chroma.amax() > 0.35
                    or _introduced_periodic_signal(core, source_core) > 4 / 255
                ):
                    raise UnstableRestorationError(
                        "NAFNet produced unstable SDR values or colour changes."
                    )

            hook = raw_model.register_forward_hook(validate_raw)
        try:
            with torch.no_grad():
                out_device = model(tile_input_device)
        finally:
            if hook is not None:
                hook.remove()

        if not torch.isfinite(out_device).all():
            raise ValueError("Model produced NaN or Infinity. Precision might be unsupported.")

        out_cpu = out_device.squeeze(0).to(torch.float32).cpu()

        scale = model_info.scale
        if pad_w > 0 or pad_h > 0:
            out_cpu = out_cpu[
                :,
                : out_cpu.shape[1] - (pad_h * scale),
                : out_cpu.shape[2] - (pad_w * scale),
            ]

        out_core = out_cpu[
            :,
            core_top * scale : (core_top + tile.core_h) * scale,
            core_left * scale : (core_left + tile.core_w) * scale,
        ]

        if float_output:
            return out_core.clamp(0, 1).numpy()
        if bit_depth == 16:
            return (
                out_core.clamp(0, 1)
                .mul_(65535.0)
                .round_()
                .to(torch.int32)
                .numpy()
                .astype(np.uint16, copy=False)
            )
        out_core = torch.clamp(out_core, 0, 1) * 255.0
        return out_core.round().byte().numpy()

    def process_frame(
        self,
        img_tensor: torch.Tensor,
        model_info,
        tile_size: int,
        halo: int,
        cancel_event: threading.Event,
        progress_callback: Callable[[int, int, int], None],
        safe_memory: bool = True,
        device: torch.device | None = None,
        precision: torch.dtype | None = None,
        tile_callback: Callable[..., None] | None = None,
        float_output: bool = False,
        whole_frame: bool = False,
    ) -> np.ndarray:
        """Process a single frame using the already-loaded model.

        ``whole_frame`` lets a fixed-shape backend that supports it run the frame
        in one call instead of tiles; video frames share one size, so a single
        program serves the whole job.

        Returns a uint8 (C, H*scale, W*scale) numpy array. Memory-mapped
        OutputWriter is avoided here because video frames are transient —
        the encoder streams them straight out.
        """
        self._unpark()
        if device is None:
            device = self._loaded_device
        if precision is None:
            precision = self._loaded_precision
        model = self.active_model
        if device is None or precision is None or model is None:
            raise RuntimeError("Model is not loaded. Call load_model() first.")

        _, h, w = img_tensor.shape
        if getattr(model_info, "architecture", "") == "DDColor" and not float_output:
            # DDColor predicts colour for the whole picture; tiling it as an upscaler
            # would feed its two colour channels into an RGB tile.
            from localsr.image_models.ddcolor import colorize_tensor

            result = colorize_tensor(model, img_tensor, device=device, cancel_event=cancel_event)
            progress_callback(1, 1, max(w, h))
            return result.rgb
        scale = model_info.scale
        out_channels = model_info.out_channels
        output_dtype = np.float32 if float_output else np.uint8

        def new_output() -> np.ndarray:
            # A (C, H, W) view of (H, W, C) memory: video encoders want
            # interleaved pixels, which then need no transposing copy.
            return np.zeros((h * scale, w * scale, out_channels), dtype=output_dtype).transpose(
                2, 0, 1
            )

        out_array = new_output()

        current_tile_size = tile_size
        min_tile_size = min(tile_size, 64) if safe_memory else 4
        frame_shape = getattr(model, "whole_frame_shape", None)
        whole = bool(whole_frame and callable(frame_shape) and frame_shape(h, w, halo))
        if whole:
            current_tile_size = max(w, h)

        while current_tile_size >= min_tile_size:
            try:
                tiles = list(generate_tiles(w, h, current_tile_size, halo, scale))
                total_tiles = len(tiles)
                self.prepare_tiles(current_tile_size, halo, frame=(h, w) if whole else None)
                _assign_tile_work(tiles, model_info, self.active_model or model)

                for i, t in enumerate(tiles):
                    if cancel_event.is_set():
                        raise InterruptedError("Cancelled")

                    if tile_callback is not None:
                        tile_callback(
                            "started",
                            t,
                            None,
                            i,
                            total_tiles,
                            w * scale,
                            h * scale,
                            current_tile_size,
                        )

                    out_core_np = self.run_tile(
                        t,
                        img_tensor,
                        model_info,
                        device,
                        precision,
                        halo,
                        model,
                        cancel_event=cancel_event,
                        tile_size=current_tile_size,
                        **({"float_output": True} if float_output else {}),
                    )

                    out_array[:, t.out_y : t.out_y + t.out_h, t.out_x : t.out_x + t.out_w] = (
                        out_core_np
                    )

                    if tile_callback is not None:
                        tile_callback(
                            "completed",
                            t,
                            out_core_np,
                            i + 1,
                            total_tiles,
                            w * scale,
                            h * scale,
                            current_tile_size,
                        )

                    progress_callback(i + 1, total_tiles, current_tile_size)

                    if safe_memory:
                        _clear_device_cache(device)
                        gc.collect()

                return out_array

            except RuntimeError as e:
                err_str = str(e).lower()
                if (
                    "out of memory" in err_str
                    or "not enough memory" in err_str
                    or "allocate" in err_str
                ):
                    if self._active_path is not None:
                        self._drop_prepared_backends(self._active_path)
                    _clear_device_cache(device)
                    gc.collect()

                    current_tile_size = current_tile_size // 2
                    if current_tile_size < min_tile_size:
                        self.release_model(memory_pressure=True)
                        raise DeviceOutOfMemoryError(
                            "Out of memory. Reduced tile size to minimum and still failed.",
                            device_type=device.type,
                        ) from e

                    if tile_callback is not None:
                        tile_callback(
                            "reset",
                            None,
                            None,
                            0,
                            0,
                            w * scale,
                            h * scale,
                            current_tile_size,
                        )
                    out_array = new_output()
                    continue
                raise

        raise RuntimeError("Failed to process frame.")

    def _process_ddcolor_image(
        self,
        img_tensor: torch.Tensor,
        model_info,
        model,
        device: torch.device,
        cancel_event: threading.Event,
        progress_callback: Callable[[int, int, int], None],
        *,
        safe_memory: bool = True,
        tile_callback: Callable[..., None] | None = None,
        temporary_directory: str | None = None,
        bit_depth: int = 8,
        expected_scratch_dir_identity: dict[str, int] | None = None,
    ) -> OutputWriter:
        from localsr.image_models.ddcolor import colorize_tensor

        _, h, w = img_tensor.shape
        full_tile = make_tile(w, h, 0, 0, w, h, 0, 1)
        active_size = max(w, h)
        writer = OutputWriter(
            (model_info.out_channels, h, w),
            dtype=np.uint16 if bit_depth == 16 else np.uint8,
            temporary_directory=temporary_directory,
            expected_dir_identity=expected_scratch_dir_identity,
        )
        try:
            if tile_callback is not None:
                tile_callback("started", full_tile, None, 0, 1, w, h, active_size)
            result = colorize_tensor(
                model,
                img_tensor,
                device=device,
                cancel_event=cancel_event,
                **({"bit_depth": 16} if bit_depth == 16 else {}),
            )
            if result.already_colorful and result.note:
                self.add_note(result.note)
                if self.status_callback is not None:
                    self.status_callback(result.note)
            writer.mmap[:] = result.rgb
            writer.mmap.flush()
            if tile_callback is not None:
                tile_callback("completed", full_tile, result.rgb, 1, 1, w, h, active_size)
            progress_callback(1, 1, active_size)
            if safe_memory:
                _clear_device_cache(device)
                gc.collect()
            return writer
        except Exception:
            writer.cleanup()
            raise

    def _group_statistics(self, model, model_info) -> TileStatistics | None:
        """The statistics holder of a model that shares the photo's statistics across tiles
        (the catalog says so) and runs on PyTorch, where its group norms can be steered."""
        torch_model = model if isinstance(model, torch.nn.Module) else getattr(model, "model", None)
        if (
            not self._torch_route
            or not getattr(model_info, "shared_tile_statistics", False)
            or not isinstance(torch_model, torch.nn.Module)
            or not has_group_norm(torch_model)
        ):
            return None
        return TileStatistics(torch_model)

    def _read_group_statistics(
        self,
        statistics: TileStatistics,
        tiles: list,
        img_tensor: torch.Tensor,
        model_info,
        device: torch.device,
        precision: torch.dtype,
        halo: int,
        model,
        cancel_event: threading.Event,
    ) -> None:
        """Run tiles spread over the photo to read its group-norm statistics, then let every
        tile of the real run use them. The pictures of these tiles are discarded."""
        statistics.collect()
        try:
            for tile in sample_tiles(tiles):
                if cancel_event.is_set():
                    raise InterruptedError("Cancelled")
                try:
                    self.run_tile(
                        tile,
                        img_tensor,
                        model_info,
                        device,
                        precision,
                        halo,
                        model,
                        cancel_event=cancel_event,
                    )
                except InterruptedError:
                    raise InterruptedError("Cancelled") from None
            statistics.freeze()
        except BaseException:
            statistics.local()
            raise

    def process_image(
        self,
        img_data: dict,
        model_info,
        model_path: str,
        device_str: str,
        precision_str: str,
        tile_size: int,
        halo: int,
        cancel_event: threading.Event,
        progress_callback: Callable[[int, int, int], None],
        safe_memory: bool = True,
        tile_callback: Callable[..., None] | None = None,
        temporary_directory: str | None = None,
        keep_partial: Callable[[], bool] | None = None,
        output_bit_depth: int = 8,
        expected_scratch_dir_identity: dict[str, int] | None = None,
    ) -> OutputWriter:
        """Run the model over the image in tiles.

        A stop raises InterruptedError; when ``keep_partial`` says the finished part is kept
        and a tile is finished, it raises TilesStopped with the output and those tiles.
        """
        from localsr.core.partial_image import TilesStopped

        device, precision = self.load_model(
            model_path, device_str, precision_str, model_info, safe_memory=safe_memory
        )
        model = self.active_model

        img_tensor = img_data["tensor"]
        _, h, w = img_tensor.shape
        if getattr(model_info, "architecture", "") == "DDColor":
            return self._process_ddcolor_image(
                img_tensor,
                model_info,
                model,
                device,
                cancel_event,
                progress_callback,
                safe_memory=safe_memory,
                tile_callback=tile_callback,
                temporary_directory=temporary_directory,
                bit_depth=output_bit_depth,
                expected_scratch_dir_identity=expected_scratch_dir_identity,
            )
        scale = model_info.scale
        out_dtype = np.uint16 if output_bit_depth == 16 else np.uint8

        current_tile_size = tile_size
        min_tile_size = min(tile_size, 64) if safe_memory else 4

        writer = OutputWriter(
            (model_info.out_channels, h * scale, w * scale),
            dtype=out_dtype,
            temporary_directory=temporary_directory,
            expected_dir_identity=expected_scratch_dir_identity,
        )
        statistics = self._group_statistics(model, model_info)
        try:
            while current_tile_size >= min_tile_size:
                try:
                    tiles = list(generate_tiles(w, h, current_tile_size, halo, scale))
                    total_tiles = len(tiles)
                    self.prepare_tiles(current_tile_size, halo)
                    _assign_tile_work(tiles, model_info, self.active_model or model)
                    finished: list[tuple[int, int, int, int]] = []
                    if statistics is not None and total_tiles > 1:
                        self._read_group_statistics(
                            statistics,
                            tiles,
                            img_tensor,
                            model_info,
                            device,
                            precision,
                            halo,
                            model,
                            cancel_event,
                        )

                    for i, t in enumerate(tiles):
                        if cancel_event.is_set():
                            raise _stop(writer, finished, total_tiles, keep_partial)

                        if tile_callback is not None:
                            tile_callback(
                                "started",
                                t,
                                None,
                                i,
                                total_tiles,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        try:
                            out_core_np = self.run_tile(
                                t,
                                img_tensor,
                                model_info,
                                device,
                                precision,
                                halo,
                                model,
                                cancel_event=cancel_event,
                                tile_size=current_tile_size,
                                **({"bit_depth": 16} if output_bit_depth == 16 else {}),
                            )
                        except InterruptedError:
                            raise _stop(writer, finished, total_tiles, keep_partial) from None

                        writer.write_tile(out_core_np, t.out_x, t.out_y)
                        finished.append((t.out_x, t.out_y, t.out_w, t.out_h))

                        if tile_callback is not None:
                            tile_callback(
                                "completed",
                                t,
                                out_core_np,
                                i + 1,
                                total_tiles,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        progress_callback(i + 1, total_tiles, current_tile_size)

                        if safe_memory:
                            _clear_device_cache(device)
                            gc.collect()

                    return writer

                except RuntimeError as e:
                    err_str = str(e).lower()
                    if (
                        "out of memory" in err_str
                        or "not enough memory" in err_str
                        or "allocate" in err_str
                    ):
                        if self._active_path is not None:
                            self._drop_prepared_backends(self._active_path)
                        _clear_device_cache(device)
                        gc.collect()

                        current_tile_size = current_tile_size // 2
                        if current_tile_size < min_tile_size:
                            writer.cleanup()
                            self.release_model(memory_pressure=True)
                            raise DeviceOutOfMemoryError(
                                "Out of memory. Reduced tile size to minimum and still failed.",
                                device_type=device.type,
                            ) from e

                        if tile_callback is not None:
                            tile_callback(
                                "reset",
                                None,
                                None,
                                0,
                                0,
                                w * scale,
                                h * scale,
                                current_tile_size,
                            )

                        writer.cleanup()
                        writer = OutputWriter(
                            (model_info.out_channels, h * scale, w * scale),
                            dtype=out_dtype,
                            temporary_directory=temporary_directory,
                            expected_dir_identity=expected_scratch_dir_identity,
                        )
                        continue
                    else:
                        writer.cleanup()
                        raise

            writer.cleanup()
            raise RuntimeError("Failed to process image.")
        except TilesStopped:
            raise  # the caller saves the finished tiles, then cleans the writer up
        except Exception:
            writer.cleanup()
            raise
        finally:
            if statistics is not None:
                statistics.local()
