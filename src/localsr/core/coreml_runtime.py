"""Core ML execution on Apple silicon: the Neural Engine first, then the GPU.

A PyTorch checkpoint is converted on first use into an fp16 Core ML program for
one square input shape, compiled, and cached on disk. Every tile is padded to
that shape because the Neural Engine only runs static shapes, and each new shape
costs a conversion and a compile. The first real tile is a gate: Core ML must
reproduce the PyTorch result on the same pixels and must not be meaningfully
slower than the PyTorch MPS path. The verdict is stored per Mac, macOS version
and toolchain, so later jobs skip the gate. Anything that fails keeps PyTorch.
"""

import contextlib
import copy
import errno
import functools
import importlib.util
import json
import logging
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import torch
import torch.nn.functional as F

from localsr.core.disk_space import available_bytes

from .. import __version__ as APP_VERSION

# The tables and the catalog rule live in coreml_units (standard library only), so the release
# checks export the desktop catalog before the engine's dependencies are installed.
from .coreml_units import (
    APPLE_GPU_FP16,
    COMPUTE_UNITS,
    COMPUTE_UNITS_BY_CHECKPOINT,
    CORE_ML_GPU,
    NEURAL_ENGINE,
)
from .coreml_units import catalog_coreml_units as catalog_coreml_units
from .coreml_units import engine_architecture as _engine_architecture
from .preparation import (
    PreparationTimeout,
    bounded_preparation,
    busy_slot,
    start_in_background,
    wait_for_background,
)

logger = logging.getLogger(__name__)

# The Neural Engine uses far less energy than the GPU, so keep it unless the
# PyTorch path is clearly faster on this Mac (newer GPUs can be).
NEURAL_ENGINE_SPEED_MARGIN = 1.3
MINIMUM_PSNR = 45.0
# Set by `benchmark_gate` while the benchmark scores its own synthetic workloads: the gate then
# checks accuracy alone, at the benchmark's frozen floor. Whether the Neural Engine beats this
# Mac's GPU is what the benchmark measures, so the jobs' speed margin must not decide whether
# its Neural Engine row runs. The workload files are no catalog model, and their verdicts are
# stored under a key of their own, so no job ever reads them.
_benchmark_floor: float | None = None
# A gate tile needs this much input detail: a blank tile can hide FP16
# overflow that occurs on detailed content.
MINIMUM_GATE_DETAIL = 4 / 255
# Limit conversion size to bound memory use. SPAN can convert whole video frames.
MAXIMUM_PIXELS = 576 * 576
MAXIMUM_PIXELS_BY_ARCHITECTURE = {"ESRGAN": 544 * 544, "SPAN": 2_400_000}
# Every frame of a video has the same size, so these run one call per frame
# instead of overlapping tiles, reducing pixels and calls.
WHOLE_FRAME_ARCHITECTURES = {"SPAN"}
# Compile whole-frame programs only when enough temporary space is free:
# bytes per input pixel, plus headroom for the system.
COMPILE_BYTES_PER_PIXEL = 1600
COMPILE_FREE_HEADROOM = 3 * 1024**3
SIDE_ALIGNMENT = 16
# RRDBNet and SPAN use convolutions, activations, elementwise ops, scale-factor
# nearest upsampling, aligned pixel-unshuffle and pixel-shuffle, so tracing at a
# small aligned side produces the identical MIL program without running the CPU
# forward pass at full tile or whole-frame resolution.
SMALL_TRACE_ARCHITECTURES = frozenset({"ESRGAN", "RealESRGAN", "SPAN"})
SMALL_TRACE_SIDE = 16
# One budget for everything a job waits for before Core ML runs its first tile:
# converting, compiling and loading, across all compute units together. When it is
# spent the job continues on PyTorch.
PREPARE_BUDGET_SECONDS = 120.0
# A program that did not finish within the budget is skipped for this long, and
# again after an app update or an OS update (the verdict key holds the OS build).
# A week lets a one-off slow compile on a busy Mac try again, but spares every
# job the wait for a program that never compiles.
TIMEOUT_RETRY_SECONDS = 7 * 86400
# A speed rejection can reflect a busy Neural Engine or GPU during the probe, so
# re-probe once after a week or after this many uses, whichever comes first.
SPEED_REJECTION_RETRY_SECONDS = 7 * 86400
SPEED_REJECTION_MAX_USES = 20
SPEED_REJECTION_REASON = "slower than PyTorch"
# An acceptance is as old as its timings: one made while another program held the GPU would
# otherwise keep a slower unit for good. Measured again after this long.
SPEED_ACCEPTANCE_SECONDS = 7 * 86400
# A load after a late finish that takes no longer than this came from the system's
# compile cache, so the next job can use the program at once.
CACHED_LOAD_SECONDS = 15.0
COREML_SLOT = "coreml"
# A photo does not wait for its model's first conversion: the program is converted on a helper
# thread (the slot above) and the photo runs on PyTorch (lane 395). Another model is read only
# after that conversion, or after this long: the two together crowd memory on a 16 GB Mac.
BACKGROUND_WAIT_SECONDS = 60.0
BACKGROUND_NOTE = (
    "Running on the standard path: the faster one is being prepared in the background "
    "for the next photos."
)
# That conversion runs in a child process of the engine, not on the helper thread itself:
# coremltools holds the GIL while it converts, and beside it the next photo's PyTorch tiles
# took 4x as long. The child runs at this nice value and is stopped after this long (stored
# as a timeout, like a job's own budget), or when the engine ends (child_processes).
CONVERTER_NICE = 10
BACKGROUND_CONVERSION_SECONDS = 600.0
CONVERT_ARGUMENT = "--coreml-convert"
# The converter's last line on stderr when it fails: the reason stored for the program.
CONVERT_ERROR_PREFIX = "LOCALSR-COREML-CONVERSION-ERROR: "
# Its exit code for a failure from missing resources (memory, disk), which stores nothing.
CONVERT_RESOURCE_EXIT = 3
# Bump when the conversion recipe changes so stale programs are not reused.
RECIPE_VERSION = 1
# Architectures whose conversion recipe changed on its own: 2 = RealPLKSR converted from
# the Neural Engine rewrite (plksr_neural_engine), so programs from the 17x17 recipe go.
RECIPE_VERSION_BY_ARCHITECTURE = {"PLKSR": 2}
GATE_VERSION = 2
CACHE_ENV = "LOCALSR_COREML_CACHE"
DISABLE_ENV = "LOCALSR_DISABLE_COREML"
FORCE_ENV = "LOCALSR_FORCE_COREML"
# Measured sustained 1080p RealESRGAN Compact ANE auto-route scope on M1 Pro 16 GiB:
# 40 full 320x320 tiles avoid the small-image edge-padding penalty (0.618x at 320x320)
# and run 1.24x faster at ~3.0x lower net energy per frame; 60 frames amortizes the
# ~5.4 s cold compile (~16-frame break-even).
COMPACT_AUTO_SCALE = 4
COMPACT_AUTO_TILE_SIZE = 256
COMPACT_AUTO_HALO = 32
COMPACT_AUTO_MIN_PIXELS = 1920 * 1080
COMPACT_AUTO_MIN_FRAMES = 60

UNIT_LABELS = {NEURAL_ENGINE: "the Neural Engine", CORE_ML_GPU: "the GPU (Core ML)"}


@dataclass(frozen=True)
class MeasuredWholeFrame:
    """A PULSE checkpoint and program shape whose whole-frame Neural Engine route was measured.

    Under ``LOCALSR_COREML_PULSE_WHOLE=auto`` (the default) only these pairs run whole frames;
    every other PULSE checkpoint and shape keeps its tiles unless the variable is ``1``.
    """

    model_id: str
    shape: tuple[int, int]
    # The chip it was measured on, or None where the per-Mac gate (accuracy and speed against
    # PyTorch) is enough: a program that small runs on the Neural Engine of every Apple chip.
    chip: str | None
    minimum_total_gb: int
    minimum_available_gb: int
    # Frames a job needs before a cold compile pays for itself; 1 once the program is loaded.
    cold_frames: int
    maximum_pixels: int

    @property
    def sha256(self) -> str:
        from .model_catalog import CATALOG_BY_ID, VIDEO_CATALOG_BY_ID

        if (image := CATALOG_BY_ID.get(self.model_id)) is not None:
            return image.sha256
        return VIDEO_CATALOG_BY_ID[self.model_id].files[0].sha256


MEASURED_PULSE_WHOLE_FRAMES: tuple[MeasuredWholeFrame, ...] = (
    # RC2 Photo S at 640x360: 154.85 -> 90.14 ms/frame, byte-identical. Four to five seconds
    # to compile, so allow at least 100 frames cold.
    MeasuredWholeFrame(
        "localsr_quick_x4_v1", (432, 704), "Apple M1 Pro", 16, 4, 100, MAXIMUM_PIXELS
    ),
    # Live x2 (PULSE 32x4) at 1280x720 on an M1 Pro: 24/24 ops on the Neural Engine, 34 ms
    # per frame, 63 dB against PyTorch (moonshot realtime-ane-video, 2026-12-22). The live
    # video mode needs the whole frame, so it starts at once; portrait is the same program
    # turned on its side.
    MeasuredWholeFrame("localsr_live_x2_v1", (720, 1280), None, 8, 2, 1, 1_100_000),
    MeasuredWholeFrame("localsr_live_x2_v1", (1280, 720), None, 8, 2, 1, 1_100_000),
)


def measured_whole_frame(identity: str, shape: tuple[int, int]) -> MeasuredWholeFrame | None:
    """The measured whole-frame rule for this checkpoint digest and program shape, if any."""
    for rule in MEASURED_PULSE_WHOLE_FRAMES:
        if rule.shape == tuple(shape) and rule.sha256 == identity:
            return rule
    return None


@contextlib.contextmanager
def benchmark_gate(minimum_psnr: float):
    """Gate Core ML on accuracy alone, at ``minimum_psnr``, while the block runs (see
    `_benchmark_floor`). Only the benchmark uses this, around its own synthetic workloads."""
    global _benchmark_floor
    previous, _benchmark_floor = _benchmark_floor, float(minimum_psnr)
    try:
        yield
    finally:
        _benchmark_floor = previous


@functools.cache
def coreml_available() -> bool:
    """Whether this process can convert and run Core ML programs."""
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    # coremltools imports even without its native module and then silently
    # cannot run anything, so look for that module. Finding it does not import
    # the package, which would add most of a second to every worker start.
    spec = importlib.util.find_spec("coremltools")
    locations = spec.submodule_search_locations if spec is not None else None
    return any(any(Path(location).glob("libcoremlpython*.so")) for location in (locations or ()))


def _coreml_disabled() -> bool:
    return os.environ.get(DISABLE_ENV, "").strip().lower() in {"1", "true", "yes", "on"}


