"""Optional TensorRT FP16 PULSE inference with the normal Torch descriptor as fallback."""

import ctypes
import hashlib
import importlib
import importlib.util
import io
import logging
import os
import subprocess
import sys
import tempfile
import threading
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path

import torch

from . import gpu_guard, nvidia_pack

logger = logging.getLogger(__name__)
_DLL_DIRECTORIES = []
_BUILD_TIMEOUT_SECONDS = 300.0
# Edge tiles are padded up to a square multiple of this, so a job needs one or two
# engine shapes instead of one per edge-tile size.
_SHAPE_BUCKET = 32
# Resident engines (one per bucketed shape), least recently used dropped first.
_MAX_SESSIONS = 3
# Below this much free GPU memory, idle engines are released before another is opened.
_MIN_FREE_BYTES = 512 * 1024**2
# Compiled engines kept on disk, newest first; each new photo or video size used to add more.
_DISK_CACHE_LIMIT = 24


def eligible(architecture: str, device: torch.device, precision: str) -> bool:
    if architecture != "PULSE" or device.type != "cuda" or precision not in {"auto", "fp16"}:
        return False
    if torch.version.hip or not str(torch.version.cuda).startswith("13."):
        return False
    from .cuda_tuning import cuda_tuning_disabled

    if cuda_tuning_disabled():
        return False
    root = nvidia_pack.pack_root()
    if root is None or not nvidia_pack.installed(root):
        return False
    try:
        return torch.cuda.get_device_capability(device) >= (7, 5)
    except (RuntimeError, AssertionError):
        return False


def cache_key(gpu: str, driver: str, version: str, graph: str, shape: tuple) -> str:
    return hashlib.sha256(repr((gpu, driver, version, graph, shape)).encode()).hexdigest()


def _driver_version() -> str:
    # NVML reports the full driver release, unlike cuDriverGetVersion (CUDA ABI).
    try:
        nvml = ctypes.CDLL("nvml.dll" if sys.platform == "win32" else "libnvidia-ml.so.1")
        if nvml.nvmlInit_v2() != 0:
            return ""
        try:
            value = ctypes.create_string_buffer(96)
            if nvml.nvmlSystemGetDriverVersion(value, len(value)) == 0:
                return value.value.decode("ascii")
        finally:
            nvml.nvmlShutdown()
    except (OSError, AttributeError, UnicodeError):
        pass
    return ""


@lru_cache(maxsize=1)
def _load_runtime(root: Path):
    if not nvidia_pack.installed(root):
        raise RuntimeError("NVIDIA pack is missing or damaged")
    runtime = root / "runtime"
    if sys.platform == "win32":
        _DLL_DIRECTORIES.append(os.add_dll_directory(str(runtime / "tensorrt_libs")))
    # Only the verified, consented pack may supply the bindings. The dynamic import
    # also keeps PyInstaller from collecting an ambient TensorRT installation.
    sys.path.insert(0, str(runtime))
    try:
        spec = importlib.util.find_spec("tensorrt_bindings")
        if (
            spec is None
            or not spec.origin
            or not Path(spec.origin).resolve().is_relative_to(runtime.resolve())
        ):
            raise RuntimeError("TensorRT bindings are outside the NVIDIA pack")
        return importlib.import_module("tensorrt_bindings")
    finally:
        sys.path.remove(str(runtime))


def _export(descriptor, shape: tuple) -> bytes:
    from .onnx_runtime import _RawImage

    buffer = io.BytesIO()
    with torch.inference_mode(False), torch.no_grad():
        module = _RawImage(descriptor)
        torch.onnx.export(
            module,
            (torch.zeros(shape, dtype=torch.float32),),
            buffer,
            input_names=["image"],
            output_names=["restored"],
            opset_version=20,
            dynamo=False,
            external_data=False,
        )
    return buffer.getvalue()


def _build(trt, log, graph: bytes) -> bytes:
    builder = trt.Builder(log)
    network = builder.create_network(0)
    parser = trt.OnnxParser(network, log)
    if not parser.parse(graph):
        raise RuntimeError("TensorRT could not parse PULSE ONNX")
    config = builder.create_builder_config()
    config.set_flag(trt.BuilderFlag.FP16)
    config.clear_flag(trt.BuilderFlag.TF32)
    config.set_memory_pool_limit(trt.MemoryPoolType.WORKSPACE, 256 * 1024**2)
    serialized = builder.build_serialized_network(network, config)
    if serialized is None:
        raise RuntimeError("TensorRT could not build PULSE engine")
    return bytes(serialized)


