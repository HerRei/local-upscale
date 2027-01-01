"""Which Core ML compute units each model may use: the tables and the catalog rule.

Standard library only. The release workflows export the desktop catalog
(scripts/export_desktop_catalog.py --check) in a fresh venv before any engine dependency
is installed, so this rule must not reach numpy, torch or coremltools. coreml_runtime and
inference import these names from here; this module is their single source.
"""

NEURAL_ENGINE = "CPU_AND_NE"
CORE_ML_GPU = "CPU_AND_GPU"

# The engine's (Spandrel's) name for a catalog architecture: `RealPLKSR` -> `PLKSR`.
GATE_ARCH_ALIASES = {"RealESRGAN": "ESRGAN", "RealPLKSR": "PLKSR"}

# SPAN, RRDBNet, FBCNN and PULSE map to the Neural Engine. RealPLKSR's 17x17
# partial convolutions fall back to the CPU on the Neural Engine (it runs odd kernels up
# to 13x13 on an M1 Pro), so its program is converted from an exact rewrite that splits
# each 17x17 kernel into 9x9 blocks over shifted inputs (core/plksr_neural_engine.py):
# every operation then runs on the Neural Engine and the 288x288 program loads in ~6 s.
# HAT, SwinIR and NAFNet produce broken fp16 output and SCUNet does not convert,
# so every other architecture keeps PyTorch. The one RealPLKSR checkpoint that shares the
# photo's group-norm statistics across tiles (CatalogModel.shared_tile_statistics, the 1x
# denoiser) is the exception: a compiled program cannot take them, so it runs on PyTorch
# (core/tile_statistics.py). The x4 RealPLKSR upscalers keep this route. NERVE and HEART
# (own checkpoints, #154) were not verified on Core ML or the Neural Engine, so they run on
# the Apple GPU through PyTorch too.
COMPUTE_UNITS = {
    "SPAN": (NEURAL_ENGINE, CORE_ML_GPU),
    "ESRGAN": (NEURAL_ENGINE, CORE_ML_GPU),
    "FBCNN": (NEURAL_ENGINE, CORE_ML_GPU),
    "PULSE": (NEURAL_ENGINE, CORE_ML_GPU),
    "PLKSR": (NEURAL_ENGINE, CORE_ML_GPU),
}
# A per-checkpoint exception to the architecture table, keyed by catalog model id. NAFNet as an
# architecture stays on PyTorch (community checkpoints break in fp16), but LocalSR's own face
# model passed the gate (every aligned face, PSNR and largest difference against CPU FP32;
# Notes/080-work/fc), so it may use Core ML.
COMPUTE_UNITS_BY_CHECKPOINT: dict[str, tuple[str, ...]] = {
    "localsr_faces_x1": (NEURAL_ENGINE, CORE_ML_GPU),
}

# Architectures that may also run in FP16 in PyTorch on the Apple GPU although Spandrel does not
# list them for half precision and their FP16 gate entry (fp16_gate.json) fails on its largest
# error: on a Mac they run in FP16 anyway, through the Core ML programs above. RealPLKSR
# (4xNomosWebPhoto) on an M5 Max: 2.2 times as fast as FP32, at least 65.8 dB and at most 4
# levels off on film frames. The 145 to 152 levels of the gate's `flat_gradient` are the model's
# own: on that synthetic gradient the FP32 output is up to 241 levels off it as well, and moves by
# 126 when the input changes by a millionth.
APPLE_GPU_FP16 = frozenset({"PLKSR"})


def engine_architecture(architecture: str) -> str:
    """The checkpoint's (Spandrel's) name for a catalog architecture: `RealPLKSR` -> `PLKSR`."""
    return GATE_ARCH_ALIASES.get(architecture, architecture)


def catalog_coreml_units(model) -> tuple[str, ...]:
    """The Core ML units the rule gives a catalog model, whatever this Mac has.

    The same rule as ``coreml_runtime.coreml_units_for_checkpoint`` (which load_model and the
    Benchmark use) without asking whether this process can run Core ML; the desktop catalog
    exports it as ``core_ml_units``, so the window's labels, the host's estimates, its Benchmark
    plan and its install-time compile follow the engine instead of keeping lists of their own.
    """
    if model.shared_tile_statistics:
        return ()
    if model.model_id in COMPUTE_UNITS_BY_CHECKPOINT:
        return COMPUTE_UNITS_BY_CHECKPOINT[model.model_id]
    return COMPUTE_UNITS.get(engine_architecture(model.architecture), ())