def _coreml_forced() -> bool:
    return not _coreml_disabled() and os.environ.get(FORCE_ENV, "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


_RUNTIME_PATCH_MARKERS = (
    "_lsr_orig_forward",
    "_lsr_rrdb_wrapped",
    "_fused_from",
    "_localsr_accel",
)
_RUNTIME_PATCH_ATTRS = (
    "forward",
    "calculate_mask",
    "_lsr_orig_forward",
    "_lsr_orig_calc_mask",
    "_lsr_rrdb_wrapped",
    "_lsr_rrdb_scratch",
    "_lsr_fft_cache",
    "_lsr_rpb_cache",
    "_lsr_mask_cache",
    "_lsr_cat_weights",
    "_fused_from",
    "_localsr_accel",
)


def _optimize_torch_fallback(module: torch.nn.Module, architecture: str) -> None:
    """Apply LocalSR's inference-only PyTorch optimizations to the Core ML fallback."""
    from types import SimpleNamespace

    from . import fast_cnn
    from .inference import _fuse_span_once
    from .restore_kernels import accelerate_restoration_model

    # Some architectures (e.g. RRDBNet) expose an inner ``.model`` Sequential; wrap
    # the root module so helpers that unwrap descriptors target ``module`` itself.
    wrapper = SimpleNamespace(model=module)
    if architecture == "SPAN":
        _fuse_span_once(wrapper)
    else:
        accelerate_restoration_model(module, architecture)
    fast_cnn.optimize_model(wrapper, architecture)


@contextlib.contextmanager
def _without_runtime_patches(root: torch.nn.Module):
    """Temporarily strip instance-level runtime forward patches before deepcopy/tracing."""
    saved: list[tuple[torch.nn.Module, dict[str, object]]] = []
    saved_inplace: list[torch.nn.Module] = []
    for module in root.modules():
        if isinstance(module, torch.nn.Mish) and module.inplace:
            saved_inplace.append(module)
            module.inplace = False
        if not any(marker in module.__dict__ for marker in _RUNTIME_PATCH_MARKERS):
            continue
        stashed: dict[str, object] = {}
        for attr in _RUNTIME_PATCH_ATTRS:
            if attr in module.__dict__:
                stashed[attr] = module.__dict__.pop(attr)
        if stashed:
            saved.append((module, stashed))
    try:
        yield
    finally:
        for module, stashed in saved:
            module.__dict__.update(stashed)
        for module in saved_inplace:
            module.inplace = True


def coreml_units_for(architecture: str) -> tuple[str, ...]:
    """Return the Core ML compute units to try for an architecture, if any."""
    if _coreml_disabled():
        return ()
    if (
        COREML_UNITS_OVERRIDE is None
        and architecture == "RealESRGAN Compact"
        and os.environ.get("LOCALSR_COREML_COMPACT", "").strip() == "1"
    ):
        return (NEURAL_ENGINE, CORE_ML_GPU) if coreml_available() else ()
    units = COREML_UNITS_OVERRIDE if COREML_UNITS_OVERRIDE is not None else COMPUTE_UNITS
    architecture = _engine_architecture(architecture)
    if not units.get(architecture) or not coreml_available():
        return ()
    return units[architecture]


def compact_sustained_auto_load_eligible(architecture: str, scale: int) -> bool:
    """Whether RealESRGAN Compact may wrap in Core ML for scoped sustained-video ANE auto."""
    if (
        _coreml_disabled()
        or COREML_UNITS_OVERRIDE is not None
        or architecture != "RealESRGAN Compact"
        or scale != COMPACT_AUTO_SCALE
        or os.environ.get("LOCALSR_COREML_COMPACT", "auto").strip().lower() != "auto"
        or os.environ.get("LOCALSR_COREML_FP16_IO") == "1"
        or not coreml_available()
        or _chip_name() != "Apple M1 Pro"
    ):
        return False
    import psutil

    return psutil.virtual_memory().total >= 16 * 1024**3


def coreml_units_for_checkpoint(
    model_id: str | None,
    architecture: str | None = None,
    *,
    shared_tile_statistics: bool = False,
) -> tuple[str, ...]:
    """Return the Core ML compute units for a catalog checkpoint, or its architecture's default.

    Used for per-checkpoint exceptions to ``COMPUTE_UNITS`` (see ``COMPUTE_UNITS_BY_CHECKPOINT``).
    A checkpoint that shares the photo's group-norm statistics across tiles gets none: a
    compiled program cannot take them, so it runs on PyTorch (core/tile_statistics.py).
    """
    if _coreml_disabled() or shared_tile_statistics:
        return ()
    if model_id and model_id in COMPUTE_UNITS_BY_CHECKPOINT:
        units = COMPUTE_UNITS_BY_CHECKPOINT[model_id]
        return units if units and coreml_available() else ()
    return coreml_units_for(architecture) if architecture else ()


# Tests replace the policy without patching the module's constant.
COREML_UNITS_OVERRIDE: dict[str, tuple[str, ...]] | None = None


def cache_directory() -> Path:
    override = os.environ.get(CACHE_ENV)
    if override:
        return Path(override)
    return Path.home() / "Library" / "Caches" / "LocalSR" / "coreml"


def _existing_parent(path: Path) -> Path:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path


def checkpoint_identity(path: str) -> str:
    """Identify a checkpoint by content, using the catalog digest when known."""
    from .model_catalog import CATALOG_BY_FILENAME, cached_file_sha256

    catalog_model = CATALOG_BY_FILENAME.get(os.path.basename(path))
    if catalog_model is not None and catalog_model.sha256:
        return catalog_model.sha256
    return cached_file_sha256(path)


def _chip_name() -> str:
    try:
        return subprocess.run(
            ["/usr/sbin/sysctl", "-n", "machdep.cpu.brand_string"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return platform.processor() or "unknown"


def _psnr(first: np.ndarray, second: np.ndarray) -> float:
    first_flat = first.reshape(-1)
    second_flat = second.reshape(-1)
    total = first_flat.size
    if total == 0:
        return math.inf
    chunk = 1 << 20
    sse = 0.0
    for start in range(0, total, chunk):
        a = np.clip(first_flat[start : start + chunk].astype(np.float32, copy=False), 0.0, 1.0)
        b = np.clip(second_flat[start : start + chunk].astype(np.float32, copy=False), 0.0, 1.0)
        diff = a - b
        sse += float(np.dot(diff, diff))
    error = sse / total
    return math.inf if error == 0 else 10 * math.log10(1 / error)


def _align(value: int, multiple: int) -> int:
    return (value + multiple - 1) // multiple * multiple


def _move_tensor_attributes(module: torch.nn.Module, device: torch.device) -> None:
    """Move plain tensor attributes that .to() does not see.

    SPAN keeps its RGB mean as an ordinary attribute and moves it to the input's
    device during forward, so a model that already ran on MPS carries an MPS
    tensor into an otherwise CPU copy.
    """
    for child in module.modules():
        for name, value in list(vars(child).items()):
            if isinstance(value, torch.Tensor) and value.device != device:
                setattr(child, name, value.to(device))


_UNIT_CODES = {"CPU_ONLY": 0, "CPU_AND_GPU": 1, "ALL": 2, "CPU_AND_NE": 3}
_ARRAY_TYPES = {65552: np.float16, 65568: np.float32}


class _NativeRunner:
    """Predict through Core ML's Objective-C API (PyObjC).

    coremltools holds the GIL for the whole prediction, so nothing else in the
    worker (decoding, the encoder hand-off) can run while the Neural Engine
    works; Core ML called through PyObjC releases it. It also hands back the
    program's FP16 output directly, which halves the time per call.
    """

    def __init__(self, path: Path, unit: str):
        import CoreML
        import Foundation

        configuration = CoreML.MLModelConfiguration.alloc().init()
        configuration.setComputeUnits_(_UNIT_CODES[unit])
        model, error = CoreML.MLModel.modelWithContentsOfURL_configuration_error_(
            Foundation.NSURL.fileURLWithPath_(str(path)), configuration, None
        )
        if model is None:
            raise RuntimeError(str(error))
        constraint = model.modelDescription().inputDescriptionsByName()["image"]
        shape = [int(value) for value in constraint.multiArrayConstraint().shape()]
        half_input = (
            os.environ.get("LOCALSR_COREML_FP16_IO") == "1"
            and int(constraint.multiArrayConstraint().dataType()) == 65552
        )
        input_type = (
            CoreML.MLMultiArrayDataTypeFloat16 if half_input else CoreML.MLMultiArrayDataTypeFloat32
        )
        array, error = CoreML.MLMultiArray.alloc().initWithShape_dataType_error_(
            shape, input_type, None
        )
        if array is None:
            raise RuntimeError(str(error))
        features, error = CoreML.MLDictionaryFeatureProvider.alloc().initWithDictionary_error_(
            {"image": array}, None
        )
        if features is None:
            raise RuntimeError(str(error))
        self.unit = unit
        self.model, self.array, self.features = model, array, features
        self.input = self._view(array, np.float16 if half_input else np.float32)

    @staticmethod
    def _view(array, dtype) -> np.ndarray:
        shape = [int(value) for value in array.shape()]
        strides = [int(value) for value in array.strides()]
        item = np.dtype(dtype).itemsize
        raw = np.frombuffer(array.dataPointer().as_buffer(strides[0] * shape[0] * item), dtype)
        return np.lib.stride_tricks.as_strided(
            raw, shape=shape, strides=[stride * item for stride in strides]
        )

    def predict(self, inputs: dict) -> dict:
        import objc

        np.copyto(self.input, inputs["image"])
        # Core ML returns autoreleased outputs (about 100 MB for a whole frame).
        # Worker threads have no run loop to drain them, so drain per call.
        with objc.autorelease_pool():
            output, error = self.model.predictionFromFeatures_error_(self.features, None)
            if output is None:
                raise RuntimeError(str(error))
            result = output.featureValueForName_("restored").multiArrayValue()
            # Copy while Core ML still owns the buffer, keeping its FP16; PyTorch's
            # copy is multithreaded, and the engine casts to FP32 once afterwards.
            view = self._view(result, _ARRAY_TYPES[int(result.dataType())])
            restored = torch.from_numpy(view).clone()
            del view, result, output
        return {"restored": restored}


_RESOURCE_FAILURE = re.compile(
    r"out of memory|out of disk|not enough memory|no space left|cannot allocate memory"
    r"|did not finish compiling|timed out|was killed|killed by signal|terminated by signal"
    r"|signal 9|\bsigkill\b",
    re.IGNORECASE,
)


def _is_resource_failure(error: BaseException | str) -> bool:
    """True when a failure came from missing resources, not from a wrong result.

    Out of memory (MPS, CUDA, Core ML), a full disk and a killed or timed-out
    compile say nothing about the Core ML program, so they are never stored as
    a rejection: a later run with more resources tries the program again.
    """
    if isinstance(error, MemoryError | TimeoutError):
        return True
    if isinstance(error, OSError) and error.errno in (errno.ENOSPC, errno.ENOMEM):
        return True
    return bool(_RESOURCE_FAILURE.search(str(error)))


def _now() -> datetime:
    return datetime.now(UTC)


class _ConversionOverran(TimeoutError):
    """A background conversion that was stopped after ``seconds``."""

    def __init__(self, seconds: float):
        super().__init__(f"The Core ML conversion did not finish in {seconds:.0f} s")
        self.seconds = seconds


def _converter_command(arguments: list[str]) -> list[str]:
    from .gpu_guard import _child_command

    return _child_command(CONVERT_ARGUMENT, *arguments)


def _run_converter(traced: Path, staging: Path, shape: tuple[int, int], channels: int) -> None:
    """Convert the traced graph in ``traced`` into ``staging/model.mlmodelc`` in a child
    process (``convert_main``), at low priority, waiting without the GIL."""
    from . import child_processes

    arguments = [str(traced), str(staging), str(shape[0]), str(shape[1]), str(channels)]
    log_path = staging / "converter.log"
    with log_path.open("wb") as log:
        process = child_processes.start(
            _converter_command(arguments), stdout=log, stderr=subprocess.STDOUT
        )
    try:
        with contextlib.suppress(AttributeError, OSError):
            os.setpriority(os.PRIO_PROCESS, process.pid, CONVERTER_NICE)
        try:
            process.wait(timeout=BACKGROUND_CONVERSION_SECONDS)
        except subprocess.TimeoutExpired:
            raise _ConversionOverran(BACKGROUND_CONVERSION_SECONDS) from None
    finally:
        child_processes.stop(process, grace=2.0)
    code = process.returncode
    if code == 0 and (staging / "model.mlmodelc" / "coremldata.bin").exists():
        return
    text = log_path.read_text(encoding="utf-8", errors="replace")
    reasons = [
        line[len(CONVERT_ERROR_PREFIX) :]
        for line in text.splitlines()
        if line.startswith(CONVERT_ERROR_PREFIX)
    ]
    if code is not None and code < 0:
        raise RuntimeError(f"The Core ML converter was killed by signal {-code}")
    reason = reasons[-1] if reasons else f"the converter ended with exit code {code}"
    if code == CONVERT_RESOURCE_EXIT:
        raise MemoryError(reason)
    logger.debug("Core ML converter output:\n%s", text[-4000:])
    raise RuntimeError(reason)


def _convert_traced(traced, input_channels: int, shape: tuple[int, int], staging: Path) -> None:
    """Convert a traced graph into the compiled program ``staging/model.mlmodelc``."""
    import coremltools as ct
    import tqdm

    # coremltools reports progress through tqdm, whose default lock is a
    # multiprocessing semaphore. Creating one starts multiprocessing's
    # resource tracker, a child process that a frozen worker would launch
    # as another copy of itself, over and over.
    tqdm.tqdm.set_lock(threading.RLock())
    program = ct.convert(
        traced,
        inputs=[ct.TensorType(name="image", shape=(1, input_channels, *shape))],
        outputs=[ct.TensorType(name="restored")],
        convert_to="mlprogram",
        compute_precision=ct.precision.FLOAT16,
        minimum_deployment_target=ct.target.macOS14,
        # Without this, convert() loads the program on every compute unit
        # to hand back a model that is only saved here, and that load
        # compiles it for the Neural Engine with no bound.
        skip_model_load=True,
    )
    package = staging / "model.mlpackage"
    program.save(str(package))
    del program
    compiled = Path(ct.models.utils.compile_model(str(package)))
    shutil.move(str(compiled), staging / "model.mlmodelc")
    shutil.rmtree(package, ignore_errors=True)


def convert_main(argv: list[str]) -> int:
    """The converter child (``--coreml-convert``): traced graph, staging folder, height,
    width and input channels in; the compiled program in the staging folder out."""
    traced_path, staging, height, width, channels = argv
    try:
        traced = torch.jit.load(traced_path)
        _convert_traced(traced, int(channels), (int(height), int(width)), Path(staging))
    except Exception as error:  # noqa: BLE001 - reported through the exit code
        import traceback

        traceback.print_exc()
        reason = " ".join(str(error).split()) or type(error).__name__
        print(CONVERT_ERROR_PREFIX + reason, file=sys.stderr, flush=True)
        return CONVERT_RESOURCE_EXIT if _is_resource_failure(error) else 1
    return 0


def timeout_verdict(seconds: float, now: datetime | None = None) -> dict:
    """The stored verdict for a program that did not finish preparing in time."""
    now = now or _now()
    return {
        "accepted": False,
        "timed_out": True,
        "reason": f"Core ML had not finished preparing this program after {seconds:.0f} s",
        "retry_after": (now + timedelta(seconds=TIMEOUT_RETRY_SECONDS)).isoformat(
            timespec="seconds"
        ),
        "app": APP_VERSION,
    }


def _timeout_holds(value: dict) -> bool:
    try:
        retry_after = datetime.fromisoformat(str(value["retry_after"]))
    except (KeyError, ValueError):
        return False
    return value.get("app") == APP_VERSION and _now() < retry_after


def _is_speed_rejection(value: dict) -> bool:
    return not value.get("accepted") and value.get("reason") == SPEED_REJECTION_REASON


def _speed_rejection_holds(value: dict) -> bool:
    uses = value.get("uses", 0)
    if not isinstance(uses, int) or isinstance(uses, bool) or uses >= SPEED_REJECTION_MAX_USES:
        return False
    try:
        recorded = datetime.fromisoformat(str(value["recorded"]))
    except (KeyError, ValueError):
        return False
    return _now() < recorded + timedelta(seconds=SPEED_REJECTION_RETRY_SECONDS)


def _speed_acceptance_holds(value: dict) -> bool:
    if value.get("coreml_ms") is None:
        return True
    try:
        recorded = datetime.fromisoformat(str(value["recorded"]))
    except (KeyError, ValueError):
        return False
    return _now() < recorded + timedelta(seconds=SPEED_ACCEPTANCE_SECONDS)


def speed_margin(unit: str) -> float:
    """How much slower than PyTorch a unit may be and still run the model."""
    return NEURAL_ENGINE_SPEED_MARGIN if unit == NEURAL_ENGINE else 1.0


# The program, as (identity, shape), whose conversion or load holds the slot, and since when.
_slot_lock = threading.Lock()
_slot_program: tuple[str, tuple[int, int]] | None = None
_slot_since = 0.0


def _for_program(key: tuple[str, tuple[int, int]], work):
    """``work`` that names its program as the slot's while it runs."""

    def run():
        global _slot_program, _slot_since
        with _slot_lock:
            _slot_program, _slot_since = key, time.monotonic()
        try:
            return work()
        finally:
            with _slot_lock:
                if _slot_program == key:
                    _slot_program = None

    return run


def _slot_busy_for(key: tuple[str, tuple[int, int]]) -> float | None:
    """Seconds the slot's work for this program has run, or None when it is not this one's."""
    with _slot_lock:
        if _slot_program != key:
            return None
        since = _slot_since
    return time.monotonic() - since if busy_slot(COREML_SLOT) else None


def wait_for_background_compile(cancel_event: threading.Event | None = None) -> None:
    """Before another model is read: let a photo's background conversion finish first."""
    wait_for_background(COREML_SLOT, BACKGROUND_WAIT_SECONDS, cancel_event=cancel_event)


def _may_try(verdict: dict | None) -> bool:
    """Whether a unit with this stored verdict is still a candidate (as ``_next_runner``)."""
    return (
        verdict is None
        or bool(verdict.get("accepted"))
        or (_coreml_forced() and _is_speed_rejection(verdict))
    )


def _load_compiled(path: Path, unit: str):
    """Load a compiled program; the Neural Engine compiles it on first load.

    That compile can run for minutes on some graphs and cannot be interrupted, so
    callers run this through ``bounded_preparation``.
    """
    try:
        try:
            return _NativeRunner(path, unit)
        except ImportError:
            import coremltools as ct

            return ct.models.CompiledMLModel(str(path), compute_units=getattr(ct.ComputeUnit, unit))
    except Exception as error:  # noqa: BLE001
        raise RuntimeError(f"Core ML could not load the program: {error}") from error


class _Program:
    """One converted shape of one checkpoint, with its stored verdicts."""

    def __init__(self, root: Path, architecture: str, identity: str, shape: tuple[int, int]):
        import coremltools as ct

        self.architecture = architecture
        self.shape = shape
        self.chip = _chip_name()
        self.macos = platform.mac_ver()[0]
        self.prefix = f"{architecture}-{identity[:16]}-{shape[0]}x{shape[1]}-"
        recipe = RECIPE_VERSION_BY_ARCHITECTURE.get(architecture, RECIPE_VERSION)
        if os.environ.get("LOCALSR_COREML_STABLE_KEY", "1").strip() != "0":
            ct_parts = str(ct.__version__).split(".")
            ct_minor = ".".join(ct_parts[:2]) if len(ct_parts) >= 2 else str(ct.__version__)
            name = f"{self.prefix}r{recipe}-ct{ct_minor}"
        else:
            name = (
                f"{self.prefix}r{recipe}-ct{ct.__version__}-torch{torch.__version__.split('+')[0]}"
            )
        self.directory = root / name
        self.compiled = self.directory / "model.mlmodelc"
        self.verdicts_path = self.directory / "verdicts.json"
        self.fp16_io = os.environ.get("LOCALSR_COREML_FP16_IO") == "1"
        self.trace_shape: tuple[int, int] | None = None
        self.torch_tag: str = ""

    def _trace_shape(self) -> tuple[int, int]:
        if self.architecture not in SMALL_TRACE_ARCHITECTURES:
            return self.shape
        candidate = self.trace_shape or (SMALL_TRACE_SIDE, SMALL_TRACE_SIDE)
        if candidate[0] <= self.shape[0] and candidate[1] <= self.shape[1]:
            return candidate
        return self.shape

    def _verdict_key(self, unit: str) -> str:
        key = f"{unit}|{self.chip}|{self.macos}"
        if self.fp16_io:
            key = f"{key}|fp16-io"
        if self.torch_tag:
            key = f"{key}|{self.torch_tag}"
        if _benchmark_floor is not None:
            return f"{key}|benchmark-{_benchmark_floor:g}"
        if _coreml_forced():
            return f"{key}|forced"
        return key

    def verdict(self, unit: str) -> dict | None:
        try:
            verdicts = json.loads(self.verdicts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        value = verdicts.get(self._verdict_key(unit))
        if not isinstance(value, dict) or value.get("gate_version") != GATE_VERSION:
            return None
        if value.get("timed_out"):
            return value if _timeout_holds(value) else None
        # Rejections stored by older builds for a resource failure are not trusted.
        if not value.get("accepted") and _is_resource_failure(str(value.get("reason", ""))):
            return None
        if _is_speed_rejection(value):
            return value if _speed_rejection_holds(value) else None
        if value.get("accepted") and not _speed_acceptance_holds(value):
            return None
        return value

    def store_verdict(self, unit: str, verdict: dict) -> None:
        try:
            verdicts = json.loads(self.verdicts_path.read_text(encoding="utf-8"))
            if not isinstance(verdicts, dict):
                verdicts = {}
        except (OSError, ValueError):
            verdicts = {}
        entry = {
            **verdict,
            "gate_version": GATE_VERSION,
            "unit": unit,
            "shape": list(self.shape),
            "chip": self.chip,
            "macos": self.macos,
            "recorded": _now().isoformat(timespec="seconds"),
        }
        if _is_speed_rejection(entry):
            entry.setdefault("uses", 0)
        verdicts[self._verdict_key(unit)] = entry
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.verdicts_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(verdicts, indent=2), encoding="utf-8")
            os.replace(temporary, self.verdicts_path)
        except OSError:
            logger.warning("Could not store the Core ML verdict", exc_info=True)

    def record_verdict_use(self, unit: str) -> int | None:
        """Increment the use count of a stored speed-rejection verdict."""
        try:
            verdicts = json.loads(self.verdicts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(verdicts, dict):
            return None
        value = verdicts.get(self._verdict_key(unit))
        if (
            not isinstance(value, dict)
            or value.get("gate_version") != GATE_VERSION
            or not _is_speed_rejection(value)
        ):
            return None
        uses = value.get("uses", 0)
        if not isinstance(uses, int) or isinstance(uses, bool):
            uses = 0
        uses += 1
        value["uses"] = uses
        try:
            temporary = self.verdicts_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(verdicts, indent=2), encoding="utf-8")
            os.replace(temporary, self.verdicts_path)
        except OSError:
            logger.warning("Could not update the Core ML verdict use count", exc_info=True)
        return uses

    def clear_timeouts(self, units) -> None:
        """Forget stored timeouts of these units, after the program finished late."""
        try:
            verdicts = json.loads(self.verdicts_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(verdicts, dict):
            return
        kept = {
            key: value
            for key, value in verdicts.items()
            if not (
                isinstance(value, dict)
                and value.get("timed_out")
                and any(key.startswith(f"{unit}|") for unit in units)
            )
        }
        if kept != verdicts:
            temporary = self.verdicts_path.with_suffix(".tmp")
            try:
                temporary.write_text(json.dumps(kept, indent=2), encoding="utf-8")
                os.replace(temporary, self.verdicts_path)
            except OSError:
                logger.warning("Could not update the Core ML verdicts", exc_info=True)

    def _prune(self) -> None:
        """Drop this shape's programs from older recipes or toolchains, and
        staging folders a crashed conversion left behind."""
        cutoff = time.time() - 86400
        for entry in self.directory.parent.iterdir():
            stale_program = entry.name.startswith(self.prefix) and entry != self.directory
            abandoned = entry.name.startswith(".staging-") and entry.stat().st_mtime < cutoff
            if entry.is_dir() and (stale_program or abandoned):
                shutil.rmtree(entry, ignore_errors=True)

    @contextlib.contextmanager
    def _static_shuffle(self, source: torch.nn.Module, trace_shape: tuple[int, int]):
        """Trace a shuffle-factor ESRGAN without the size arithmetic of its forward pass.

        spandrel pads the input to a multiple of the shuffle factor and crops the output
        to ``size * scale``. Traced, that becomes integer operations on the tensor size,
        which coremltools casts with ``int(array)``; NumPy 2.4 rejects that for a
        one-element array, so RealESRGAN x2 failed to convert there and ran on PyTorch.
        The traced shape and the program shape are both aligned to the factor, so the
        pad and the crop do nothing and the forward pass is just unshuffle plus the body.
        Any other shape keeps the original forward pass.
        """
        patched = []
        if self.architecture in SMALL_TRACE_ARCHITECTURES and self.shape is not None:
            for part in source.modules():
                factor = getattr(part, "shuffle_factor", None)
                body = getattr(part, "model", None)
                aligned = isinstance(factor, int) and factor > 0
                aligned = aligned and all(
                    side % factor == 0 for shape in (trace_shape, self.shape) for side in shape
                )
                if aligned and isinstance(body, torch.nn.Module):

                    def forward(image, _factor=factor, _body=body):
                        return _body(torch.pixel_unshuffle(image, downscale_factor=_factor))

                    part.forward = forward
                    patched.append(part)
        try:
            yield
        finally:
            for part in patched:
                del part.forward

    def _traced(self, source: torch.nn.Module, input_channels: int):
        _move_tensor_attributes(source, torch.device("cpu"))
        with torch.inference_mode(False), torch.no_grad():
            trace_shape = self._trace_shape()
            example = torch.rand(1, input_channels, *trace_shape)
            with self._static_shuffle(source, trace_shape):
                return torch.jit.trace(source, example, check_trace=False)

    def _install(self, staging: Path) -> None:
        if self.directory.exists():
            # A previous attempt left a verdict file but no program.
            shutil.move(str(staging / "model.mlmodelc"), self.compiled)
        else:
            os.replace(staging, self.directory)

    def ensure_compiled(self, source: torch.nn.Module, input_channels: int) -> None:
        if (self.compiled / "coremldata.bin").exists():
            return
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self._prune()
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.directory.parent))
        try:
            started = time.perf_counter()
            traced = self._traced(source, input_channels)
            _convert_traced(traced, input_channels, self.shape, staging)
            del traced
            self._install(staging)
            logger.info(
                "Converted %s for Core ML at %sx%s px in %.1f s",
                self.architecture,
                *self.shape,
                time.perf_counter() - started,
            )
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def compile_in_child(self, source: torch.nn.Module, input_channels: int) -> None:
        """As ``ensure_compiled``, but only the trace runs here: the conversion runs in a child
        process (``_run_converter``), so it neither holds this process's GIL nor its memory,
        and can be stopped. The program lands at the same path, moved into place at once."""
        if (self.compiled / "coremldata.bin").exists():
            return
        self.directory.parent.mkdir(parents=True, exist_ok=True)
        self._prune()
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.directory.parent))
        try:
            started = time.perf_counter()
            traced_path = staging / "traced.pt"
            traced = self._traced(source, input_channels)
            torch.jit.save(traced, str(traced_path))
            del traced
            _run_converter(traced_path, staging, self.shape, input_channels)
            for name in ("traced.pt", "converter.log"):
                (staging / name).unlink(missing_ok=True)
            self._install(staging)
            logger.info(
                "Converted %s for Core ML at %sx%s px in a separate process in %.1f s",
                self.architecture,
                *self.shape,
                time.perf_counter() - started,
            )
        finally:
            shutil.rmtree(staging, ignore_errors=True)