def build_main(args: list[str]) -> int:
    source, destination, index = args
    root = nvidia_pack.pack_root()
    if root is None or not nvidia_pack.installed(root):
        raise RuntimeError("NVIDIA pack is missing or damaged")
    with torch.cuda.device(int(index)):
        trt = _load_runtime(root)
        log = trt.Logger(trt.Logger.WARNING)
        Path(destination).write_bytes(_build(trt, log, Path(source).read_bytes()))
    return 0


def _build_in_child(root: Path, graph: bytes, device: torch.device) -> bytes:
    # A faulty builder, or one that runs out of time, cannot kill the inference worker.
    # This is the same local executable used for the GPU preflight, with no downloads.
    with tempfile.TemporaryDirectory(prefix="localsr-pulse-tensorrt-") as directory:
        source = Path(directory) / "pulse.onnx"
        destination = Path(directory) / "pulse.engine"
        source.write_bytes(graph)
        index = device.index if device.index is not None else torch.cuda.current_device()
        command = gpu_guard._child_command(
            "--nvidia-build", str(source), str(destination), str(index)
        )
        with (Path(directory) / "builder.log").open("wb") as log:
            subprocess.run(
                command,
                env=dict(os.environ, **{nvidia_pack.ROOT_ENV: str(root)}),
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                timeout=min(gpu_guard.TIMEOUT_SECONDS, _BUILD_TIMEOUT_SECONDS),
                check=True,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
        return destination.read_bytes()


def _trim_engine_cache(directory: Path) -> None:
    try:
        engines = sorted(
            directory.glob("*.engine"), key=lambda path: path.stat().st_mtime_ns, reverse=True
        )
        for stale in engines[_DISK_CACHE_LIMIT:]:
            stale.unlink(missing_ok=True)
    except OSError:
        logger.warning("Could not trim the PULSE engine cache", exc_info=True)


def _bucket_shape(shape: tuple) -> tuple:
    side = -(-max(shape[-2:]) // _SHAPE_BUCKET) * _SHAPE_BUCKET
    return (*shape[:-2], side, side)


def _save(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        pending = Path(temp.name)
        temp.write(data)
    try:
        os.replace(pending, path)
    finally:
        pending.unlink(missing_ok=True)


class _Session:
    def __init__(self, root: Path, graph: bytes, cache: Path | None, device: torch.device):
        data = None
        if cache is None or not cache.is_file():
            data = _build_in_child(root, graph, device)
        trt = _load_runtime(root)
        self.log = trt.Logger(trt.Logger.WARNING)
        self.runtime = trt.Runtime(self.log)
        self.engine = None
        if cache is not None and cache.is_file():
            try:
                self.engine = self.runtime.deserialize_cuda_engine(cache.read_bytes())
                if self.engine is not None:
                    logger.info("PULSE TensorRT disk engine cache hit: %s", cache.name)
                    # Recently used engines survive the trim.
                    os.utime(cache)
            except (OSError, RuntimeError):
                pass
        if self.engine is None:
            if data is None:
                data = _build_in_child(root, graph, device)
            self.engine = self.runtime.deserialize_cuda_engine(data)
            logger.info("PULSE TensorRT built a new engine")
            if self.engine is not None and cache is not None:
                try:
                    _save(cache, data)
                except OSError:
                    logger.warning("Could not save PULSE engine cache", exc_info=True)
                _trim_engine_cache(cache.parent)
        if self.engine is None:
            raise RuntimeError("TensorRT could not deserialize PULSE engine")
        self.context = self.engine.create_execution_context()
        if self.context is None:
            raise RuntimeError("TensorRT could not create PULSE context")
        # FP16 tactics with float32 network input and output.
        if any(self.engine.get_tensor_dtype(name) != trt.float32 for name in ("image", "restored")):
            raise RuntimeError("Unexpected PULSE TensorRT tensor type")

    def run(self, image: torch.Tensor) -> torch.Tensor:
        source = image.float().contiguous()
        output = torch.empty(
            tuple(self.engine.get_tensor_shape("restored")),
            device=image.device,
            dtype=torch.float32,
        )
        if not (
            self.context.set_tensor_address("image", source.data_ptr())
            and self.context.set_tensor_address("restored", output.data_ptr())
        ):
            raise RuntimeError("TensorRT could not bind PULSE buffers")
        stream = torch.cuda.current_stream(image.device)
        if not self.context.execute_async_v3(stream.cuda_stream):
            raise RuntimeError("TensorRT PULSE execution failed")
        if not torch.isfinite(output).all().item():
            raise RuntimeError("TensorRT returned non-finite PULSE pixels")
        return output.clamp_(0, 1).to(image.dtype)


class PulseTensorRT:
    """A few resident static-shape engines, lazy preparation and per-shape quality checks."""

    def __init__(self, descriptor, root: Path):
        self._descriptor = descriptor
        self.root = root
        # Bucketed input shape -> a session whose quality check passed, oldest first.
        self._sessions: OrderedDict[tuple, _Session] = OrderedDict()
        self._disabled = False
        self.last_tile_used_tensorrt = False
        self._lock = threading.RLock()
        self._crash_key = None
        self._notes = gpu_guard.CrashNotes(gpu_guard.gate_cache_directory())

    def __getattr__(self, name):
        return getattr(self._descriptor, name)

    def clear_tensorrt(self):
        with self._lock:
            self._sessions.clear()

    def _make_room(self, device) -> None:
        while len(self._sessions) >= _MAX_SESSIONS:
            self._sessions.popitem(last=False)
        if not self._sessions:
            return
        try:
            free, _total = torch.cuda.mem_get_info(device)
        except (RuntimeError, AssertionError, ValueError):
            return
        if free < _MIN_FREE_BYTES:
            self._sessions.clear()
            torch.cuda.empty_cache()

    def _open(self, image):
        properties = torch.cuda.get_device_properties(image.device)
        gpu = repr(
            (
                properties.name,
                properties.major,
                properties.minor,
                properties.total_memory,
                getattr(properties, "uuid", None),
                image.device.index,
            )
        )
        driver = _driver_version()
        version = f"{nvidia_pack.VERSION}/{torch.__version__}/fp16-workspace256-v1"
        self._crash_key = "pulse-tensorrt:" + cache_key(gpu, driver, version, "", ())
        if self._notes.crashed(self._crash_key):
            raise RuntimeError("TensorRT previously crashed on this GPU and driver")
        graph = _export(self._descriptor, tuple(image.shape))
        key = cache_key(gpu, driver, version, hashlib.sha256(graph).hexdigest(), tuple(image.shape))
        # Unknown driver identity may use an in-memory engine only.
        cache = self.root / "engines" / f"{key}.engine" if driver else None
        with self._notes.watch(self._crash_key), torch.cuda.device(image.device):
            return _Session(self.root, graph, cache, image.device)

    def _check_quality(self, image, candidate):
        reference = self._descriptor(image)
        if reference.shape != candidate.shape:
            raise RuntimeError("TensorRT PULSE output shape differs")
        difference = (reference.float() - candidate.float()).abs()
        if (
            not torch.isfinite(difference).all().item()
            or difference.max().item() > 8 / 255
            or difference.square().mean().item() > 1e-5
        ):
            raise RuntimeError("TensorRT PULSE quality check failed")

    def __call__(self, image):
        self.last_tile_used_tensorrt = False
        # Preserve the original Spandrel route for unsupported devices/large frames.
        if self._disabled or max(image.shape[-2:]) > 512:
            return self._descriptor(image)
        height, width = image.shape[-2:]
        shape = _bucket_shape(tuple(image.shape))
        if shape != tuple(image.shape):
            # Only the far sides grow, beyond the tile's halo; the result is cropped back.
            image = torch.nn.functional.pad(
                image, (0, shape[-1] - width, 0, shape[-2] - height), mode="replicate"
            )
        with self._lock:
            try:
                session = self._sessions.get(shape)
                new_shape = session is None
                if new_shape:
                    self._make_room(image.device)
                    session = self._open(image)
                else:
                    self._sessions.move_to_end(shape)
                with self._notes.watch(self._crash_key), torch.cuda.device(image.device):
                    candidate = session.run(image)
                    if new_shape:
                        from .onnx_runtime import _test_pattern

                        self._check_quality(image, candidate)
                        pattern = _test_pattern(shape).to(device=image.device, dtype=image.dtype)
                        self._check_quality(pattern, session.run(pattern))
                        self._sessions[shape] = session
                        logger.info("PULSE TensorRT FP16 accepted for %s", shape)
                self.last_tile_used_tensorrt = True
                scale = candidate.shape[-1] // shape[-1]
                return candidate[..., : height * scale, : width * scale]
            except Exception as error:  # noqa: BLE001 - native bindings raise varying exceptions
                self._disabled = True
                self.clear_tensorrt()
                logger.warning("PULSE TensorRT unavailable, using PyTorch: %s", error)
                return self._descriptor(image[..., :height, :width])