class _CoreMLImage(torch.nn.Module):
    """Run a Spandrel model through Core ML at one fixed, padded input shape."""

    def __init__(
        self,
        descriptor,
        units: tuple[str, ...],
        identity: str,
        *,
        fallback_fast_dtype: torch.dtype | None = None,
        scoped_compact_auto: bool = False,
    ):
        super().__init__()
        self.fallback = descriptor.model
        self.fallback_call = descriptor._call_fn
        reference = next(descriptor.model.parameters())
        self.fallback_device, self.fallback_dtype = reference.device, reference.dtype
        self.fallback_fast_dtype = (
            fallback_fast_dtype if fallback_fast_dtype is not None else self.fallback_dtype
        )
        # The fallback is the gate's reference and the path for anything Core ML cannot run.
        # Once Core ML is accepted it waits on the CPU and returns to fallback_device on demand.
        self._fallback_parked = False
        self._fast_fallback: torch.nn.Module | None = None
        self.architecture = descriptor.architecture.name
        # FP16 on the Apple GPU is compared with FP32 on the first tile for APPLE_GPU_FP16.
        self._fast_unchecked = _engine_architecture(self.architecture) in APPLE_GPU_FP16
        self._refused_dtype: torch.dtype | None = None
        _optimize_torch_fallback(self.fallback, self.architecture)
        factor = getattr(descriptor.model, "shuffle_factor", None)
        self.window_phase = factor if isinstance(factor, int) and factor > 0 else 1
        self.scale = descriptor.scale
        self.input_channels = descriptor.input_channels
        requirements = descriptor.size_requirements
        self.minimum = int(getattr(requirements, "minimum", 0) or 0)
        multiple = int(getattr(requirements, "multiple_of", 1) or 1)
        self.alignment = math.lcm(SIDE_ALIGNMENT, multiple)
        self.maximum_pixels = MAXIMUM_PIXELS_BY_ARCHITECTURE.get(self.architecture, MAXIMUM_PIXELS)
        self.units = units
        self.identity = identity
        self.scoped_compact_auto = scoped_compact_auto
        self._scoped_active = not scoped_compact_auto
        self._pulse_whole_chip = _chip_name() if self.architecture == "PULSE" else None
        self._compact_auto_chip = (
            _chip_name() if self.architecture == "RealESRGAN Compact" else None
        )
        self.source_descriptor = descriptor
        # (height, width) of the one input shape Core ML runs at.
        self.shape: tuple[int, int] | None = None
        # A video's (height, width), and how many times as many pixels as PyTorch's tiles the
        # fixed tile shape computes for one of its frames.
        self.picture: tuple[int, int] | None = None
        self._prepared_picture: tuple[int, int] | None = None
        self.padding_cost = 1.0
        self._padded_shape: tuple[int, int] | None = None
        self.cancel_event: threading.Event | None = None
        self.status_callback: Callable[[str], None] | None = None
        self.note_callback: Callable[[str], None] | None = None
        # When this job's preparation budget ends (a monotonic time), once it started.
        self.deadline: float | None = None
        self.prepare_began: float = 0.0
        self.clock: Callable[[], float] = time.monotonic
        # shape -> {"program", "runner", "unit", "pending", "remaining"}
        self.states: OrderedDict[tuple[int, int], dict] = OrderedDict()
        self.active_unit: str | None = None
        # The last "runs on" sentence, said again only when it changes.
        self.unit_message: str | None = None
        self.batch_shape: tuple[int, int] | None = None
        self.batch_runners: dict[str, list] = {}

    def export_state(self) -> dict:
        return {
            "states": self.states,
            "active_unit": self.active_unit,
            "unit_message": self.unit_message,
            "shape": self.shape,
            "batch_shape": self.batch_shape,
            "batch_runners": self.batch_runners,
            "fallback_fast_dtype": self.fallback_fast_dtype,
        }

    def restore_state(self, saved: dict) -> None:
        if (
            "fallback_fast_dtype" in saved
            and saved["fallback_fast_dtype"] != self.fallback_fast_dtype
        ):
            return
        self.states = saved["states"]
        self.active_unit = saved["active_unit"]
        self.unit_message = saved.get("unit_message")
        self.shape = saved["shape"]
        self.batch_shape = saved["batch_shape"]
        self.batch_runners = saved["batch_runners"]

    # Engine hooks ---------------------------------------------------------
    def _shape_for(self, height: int, width: int) -> tuple[int, int]:
        return (
            _align(max(height, self.minimum, 1), self.alignment),
            _align(max(width, self.minimum, 1), self.alignment),
        )

    def prepare(self, tile_size: int, halo: int, frame: tuple[int, int] | None = None) -> None:
        """Choose the input shape: a square tile, or a whole (height, width) frame."""
        if self.architecture == "PULSE":
            rule = (
                measured_whole_frame(
                    self.identity, self._shape_for(frame[0] + 2 * halo, frame[1] + 2 * halo)
                )
                if frame is not None
                else None
            )
            self.maximum_pixels = (
                1_100_000
                if frame is not None and os.environ.get("LOCALSR_COREML_PULSE_WHOLE") == "1"
                else rule.maximum_pixels
                if rule is not None
                and os.environ.get("LOCALSR_COREML_PULSE_WHOLE", "auto") == "auto"
                else MAXIMUM_PIXELS_BY_ARCHITECTURE.get(self.architecture, MAXIMUM_PIXELS)
            )
        if frame is not None:
            shape = self._shape_for(frame[0] + 2 * halo, frame[1] + 2 * halo)
        else:
            side = tile_size + 2 * halo
            shape = self._shape_for(side, side)
        # A new job gets its own budget, and tries again the routes it gave up for lack
        # of time (a stored timeout still skips its unit at once).
        self.deadline = None
        # Every frame of a video comes here. It is one use of a speed rejection, not one each:
        # the units would be measured again every SPEED_REJECTION_MAX_USES frames.
        same_video = self.picture is not None and self.picture == self._prepared_picture
        self._prepared_picture = self.picture
        for state in self.states.values():
            if same_video and state.get("too_slow"):
                continue
            if state.pop("retry", False) and state["runner"] is None:
                state["remaining"] = list(self.units)
                skipped = state.get("skipped_speed_units")
                if isinstance(skipped, list):
                    skipped.clear()
        current = self.shape
        # Keep a larger existing program for smaller tiles (the OOM retry), but not
        # one so much larger that padding would waste most of the work.
        if (
            current is None
            or not self._usable(current)
            or shape[0] > current[0]
            or shape[1] > current[1]
            or current[0] * current[1] > 1.5 * shape[0] * shape[1]
        ):
            self.shape = shape
        self._weigh_padding(tile_size, halo, whole=frame is not None)
        active = self.states.get(self.shape) if self.shape is not None else None
        if (
            self._scoped_active
            and not same_video
            and active is not None
            and active["runner"] is not None
        ):
            skipped = active.get("skipped_speed_units")
            program: _Program | None = active["program"]
            if skipped and program is not None:
                expired = False
                for unit in list(skipped):
                    verdict = program.verdict(unit)
                    if verdict is None:
                        expired = True
                        break
                    if _is_speed_rejection(verdict):
                        record_use = getattr(program, "record_verdict_use", None)
                        if callable(record_use):
                            record_use(unit)
                if expired:
                    active["runner"] = None
                    active["unit"] = None
                    active["pending"] = False
                    active["remaining"] = list(self.units)
                    skipped.clear()
                    if self.batch_shape == self.shape:
                        self.batch_runners.clear()

    def _weigh_padding(self, tile_size: int, halo: int, *, whole: bool) -> None:
        """Set ``padding_cost`` for this job's pictures.

        PyTorch computes a tile at the size it has, a compiled program always at its full
        shape: a 720x576 frame in 512 px tiles is 2.4 times the work for it. A whole-frame
        program has no such tiles, and a scoped one (configure_video_scope) was measured on
        whole videos."""
        cost = 1.0
        tiled = not whole and not self.scoped_compact_auto
        if self.picture is not None and self.shape is not None and tiled:
            height, width = self.picture
            rows, columns = -(-height // tile_size), -(-width // tile_size)
            cost = (rows * columns * self.shape[0] * self.shape[1]) / (
                (height + 2 * halo * rows) * (width + 2 * halo * columns)
            )
        cost = max(1.0, cost)
        shape = self.shape if cost > 1.0 else None
        if (cost, shape) == (self.padding_cost, self._padded_shape):
            return
        self.padding_cost, self._padded_shape = cost, shape
        for state in self.states.values():
            # Decide again where the padding decided, or now would.
            program, unit = state["program"], state["unit"]
            loaded = state["runner"] is not None and not state["pending"]
            if state.pop("skipped_for_padding", False) or (
                loaded and not self._worth_padding(unit, program.verdict(unit), program.shape)
            ):
                state.update(runner=None, unit=None, pending=False, remaining=list(self.units))

    def _worth_padding(self, unit: str, verdict: dict | None, shape: tuple[int, int]) -> bool:
        """Whether an accepted unit is still fast enough at ``shape`` with this job's padding."""
        if shape != self._padded_shape:
            return True
        if verdict is None or verdict.get("coreml_ms") is None or verdict.get("torch_ms") is None:
            return True
        cost = verdict["coreml_ms"] * self.padding_cost
        return cost <= verdict["torch_ms"] * speed_margin(unit)

    def prepare_whole_frame(self) -> bool:
        """Convert and load the prepared whole-frame program; False when unavailable."""
        self._check_cancelled()
        if not self._scoped_active:
            return False
        shape = self.shape
        if shape is None or shape[0] * shape[1] > self.maximum_pixels:
            return False
        state = self._state(shape)
        if state["runner"] is None and state["remaining"]:
            self._next_runner(state)
        return state["runner"] is not None

    def load_program(self) -> None:
        """Convert or read and load the program for the prepared shape, as the first tile
        would, without running one (a prepare_request: worker/prepare.py). A program not yet
        checked against PyTorch keeps that check for the first real tile."""
        if not self._scoped_active:
            return
        shape = self.shape
        if shape is None or shape[0] * shape[1] > self.maximum_pixels:
            return
        state = self._state(shape)
        if state["runner"] is None and state["remaining"]:
            try:
                # The conversion runs on the background helper, as for a photo, so a photo
                # that stops this prepare (worker/prepare.py) leaves it running.
                program = state["program"]
                self._check_cancelled()
                if not (program.compiled / "coremldata.bin").exists() and (
                    self._compile_aside(program, shape, state["remaining"])
                    or _slot_busy_for((self.identity, shape)) is not None
                ):
                    wait_for_background(
                        COREML_SLOT, PREPARE_BUDGET_SECONDS, cancel_event=self.cancel_event
                    )
                self._next_runner(state, count_use=False)
            except InterruptedError:
                # The prepare was stopped: the job tries the units again (prepare()).
                state["retry"] = True
                raise
        if state["runner"] is not None and not state["pending"]:
            self._check_cancelled()
            # A program's first prediction can still hold lazy set-up; a blank tile takes it.
            try:
                self._predict(state["runner"], torch.zeros(1, self.input_channels, *shape))
            except Exception:  # noqa: BLE001 - the first real tile meets and handles it
                logger.debug("Core ML warm-up prediction failed", exc_info=True)
        # The job's own budget starts with the job.
        self.deadline = None

    def defer_compile(self) -> None:
        """For a photo: when the program for the prepared shape is not converted yet, run this
        photo on PyTorch instead of waiting for it, and convert the program in the background
        once the photo's tiles are done (``compile_deferred``; lane 395). Converting beside the
        tiles would slow them: coremltools holds the GIL. A conversion a prepare left running
        goes on. The next photo finds the program; a video still waits for its own."""
        if not self._scoped_active:
            return
        shape = self.shape
        if shape is None or shape[0] * shape[1] > self.maximum_pixels:
            return
        state = self._state(shape)
        program = state["program"]
        if program is None or state["runner"] is not None or not state["remaining"]:
            return
        if (program.compiled / "coremldata.bin").exists():
            return
        candidates = [unit for unit in state["remaining"] if _may_try(program.verdict(unit))]
        if not candidates:
            return
        running = _slot_busy_for((self.identity, shape))
        if running is not None:
            if running >= PREPARE_BUDGET_SECONDS:
                # As a job's own wait would have: later jobs skip it until it ends (which lifts
                # this) or a week passes.
                for unit in candidates:
                    program.store_verdict(unit, timeout_verdict(running))
                return
        elif busy_slot(COREML_SLOT):
            return  # Another program's: the normal path says so and does not wait either.
        else:
            state["compile_after"] = candidates
        # prepare() offers the units again to the next job.
        state["remaining"].clear()
        state["retry"] = True
        self._note(BACKGROUND_NOTE)

    def compile_deferred(self) -> None:
        """Start the conversions ``defer_compile`` put off, once the photo's tiles are done."""
        for shape, state in list(self.states.items()):
            units = state.pop("compile_after", None)
            if units and state["program"] is not None:
                self._compile_aside(state["program"], shape, units)

    def _export_copy(self) -> torch.nn.Module:
        from .onnx_runtime import _RawImage

        with _without_runtime_patches(self.source_descriptor.model):
            raw = _RawImage(self.source_descriptor).eval()
        if self.architecture == "PLKSR":
            from .plksr_neural_engine import prepare_for_neural_engine

            prepare_for_neural_engine(raw.model)
        return raw

    def _compile_aside(self, program: _Program, shape: tuple[int, int], units) -> bool:
        """Convert the program on the background helper, then load it there once so the system
        compiles it for its first unit. False, starting nothing, when it is converted already,
        no unit is left to try or the helper is busy."""
        candidates = [unit for unit in units if _may_try(program.verdict(unit))]
        if (
            not candidates
            or (program.compiled / "coremldata.bin").exists()
            or busy_slot(COREML_SLOT)
        ):
            return False
        key = (self.identity, shape)
        # The copy is made on the caller's thread: the model must not change under a tile
        # while the helper traces.
        raw = self._export_copy()
        architecture, channels, all_units = self.architecture, self.input_channels, self.units

        def work() -> None:
            try:
                program.compile_in_child(raw, channels)
            except _ConversionOverran as error:
                logger.warning("Core ML conversion of %s stopped: %s", architecture, error)
                for unit in candidates:
                    program.store_verdict(unit, timeout_verdict(error.seconds))
                raise
            except Exception as error:
                logger.warning("Core ML conversion of %s failed: %s", architecture, error)
                if not _is_resource_failure(error):
                    for unit in candidates:
                        program.store_verdict(
                            unit, {"accepted": False, "reason": f"conversion: {error}"[:500]}
                        )
                raise
            program.clear_timeouts(all_units)
            started = time.perf_counter()
            try:
                runner = _load_compiled(program.compiled, candidates[0])
                del runner
            except Exception:  # noqa: BLE001 - the next job's load meets and handles it
                logger.debug("Core ML background load failed", exc_info=True)
                return
            logger.info(
                "Loaded %s on %s in the background in %.1f s",
                architecture,
                candidates[0],
                time.perf_counter() - started,
            )

        return start_in_background(COREML_SLOT, _for_program(key, work))

    def whole_frame_shape(
        self, height: int, width: int, halo: int, *, expected_frames: int | None = None
    ) -> tuple[int, int] | None:
        """The program shape for one whole frame, if this model can run it."""
        shape = self._shape_for(height + 2 * halo, width + 2 * halo)
        if self.architecture == "PULSE":
            setting = os.environ.get("LOCALSR_COREML_PULSE_WHOLE", "auto")
            if setting not in ("1", "auto"):
                return None
            import psutil

            memory = psutil.virtual_memory()
            if setting == "1":
                if memory.available < 4 * 1024**3:
                    return None
                return (
                    shape
                    if self._usable(shape, 1_100_000) and self._room_to_compile(shape)
                    else None
                )

            # Only the measured (checkpoint, shape) pairs are automatic (MEASURED_PULSE_WHOLE_FRAMES).
            rule = measured_whole_frame(self.identity, shape)
            if (
                rule is None
                or os.environ.get("LOCALSR_COREML_FP16_IO") == "1"
                or (rule.chip is not None and self._pulse_whole_chip != rule.chip)
                or memory.total < rule.minimum_total_gb * 1024**3
                or memory.available < rule.minimum_available_gb * 1024**3
                or self.fallback_device.type != "mps"
                or NEURAL_ENGINE not in self.units
            ):
                return None
            state = self._state(shape)
            program = state["program"]
            if program is None or state["unit"] not in (None, NEURAL_ENGINE):
                return None
            minimum = (
                1 if state["runner"] is not None and not state["pending"] else rule.cold_frames
            )
            if expected_frames is None or expected_frames < minimum:
                return None
            # Only the measured Neural Engine route is automatic for this program.
            if state.pop("retry", False) and state["runner"] is None:
                state["remaining"] = [NEURAL_ENGINE]
            else:
                state["remaining"] = [unit for unit in state["remaining"] if unit == NEURAL_ENGINE]
            return (
                shape
                if self._usable(shape, max(self.maximum_pixels, rule.maximum_pixels))
                and self._room_to_compile(shape)
                else None
            )
        elif self.architecture not in WHOLE_FRAME_ARCHITECTURES:
            return None
        return shape if self._usable(shape) and self._room_to_compile(shape) else None

    def _room_to_compile(self, shape: tuple[int, int]) -> bool:
        """False, with a message, when compiling this program could fill the disk.

        The frame then runs in tiles, whose programs are small. Nothing is stored
        as a verdict, so a later run with free space still uses the whole frame.
        """
        state = self._state(shape)
        program: _Program = state["program"]
        if (program.compiled / "coremldata.bin").exists():
            return True
        needed = COMPILE_BYTES_PER_PIXEL * shape[0] * shape[1] + COMPILE_FREE_HEADROOM
        free = min(
            available_bytes(path)
            for path in (_existing_parent(cache_directory()), Path(tempfile.gettempdir()))
        )
        if free >= needed:
            return True
        if not state.get("low_space"):
            state["low_space"] = True
            self._status(
                f"Not enough free disk space to prepare {self.architecture} for "
                f"{shape[1]} × {shape[0]} px frames ({needed / 1024**3:.1f} GB needed, "
                f"{free / 1024**3:.1f} GB free). Using smaller tiles instead."
            )
        return False

    def _usable(self, shape: tuple[int, int], maximum_pixels: int | None = None) -> bool:
        if shape[0] * shape[1] > (
            self.maximum_pixels if maximum_pixels is None else maximum_pixels
        ):
            return False
        state = self._state(shape)
        if state["program"] is None:
            return False
        if state["runner"] is not None:
            return True
        program: _Program = state["program"]
        return any(
            (verdict := program.verdict(unit)) is None
            or (verdict.get("accepted") and self._worth_padding(unit, verdict, shape))
            for unit in state["remaining"]
        )

    def configure_video_scope(
        self,
        *,
        height: int,
        width: int,
        tile_size: int,
        halo: int,
        safe_memory: bool,
        float_output: bool,
        expected_frames: int | None,
    ) -> bool:
        """Enable or disable a scoped-auto Core ML wrapper for the current job/frame."""
        if not self.scoped_compact_auto:
            return True
        setting = os.environ.get("LOCALSR_COREML_COMPACT", "auto").strip().lower()
        if (
            _coreml_disabled()
            or setting not in ("auto", "1")
            or os.environ.get("LOCALSR_COREML_FP16_IO") == "1"
            or self.scale != COMPACT_AUTO_SCALE
            or self._compact_auto_chip != "Apple M1 Pro"
            or self.fallback_device.type != "mps"
            or NEURAL_ENGINE not in self.units
            or safe_memory
            or float_output
            or tile_size != COMPACT_AUTO_TILE_SIZE
            or halo != COMPACT_AUTO_HALO
            or height * width < COMPACT_AUTO_MIN_PIXELS
        ):
            self._scoped_active = False
            return False
        import psutil

        memory = psutil.virtual_memory()
        if memory.total < 16 * 1024**3 or memory.available < 4 * 1024**3:
            self._scoped_active = False
            return False
        side = tile_size + 2 * halo
        shape = self._shape_for(side, side)
        state = self._state(shape)
        if state["program"] is None or state["unit"] not in (None, NEURAL_ENGINE):
            self._scoped_active = False
            return False
        resident = state["runner"] is not None and not state["pending"]
        minimum = 1 if resident else COMPACT_AUTO_MIN_FRAMES
        eligible = expected_frames is not None and expected_frames >= minimum
        self._scoped_active = eligible
        return eligible

    def fixed_shape(self) -> tuple[int, int] | None:
        """The input shape Core ML runs at, or None once it is ruled out."""
        if not self._scoped_active:
            return None
        shape = self.shape
        return shape if shape is not None and self._usable(shape) else None

    def _status(self, message: str) -> None:
        logger.info(message)
        if self.status_callback is not None:
            try:
                self.status_callback(message)
            except Exception:  # noqa: BLE001
                logger.debug("Core ML status callback failed", exc_info=True)

    def _note(self, message: str, *, status: bool = True) -> None:
        """A sentence for the finished result, and for the status line unless ``status`` is off."""
        if status:
            self._status(message)
        if self.note_callback is not None:
            try:
                self.note_callback(message)
            except Exception:  # noqa: BLE001
                logger.debug("Core ML note callback failed", exc_info=True)

    def _fallback_label(self) -> str:
        return "the Apple GPU" if self.fallback_device.type == "mps" else "the CPU"

    def _check_cancelled(self) -> None:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise InterruptedError("Cancelled")

    # Execution ------------------------------------------------------------
    def _run_fallback(self, image: torch.Tensor) -> torch.Tensor:
        self._unpark_fallback()
        image = image.to(self.fallback_device, self.fallback_dtype)
        return self.fallback_call(self.fallback, image)

    def _run_fast_fallback(self, image: torch.Tensor) -> torch.Tensor:
        if self.fallback_fast_dtype == self.fallback_dtype or self.fallback_device.type == "cpu":
            return self._run_fallback(image)
        if self._fast_fallback is None:
            self._unpark_fallback()
            with _without_runtime_patches(self.fallback):
                fast_model = copy.deepcopy(self.fallback)
            self._fast_fallback = fast_model.to(
                self.fallback_device, self.fallback_fast_dtype
            ).eval()
            _optimize_torch_fallback(self._fast_fallback, self.architecture)
            self._park_fallback()
        fast = self.fallback_call(
            self._fast_fallback, image.to(self.fallback_device, self.fallback_fast_dtype)
        )
        return self._checked_fast(image, fast) if self._fast_unchecked else fast

    def _checked_fast(self, image: torch.Tensor, fast: torch.Tensor) -> torch.Tensor:
        """Hold the fast precision to Core ML's own accuracy bar on a real tile, once.

        Below it the model stays in FP32. A tile without detail says nothing, so the next one
        is compared."""
        reference = self._run_fallback(image)
        detail = float(image.detach().float().std(dim=(-2, -1), unbiased=False).max())
        if detail < MINIMUM_GATE_DETAIL:
            return reference
        ours = fast.detach().to("cpu", torch.float32).numpy()
        psnr = _psnr(ours, reference.detach().to("cpu", torch.float32).numpy())
        if np.isfinite(ours).all() and psnr >= MINIMUM_PSNR:
            self._fast_unchecked = False
            self._park_fallback()
            return fast
        logger.warning("%s keeps FP32: FP16 is only %.1f dB close", self.architecture, psnr)
        refused = self.fallback_fast_dtype
        # The units were timed against a precision that is not used: time them again.
        self.set_fallback_fast_dtype(self.fallback_dtype)
        self._refused_dtype = refused
        return reference

    def _run_fallback_tiled(
        self,
        image: torch.Tensor,
        runner: Callable[[torch.Tensor], torch.Tensor] | None = None,
    ) -> torch.Tensor:
        """Run a PyTorch fallback path in tiles for whole-frame inputs larger than a tile.

        A 1080p FP32 MPS pass for SPAN exceeds the 16 GB allocator cap, so whole-frame
        gating and fallback tile the reference while keeping outer boundaries exact.
        """
        run_tile = self._run_fallback if runner is None else runner
        _, _, height, width = image.shape
        max_side = max(int(math.isqrt(MAXIMUM_PIXELS)), 1)
        halo = min(32, max_side // 4)
        tile = max(min(256, max_side - 2 * halo), 1)
        requirements = self.source_descriptor.size_requirements
        multiple = int(getattr(requirements, "multiple_of", 1) or 1)
        scale = self.scale
        output: torch.Tensor | None = None
        with torch.no_grad():
            for cy in range(0, height, tile):
                ch = min(tile, height - cy)
                y0, y1 = max(0, cy - halo), min(height, cy + ch + halo)
                for cx in range(0, width, tile):
                    self._check_cancelled()
                    cw = min(tile, width - cx)
                    x0, x1 = max(0, cx - halo), min(width, cx + cw + halo)
                    chunk = image[:, :, y0:y1, x0:x1]
                    ch_in, cw_in = chunk.shape[-2:]
                    pad_h = _align(max(ch_in, self.minimum), multiple) - ch_in
                    pad_w = _align(max(cw_in, self.minimum), multiple) - cw_in
                    if pad_h > 0 or pad_w > 0:
                        chunk = F.pad(chunk, (0, pad_w, 0, pad_h), mode="replicate")
                    piece = run_tile(chunk).detach().to("cpu", torch.float32)
                    if output is None:
                        output = torch.empty(
                            (1, piece.shape[1], height * scale, width * scale),
                            dtype=torch.float32,
                        )
                    output[:, :, cy * scale : (cy + ch) * scale, cx * scale : (cx + cw) * scale] = (
                        piece[
                            :,
                            :,
                            (cy - y0) * scale : (cy - y0 + ch) * scale,
                            (cx - x0) * scale : (cx - x0 + cw) * scale,
                        ]
                    )
                    del chunk, piece
        if self.fallback_device.type == "mps" and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        assert output is not None
        return output

    def _drop_fast_fallback(self) -> None:
        if self._fast_fallback is not None:
            self._fast_fallback = None
            if self.fallback_device.type == "mps" and torch.backends.mps.is_available():
                torch.mps.empty_cache()
            elif self.fallback_device.type == "cuda" and torch.cuda.is_available():
                torch.cuda.empty_cache()

    def set_fallback_fast_dtype(self, dtype: torch.dtype) -> None:
        if self.fallback_fast_dtype != dtype and dtype != self._refused_dtype:
            self.fallback_fast_dtype = dtype
            self._fast_unchecked = _engine_architecture(self.architecture) in APPLE_GPU_FP16
            self._drop_fast_fallback()
            self.states.clear()
            self.active_unit = None
            self.unit_message = None

    def _torch_tag(self) -> str:
        from . import fast_cnn, restore_kernels

        tags: list[str] = []
        if self.fallback_fast_dtype != torch.float32:
            tags.append(str(self.fallback_fast_dtype).removeprefix("torch."))
        if fast_cnn._disabled() or restore_kernels.accel_disabled():
            tags.append("nofast")
        return "-".join(tags)

    def _park_fallback(self) -> None:
        """Move the PyTorch fallback to the CPU while Core ML runs the tiles.

        The weights sit twice otherwise (compiled program plus PyTorch on the GPU), and the
        gate's reference run leaves its peak in the driver's cache. ``_run_fallback`` brings
        the module back when a tile needs it.
        """
        if self._fallback_parked or self.fallback_device.type == "cpu":
            return
        self.fallback.to("cpu")
        self._fallback_parked = True
        # Only a backend that is really there: emptying the cache of an unusable Metal
        # device crashes the process (CI's macOS VMs have none).
        if self.fallback_device.type == "mps" and torch.backends.mps.is_available():
            torch.mps.empty_cache()
        elif self.fallback_device.type == "cuda" and torch.cuda.is_available():
            torch.cuda.empty_cache()

    def _unpark_fallback(self) -> None:
        if self._fallback_parked:
            self.fallback.to(self.fallback_device)
            self._fallback_parked = False

    def _predict(self, runner, image: torch.Tensor) -> torch.Tensor:
        array = image.detach().to("cpu", torch.float32).contiguous().numpy()
        output = runner.predict({"image": array})["restored"]
        if isinstance(output, torch.Tensor):
            return output
        return torch.from_numpy(np.asarray(output, dtype=np.float32))

    def _pad(self, image: torch.Tensor, shape: tuple[int, int]) -> torch.Tensor:
        height, width = image.shape[-2:]
        if (height, width) == shape:
            return image
        # Replicate like LocalSR's own size-multiple padding: right and bottom.
        return F.pad(image, (0, shape[1] - width, 0, shape[0] - height), mode="replicate")

    def _state(self, shape: tuple[int, int]) -> dict:
        state = self.states.get(shape)
        if state is not None:
            self.states.move_to_end(shape)
            return state
        try:
            program = _Program(cache_directory(), self.architecture, self.identity, shape)
            program.torch_tag = self._torch_tag()
            if self.architecture in SMALL_TRACE_ARCHITECTURES:
                program.trace_shape = self._shape_for(SMALL_TRACE_SIDE, SMALL_TRACE_SIDE)
        except Exception:  # noqa: BLE001
            # A broken coremltools installation must not fail the job.
            logger.warning("Core ML is unavailable; using PyTorch", exc_info=True)
            program = None
        state = {
            "program": program,
            "runner": None,
            "unit": None,
            "pending": False,
            "remaining": list(self.units) if program is not None else [],
        }
        self.states[shape] = state
        while len(self.states) > 2:
            self.states.popitem(last=False)
        return state

    def _bounded(self, unit: str, work, on_late=None):
        """Run one preparation step inside the job's shared budget.

        Raises ``PreparationTimeout`` (with ``allowed``, the seconds the step had) when
        the budget runs out, and ``InterruptedError`` on cancellation.
        """
        if self.deadline is None:
            self.prepare_began = self.clock()
            self.deadline = self.prepare_began + PREPARE_BUDGET_SECONDS
        allowed = self.deadline - self.clock()
        # The user chooses nothing here: Core ML is the faster path and PyTorch the standard
        # one, on the same GPU. Only the Neural Engine is a different piece of hardware.
        if unit == NEURAL_ENGINE:
            name = "Preparing the Neural Engine (once per model and tile size)"
            fallback = f"continues on {self._fallback_label()}"
        else:
            name = "Preparing the faster path (once per model and tile size)"
            fallback = "starts on the standard path"
        if allowed <= 0:
            error = PreparationTimeout(name, PREPARE_BUDGET_SECONDS)
            error.allowed = 0.0
            raise error
        try:
            return bounded_preparation(
                name,
                PREPARE_BUDGET_SECONDS,
                work,
                fallback=fallback,
                slot=COREML_SLOT,
                cancel_event=self.cancel_event,
                status=self._status,
                deadline=self.deadline,
                since=self.prepare_began,
                on_late=on_late,
                clock=self.clock,
            )
        except PreparationTimeout as error:
            error.allowed = allowed
            raise

    def _load_unit(self, program: _Program, unit: str):
        """Load the compiled program on one unit, within the budget.

        A load that finishes after the job gave up is timed again: when the second
        load is quick, the system kept the result and stored timeouts are lifted, so
        the next job uses Core ML at once.
        """

        def finished_late(kind: str, value) -> None:
            if kind != "ok":
                return
            del value
            started = time.perf_counter()
            try:
                again = _load_compiled(program.compiled, unit)
            except Exception:  # noqa: BLE001
                return
            del again
            if time.perf_counter() - started <= CACHED_LOAD_SECONDS:
                program.clear_timeouts((unit,))

        key = (self.identity, program.shape)
        return self._bounded(
            unit, _for_program(key, lambda: _load_compiled(program.compiled, unit)), finished_late
        )

    def _convert(self, state: dict, unit: str) -> None:
        program: _Program = state["program"]
        raw = self._export_copy()

        def convert() -> None:
            program.ensure_compiled(raw, self.input_channels)

        def finished_late(kind: str, _value) -> None:
            if kind == "ok":
                program.clear_timeouts(self.units)

        self._bounded(unit, _for_program((self.identity, program.shape), convert), finished_late)

    def _give_up(self, state: dict, error: PreparationTimeout, units: list[str]) -> None:
        """Continue this job on PyTorch because Core ML was not ready within the budget."""
        program: _Program = state["program"]
        state["remaining"].clear()
        state["retry"] = True
        allowed = getattr(error, "allowed", 0.0)
        # A program that had less than half the budget, or that was refused because an
        # earlier compile still runs, may be fine with more time: store nothing.
        if not error.busy and allowed >= PREPARE_BUDGET_SECONDS / 2:
            for unit in units:
                program.store_verdict(unit, timeout_verdict(allowed))
        reason = (
            "the faster one is still being prepared for an earlier model"
            if error.busy
            else "the faster one was not ready in time"
        )
        logger.warning("Core ML: %s, for %s: %s", reason, self.architecture, error)
        if error.busy and _slot_busy_for((self.identity, program.shape)) is not None:
            self._note(BACKGROUND_NOTE)
            return
        self._note(f"Running on the standard path: {reason}.")

    def _next_runner(self, state: dict, *, count_use: bool = True) -> None:
        """Load the next candidate unit, honouring stored verdicts."""
        program: _Program = state["program"]
        state["runner"], state["unit"], state["pending"] = None, None, False
        skipped_for_timeout = False
        skipped_for_speed = False
        while state["remaining"]:
            unit = state["remaining"].pop(0)
            verdict = program.verdict(unit)
            if verdict is not None and not verdict.get("accepted"):
                if _coreml_forced() and _is_speed_rejection(verdict):
                    verdict = None
                else:
                    skipped_for_timeout |= bool(verdict.get("timed_out"))
                    if _is_speed_rejection(verdict):
                        skipped_for_speed = True
                        skipped = state.setdefault("skipped_speed_units", [])
                        if unit not in skipped:
                            skipped.append(unit)
                        if count_use:
                            record_use = getattr(program, "record_verdict_use", None)
                            if callable(record_use):
                                record_use(unit)
                    continue
            if verdict is not None and not self._worth_padding(unit, verdict, program.shape):
                state["skipped_for_padding"] = True
                continue
            if not (program.compiled / "coremldata.bin").exists():
                try:
                    self._convert(state, unit)
                except InterruptedError:
                    raise
                except PreparationTimeout as error:
                    # Conversion does not depend on the compute unit.
                    self._give_up(state, error, [unit, *state["remaining"]])
                    return
                except Exception as error:  # noqa: BLE001
                    logger.warning("Core ML conversion of %s failed: %s", self.architecture, error)
                    if not _is_resource_failure(error):
                        for rejected in (unit, *state["remaining"]):
                            program.store_verdict(
                                rejected,
                                {"accepted": False, "reason": f"conversion: {error}"[:500]},
                            )
                    state["remaining"].clear()
                    break
            try:
                self._check_cancelled()
                runner = self._load_unit(program, unit)
            except InterruptedError:
                raise
            except PreparationTimeout as error:
                self._give_up(state, error, [unit])
                return
            except Exception as error:  # noqa: BLE001
                logger.warning("Core ML %s for %s failed: %s", unit, self.architecture, error)
                if not _is_resource_failure(error):
                    program.store_verdict(unit, {"accepted": False, "reason": str(error)[:500]})
                continue
            state["runner"], state["unit"] = runner, unit
            state["pending"] = verdict is None
            if not state["pending"]:
                self._announce(unit)
            return
        if skipped_for_speed:
            state["retry"] = state["too_slow"] = True
        if skipped_for_timeout:
            state["too_slow"] = False
            # Every later job looks again: the stored timeout may have expired or been lifted,
            # and each result that ran without Core ML for this reason says so.
            state["retry"] = True
            # Not a status: a video asks again for every frame, and the line would repeat.
            self._note(
                "Running on the standard path: the faster one was not ready in time for this "
                "model earlier.",
                status=False,
            )

    def batch_lanes(self, sample: torch.Tensor, shape: tuple[int, int], *, gpu: bool) -> list:
        """Two native runners per accepted unit at one fixed shape, for photo batches.

        Each runner owns its input buffer, so two calls per unit can be in flight.
        Every unit passes the same accuracy and speed gate as the normal path, at
        this shape, on ``sample`` (a real padded tile), and stored verdicts are
        reused. The GPU lane is added only when ``gpu`` is set (on AC power).
        Without an accepted Neural Engine, or with an inconclusive sample, the
        result is empty and photos keep the normal path. Only native runners
        release the GIL, so the coremltools fallback never runs lanes.
        """
        if not self._scoped_active:
            return []
        if NEURAL_ENGINE not in self.units or shape != self._shape_for(*shape):
            return []
        if shape[0] * shape[1] > self.maximum_pixels or self.normal_path_gave_up(shape):
            return []
        if self.batch_shape != shape:
            self.batch_shape = shape
            self.batch_runners.clear()
        program = self._state(shape)["program"]
        if program is None:
            return []
        if not (program.compiled / "coremldata.bin").exists():
            # The photos run the normal path, which does not wait for it either.
            return []
        lanes = []
        for unit in (NEURAL_ENGINE, CORE_ML_GPU) if gpu else (NEURAL_ENGINE,):
            self._check_cancelled()
            if unit not in self.units:
                continue
            if unit not in self.batch_runners:
                state = dict(
                    program=program, runner=None, unit=None, pending=False, remaining=[unit]
                )
                try:
                    self._next_runner(state, count_use=unit != NEURAL_ENGINE)
                    if state["runner"] is not None and state["pending"]:
                        self._gate(state, sample)
                    runner = state["runner"]
                    second = None
                    if isinstance(runner, _NativeRunner) and not state["pending"]:
                        second = self._load_unit(program, unit)
                    if not isinstance(second, _NativeRunner):
                        if unit == NEURAL_ENGINE:
                            return []
                        continue
                    self.batch_runners[unit] = [runner, second]
                except InterruptedError:
                    raise
                except Exception as error:  # A failed lane must not prevent the serial fallback.
                    logger.warning("Core ML batch lane %s unavailable: %s", unit, error)
                    if unit == NEURAL_ENGINE:
                        return []
                    continue
            lanes.extend(self.batch_runners[unit])
        units = [unit for unit in (NEURAL_ENGINE, CORE_ML_GPU) if unit in self.batch_runners]
        units = units if gpu else [NEURAL_ENGINE]
        # The gate announces each unit it accepts; name the pair that shares the work.
        self._say_units(NEURAL_ENGINE, " and ".join(UNIT_LABELS[unit] for unit in units))
        return lanes

    def normal_path_gave_up(self, shape: tuple[int, int]) -> bool:
        """Whether the normal path runs PyTorch at this shape for the rest of the run: no
        runner and no unit left to try (after a resource failure or the time budget)."""
        state = self.states.get(shape)
        return state is not None and state["runner"] is None and not state["remaining"]

    def forget_batch_unit(self, unit: str) -> None:
        """Drop a unit's batch runners after one failed; the next batch loads new ones."""
        self.batch_runners.pop(unit, None)

    def _say_units(self, unit: str, labels: str) -> None:
        """Say which units run the model, once: a run of photos or tiles repeats nothing."""
        message = f"{self.architecture} runs on {labels}."
        if self.active_unit != unit or self.unit_message != message:
            self.active_unit, self.unit_message = unit, message
            self._status(message)

    def _announce(self, unit: str) -> None:
        self._say_units(unit, UNIT_LABELS.get(unit, unit))

    def _gate(self, state: dict, padded: torch.Tensor) -> torch.Tensor | None:
        """Compare Core ML with PyTorch on a real tile and decide.

        Returns the PyTorch output when the tile is inconclusive (the reference
        itself is unstable, or the tile has no detail to compare), so the next tile
        repeats the gate.
        """
        unit, runner, program = state["unit"], state["runner"], state["program"]
        large = padded.shape[-2] * padded.shape[-1] > MAXIMUM_PIXELS
        fallback = self._run_fallback_tiled if large else self._run_fallback
        reference = fallback(padded)
        if (
            float(padded.detach().float().std(dim=(-2, -1), unbiased=False).max())
            < MINIMUM_GATE_DETAIL
        ):
            return reference
        reference_cpu = reference.detach().to("cpu", torch.float32)
        if not torch.isfinite(reference_cpu).all() or (
            reference_cpu.amin() < -4 or reference_cpu.amax() > 5
        ):
            return reference
        # The program's first prediction can still hold lazy set-up, so it is bounded
        # like the load; the timing runs after it are not.
        try:
            candidate = self._bounded(unit, lambda: self._predict(runner, padded))
        except PreparationTimeout as error:
            state["runner"], state["unit"], state["pending"] = None, None, False
            self._give_up(state, error, [unit])
            return None
        psnr = _psnr(candidate.numpy(), reference_cpu.numpy())
        del reference, reference_cpu
        floor = _benchmark_floor
        forced = _coreml_forced()
        accepted = bool(np.isfinite(candidate.numpy()).all()) and psnr >= (
            MINIMUM_PSNR if floor is None else floor
        )
        coreml_ms = torch_ms = None
        if accepted and floor is None and not forced:
            # The bounded prediction above ran this program on this tile: it is warm.
            coreml_ms = self._time(lambda: self._predict(runner, padded), warm=True)
            torch_ms = self._time_torch_path(padded)
            accepted = coreml_ms <= torch_ms * speed_margin(unit)
        reason = (
            (
                "matched"
                if floor is not None
                else ("matched (forced)" if forced else "matched and fast enough")
            )
            if accepted
            else (SPEED_REJECTION_REASON if coreml_ms is not None else "did not match PyTorch")
        )
        program.store_verdict(
            unit,
            {
                "accepted": accepted,
                "reason": reason,
                "psnr": None if math.isinf(psnr) else round(psnr, 2),
                "coreml_ms": None if coreml_ms is None else round(coreml_ms, 2),
                "torch_ms": None if torch_ms is None else round(torch_ms, 2),
            },
        )
        logger.info(
            "Core ML gate %s %s: %s (PSNR %.1f dB, %s ms vs PyTorch %s ms)",
            self.architecture,
            unit,
            reason,
            psnr,
            coreml_ms,
            torch_ms,
        )
        if accepted and not self._worth_padding(
            unit, {"coreml_ms": coreml_ms, "torch_ms": torch_ms}, program.shape
        ):
            state["skipped_for_padding"] = True
            self._next_runner(state)
            return None
        if accepted:
            state["pending"] = False
            self._announce(unit)
            self._drop_fast_fallback()
            self._park_fallback()
            return candidate
        if reason == SPEED_REJECTION_REASON:
            state["retry"] = state["too_slow"] = True
            skipped = state.setdefault("skipped_speed_units", [])
            if unit not in skipped:
                skipped.append(unit)
        self._next_runner(state)
        return None

    def _time_torch_path(self, padded: torch.Tensor) -> float:
        """Time the PyTorch path production would run for this tile shape.

        When that path is the gate's reference call (same function, same tile), the reference
        just ran it and it is warm; a fast-precision copy is new and is run once first."""
        large = padded.shape[-2] * padded.shape[-1] > MAXIMUM_PIXELS
        if self.fallback_fast_dtype == self.fallback_dtype or self.fallback_device.type == "cpu":
            if large:
                return self._time(
                    lambda: self._run_fallback_tiled(padded),
                    synchronize=self.fallback_device,
                    repeats=1,
                    warm=True,
                )
            return self._time(
                lambda: self._run_fallback(padded), synchronize=self.fallback_device, warm=True
            )
        self._unpark_fallback()
        with _without_runtime_patches(self.fallback):
            fast_model = copy.deepcopy(self.fallback)
        try:
            fast_model = fast_model.to(self.fallback_device, self.fallback_fast_dtype).eval()
            _optimize_torch_fallback(fast_model, self.architecture)

            def run_fast(tensor, _model=fast_model):
                return self.fallback_call(
                    _model, tensor.to(self.fallback_device, self.fallback_fast_dtype)
                )

            if large:
                return self._time(
                    lambda: self._run_fallback_tiled(padded, run_fast),
                    synchronize=self.fallback_device,
                    repeats=1,
                )
            return self._time(lambda: run_fast(padded), synchronize=self.fallback_device)
        finally:
            del fast_model
            if self.fallback_device.type == "mps" and torch.backends.mps.is_available():
                torch.mps.empty_cache()
            elif self.fallback_device.type == "cuda" and torch.cuda.is_available():
                torch.cuda.empty_cache()

    @staticmethod
    def _time(
        function,
        *,
        synchronize: torch.device | None = None,
        repeats: int = 3,
        warm: bool = False,
    ) -> float:
        """Median milliseconds of ``repeats`` runs, after one untimed run unless ``warm`` says
        the caller has just run the same call (lazy set-up, kernel compiles, caches)."""

        def run():
            function()
            if synchronize is not None and synchronize.type == "mps":
                torch.mps.synchronize()

        if not warm:
            run()
        samples = []
        for _ in range(repeats):
            started = time.perf_counter()
            run()
            samples.append((time.perf_counter() - started) * 1000)
        samples.sort()
        return samples[len(samples) // 2]

    def forward(self, image: torch.Tensor) -> torch.Tensor:
        self._check_cancelled()
        if not self._scoped_active:
            return self._run_fast_fallback(image)
        height, width = image.shape[-2:]
        shape = self.shape
        if shape is None:
            side = max(height, width)
            shape = self.shape = self._shape_for(side, side)
        if height > shape[0] or width > shape[1] or shape[0] * shape[1] > self.maximum_pixels:
            # Larger recovery crops and tile sizes keep PyTorch.
            return self._run_fallback(image)
        state = self._state(shape)
        if state["runner"] is None and state["remaining"]:
            self._next_runner(state)
        padded = self._pad(image, shape)
        while state["runner"] is not None:
            self._check_cancelled()
            try:
                if state["pending"]:
                    output = self._gate(state, padded)
                    if output is None:
                        continue
                else:
                    output = self._predict(state["runner"], padded)
                    self._park_fallback()
            except InterruptedError:
                raise
            except Exception as error:  # noqa: BLE001
                logger.warning("Core ML %s failed during a tile: %s", state["unit"], error)
                if _is_resource_failure(error):
                    # Out of resources says nothing about the program: store nothing
                    # and finish this run on PyTorch.
                    state["remaining"].clear()
                    state["runner"], state["unit"], state["pending"] = None, None, False
                    break
                state["program"].store_verdict(
                    state["unit"], {"accepted": False, "reason": str(error)[:500]}
                )
                self._next_runner(state)
                continue
            self._check_cancelled()
            return output[..., : height * self.scale, : width * self.scale]
        if self.active_unit is not None:
            self.active_unit = None
            if NEURAL_ENGINE in self.units:
                self._status(f"{self.architecture} runs on the GPU, not the Neural Engine.")
            else:
                self._status(f"{self.architecture} runs on the GPU.")
        if image.shape[-2] * image.shape[-1] > MAXIMUM_PIXELS:
            return self._run_fallback_tiled(image, self._run_fast_fallback)
        return self._run_fast_fallback(image)


class CoreMLImageDescriptor:
    """A Spandrel descriptor whose network runs through Core ML when it can."""

    def __init__(
        self,
        descriptor,
        *,
        units: tuple[str, ...],
        identity: str,
        fallback_fast_dtype: torch.dtype | None = None,
        scoped_compact_auto: bool = False,
    ):
        self.descriptor = copy.copy(descriptor)
        self.descriptor._model = _CoreMLImage(
            descriptor,
            units,
            identity,
            fallback_fast_dtype=fallback_fast_dtype,
            scoped_compact_auto=scoped_compact_auto,
        ).eval()
        self.descriptor._call_fn = lambda model, image: model(image)

    def set_fallback_fast_dtype(self, dtype: torch.dtype) -> None:
        self.model.set_fallback_fast_dtype(dtype)

    def __getattr__(self, name):
        return getattr(self.descriptor, name)

    def __call__(self, image):
        return self.descriptor(image)

    def batch_lanes(self, sample: torch.Tensor, shape: tuple[int, int], *, gpu: bool) -> list:
        return self.model.batch_lanes(sample, shape, gpu=gpu)

    def forget_batch_unit(self, unit: str) -> None:
        self.model.forget_batch_unit(unit)

    def normal_path_gave_up(self, shape: tuple[int, int]) -> bool:
        return self.model.normal_path_gave_up(shape)

    def set_cancel_event(self, cancel_event):
        self.model.cancel_event = cancel_event

    def set_status_callback(self, callback):
        self.model.status_callback = callback

    def set_note_callback(self, callback):
        self.model.note_callback = callback

    def set_picture(self, picture: tuple[int, int] | None) -> None:
        """A video's (height, width), or None for photos; used by the next prepare_tiles."""
        self.model.picture = picture

    def prepare_tiles(self, tile_size: int, halo: int, frame: tuple[int, int] | None = None):
        self.model.prepare(tile_size, halo, frame)

    def prepare_whole_frame(self) -> bool:
        return self.model.prepare_whole_frame()

    def load_program(self) -> None:
        self.model.load_program()

    def defer_compile(self) -> None:
        self.model.defer_compile()

    def compile_deferred(self) -> None:
        self.model.compile_deferred()

    def whole_frame_shape(
        self, height: int, width: int, halo: int, *, expected_frames: int | None = None
    ) -> tuple[int, int] | None:
        return self.model.whole_frame_shape(height, width, halo, expected_frames=expected_frames)

    def configure_video_scope(
        self,
        *,
        height: int,
        width: int,
        tile_size: int,
        halo: int,
        safe_memory: bool,
        float_output: bool,
        expected_frames: int | None,
    ) -> bool:
        return self.model.configure_video_scope(
            height=height,
            width=width,
            tile_size=tile_size,
            halo=halo,
            safe_memory=safe_memory,
            float_output=float_output,
            expected_frames=expected_frames,
        )

    def checked_tile_runner(self) -> object | None:
        """The current fixed-shape runner after it passed its gate and produced a tile."""
        runtime = self.model
        if not runtime._scoped_active:
            return None
        state = runtime.states.get(runtime.shape)
        if state is not None and not state["pending"] and runtime._fallback_parked:
            return state["runner"]
        return None

    @property
    def fixed_input_shape(self) -> tuple[int, int] | None:
        return self.model.fixed_shape()

    @property
    def window_phase(self) -> int:
        return self.model.window_phase

    @property
    def input_device(self) -> torch.device | None:
        return torch.device("cpu") if self.model.fixed_shape() is not None else None

    def export_backend_state(self) -> dict:
        return self.model.export_state()

    def restore_backend_state(self, state: dict) -> None:
        self.model.restore_state(state)
