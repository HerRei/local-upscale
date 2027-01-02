"""Image editing in a disposable native GGUF process, with guarded admission."""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import warnings
from collections import deque
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageCms, ImageOps

from localsr.core.child_processes import native_environment, stop_process_tree, track
from localsr.core.disk_space import edit_bytes, encoded_bound, format_size, require_room
from localsr.core.edit_memory import (
    ALLOWED_EDIT_DIMENSIONS,
    GIB,
    PLACEMENT_CHOICES,
    EditAdmissionError,
    EditMemory,
    EditPlan,
    edit_ceiling,
    edit_gpu,
    is_kandinsky_i2i,
    mapped_size,
    minimum_unified_memory_gb,
    minimum_vram_gb,
    on_cpu_route,
    on_device,
    plan_edit,
    read_edit_memory,
    runs_on_cpu,
    with_addon,
    with_expand_photo_model,
    with_user_loras,
)
from localsr.core.edit_memory import (
    EDIT_USER_LORAS_FEATURE as EDIT_USER_LORAS_FEATURE,
)
from localsr.core.face_compositing import load_mask
from localsr.core.image_formats import (
    PILLOW_INPUT_FORMATS,
    is_system_decoded,
    needs_raw_grey_tiff_decode,
)
from localsr.core.memory_errors import (
    EDIT_OUT_OF_MEMORY_MESSAGE,
    DeviceOutOfMemoryError,
    EditMemoryStop,
    is_edit_out_of_memory,
)
from localsr.core.model_catalog import verify_file_checksum
from localsr.core.output_publish import (
    file_identity_of_open_file,
    open_owned_temporary_verified,
    open_verified_source_bytes,
    owned_temporary,
    publish_output,
    require_output_name,
    save_status_message,
    unlink_verified_child,
)
from localsr.protocol.messages import (
    EngineStatus,
    JobCompleted,
    LogMessage,
    ProgressUpdate,
    StageStarted,
)

CATALOG_PATH = Path(__file__).with_name("edit_catalog.json")
REQUIRED_FLAGS = ("--max-vram", "--mmap", "--model-args", "--backend", "--vae-tiling")
# A Lightning edit also needs the runtime to apply a LoRA from a folder.
LORA_FLAGS = ("--lora-model-dir", "--lora-apply-mode")
# Reflections runs a one-step model on a conditioning file (LocalSR's runtime patch).
ONE_STEP_FLAGS = ("--cond-file", "--one-step")
# The catalog kind of a pipeline step's bundle (Reflections' WindowSeat sizes).
STEP_MODEL_KIND = "step_model"
# "full" runs the bundle's own steps and guidance; "lightning" adds the family's 4-step
# LoRA from the catalog and runs its steps and guidance instead.
EDIT_SPEEDS = ("full", "lightning")
MAX_USER_LORAS = 6
MIN_USER_LORA_WEIGHT = 0.0
MAX_USER_LORA_WEIGHT = 2.0
CUSTOM_EDIT_MODEL_ID = "__custom__"
MOSS_IMAGE_FAMILIES: frozenset[str] = frozenset({"moss-image", "moss-image-sft"})
# The runtime loads every <lora:NAME:WEIGHT> in a prompt, from its LoRA folder or from
# an absolute path, so an instruction never carries one, closed or not.
LORA_TAG = re.compile(r"<lora:[^>]*>", re.IGNORECASE)
LORA_TAG_START = re.compile(r"<lora:", re.IGNORECASE)
CUSTOM_EDIT_FAMILIES: dict[str, dict] = {
    "qwen-image-edit-2511": {
        "roles": ("diffusion", "text_encoder", "vision", "vae"),
        "default_steps": 40,
        "cfg_scale": 2.5,
    },
    "qwen-image-2.1": {
        "roles": ("diffusion", "text_encoder", "vision", "vae"),
        "default_steps": 40,
        "cfg_scale": 6.0,
    },
    "flux2-klein": {
        "roles": ("diffusion", "text_encoder", "vae"),
        "default_steps": 4,
        "cfg_scale": 1.0,
    },
    "flux3-klein": {
        "roles": ("diffusion", "text_encoder", "vae"),
        "default_steps": 16,
        "cfg_scale": 1.0,
    },
    "mage-flow-edit-turbo": {
        "roles": ("diffusion", "text_encoder", "vision", "vae"),
        "default_steps": 4,
        "cfg_scale": 1.0,
        # As the catalog's bundle (edit_memory.runs_on_cpu).
        "cpu_only": True,
    },
    "moss-image": {
        "roles": ("diffusion", "text_encoder", "tokenizer", "vae"),
        "optional_roles": ("vision", "edit_lora"),
        "default_steps": 50,
        "cfg_scale": 3.0,
    },
}


PROBE_TIMEOUTS = {"--help": 90, "--list-devices": 120}
# Runtimes whose --help already passed, keyed by path, size and modification time, and
# those of them that also list the LoRA options.
_CHECKED_RUNTIMES: set[tuple[str, int, int]] = set()
_LORA_RUNTIMES: set[tuple[str, int, int]] = set()
_TOKENIZER_RUNTIMES: set[tuple[str, int, int]] = set()
_ONE_STEP_RUNTIMES: set[tuple[str, int, int]] = set()
_COND_FILE_RUNTIMES: set[tuple[str, int, int]] = set()
_MASK_RUNTIMES: set[tuple[str, int, int]] = set()
_NO_CONV_DIRECT_RUNTIMES: set[tuple[str, int, int]] = set()
# --conv-direct per backend (see conv_direct_mode).
# vulkan: "off". Lane 435's runs on the RX 9060 XT (FLUX.2 klein Expand, 1024 px, seed 42,
#   ddp:~/scratch/g435/out/cd_*.json): off gave one SHA in 4 of 4 runs and on another in 4 of
#   4, while auto gave either, as its probe picked (1 of 3 off, 2 of 3 on). A pass took the
#   same with both: off 14.54-15.56 s (sampling 9.44-10.88 s), on 14.54-15.55 s (sampling
#   9.53-9.86 s) after a first run of 27.06 s. The probe's lead for direct (conv2d 0.169
#   against 0.207 ms) does not show in a pass, so the long-standing im2col path stays.
# metal, rocm, cuda: "off" (im2col, the runtime's long-standing path) until measured: lane 435
#   could not run the Mac (swap and disk gates) or reach those cards; switch a row to "on"
#   only with timings and the same-seed SHA from that backend.
# cpu: "off"; the CPU backend has no direct-conv kernel worth probing.
CONV_DIRECT_BY_BACKEND = {
    "metal": "off",
    "vulkan": "off",
    "rocm": "off",
    "cuda": "off",
    "cpu": "off",
}


def probe_runtime(runtime: Path, option: str):
    command = [str(runtime), option]
    if os.name == "nt" and getattr(sys, "frozen", False):
        # Isolate PyInstaller's DLL-search reset from the long-lived worker.
        command = [sys.executable, "--edit-probe", *command]
    return subprocess.run(
        command,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        # The first start of a CUDA sd-cli on Windows loads large DLLs that the antivirus
        # scans, and the frozen worker that wraps it starts cold: allow for that (#160).
        timeout=PROBE_TIMEOUTS[option],
        env=native_environment(),
        creationflags=0x08000000 if os.name == "nt" else 0,
    )


SOFTWARE_VULKAN_DEVICES = ("llvmpipe", "lavapipe", "swiftshader")
GPU_VENDORS = {
    "amd": "amd",
    "radeon": "amd",
    "nvidia": "nvidia",
    "geforce": "nvidia",
    "intel": "intel",
}


def match_vulkan_device(
    devices: str, selected_name: str, *, visible_devices_set: bool = False
) -> str:
    """The Vulkan id of the GPU PyTorch selected, never a different card.

    PyTorch and the Vulkan driver often name the same AMD GPU differently: ROCm may
    report "AMD Radeon Graphics" where Mesa says "AMD Radeon 780M (RADV PHOENIX)", or
    the other way round (issue #131). When the names differ, the only real Vulkan GPU
    is still taken if it comes from the same vendor and one of the two names carries no
    model number, or if the user narrowed Vulkan to it with GGML_VK_VISIBLE_DEVICES.
    """

    def normalize(name):
        # Mesa may append a driver description to the actual card name.
        name = re.sub(r"\([^)]*\)", "", name)
        return " ".join(re.findall(r"[a-z0-9]+", name.lower()))

    def vendor(name):
        return next(
            (GPU_VENDORS[word] for word in normalize(name).split() if word in GPU_VENDORS), None
        )

    def generic(name):
        return not re.search(r"\d", normalize(name))

    gpus = []
    for line in devices.splitlines():
        identifier, separator, description = line.partition("\t")
        if separator and re.fullmatch(r"Vulkan\d+", identifier):
            gpus.append((identifier, description))
    named = [
        identifier
        for identifier, description in gpus
        if normalize(description) == normalize(selected_name)
    ]
    if len(named) == 1:
        return named[0]
    hardware = [
        (identifier, description)
        for identifier, description in gpus
        if not any(word in description.lower() for word in SOFTWARE_VULKAN_DEVICES)
    ]
    if not named and len(hardware) == 1:
        identifier, description = hardware[0]
        same_gpu = vendor(description) is not None and vendor(description) == vendor(selected_name)
        if visible_devices_set or (same_gpu and (generic(description) or generic(selected_name))):
            return identifier
    listed = "; ".join(f"{index}: {description}" for index, (_id, description) in enumerate(gpus))
    raise ValueError(
        f"The Vulkan runtime cannot uniquely identify the selected GPU ({selected_name}). "
        f"Vulkan lists: {listed or 'no GPU'}. Use a CUDA/ROCm native runtime, or start "
        "LocalSR with GGML_VK_VISIBLE_DEVICES set to that GPU's number. No model was loaded."
    )


def resolve_edit_gpu(runtime: Path, device: str, backend: str) -> str:
    if device == "mps":
        from .edition import LEGACY_APPLE_SILICON_MACOS_REASON, is_legacy_apple_silicon_macos

        if is_legacy_apple_silicon_macos():
            raise ValueError(LEGACY_APPLE_SILICON_MACOS_REASON)
        return "MTL0"
    import torch

    index = int(device.partition(":")[2]) if ":" in device else torch.cuda.current_device()
    if backend == "VULKAN":
        listing = probe_runtime(runtime, "--list-devices")
        if listing.returncode != 0:
            raise ValueError("The native Vulkan runtime cannot enumerate GPUs. Check the driver.")
        return match_vulkan_device(
            listing.stdout,
            torch.cuda.get_device_name(index),
            visible_devices_set=bool(os.environ.get("GGML_VK_VISIBLE_DEVICES", "").strip()),
        )
    return f"{'ROCm' if torch.version.hip else 'CUDA'}{index}"


def _catalog_document() -> dict:
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        return {"models": raw, "edit_kinds": []}
    return raw


def _catalog_entries() -> list[dict]:
    return list(_catalog_document().get("models", ()))


def edit_kinds() -> list[dict]:
    """Model family hints by kind of editing instruction (`remove`, `restyle`, `light`, C9)."""
    return list(_catalog_document().get("edit_kinds", ()))


def edit_catalog() -> list[dict]:
    """The editing bundles a user can choose. Entries with a `kind` are add-ons."""
    return [entry for entry in _catalog_entries() if "kind" not in entry]


def step_models(task: str) -> list[dict]:
    """The catalog's bundles for a pipeline step (kind `step_model`, Reflections' WindowSeat
    sizes) whose `task` is the step's `model_task`. They are never models to edit with."""
    return [
        entry
        for entry in _catalog_entries()
        if entry.get("kind") == STEP_MODEL_KIND and entry.get("task") == task
    ]


def speed_addon(family: str, speed: str) -> dict | None:
    """The catalog's speed add-on for a model family, or None when the family has none."""
    return next(
        (
            entry
            for entry in _catalog_entries()
            if entry.get("kind") == "speed_addon"
            and entry["family"] == family
            and entry.get("speed") == speed
        ),
        None,
    )


def expand_addon(family: str) -> dict | None:
    """The catalog's Expand add-on (an outpaint LoRA) for a model family, or None."""
    return next(
        (
            entry
            for entry in _catalog_entries()
            if entry.get("kind") == "task_addon"
            and entry.get("task") == "expand"
            and entry["family"] == family
        ),
        None,
    )


def lighter_alternative(model: dict) -> dict | None:
    """The catalog's size that stands in for ``model`` where memory is short, or None: the
    entry whose `alternative_to` names it (Qwen Image Edit 2511 Small for the Q2_K size)."""
    return next(
        (e for e in edit_catalog() if e.get("alternative_to") == model.get("model_id")), None
    )


def _edit_plan_options(data: dict) -> dict:
    return {
        "text_encoder": str(data.get("edit_text_encoder", "auto")),
        "vae": str(data.get("edit_vae", "auto")),
        "vram_limit_mb": int(data.get("edit_vram_limit_mb", 0)),
        "exact_size": bool(data.get("edit_exact_size", False)),
        "allow_any_size": bool(data.get("edit_allow_any_size", False)),
        "allow_over_minimum": bool(data.get("edit_allow_over_minimum", False)),
    }


def edit_device_supports(device: str, model: dict) -> bool:
    return edit_gpu(device) or (device == "cpu" and runs_on_cpu(model))


def _preview_preference(model: dict, addon: dict | None, memory: EditMemory) -> tuple:
    family = model["family"]
    qwen = family == "qwen-image-edit-2511"
    flux = family == "flux2-klein-4b"
    if memory.unified:
        peak = model.get("peak_unified_quick_bytes") if addon else None
        comfortable = (
            model.get("quantization") != "Q2_K"
            and (peak or model.get("peak_unified_bytes", float("inf"))) <= memory.total_ram * 0.35
        )
        return (not comfortable, not qwen, not flux, -mapped_size(model))
    discrete = not runs_on_cpu(model)
    qwen_first = memory.gpu_total + 256 * 1024**2 >= 10 * GIB
    # On the CPU route the smaller size comes first: it downloads and edits faster, and
    # ggml's Q4_0 kernels are its quickest on a CPU.
    size = mapped_size(model) if on_cpu_route(model) else -mapped_size(model)
    return (not discrete, not (qwen if qwen_first else flux), not qwen, size)


def preview_edits(
    device: str,
    candidates: list[dict],
    *,
    sampler=read_edit_memory,
    runtime_path: str | None = None,
) -> list[dict]:
    """Describe live plans using catalog and file metadata, before opening any weights."""
    catalog = {model["model_id"]: model for model in edit_catalog()}
    readings: dict[str, EditMemory | None] = {}
    runtime = None
    if runtime_path:
        try:
            runtime = check_runtime(runtime_path)
        except (ValueError, OSError, RuntimeError):
            pass
    lightning_available = False
    tokenizer_available = False
    if runtime is not None:
        try:
            require_lora_support(runtime)
        except (ValueError, OSError):
            pass
        else:
            lightning_available = True
        try:
            require_tokenizer_support(runtime)
        except (ValueError, OSError):
            pass
        else:
            tokenizer_available = True
    results = []
    for candidate in candidates:
        model_id = candidate["model_id"]
        model = (
            custom_edit_model(candidate)
            if model_id == CUSTOM_EDIT_MODEL_ID
            else catalog.get(model_id)
        )
        if model is None:
            continue
        model = on_device(model, device)
        route = "cpu" if runs_on_cpu(model) else device
        result = {
            "model_id": model_id,
            "device": route,
            "plan": None,
            "smaller_size": None,
            "ceiling": 512,
            "sizes": [],
            "reason": "",
            "message": "",
            "required_bytes": 0,
            "available_ram": 0,
            "available_gpu": 0,
            "missing_bytes": candidate.get("missing_bytes", 0),
        }
        preference = (True, True, True, 0)
        needs_native = not is_kandinsky_i2i(model)
        lightning = candidate.get("speed") == "lightning"
        needs_lora = lightning or _model_needs_lora(model)
        needs_tokenizer = _model_needs_tokenizer(model)
        preview_loras: list[dict[str, Any]] = []
        missing_lora_message = ""
        if needs_native and candidate.get("user_loras"):
            try:
                preview_loras = _preview_user_loras(candidate["user_loras"])
            except (FileNotFoundError, ValueError) as error:
                missing_lora_message = str(error)
        has_user_loras = bool(preview_loras)
        if missing_lora_message:
            result.update(reason="missing_lora", message=missing_lora_message)
        elif (
            runtime_path is not None
            and needs_native
            and (
                runtime is None
                or ((needs_lora or has_user_loras) and not lightning_available)
                or (needs_tokenizer and not tokenizer_available)
            )
        ):
            if runtime is not None and has_user_loras and not lightning and not lightning_available:
                runtime_message = (
                    "This editing runtime cannot load LoRAs. "
                    "Reinstall LocalSR to get its own runtime back."
                )
            elif runtime is not None and lightning and not lightning_available:
                runtime_message = (
                    "Lightning editing isn’t available with this runtime. Turn Lightning off."
                )
            elif runtime is not None:
                runtime_message = (
                    "Editing with this model isn’t available with this runtime. "
                    "Reinstall LocalSR to restore it."
                )
            else:
                runtime_message = "Editing isn’t available in this build. Use Fix."
            result.update(reason="runtime", message=runtime_message)
        elif not edit_device_supports(route, model):
            result.update(
                reason="unsupported_device", message="This model needs an Apple or NVIDIA/AMD GPU."
            )
        else:
            if route not in readings:
                try:
                    readings[route] = sampler(route)
                except (OSError, RuntimeError, ValueError):
                    readings[route] = None
            memory = readings[route]
            if memory is None:
                result.update(reason="unknown_memory", message="Can’t check memory. Use Fix.")
            else:
                addon = speed_addon(model["family"], "lightning") if lightning else None
                planned = with_addon(model, addon) if addon else model
                if preview_loras:
                    planned = with_user_loras(planned, preview_loras)
                options = _edit_plan_options(candidate)
                preference = _preview_preference(model, addon, readings.get(device) or memory)
                ceiling = edit_ceiling(planned, memory)
                explicit = candidate.get("max_dimension") or 0
                result.update(
                    ceiling=ceiling, available_ram=memory.free_ram, available_gpu=memory.gpu_free
                )
                try:
                    plan = plan_edit(
                        planned,
                        memory,
                        explicit or ceiling,
                        **{**options, "exact_size": bool(explicit)},
                    )
                except (MemoryError, ValueError) as error:
                    result.update(message=str(error), reason="placement")
                    if isinstance(error, EditAdmissionError):
                        result.update(reason=error.reason, required_bytes=error.required_bytes)
                else:
                    if candidate.get("expand_upscale_model_path"):
                        plan = with_expand_photo_model(plan)
                    result.update(
                        plan=asdict(plan), required_bytes=plan.required_ram + plan.reserve_ram
                    )
                for size in ALLOWED_EDIT_DIMENSIONS:
                    try:
                        plan_edit(planned, memory, size, **{**options, "exact_size": True})
                    except (MemoryError, ValueError):
                        continue
                    result["sizes"].append(size)
                if explicit and result["plan"] is None:
                    smaller = next((size for size in result["sizes"] if size < explicit), None)
                    if smaller is not None:
                        result.update(smaller_size=smaller)
                        advice = f"{explicit} px needs more free memory. Use {smaller} px."
                        result["message"] = f"{advice} {result['message']}"
        if (
            model.get("alternative_to")
            or model.get("terms_acceptance_required")
            or model.get("support_tier") == "labs"
            or model_id == CUSTOM_EDIT_MODEL_ID
        ):
            preference = (True, True, True, float("inf"))
            result["automatic"] = False
        else:
            result["automatic"] = True
        results.append((preference, result))
    return [result for _, result in sorted(results, key=lambda item: item[0])]


def plan_or_suggest_alternative(
    model: dict,
    addon: dict | None,
    memory: EditMemory,
    data: dict,
    *,
    bundle_dir: str | None = None,
    user_loras: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> EditPlan:
    """Plan the run and name a smaller, currently admissible alternative on refusal."""
    settings = _edit_plan_options(data)
    dimension = data.get("max_dimension", 512)
    base = with_addon(model, addon) if addon else model
    planned_model = with_user_loras(base, user_loras) if user_loras else base
    try:
        return plan_edit(planned_model, memory, dimension, **settings)
    except MemoryError as refusal:
        alternative = lighter_alternative(model)
        planned = None
        if alternative is not None:
            try:
                alt_base = with_addon(alternative, addon) if addon else alternative
                alt_planned = with_user_loras(alt_base, user_loras) if user_loras else alt_base
                planned = plan_edit(alt_planned, memory, dimension, **settings)
            except (MemoryError, ValueError):
                pass
        if planned is None:
            # Try the closest smaller catalog size first, preserving the explicit
            # placement, speed and reference requirements. Do not suggest a model
            # that requires accepting additional terms.
            device = str(data.get("device", "mps"))
            candidates = [
                on_device(candidate, device)
                for candidate in edit_catalog()
                if mapped_size(candidate) < mapped_size(model)
                and candidate.get("runtime") == model.get("runtime")
                and candidate.get("availability", "available") == "available"
                and not candidate.get("terms_acceptance_required")
                and not candidate.get("alternative_to")
                and model_max_references(candidate) >= len(data.get("reference_paths") or [])
            ]
            candidates.sort(
                key=lambda candidate: (
                    candidate["family"] == model["family"],
                    mapped_size(candidate),
                ),
                reverse=True,
            )
            for candidate in candidates:
                candidate_addon = speed_addon(candidate["family"], "lightning") if addon else None
                if addon and candidate_addon is None:
                    continue
                try:
                    cand_base = (
                        with_addon(candidate, candidate_addon) if candidate_addon else candidate
                    )
                    cand_planned = (
                        with_user_loras(cand_base, user_loras) if user_loras else cand_base
                    )
                    candidate_plan = plan_edit(cand_planned, memory, dimension, **settings)
                except (MemoryError, ValueError):
                    continue
                raise MemoryError(
                    f"{refusal} {candidate['name']} would fit at {candidate_plan.max_dimension} px. "
                    "Pick it under Change…, then retry."
                ) from refusal
            if "Use Fix." in str(refusal):
                raise refusal
            raise MemoryError(f"{refusal} Use Fix.") from refusal
        label = alternative.get("variant_name") or alternative["name"]
        file = next(entry for entry in alternative["files"] if entry["role"] == "diffusion")
        have = (
            bundle_dir is not None
            and (Path(bundle_dir) / file["filename"]).is_file()
            and (Path(bundle_dir) / file["filename"]).stat().st_size == file["size_bytes"]
        )
        state = "already downloaded" if have else f"a {format_size(file['size_bytes'])} download"
        raise MemoryError(
            f"{refusal} The {label} size of {model['name'].split(' · ')[0]} would fit: it needs "
            f"about {planned.required_ram / GIB:.1f} GiB ({state}). Pick it under Change…, "
            "then retry."
        ) from refusal


def strip_lora_tags(prompt: str) -> str:
    """The instruction without any <lora:...> tag or unclosed start of one."""
    while True:
        cleaned = LORA_TAG_START.sub("", LORA_TAG.sub("", prompt))
        if cleaned == prompt:
            return cleaned
        prompt = cleaned


def sanitize_lora_stem(filename: str, index: int, prefix: str = "user_lora") -> str:
    """Return a collision-free ASCII stem safe for sd-cli's <lora:NAME:WEIGHT> parser."""
    stem = filename
    if stem.lower().endswith(".safetensors"):
        stem = stem[:-12]
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", stem).strip("_-")[:48]
    if not cleaned:
        cleaned = "adapter"
    return f"{prefix}_{index}_{cleaned}"


def _preview_user_loras(raw_loras: Any) -> list[dict[str, Any]]:
    """Resolve user LoRA sizes for memory preview without exposing full paths in errors."""
    if not raw_loras:
        return []
    if not isinstance(raw_loras, list):
        raise ValueError("user_loras must be a list of LoRA adapters.")
    if len(raw_loras) > MAX_USER_LORAS:
        raise ValueError(f"You can add up to {MAX_USER_LORAS} LoRAs.")
    resolved: list[dict[str, Any]] = []
    for entry in raw_loras:
        if not isinstance(entry, dict):
            raise ValueError("user_loras entries must be objects.")
        raw_size = entry.get("size_bytes")
        raw_path = entry.get("path")
        if isinstance(raw_size, int) and not isinstance(raw_size, bool) and raw_size > 0:
            name = str(
                entry.get("filename")
                or (Path(raw_path).name if isinstance(raw_path, str) else "lora.safetensors")
            )
            resolved.append({"filename": name, "size_bytes": raw_size})
            continue
        if not isinstance(raw_path, str) or not raw_path.strip() or "\0" in raw_path:
            raise ValueError("Choose a .safetensors file.")
        path = Path(raw_path)
        if path.suffix.lower() != ".safetensors":
            raise ValueError("Choose a .safetensors file.")
        try:
            real = path.resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError(
                f"Can\u2019t find {path.name}. Remove it and add it again."
            ) from error
        if not real.is_file() or real.suffix.lower() != ".safetensors":
            raise ValueError(f"Can\u2019t read {path.name}.")
        size_bytes = real.stat().st_size
        if size_bytes <= 0:
            raise ValueError(f"{path.name} isn\u2019t a valid LoRA.")
        resolved.append({"filename": path.name, "size_bytes": size_bytes})
    return resolved


def validate_user_loras(
    raw_loras: Any, model: dict, *, expanding: bool = False
) -> list[dict[str, Any]]:
    """Validate user-selected .safetensors LoRAs and return canonicalized entries with sizes."""
    if raw_loras is None:
        return []
    if not isinstance(raw_loras, list):
        raise ValueError("user_loras must be a list of LoRA adapters.")
    if not raw_loras:
        return []
    if is_kandinsky_i2i(model):
        raise ValueError("LoRAs are unavailable for this model.")
    if expanding:
        raise ValueError("Expand cannot be combined with user LoRAs.")
    if len(raw_loras) > MAX_USER_LORAS:
        raise ValueError(f"You can add up to {MAX_USER_LORAS} LoRAs.")
    seen: set[Path] = set()
    validated: list[dict[str, Any]] = []
    for entry in raw_loras:
        if not isinstance(entry, dict):
            raise ValueError("Each user LoRA must specify path and weight.")
        raw_path = entry.get("path")
        if not isinstance(raw_path, str) or not raw_path.strip() or "\0" in raw_path:
            raise ValueError("Choose a .safetensors file.")
        path = Path(raw_path)
        if path.suffix.lower() != ".safetensors":
            raise ValueError("Choose a .safetensors file.")
        weight = entry.get("weight", 1.0)
        if (
            isinstance(weight, bool)
            or not isinstance(weight, (int, float))
            or not math.isfinite(weight)
            or not MIN_USER_LORA_WEIGHT <= float(weight) <= MAX_USER_LORA_WEIGHT
        ):
            raise ValueError(
                f"LoRA strength must be between {MIN_USER_LORA_WEIGHT:g} and {MAX_USER_LORA_WEIGHT:g}."
            )
        try:
            real = path.resolve(strict=True)
        except OSError as error:
            raise FileNotFoundError(
                f"Can\u2019t find {path.name}. Remove it and add it again."
            ) from error
        if not real.is_file():
            raise ValueError(f"Can\u2019t read {path.name}.")
        if real.suffix.lower() != ".safetensors":
            raise ValueError("Choose a .safetensors file.")
        size_bytes = real.stat().st_size
        if size_bytes <= 0:
            raise ValueError(f"{path.name} isn\u2019t a valid LoRA.")
        if real in seen:
            raise ValueError(f"{path.name} is already added.")
        seen.add(real)
        validated.append(
            {
                "path": str(real),
                "filename": path.name,
                "size_bytes": size_bytes,
                "weight": float(weight),
            }
        )
    return validated


def _link_or_copy_lora(source: Path, destination: Path) -> None:
    try:
        os.symlink(source, destination)
        return
    except OSError:
        pass
    try:
        os.link(source, destination)
        return
    except OSError:
        pass
    shutil.copyfile(source, destination)


def stage_loras(
    work: Path,
    catalog_lora: Path | list[Path] | tuple[Path, ...] | None,
    user_loras: list[dict[str, Any]],
) -> tuple[Path, list[tuple[str, float]]]:
    """Stage all active catalog and user LoRAs into a job-scoped directory with ASCII stems."""
    lora_dir = work / "loras"
    lora_dir.mkdir(parents=True, exist_ok=True)
    tags: list[tuple[str, float]] = []
    catalog_list: list[Path] = (
        []
        if catalog_lora is None
        else [catalog_lora]
        if isinstance(catalog_lora, Path)
        else list(catalog_lora)
    )
    for idx, adapter in enumerate(catalog_list):
        stem = sanitize_lora_stem(adapter.name, idx, prefix="catalog_lora")
        _link_or_copy_lora(adapter.resolve(), lora_dir / f"{stem}.safetensors")
        tags.append((stem, 1.0))
    for index, entry in enumerate(user_loras):
        source = Path(entry["path"]).resolve(strict=True)
        stem = sanitize_lora_stem(entry["filename"], index, prefix="user_lora")
        _link_or_copy_lora(source, lora_dir / f"{stem}.safetensors")
        tags.append((stem, float(entry["weight"])))
    return lora_dir, tags


def custom_edit_model(data: dict) -> dict:
    """Build a model descriptor from the user's local files and their real sizes."""
    family = str(data.get("family") or "")
    spec = CUSTOM_EDIT_FAMILIES.get(family)
    if spec is None:
        raise ValueError("Unsupported editing model family.")
    raw_files = data.get("custom_files")
    if not isinstance(raw_files, dict):
        raise ValueError("Choose all required editing model files first.")
    files = []

    def add_custom_role(role: str, raw_path: Any) -> None:
        path = Path(raw_path)
        if not path.is_file():
            raise FileNotFoundError(
                f"The custom {role.replace('_', ' ')} file is missing. Choose your edit model files again."
            )
        size_bytes = path.stat().st_size
        if size_bytes <= 0:
            raise ValueError(f"The custom {role.replace('_', ' ')} file is empty.")
        files.append(
            {"role": role, "path": str(path), "filename": path.name, "size_bytes": size_bytes}
        )

    for role in spec["roles"]:
        raw_path = raw_files.get(role)
        if not isinstance(raw_path, str) or not raw_path.strip():
            raise ValueError("Choose all required editing model files first.")
        add_custom_role(role, raw_path)
    for role in spec.get("optional_roles", ()):
        raw_path = raw_files.get(role)
        if raw_path is None or (isinstance(raw_path, str) and not raw_path.strip()):
            continue
        if not isinstance(raw_path, str):
            raise ValueError(f"The custom {role.replace('_', ' ')} path must be a string.")
        add_custom_role(role, raw_path)
    model = {
        "model_id": CUSTOM_EDIT_MODEL_ID,
        # Never expose custom filenames or paths in job labels or crash reports.
        "name": "Your edit model",
        "family": family,
        "quantization": "Custom",
        "files": files,
        "default_steps": spec["default_steps"],
        "cfg_scale": spec["cfg_scale"],
        "max_references": 0,
        "terms_acceptance_required": False,
    }
    if spec.get("cpu_only"):
        model["cpu_only"] = True
    model["min_unified_memory_gb"] = minimum_unified_memory_gb(model)
    model["min_vram_gb"] = minimum_vram_gb(model)
    return model


def model_max_references(model: dict) -> int:
    if model.get("model_id") == CUSTOM_EDIT_MODEL_ID:
        return 0
    return max(0, int(model.get("max_references", 0)))


def _validate_expand_request(data: dict, model: dict) -> None:
    """What an Expand job needs besides its sizes (those are checked against the photo)."""
    if model.get("family") != "flux2-klein-4b" or expand_addon(model["family"]) is None:
        raise ValueError("Expand needs FLUX.2 klein 4B.")
    if data.get("mask_path"):
        raise ValueError("Expand and a painted mask cannot be combined; use one of them.")
    if data.get("reference_paths"):
        raise ValueError("Expand uses no reference images.")
    if data.get("speed", "full") != "full":
        raise ValueError("Expand has its own speed; do not combine it with Quick.")
    lora = data.get("expand_lora_path")
    if not isinstance(lora, str) or not lora.strip() or "\0" in lora:
        raise ValueError("Expand needs its Expand add-on, which is not downloaded.")
    if not isinstance(data["expand"], dict):
        raise ValueError("expand needs left, top, right and bottom, in pixels.")


def validate_request(data: dict) -> dict:
    if data.get("model_id") == CUSTOM_EDIT_MODEL_ID:
        model = custom_edit_model(data)
    else:
        model = next((m for m in edit_catalog() if m["model_id"] == data.get("model_id")), None)
    if model is None:
        raise ValueError("Unknown editing model.")
    model = on_device(model, str(data.get("device", "mps")))
    if not edit_device_supports(str(data.get("device", "mps")), model):
        raise ValueError(
            "This model needs an Apple or NVIDIA/AMD GPU. Use Mage-Flow on CPU or Upscale & restore."
        )
    expanding = data.get("expand") is not None
    if expanding and on_cpu_route(model):
        # The Expand add-on (a LoRA) is checked on the GPU runtimes only.
        raise ValueError(
            "Expand needs an Apple, NVIDIA or AMD GPU. On the CPU, FLUX.2 klein 4B edits but "
            "does not expand."
        )
    prompt = data.get("prompt", "")
    if (
        not isinstance(prompt, str)
        # Expand fills the new area by itself: its prompt is optional.
        or (not strip_lora_tags(prompt).strip() and not expanding)
        or len(prompt) > 4000
        or "\0" in prompt
    ):
        raise ValueError("Describe the edit in 1–4000 characters.")
    if expanding:
        _validate_expand_request(data, model)
    speed = data.get("speed", "full")
    if speed not in EDIT_SPEEDS:
        raise ValueError("speed must be full or lightning.")
    if speed == "lightning":
        # The family's Lightning file is made for the catalog's bundles, not for own files.
        if model["model_id"] == CUSTOM_EDIT_MODEL_ID or speed_addon(model["family"], speed) is None:
            raise ValueError(f"Lightning is not available for {model['name']}. Turn Lightning off.")
        lora_path = data.get("lightning_lora_path")
        if not isinstance(lora_path, str) or not lora_path.strip() or "\0" in lora_path:
            raise ValueError("Lightning needs its add-on file, which is not downloaded.")
    if data.get("max_dimension", 512) not in (512, 768, 1024):
        raise ValueError("Edit size must be 512, 768 or 1024 pixels.")
    steps = data.get("steps") or model.get("default_steps", 40)
    if not isinstance(steps, int) or not 1 <= steps <= 60:
        raise ValueError("Editing steps must be between 1 and 60.")
    seed = data.get("seed", 42)
    if not isinstance(seed, int) or not 0 <= seed <= 2**31 - 1:
        raise ValueError("Seed must be between 0 and 2147483647.")
    if model["terms_acceptance_required"] and data.get("accepted_terms") is not True:
        raise ValueError("Review and accept this model's license before editing.")
    for key in ("edit_text_encoder", "edit_vae"):
        if data.get(key, "auto") not in PLACEMENT_CHOICES:
            raise ValueError(f"{key} must be auto, gpu or cpu.")
    vram_limit = data.get("edit_vram_limit_mb", 0)
    if (
        isinstance(vram_limit, bool)
        or not isinstance(vram_limit, int)
        or vram_limit < 0
        or 0 < vram_limit < 1024
    ):
        raise ValueError("edit_vram_limit_mb must be 0 or at least 1024 MiB.")
    if not isinstance(data.get("edit_exact_size", False), bool):
        raise ValueError("edit_exact_size must be true or false.")
    if not isinstance(data.get("edit_allow_any_size", False), bool):
        raise ValueError("edit_allow_any_size must be true or false.")
    if not isinstance(data.get("edit_allow_over_minimum", False), bool):
        raise ValueError("edit_allow_over_minimum must be true or false.")
    reference_paths = data.get("reference_paths")
    if reference_paths is not None:
        if not isinstance(reference_paths, list) or any(
            not isinstance(p, str) or not p.strip() or "\0" in p for p in reference_paths
        ):
            raise ValueError("reference_paths must be a list of file paths.")
        limit = model_max_references(model)
        if len(reference_paths) > limit:
            if limit <= 0:
                raise ValueError(f"{model['name']} takes no reference images.")
            noun = "reference" if limit == 1 else "references"
            raise ValueError(f"{model['name']} takes at most {limit} {noun}.")
    if data.get("user_loras"):
        validate_user_loras(data["user_loras"], model, expanding=expanding)
    return model


class EditProgress:
    """Turns the native runtime's log into a phase label and a moving percentage.

    Phase weights allocate progress to loading, sampling and decoding. Phases
    without a counter creep forward with time so the bar never stands still.
    """

    PHASES = (
        ("checking_files", "Checking the model files", 0.04),
        ("loading_model", "Loading the model", 0.03),
        ("reading_photo", "Reading the photo", 0.14),
        ("reading_instruction", "Reading your instruction", 0.14),
        ("editing", "Editing", 0.38),
        ("finishing_image", "Finishing the image", 0.24),
        ("saving", "Saving", 0.03),
    )
    # Log markers that start each phase after the first two.
    MARKERS = (
        (2, "loading tensors completed"),
        (2, "VAE weights:"),
        (3, "encode_first_stage completed"),
        (4, "get_learned_condition completed"),
        (4, "computing condition graph completed"),
        (4, "sampling started:"),
        (5, "sampling completed"),
        (6, "decode_first_stage completed"),
        (6, "computing vae decode graph completed"),
    )

    def __init__(self, steps: int, clock=time.monotonic):
        self.steps = steps
        self.clock = clock
        self.phase = 0
        self.since = clock()
        self.count = (0, 0)
        self.completed_steps = 0
        self.fraction = 0.0
        self.shown = 0.0
        # Expand runs the model once or twice; the bar spans all of them.
        self.pass_index = 0
        self.pass_count = 1

    def begin_pass(self, index: int, count: int) -> None:
        """Start model pass ``index`` of ``count`` (the files are checked once, in the first)."""
        self.pass_index, self.pass_count = index, count
        if index:
            self.phase, self.since, self.count, self.completed_steps = 1, self.clock(), (0, 0), 0

    def enter(self, phase: int) -> None:
        if phase > self.phase:
            self.phase, self.since, self.count = phase, self.clock(), (0, 0)

    def checked(self, fraction: float) -> None:
        self.fraction = max(self.fraction, min(1.0, fraction))

    def feed(self, line: str) -> None:
        for phase, marker in self.MARKERS:
            if marker in line and (phase != 2 or self.phase == 1):
                self.enter(phase)
        # Compute bars end in s/it or it/s (sampling steps, VAE tiles); tensor
        # loading prints its own "149/149 - 0.07MB/s" bars, which are not progress.
        match = re.search(r"\|\s*(\d+)\s*/\s*(\d+)\s*-\s*[\d.]+\s*(?:s/it|it/s)", line)
        if not match or int(match[2]) <= 0:
            return
        done, total = int(match[1]), int(match[2])
        if self.phase == 4 and total == self.steps:
            self.count = (done, total)
            self.completed_steps = done
        elif self.phase in (2, 5):
            self.count = (done, total)

    def snapshot(self) -> tuple[float, str]:
        """(percentage, label) for the current moment."""
        _, label, share = self.PHASES[self.phase]
        done, total = self.count
        if self.phase == 0:
            within = self.fraction
        elif total:
            within = done / total
        else:
            # About two thirds of the phase after 15 s, never quite all of it.
            within = 0.9 * (1 - math.exp(-(self.clock() - self.since) / 15))
        before = sum(weight for _, _, weight in self.PHASES[: self.phase])
        position = (self.pass_index + before + share * within) / self.pass_count
        # Never move the bar backwards.
        self.shown = max(self.shown, min(99.0, 100 * position))
        percentage = self.shown
        passes = (
            f" · pass {self.pass_index + 1} of {self.pass_count}" if self.pass_count > 1 else ""
        )
        if self.phase == 4 and total:
            label = f"Editing{passes} · step {done} of {total}"
        elif self.phase == 5 and total:
            label = f"Finishing the image{passes} · part {done} of {total}"
        elif passes:
            label = f"{label}{passes}"
        return percentage, label


def verify_custom_files(model: dict, progress=None) -> dict[str, Path]:
    """Verify the user's own model files stay present in place without copying or catalog hashes."""
    paths = {}
    for entry in model["files"]:
        path = Path(entry["path"])
        if not path.is_file() or path.stat().st_size <= 0:
            raise FileNotFoundError(
                f"The custom {entry['role'].replace('_', ' ')} file is missing. Choose your edit model files again."
            )
        paths[entry["role"]] = path
    if progress is not None:
        progress(1.0)
    return paths


def verify_bundle(
    model: dict, directory: Path, cancel: threading.Event, progress=None
) -> dict[str, Path]:
    paths = {}
    total = sum(entry["size_bytes"] for entry in model["files"]) or 1
    hashed = 0
    for entry in model["files"]:
        path = directory / entry["filename"]
        if not path.is_file() or path.stat().st_size != entry["size_bytes"]:
            raise FileNotFoundError(
                "The editing model is incomplete. Download all components again."
            )
        if cancel.is_set():
            raise InterruptedError("Editing cancelled.")
        read = 0

        def count(block: int) -> None:
            nonlocal hashed, read
            if cancel.is_set():
                raise InterruptedError("Editing cancelled.")
            hashed += block
            read += block
            if progress is not None and block:
                progress(hashed / total)

        # The catalog's checksum cache: keyed by the resolved path, reused only for a settled
        # file with the same stamp, safe across threads (and hashes a shared file once).
        if not verify_file_checksum(path, entry["sha256"], on_block=count):
            raise ValueError(f"Editing model checksum failed: {path.name}. Download it again.")
        if read == 0:
            # Verified earlier in this worker: no bytes were read.
            hashed += entry["size_bytes"]
            if progress is not None:
                progress(hashed / total)
        paths[entry["role"]] = path
    return paths


def verify_speed_addon(
    addon: dict, path: Path, cancel: threading.Event, progress=None, what: str = "Lightning"
) -> Path:
    """Check the add-on file the host named against the catalog's name, size and SHA-256."""
    expected = addon["files"][0]
    if path.name != expected["filename"]:
        raise ValueError(f"The {what} file is not the catalog's. Download it again.")
    try:
        return verify_bundle(addon, path.parent, cancel, progress)[expected["role"]]
    except FileNotFoundError as error:
        raise FileNotFoundError(
            f"The {what} file is missing or incomplete. Download it again in the model library."
        ) from error


def require_lora_support(runtime: Path, what: str = "Quick") -> None:
    """Refuse a runtime whose --help did not list the LoRA options (see check_runtime)."""
    stat = runtime.stat()
    if (str(runtime), stat.st_size, stat.st_mtime_ns) not in _LORA_RUNTIMES:
        if what != "Quick":
            raise ValueError(
                f"This editing runtime cannot load the {what} add-on. Reinstall LocalSR to get "
                "its own runtime back."
            )
        raise ValueError(
            "This editing runtime cannot run Lightning. Turn Lightning off, or reinstall LocalSR "
            "to get its own runtime back."
        )


def _model_needs_tokenizer(model: dict) -> bool:
    return model.get("family") in MOSS_IMAGE_FAMILIES or any(
        entry.get("role") == "tokenizer" for entry in model.get("files", ())
    )


def _model_needs_lora(model: dict) -> bool:
    return any(entry.get("role") in {"lora", "edit_lora"} for entry in model.get("files", ()))


def require_tokenizer_support(runtime: Path) -> None:
    """Refuse a runtime whose --help did not list --tokenizer (needed by MOSS-Image)."""
    stat = runtime.stat()
    if (str(runtime), stat.st_size, stat.st_mtime_ns) not in _TOKENIZER_RUNTIMES:
        raise ValueError(
            "This editing runtime cannot load an external tokenizer. Reinstall LocalSR to get "
            "its own runtime back."
        )


def supports_one_step(runtime: Path) -> bool:
    """Whether the runtime's --help listed the conditioning-file and one-step options (see
    check_runtime): the runtimes LocalSR builds from source with its patch."""
    stat = runtime.stat()
    return (str(runtime), stat.st_size, stat.st_mtime_ns) in _ONE_STEP_RUNTIMES


def supports_cond_file(runtime: Path) -> bool:
    """Whether the runtime supports both ``--cond-file`` and DGL ``--script`` mode."""
    try:
        stat = runtime.stat()
    except OSError:
        return False
    return (str(runtime), stat.st_size, stat.st_mtime_ns) in _COND_FILE_RUNTIMES


def lacks_conv_direct(runtime) -> bool:
    """True only for a runtime whose --help was read and did not list --conv-direct."""
    try:
        stat = Path(runtime).stat()
    except OSError:
        return False
    return (str(Path(runtime)), stat.st_size, stat.st_mtime_ns) in _NO_CONV_DIRECT_RUNTIMES


def supports_mask(runtime: Path) -> bool:
    stat = runtime.stat()
    return (str(runtime), stat.st_size, stat.st_mtime_ns) in _MASK_RUNTIMES


def conv_direct_mode(device: str, backend: str = "", rocm: bool = False) -> str:
    """The ``--conv-direct`` value for a GPU backend.

    Left on its default (auto), sd-cli times im2col against direct convolution at every
    start and keeps the faster one. The two paths round differently, so a timing race on a
    busy machine changed the bytes of a same-seed edit (9 of 60 passes on one ddp card).
    Each backend is pinned to the mode its probe picks when the machine is idle; see
    CONV_DIRECT_BY_BACKEND for the measurements."""
    if device == "mps":
        kind = "metal"
    elif backend == "VULKAN":
        kind = "vulkan"
    elif rocm:
        kind = "rocm"
    elif device.startswith("cuda"):
        kind = "cuda"
    else:
        kind = "cpu"
    return CONV_DIRECT_BY_BACKEND[kind]


def check_runtime(path: str) -> Path:
    runtime = Path(path).resolve(strict=True)
    if not runtime.is_file():
        raise ValueError("Select the native sd-cli editing runtime.")
    stat = runtime.stat()
    key = (str(runtime), stat.st_size, stat.st_mtime_ns)
    if key in _CHECKED_RUNTIMES:
        return runtime
    try:
        help_result = probe_runtime(runtime, "--help")
    except subprocess.TimeoutExpired as error:
        raise ValueError(
            "The editing runtime did not answer in time. Try the edit again; if it keeps "
            "happening, use Help > Report a problem."
        ) from error
    listed = help_result.stdout + help_result.stderr
    if help_result.returncode != 0 or any(flag not in listed for flag in REQUIRED_FLAGS):
        raise ValueError("The editing runtime is too old. Reinstall LocalSR to restore it.")
    if all(flag in listed for flag in LORA_FLAGS):
        _LORA_RUNTIMES.add(key)
    if re.search(r"(?<![\w-])--tokenizer(?![\w-])", listed):
        _TOKENIZER_RUNTIMES.add(key)
    if all(flag in listed for flag in ONE_STEP_FLAGS):
        _ONE_STEP_RUNTIMES.add(key)
    if "--cond-file" in listed and "--script" in listed and "dgl" in listed:
        _COND_FILE_RUNTIMES.add(key)
    if re.search(r"(?<![\w-])--mask(?![\w-])", listed):
        _MASK_RUNTIMES.add(key)
    if "--conv-direct" not in listed:
        _NO_CONV_DIRECT_RUNTIMES.add(key)
    _CHECKED_RUNTIMES.add(key)
    return runtime


def edit_dimensions(width: int, height: int, limit: int) -> tuple[int, int]:
    ratio = min(1.0, limit / max(width, height))
    return (
        max(32, math.floor(width * ratio / 32) * 32),
        max(32, math.floor(height * ratio / 32) * 32),
    )


# A masked edit crops a window around the paint, padded by this share of the mask's own
# span (and at least MASK_WINDOW_MIN_CONTEXT px) on each side, with a minimum window side
# of min(max_dimension, MASK_WINDOW_MIN_SIDE) so small masks on 1024 px GPUs avoid running
# full 1024 px token grids while preserving surrounding scene context. Masks wider than
# MASK_SOFTER_RATIO * edit_size show the softer-output note in the desktop panel.
MASK_WINDOW_MARGIN = 0.25
MASK_SOFTER_RATIO = 1.5
MASK_WINDOW_MIN_CONTEXT = 96
MASK_WINDOW_MIN_SIDE = 512
TIGHT_MASK_WINDOW_ENV = "LOCALSR_EDIT_TIGHT_MASK_WINDOW"
VAE_TILE_OVERLAP_ENV = "LOCALSR_EDIT_VAE_TILE_OVERLAP"
DEFAULT_VAE_TILE_OVERLAP = "0.25"
CPU_EDIT_THREADS_ENV = "LOCALSR_EDIT_CPU_THREADS"


def vae_tile_overlap() -> str:
    """Fraction of VAE tile size overlapped between adjacent 256 px tiles (default 0.25)."""
    raw = os.environ.get(VAE_TILE_OVERLAP_ENV, "").strip()
    if not raw:
        return DEFAULT_VAE_TILE_OVERLAP
    try:
        value = float(raw)
    except ValueError:
        return DEFAULT_VAE_TILE_OVERLAP
    if not (0.0 < value <= 0.5):
        return DEFAULT_VAE_TILE_OVERLAP
    return f"{value:g}"


def cpu_edit_threads() -> int | None:
    """Thread count for CPU-only native edits (pins to Performance cores on Apple Silicon)."""
    raw = os.environ.get(CPU_EDIT_THREADS_ENV, "").strip().lower()
    if raw in {"0", "off", "false", "auto"}:
        return None
    if raw:
        try:
            parsed = int(raw)
        except ValueError:
            parsed = 0
        return parsed if parsed > 0 else None
    if sys.platform == "darwin":
        from localsr.core import edit_memory

        perf_cores = edit_memory._sysctl_int("hw.perflevel0.physicalcpu")
        if perf_cores is not None and perf_cores > 0:
            return perf_cores
    return None


def mask_window(mask: np.ndarray, max_dimension: int) -> tuple[int, int, int, int] | None:
    """The crop ``(left, top, right, bottom)`` around ``mask > 0`` to edit at
    ``max_dimension``, or ``None`` when the mask is empty.
    """
    ys, xs = np.nonzero(mask > 0)
    if not len(ys):
        return None
    height, width = mask.shape
    x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1
    box_w, box_h = x1 - x0, y1 - y0
    tight = os.environ.get(TIGHT_MASK_WINDOW_ENV, "1").strip().lower() not in {
        "0",
        "false",
        "no",
        "off",
    }
    if tight:
        min_pad = min(max_dimension // 4, MASK_WINDOW_MIN_CONTEXT)
        min_side = min(max_dimension, MASK_WINDOW_MIN_SIDE)
    else:
        min_pad = max_dimension // 4
        min_side = max_dimension
    pad_x = max(min_pad, int(math.ceil(box_w * MASK_WINDOW_MARGIN)))
    pad_y = max(min_pad, int(math.ceil(box_h * MASK_WINDOW_MARGIN)))
    win_w = min(width, max(min_side, box_w + 2 * pad_x))
    win_h = min(height, max(min_side, box_h + 2 * pad_y))
    cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
    left = max(0, min(width - win_w, cx - win_w // 2))
    top = max(0, min(height - win_h, cy - win_h // 2))
    return left, top, left + win_w, top + win_h


def apply_edit_mask(
    original: Image.Image,
    edited_window: Image.Image,
    mask: np.ndarray,
    box: tuple[int, int, int, int],
) -> Image.Image:
    """Composite ``edited_window`` back into ``original`` at ``box`` through ``mask``,
    keeping every pixel where ``mask <= 0`` identical to ``original``.
    """
    from localsr.core.remove_objects import paste, resize

    left, top, right, bottom = box
    win_w, win_h = right - left, bottom - top
    if original.has_transparency_data:
        rgba_orig = original if original.mode == "RGBA" else original.convert("RGBA")
        orig_rgba_u8 = np.asarray(rgba_orig, dtype=np.uint8)
        orig_u8 = orig_rgba_u8[..., :3]
        alpha = orig_rgba_u8[..., 3]
    else:
        orig_u8 = np.asarray(original.convert("RGB"), dtype=np.uint8)
        alpha = None
    picture = orig_u8.astype(np.float32) / 255.0
    fill_raw = np.asarray(edited_window.convert("RGB"), dtype=np.float32) / 255.0
    fill = resize(fill_raw, win_w, win_h)
    weight = mask[top:bottom, left:right].astype(np.float32, copy=False)
    paste(picture, fill, box, weight)
    out_u8 = np.rint(np.clip(picture, 0.0, 1.0) * 255.0).astype(np.uint8)
    outside = mask <= 0
    out_u8[outside] = orig_u8[outside]
    if alpha is not None:
        return Image.fromarray(np.dstack((out_u8, alpha)), mode="RGBA")
    return Image.fromarray(out_u8, mode="RGB")


def placement_note(model: dict, plan: EditPlan, device: str) -> str:
    if runs_on_cpu(model):
        return "Diffusion model, text encoder, and VAE ran on the CPU."
    if plan.text_encoder == "gpu" and plan.vae == "gpu":
        return "Text encoder and VAE ran on the GPU."
    if plan.text_encoder == "gpu":
        return "Text encoder ran on the GPU; VAE ran on the CPU."
    if plan.vae == "gpu":
        return "VAE ran on the GPU; text encoder ran on the CPU."
    return "Text encoder and VAE ran on the CPU."


def build_edit_command(
    runtime,
    model,
    files,
    reference,
    output,
    prompt,
    plan,
    device,
    steps,
    seed,
    dimensions,
    rocm=False,
    backend="",
    gpu_override=None,
    cfg_scale=None,
    extra_references=(),
    cond_file: Path | None = None,
    lora_dir: Path | None = None,
    lora_tags: list[tuple[str, float]] | tuple[tuple[str, float], ...] = (),
):
    """The sd-cli command line. A "lora" entry in `files` applies that speed LoRA, with
    `cfg_scale` (its guidance) in place of the model's own. When `lora_dir` and `lora_tags`
    are provided, stages all active catalog and user LoRAs from `lora_dir`. When `cond_file`
    is provided, passes `--cond-file` and omits `--llm` so the text encoder is neither loaded
    nor run."""
    # The runtime reads <lora:...> tags from the prompt; only LocalSR's own may reach it.
    prompt = strip_lora_tags(prompt)
    if model["family"] in MOSS_IMAGE_FAMILIES and cond_file is None and "tokenizer" not in files:
        raise ValueError("MOSS-Image requires the Qwen3.5 tokenizer.json file.")
    loras = [Path(files[role]) for role in ("edit_lora", "lora") if files.get(role) is not None]
    if lora_dir is not None and lora_tags:
        for stem, weight in lora_tags:
            prompt = f"{prompt} <lora:{stem}:{weight:g}>"
    else:
        for adapter in loras:
            if any(ch in adapter.name for ch in "<>:"):
                raise ValueError("LoRA filename cannot contain '<', '>' or ':'.")
            # The full file name matches that one file in --lora-model-dir and nothing else.
            prompt = f"{prompt} <lora:{adapter.name}:1>"
    guidance = model.get("cfg_scale", 2.5) if cfg_scale is None else cfg_scale
    gpu_kind = "Vulkan" if backend == "VULKAN" else "ROCm" if rocm else "CUDA"
    gpu = gpu_override or (
        "MTL0" if device == "mps" else f"{gpu_kind}{device.partition(':')[2] or '0'}"
    )
    # A CPU-only bundle (Mage-Flow: blank output on Metal, noise on Vulkan) runs entirely on
    # the CPU backend; with default physical-core threading a 512 px Mage-Flow edit takes
    # about 96 s on an M1 Pro.
    use_cpu = runs_on_cpu(model)
    te_backend = gpu if plan.text_encoder == "gpu" else "cpu"
    vae_backend = gpu if plan.vae == "gpu" else "cpu"
    width, height = dimensions
    text_args = (
        ["--cond-file", str(cond_file)]
        if cond_file is not None
        else [
            "--llm",
            str(files["text_encoder"]),
            *(["--tokenizer", str(files["tokenizer"])] if "tokenizer" in files else []),
            *(["--llm_vision", str(files["vision"])] if "vision" in files else []),
        ]
    )
    args = [
        str(runtime),
        "--diffusion-model",
        str(files["diffusion"]),
        *text_args,
        "--vae",
        str(files["vae"]),
        "-r",
        str(reference),
        *[arg for extra in extra_references for arg in ("-r", str(extra))],
        "-o",
        str(output),
        "-p",
        prompt,
        "--steps",
        str(steps),
        "--seed",
        str(seed),
        "-W",
        str(width),
        "-H",
        str(height),
        "--sampling-method",
        "euler",
        *(["--offload-to-cpu"] if plan.offload else []),
        "--mmap",
        "--disable-prefetch",
        "--fa",
        "--vae-tiling",
        "--vae-tile-size",
        "256",
        "--vae-tile-overlap",
        vae_tile_overlap(),
        "--conditioning-cache-size",
        "0",
        "--backend",
        "cpu" if use_cpu else f"diffusion={gpu},te={te_backend},vae={vae_backend}",
        "--max-vram",
        f"{plan.gpu_budget / GIB:.2f}",
        "--cfg-scale",
        f"{guidance:g}",
    ]
    if not lacks_conv_direct(runtime):
        # Always explicit: the runtime's own auto probe makes same-seed edits differ.
        args += ["--conv-direct", "off" if use_cpu else conv_direct_mode(device, backend, rocm)]
    if use_cpu:
        threads = cpu_edit_threads()
        if threads is not None:
            args += ["--threads", str(threads)]
    if lora_dir is not None and lora_tags:
        # "auto" applies every staged LoRA at run time to quantized weights instead of merging.
        args += ["--lora-model-dir", str(lora_dir), "--lora-apply-mode", "auto"]
    elif loras:
        lora_dirs = {adapter.parent for adapter in loras}
        if len(lora_dirs) > 1:
            raise ValueError("Multiple LoRA files must share one directory.")
        # "auto" applies the LoRA at run time to quantized weights instead of merging it.
        args += ["--lora-model-dir", str(loras[0].parent), "--lora-apply-mode", "auto"]
    if model["family"] == "qwen-image-edit-2511":
        args += ["--flow-shift", "3", "--model-args", "qwen_image_zero_cond_t=true"]
    elif model["family"] == "qwen-image-2.1":
        args += ["--model-args", "qwen_image_2_1_prefix_cache=false"]
    elif model["family"] in MOSS_IMAGE_FAMILIES:
        args += ["--flow-shift", "5"]
    # FLUX.2 klein is distilled: guidance 1.0, a handful of steps, no model arguments.
    return args


def build_kandinsky_command(spec_path: Path) -> list[str]:
    """The disposable Python child command that runs Kandinsky 5.0 I2I Lite under edit_guard."""
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command += ["-m", "localsr.worker"]
    command += ["--kandinsky-i2i", str(spec_path)]
    return command


def _kandinsky_worker_files(files: dict[str, Path]) -> dict[str, Any]:
    shards = [
        str(files[role]) for role in sorted(k for k in files if k.startswith("text_encoder_"))
    ]
    return {
        "diffusion": str(files["diffusion"]),
        "text_encoder_shards": shards,
        "qwen_vocab": str(files["qwen_vocab"]),
        "qwen_merges": str(files["qwen_merges"]),
        "clip_text_encoder": str(files["clip_text_encoder"]),
        "clip_vocab": str(files["clip_vocab"]),
        "clip_merges": str(files["clip_merges"]),
        "vae": str(files["vae"]),
    }


def run_guarded(
    command: list[str],
    plan: EditPlan,
    memory: EditMemory,
    work: Path,
    cancel: threading.Event,
    *,
    on_line,
    on_wait,
    step: str = "edit",
    what: str = "Editing",
    log=None,
    deadline_seconds: float | None = None,
) -> None:
    """Run one native sd-cli command under the edit guard (worker/edit_guard.py).

    The guard runs exactly the plan written to ``work``: it checks memory again just before
    it starts the command, watches it while it runs, and stops it when memory runs short,
    when this worker's pipe closes, or on ``cancel``. ``on_line`` gets every log line,
    ``on_wait`` is called about twice a second while the command runs. Raises
    InterruptedError on cancel, EditMemoryStop or DeviceOutOfMemoryError when memory ran
    short, and RuntimeError on any other failure; ``what`` starts those messages. The
    runtime's last lines, which name files and folders, go to ``log`` and the error's cause,
    never into its message.
    """
    specification = work / "guard.json"
    payload = json.dumps(
        {
            "command": command,
            "plan": asdict(plan),
            "unified": memory.unified,
            "swap_used": memory.swap_used,
        }
    ).encode("utf-8")
    specification.write_bytes(payload)
    guard_command = [sys.executable]
    if not getattr(sys, "frozen", False):
        guard_command += ["-m", "localsr.worker"]
    guard_command += [
        "--edit-guard",
        hashlib.sha256(payload).hexdigest(),
        str(specification),
    ]
    logs = deque(maxlen=12)
    process = track(
        subprocess.Popen(
            guard_command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
    )

    def read_logs():
        buffer = ""
        while chunk := process.stdout.read(1):
            character = chunk.decode("utf-8", errors="replace")
            if character in "\r\n":
                if buffer:
                    logs.append(buffer[-400:])
                    on_line(buffer)
                buffer = ""
            elif len(buffer) < 4096:
                buffer += character

    reader = threading.Thread(target=read_logs, daemon=True)
    reader.start()
    device_type = "cpu" if memory.unified else "cuda"
    deadline = time.monotonic() + deadline_seconds if deadline_seconds is not None else None
    try:
        while process.poll() is None:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"{what} timed out. Try again.")
            if cancel.wait(0.5):
                process.stdin.close()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    stop_process_tree(process)
                raise InterruptedError(f"{what} cancelled.")
            on_wait()
        reader.join(timeout=1)
        if process.returncode == 130 or cancel.is_set():
            raise InterruptedError(f"{what} cancelled.")
        if process.returncode != 0:
            detail = "\n".join(logs)
            # The guard uses exit 75 when memory runs short. A stop while the editor ran
            # says what the guard saw; sd-cli's own out-of-memory failures, and the
            # guard's check before loading, get the edit size/placement advice.
            guard = [line for line in logs if line.startswith("Editing stopped")]
            if process.returncode == 75 and guard:
                raise EditMemoryStop(guard[-1], device_type=device_type, step=step)
            if process.returncode == 75:
                cause = MemoryError(detail)
                raise DeviceOutOfMemoryError(
                    EDIT_OUT_OF_MEMORY_MESSAGE, device_type=device_type, step=step
                ) from cause
            if is_edit_out_of_memory(detail):
                raise DeviceOutOfMemoryError(
                    EDIT_OUT_OF_MEMORY_MESSAGE, device_type=device_type, step=step
                ) from RuntimeError(f"{what} stopped (exit {process.returncode}). {detail}")
            failure = f"{what} stopped (exit {process.returncode}). Last runtime output:\n{detail}"
            if log is not None:
                log(failure)
            raise RuntimeError(
                f"{what} stopped unexpectedly (exit {process.returncode}). Try again; if it "
                "keeps happening, use Help > Report a problem."
            ) from RuntimeError(failure)
    finally:
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        if process.poll() is None:
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                stop_process_tree(process)
        process.stdout.close()


def _open_oriented_srgb(
    path: str,
    *,
    expected_source_file_identity: Any = None,
    too_large_message: str = "The source image is too large for a safe edit.",
) -> Image.Image:
    # Loaded here, not with the module: the engine's handshake reads the runtime checks
    # below, and the photo readers bring PyTorch with them.
    from localsr.core.image_io import WIDE_GREY_MODES, _narrow_wide_grey, _to_srgb, open_photo
    from localsr.core.image_io_16bit import apply_exif_orientation, read_tiff_16

    source_ctx = open_photo(path, expected_source_file_identity=expected_source_file_identity)
    with source_ctx as source:
        if source.width * source.height > 100_000_000:
            raise ValueError(too_large_message)
        bits = getattr(source, "tag_v2", {}).get(258, 16)
        bits = bits[0] if isinstance(bits, tuple) else bits
        bits = bits if isinstance(bits, int) and 8 < bits <= 16 else 16
        orientation = int(source.getexif().get(274, 1) or 1)
        if (
            needs_raw_grey_tiff_decode(source, orientation)
            or (
                source.format == "TIFF"
                and source.mode.startswith("I;16")
                and orientation in (5, 6, 7, 8)
            )
        ) and not is_system_decoded(path):
            verified = (
                open_verified_source_bytes(path, expected_source_file_identity)
                if expected_source_file_identity is not None
                else path
            )
            pixels = apply_exif_orientation(read_tiff_16(verified), orientation)
            image = Image.fromarray(pixels)
            image.info.update(source.info)
            bits = 16
        else:
            image = ImageOps.exif_transpose(source)
            if image is source:
                source.load()
                image = source.copy()
        profile = image.info.get("icc_profile")
        if profile:
            try:
                image = _to_srgb(
                    image,
                    ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                    ImageCms.createProfile("sRGB"),
                )
            except (ImageCms.PyCMSError, OSError, ValueError) as error:
                warnings.warn(f"Invalid ICC profile: {error}", RuntimeWarning, stacklevel=2)
        if image.mode in WIDE_GREY_MODES:
            image = _narrow_wide_grey(image, bits, in_strips=True)
        return image


class EditPlanChanged(MemoryError):
    """An agreed edit cannot load with the memory now available."""


def _admit_edit_load(
    model: dict,
    addon: dict | None,
    memory: EditMemory,
    data: dict,
    *,
    user_loras: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> EditPlan:
    try:
        if not data.get("edit_exact_size"):
            plan = plan_or_suggest_alternative(
                model,
                addon,
                memory,
                data,
                bundle_dir=data.get("bundle_dir"),
                user_loras=user_loras,
            )
        else:
            base = with_addon(model, addon) if addon else model
            planned = with_user_loras(base, user_loras) if user_loras else base
            plan = plan_edit(
                planned,
                memory,
                data.get("max_dimension", 512),
                **_edit_plan_options(data),
            )
        # Expand's new area is enlarged by LocalSR Photo S when the host sends it.
        return with_expand_photo_model(plan) if data.get("expand_upscale_model_path") else plan
    except MemoryError as error:
        if not data.get("edit_exact_size"):
            raise
        message = str(error)
        if not message.endswith("Use Fix."):
            message = f"{message} {_edit_load_alternative(model, addon, memory, data, user_loras=user_loras)}"
        raise EditPlanChanged(message) from error


def _edit_load_alternative(
    model: dict,
    addon: dict | None,
    memory: EditMemory,
    data: dict,
    *,
    user_loras: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
) -> str:
    dimension = data.get("max_dimension", 512)
    base = with_addon(model, addon) if addon else model
    planned = with_user_loras(base, user_loras) if user_loras else base
    options = _edit_plan_options(data)
    for limit in ALLOWED_EDIT_DIMENSIONS:
        if limit < dimension:
            try:
                plan_edit(planned, memory, limit, **options)
            except (MemoryError, ValueError):
                continue
            return f"{dimension} px needs more free memory. Use {limit} px."
    # Review a replacement before attempting any new bundle. Match the saved size, references
    # and speed preference. A CPU choice has its own free-memory pool and no GPU placement.
    listed = [
        item
        for item in edit_catalog()
        if item["model_id"] != model["model_id"]
        and model_max_references(item) >= len(data.get("reference_paths") or [])
        and is_kandinsky_i2i(item) == is_kandinsky_i2i(model)
    ]
    device = str(data.get("device", "mps"))
    results = preview_edits(
        device,
        [
            {
                "model_id": item["model_id"],
                "max_dimension": dimension,
                "speed": "lightning" if addon and item["family"] == model["family"] else "full",
                **({"user_loras": list(user_loras)} if user_loras else {}),
            }
            for item in listed
        ],
        sampler=lambda route: (
            memory if route == device else replace(memory, gpu_total=0, gpu_free=0)
        ),
    )
    lighter = lighter_alternative(model)
    suggestion = next(
        (
            result
            for result in results
            if result["plan"]
            and (result["automatic"] or (lighter and result["model_id"] == lighter["model_id"]))
        ),
        None,
    )
    if suggestion is not None:
        alternative = next(item for item in listed if item["model_id"] == suggestion["model_id"])
        return f"Use {alternative['name']} at {suggestion['plan']['max_dimension']} px."
    return "Close other apps and check again, or use Fix."


def _run_expand_passes(
    image,
    data,
    work,
    *,
    model,
    files,
    prompt,
    plan,
    initial,
    runtime,
    device,
    steps,
    addon,
    cancel,
    tracker,
    report,
    emit,
) -> bytes:
    """Expand ``image`` (one or two model passes) and return the PNG, marked as a composite."""
    from localsr.core import image_expand

    assert runtime is not None
    metadata = runtime.parent / "runtime.json"
    backend = (
        json.loads(metadata.read_text(encoding="utf-8")).get("backend", "")
        if metadata.is_file()
        else ""
    )
    gpu_override = None if runs_on_cpu(model) else resolve_edit_gpu(runtime, device, backend)

    def run_native(reference_path, result_path, dimensions, index, count):
        tracker.begin_pass(index, count)
        command = build_edit_command(
            runtime,
            model,
            files,
            reference_path,
            result_path,
            prompt,
            plan,
            device,
            steps,
            data.get("seed", 42),
            dimensions,
            backend=backend,
            gpu_override=gpu_override,
            cfg_scale=addon["cfg_scale"],
        )
        run_guarded(
            command,
            plan,
            initial,
            work,
            cancel,
            on_line=tracker.feed,
            on_wait=lambda: report(force=True),
            log=lambda message: emit(LogMessage(level="warning", message=message)),
        )

    def warn(message):
        emit(LogMessage(level="warning", message=message))

    # The new area is enlarged by the app's photo model when the host sends one (it is much
    # less soft at 100 % than a bicubic enlargement of the model's <= 1024 px picture).
    upscale = None
    photo_model = data.get("expand_upscale_model_path")
    if photo_model:
        try:
            upscale = image_expand.model_upscaler(photo_model, device, log=warn)
        except Exception as error:  # noqa: BLE001 - a photo model that cannot load costs nothing
            warn(f"The new area is enlarged without the photo model: {error}")
    try:
        expanded = image_expand.run_passes(
            image,
            data["expand"],
            max_dimension=plan.max_dimension,
            run_native=run_native,
            work=work,
            cancel=cancel,
            upscale=upscale,
        )
    except InterruptedError:
        raise InterruptedError("Expanding cancelled.") from None
    try:
        return image_expand.png_with_tag(expanded)
    finally:
        expanded.close()


def run_edit_job(data: dict, cancel: threading.Event, emit, *, sampler=read_edit_memory):
    started = time.monotonic()
    model = validate_request(data)
    # Expand (Labs) is a plain edit with one more field; its add-on is applied like Lightning's.
    expanding = data.get("expand") is not None
    if expanding:
        addon = expand_addon(model["family"])
    else:
        addon = (
            speed_addon(model["family"], "lightning") if data.get("speed") == "lightning" else None
        )
    requested_steps = int(data.get("steps") or model.get("default_steps", 40))
    # Lightning is distilled for its own step count and guidance; the request's steps
    # (the model's own or an Expert choice) do not apply to it.
    steps = int(addon["default_steps"]) if addon else requested_steps
    if addon and not expanding and requested_steps != steps:
        emit(
            LogMessage(
                level="info",
                message=(
                    f"Lightning runs {steps} steps at guidance {addon['cfg_scale']:g}; "
                    f"the {requested_steps} steps set for this edit are not used."
                ),
            )
        )
    prompt = strip_lora_tags(data["prompt"]).strip()
    if prompt != data["prompt"].strip():
        emit(
            LogMessage(
                level="info",
                message="LoRA tags were removed from the instruction; LocalSR adds its own.",
            )
        )
    if expanding:
        from localsr.core.image_expand import DEFAULT_PROMPT

        prompt = f"{DEFAULT_PROMPT}. {prompt}" if prompt else DEFAULT_PROMPT
    # The plan counts the add-on and any user LoRAs with the bundle they run with.
    user_loras = validate_user_loras(data.get("user_loras"), model, expanding=expanding)
    planned = with_addon(model, addon) if addon else model
    if user_loras:
        planned = with_user_loras(planned, user_loras)
    device = str(data.get("device", "mps"))
    edit_vram_limit_mb = int(data.get("edit_vram_limit_mb", 0))
    initial = sampler(device)
    if initial.unified and edit_vram_limit_mb:
        emit(
            LogMessage(
                level="info",
                message=f"Ignoring edit_vram_limit_mb={edit_vram_limit_mb} MiB on unified memory.",
            )
        )
    plan = _admit_edit_load(model, addon, initial, data, user_loras=user_loras)
    if cancel.is_set():
        raise InterruptedError("Editing cancelled.")
    require_output_name(data["output_path"])
    kandinsky_i2i = is_kandinsky_i2i(model)
    runtime: Path | None = None
    if not kandinsky_i2i:
        runtime = check_runtime(str(data.get("runtime_path", "")))
        if _model_needs_tokenizer(model):
            require_tokenizer_support(runtime)
        if addon and expanding:
            require_lora_support(runtime, "Expand")
        elif addon:
            require_lora_support(runtime)
        elif _model_needs_lora(model):
            require_lora_support(runtime, model["name"])
        elif user_loras:
            require_lora_support(runtime, "LoRA")
    job_id = str(data["job_id"])
    emit(StageStarted(job_id, 0, 1, "edit", model["name"]))
    tracker = EditProgress(steps)
    last_report = [0.0]

    def report(force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - last_report[0] < 0.5:
            return
        last_report[0] = now
        percentage, label = tracker.snapshot()
        emit(
            ProgressUpdate(
                job_id,
                tracker.completed_steps,
                steps,
                percentage,
                now - started,
                0.0,
                0,
                system_ram_available=sampler(device).available_ram,
                unit="steps",
                detail=label,
                detail_phase=tracker.PHASES[tracker.phase][0],
                detail_completed=tracker.count[0],
                detail_total=tracker.count[1],
            )
        )

    report(force=True)

    def checked(fraction: float) -> None:
        tracker.checked(fraction)
        report()

    # The bundle and the add-on share one checking bar, by size.
    share = mapped_size(model) / mapped_size(planned) if addon else 1.0
    files = (
        verify_custom_files(model, lambda fraction: checked(fraction * share))
        if model["model_id"] == CUSTOM_EDIT_MODEL_ID
        else verify_bundle(
            model, Path(data["bundle_dir"]), cancel, lambda fraction: checked(fraction * share)
        )
    )
    if addon:
        files["lora"] = verify_speed_addon(
            addon,
            Path(data["expand_lora_path"] if expanding else data["lightning_lora_path"]),
            cancel,
            lambda fraction: checked(share + fraction * (1 - share)),
            "Expand" if expanding else "Lightning",
        )
    tracker.enter(1)
    # Re-admit after the potentially long checksum pass, without trusting stale free RAM.
    if user_loras:
        user_loras = validate_user_loras(data.get("user_loras"), model, expanding=expanding)
    initial = sampler(device)
    plan = _admit_edit_load(model, addon, initial, data, user_loras=user_loras)
    output = Path(data["output_path"])
    if output.exists():
        raise FileExistsError("The edit result already exists; choose a new output filename.")
    expected_dir_identity = data.get("expected_output_dir_identity")
    expected_scratch_identity = data.get("expected_scratch_dir_identity")
    expected_source_identity = data.get("expected_source_file_identity")
    if expected_dir_identity is None:
        output.parent.mkdir(parents=True, exist_ok=True)
    scratch = data.get("output_temporary_directory") or data.get("scratch_directory")
    stage_parent = scratch or output.parent
    stage_parent_identity = (
        expected_scratch_identity if scratch is not None else expected_dir_identity
    )
    require_room([(stage_parent, edit_bytes(plan.max_dimension))])
    # Run the native runtime and its `guard.json` inside a private 0700 OS temp directory
    # (never inside a replaceable scratch folder), then stream the verified result bytes into
    # a handle-anchored staging file inside `stage_parent` for atomic publication.
    with tempfile.TemporaryDirectory(prefix="localsr-edit-") as work_dir:
        work = Path(work_dir)
        reference, result = work / "reference.png", work / "result.png"
        extra_references: list[Path] = []
        mask_alpha: np.ndarray | None = None
        masked_box: tuple[int, int, int, int] | None = None
        kept_original: Image.Image | None = None
        kandinsky_step_downs: list[dict[str, Any]] = []
        image = _open_oriented_srgb(
            data["image_path"],
            expected_source_file_identity=expected_source_identity,
        )
        try:
            if expanding:
                from localsr.core.image_expand import parse_expand

                # The result is the whole expanded canvas at the photo's own scale, not a
                # picture of at most max_dimension.
                canvas = parse_expand(data["expand"], image.width, image.height).canvas(
                    image.width, image.height
                )
                require_room([(stage_parent, encoded_bound("png", *canvas))])
                result_bytes = _run_expand_passes(
                    image,
                    data,
                    work,
                    model=model,
                    files=files,
                    prompt=prompt,
                    plan=plan,
                    initial=initial,
                    runtime=runtime,
                    device=device,
                    steps=steps,
                    addon=addon,
                    cancel=cancel,
                    tracker=tracker,
                    report=report,
                    emit=emit,
                )
                image.close()
            else:
                mask_path = data.get("mask_path")
                if mask_path:
                    loaded_mask = load_mask(mask_path, image.width, image.height)
                    masked_box = mask_window(loaded_mask, plan.max_dimension)
                    if masked_box is not None:
                        mask_alpha = loaded_mask
                if masked_box is not None:
                    require_room([(stage_parent, encoded_bound("png", image.width, image.height))])
                    win_w = masked_box[2] - masked_box[0]
                    win_h = masked_box[3] - masked_box[1]
                    dimensions = edit_dimensions(win_w, win_h, plan.max_dimension)
                    window_crop = image.crop(masked_box)
                    small = window_crop.resize(dimensions, Image.Resampling.LANCZOS).convert("RGB")
                    window_crop.close()
                    small.save(reference)
                    small.close()
                    kept_original = image
                else:
                    dimensions = edit_dimensions(image.width, image.height, plan.max_dimension)
                    small = image.resize(dimensions, Image.Resampling.LANCZOS).convert("RGB")
                    small.save(reference)
                    small.close()
                    image.close()
                for index, ref_path in enumerate(data.get("reference_paths") or []):
                    ref_img = _open_oriented_srgb(
                        ref_path,
                        too_large_message="A reference image is too large for a safe edit.",
                    )
                    try:
                        ref_dims = edit_dimensions(
                            ref_img.width, ref_img.height, plan.max_dimension
                        )
                        small_ref = ref_img.resize(ref_dims, Image.Resampling.LANCZOS).convert(
                            "RGB"
                        )
                        try:
                            ref_file = work / f"ref_{index + 2}.png"
                            small_ref.save(ref_file)
                            extra_references.append(ref_file)
                        finally:
                            small_ref.close()
                    finally:
                        ref_img.close()
                if kandinsky_i2i:
                    if str(device).split(":", 1)[0] == "mps":
                        from localsr.core.edition import (
                            LEGACY_APPLE_SILICON_MACOS_REASON,
                            is_legacy_apple_silicon_macos,
                        )

                        if is_legacy_apple_silicon_macos():
                            raise ValueError(LEGACY_APPLE_SILICON_MACOS_REASON)
                    spec_path = work / "kandinsky_spec.json"
                    spec_path.write_text(
                        json.dumps(
                            {
                                "image_path": str(reference),
                                "output_path": str(result),
                                "prompt": prompt,
                                "negative_prompt": "",
                                "files": _kandinsky_worker_files(files),
                                "device": device,
                                "steps": steps,
                                "cfg_scale": float(model.get("cfg_scale", 3.5)),
                                "seed": int(data.get("seed", 42)),
                                "width": int(dimensions[0]),
                                "height": int(dimensions[1]),
                                "quantize_dit_int8": True,
                                "memory_plan": "auto" if plan.kandinsky_memory_plan else None,
                                "allocator_budget_bytes": edit_vram_limit_mb * 1024**2,
                                "scratch_dir": str(stage_parent),
                                "stream_text_encoder": bool(plan.stream_text_encoder),
                                "stream_dit_blocks": bool(plan.stream_dit_blocks),
                                "vae_tiling": bool(plan.vae_tiling),
                                "use_flash_attention": bool(plan.use_flash_attention),
                            }
                        ),
                        encoding="utf-8",
                    )
                    command = build_kandinsky_command(spec_path)
                else:
                    assert runtime is not None
                    metadata = runtime.parent / "runtime.json"
                    backend = (
                        json.loads(metadata.read_text(encoding="utf-8")).get("backend", "")
                        if metadata.is_file()
                        else ""
                    )
                    gpu_override = (
                        None if runs_on_cpu(model) else resolve_edit_gpu(runtime, device, backend)
                    )
                    effective_cfg = (
                        addon["cfg_scale"] if addon else float(model.get("cfg_scale", 2.5))
                    )
                    cond_for_run: Path | None = None
                    from localsr.core.edit_conditioning_cache import (
                        build_dgl_encode_command,
                        can_use_conditioning_cache,
                        make_cache_key,
                        session_conditioning_cache,
                        stage_cond_file,
                    )

                    if can_use_conditioning_cache(
                        runtime,
                        model,
                        files,
                        effective_cfg,
                        runtime_supports_cond_file=supports_cond_file(runtime),
                        has_user_loras=bool(user_loras),
                    ):
                        clean_prompt = strip_lora_tags(prompt)
                        gpu_kind = "Vulkan" if backend == "VULKAN" else "CUDA"
                        resolved_gpu = gpu_override or (
                            "MTL0"
                            if device == "mps"
                            else f"{gpu_kind}{device.partition(':')[2] or '0'}"
                        )
                        te_backend = (
                            "cpu"
                            if runs_on_cpu(model) or plan.text_encoder != "gpu"
                            else resolved_gpu
                        )
                        try:
                            cache_key = make_cache_key(
                                family=str(model["family"]),
                                text_encoder=files["text_encoder"],
                                runtime=runtime,
                                te_backend=te_backend,
                                offload=bool(plan.offload),
                                prompt=clean_prompt,
                            )
                            cache = session_conditioning_cache()
                            cached_cond = cache.get(cache_key)
                            if cached_cond is not None:
                                cond_for_run = stage_cond_file(cached_cond, work / "cached.sdcond")
                                emit(
                                    LogMessage(
                                        level="info",
                                        message="Reused cached prompt conditioning.",
                                    )
                                )
                            else:
                                cond_npy = work / "cond.npy"
                                dgl_command = build_dgl_encode_command(
                                    runtime,
                                    family=str(model["family"]),
                                    text_encoder=files["text_encoder"],
                                    prompt=clean_prompt,
                                    te_backend=te_backend,
                                    plan=plan,
                                    work=work,
                                    out_npy=cond_npy,
                                )
                                run_guarded(
                                    dgl_command,
                                    plan,
                                    initial,
                                    work,
                                    cancel,
                                    on_line=tracker.feed,
                                    on_wait=lambda: report(force=True),
                                    log=lambda message: emit(
                                        LogMessage(level="warning", message=message)
                                    ),
                                )
                                if cond_npy.is_file():
                                    stored = cache.put_from_npy(cache_key, cond_npy)
                                    cond_for_run = stage_cond_file(stored, work / "cached.sdcond")
                                cond_npy.unlink(missing_ok=True)
                        except (InterruptedError, EditMemoryStop, DeviceOutOfMemoryError):
                            raise
                        except (OSError, ValueError, RuntimeError) as error:
                            emit(
                                LogMessage(
                                    level="warning",
                                    message=f"Conditioning cache fallback to text encoder: {error}",
                                )
                            )
                            cond_for_run = None

                    model_loras = [
                        Path(files[role])
                        for role in ("edit_lora", "lora")
                        if files.get(role) is not None
                    ]
                    staged_lora_dir: Path | None = None
                    staged_lora_tags: list[tuple[str, float]] = []
                    if user_loras or len({adapter.parent for adapter in model_loras}) > 1:
                        staged_lora_dir, staged_lora_tags = stage_loras(
                            work, model_loras, user_loras
                        )

                    command = build_edit_command(
                        runtime,
                        model,
                        files,
                        reference,
                        result,
                        prompt,
                        plan,
                        device,
                        steps,
                        data.get("seed", 42),
                        dimensions,
                        backend=backend,
                        # A CPU-only bundle needs no GPU, nor a Vulkan listing that names one.
                        gpu_override=gpu_override,
                        cfg_scale=addon["cfg_scale"] if addon else None,
                        extra_references=extra_references,
                        cond_file=cond_for_run,
                        lora_dir=staged_lora_dir,
                        lora_tags=staged_lora_tags,
                    )

                def _on_runtime_line(line: str) -> None:
                    tracker.feed(line)
                    if kandinsky_i2i and line.startswith(
                        (
                            "Kandinsky I2I memory plan:",
                            "Kandinsky I2I compute dtype:",
                            "Kandinsky I2I attention kernel:",
                            "Kandinsky I2I ran out of graphics memory",
                            "ROCm flash attention kernel failed",
                            "CUDA flash attention kernel failed",
                            "Enabling VAE tiling",
                            "kandinsky_i2i_result:",
                        )
                    ):
                        emit(LogMessage(level="info", message=line))
                        if line.startswith("kandinsky_i2i_result:"):
                            try:
                                payload = json.loads(line.split(":", 1)[1].strip())
                            except (ValueError, TypeError):
                                payload = None
                            if isinstance(payload, dict) and isinstance(
                                payload.get("step_downs"), list
                            ):
                                kandinsky_step_downs[:] = payload["step_downs"]

                run_guarded(
                    command,
                    plan,
                    initial,
                    work,
                    cancel,
                    on_line=_on_runtime_line,
                    on_wait=lambda: report(force=True),
                    log=lambda message: emit(LogMessage(level="warning", message=message)),
                )
                if not result.is_file():
                    raise RuntimeError("The editing runtime returned no image.")
                result_bytes = result.read_bytes()
                with Image.open(
                    io.BytesIO(result_bytes), formats=PILLOW_INPUT_FORMATS
                ) as edited_img:
                    edited_img.verify()
                if masked_box is not None and mask_alpha is not None and kept_original is not None:
                    with Image.open(
                        io.BytesIO(result_bytes), formats=PILLOW_INPUT_FORMATS
                    ) as edited_img:
                        composed = apply_edit_mask(
                            kept_original, edited_img, mask_alpha, masked_box
                        )
                    encoded = io.BytesIO()
                    composed.save(encoded, format="PNG")
                    composed.close()
                    result_bytes = encoded.getvalue()
        finally:
            if kept_original is not None:
                kept_original.close()
        # The edit is finished. A cancel up to here stops it; once the write has begun the
        # result is kept, so say it is being saved and publish with a cancel of its own.
        if cancel.is_set():
            raise InterruptedError("Editing cancelled.")
        with Image.open(io.BytesIO(result_bytes), formats=PILLOW_INPUT_FORMATS) as written:
            emit(
                EngineStatus(
                    job_id=job_id,
                    message=save_status_message(written.width, written.height, "png"),
                )
            )
        save_cancel = threading.Event()
        # Publish without overwriting an existing result, even in a filename race.
        publish_kw: dict[str, Any] = {}
        if expected_dir_identity is not None:
            publish_kw["expected_dir_identity"] = expected_dir_identity
        published_sha256: str | None = None
        if stage_parent_identity is not None:
            publish_kw["expected_scratch_dir_identity"] = stage_parent_identity
            staged_path, staged_handle = open_owned_temporary_verified(
                stage_parent, "edit", expected_dir_identity=stage_parent_identity
            )
            staged_id = file_identity_of_open_file(staged_handle)
            if staged_id is not None:
                publish_kw["expected_staged_file_identity"] = staged_id
            try:
                with staged_handle:
                    try:
                        staged_handle.write(result_bytes)
                        staged_handle.flush()
                    finally:
                        # FAT32 and exFAT number a file by its first cluster: pin it as written
                        # before closing, even if writing or flushing fails partway through.
                        try:
                            staged_id = file_identity_of_open_file(staged_handle) or staged_id
                        except (OSError, ValueError):
                            pass
                        if staged_id is not None:
                            publish_kw["expected_staged_file_identity"] = staged_id
                published_sha256 = publish_output(staged_path, output, save_cancel, **publish_kw)
            except BaseException:
                unlink_verified_child(
                    stage_parent,
                    staged_path.name,
                    expected_dir_identity=stage_parent_identity,
                    expected_file_identity=staged_id,
                )
                raise
        else:
            staged_path = owned_temporary(stage_parent, "edit")
            try:
                staged_path.write_bytes(result_bytes)
                published_sha256 = publish_output(staged_path, output, save_cancel, **publish_kw)
            except BaseException:
                try:
                    staged_path.unlink()
                except OSError:
                    pass
                raise
        step_down_suffix = ""
        if kandinsky_step_downs:
            chain = [str(kandinsky_step_downs[0].get("from_plan", ""))]
            chain.extend(str(entry.get("to_plan", "")) for entry in kandinsky_step_downs)
            step_down_suffix = (
                f" Kandinsky I2I stepped down its memory plan ({' -> '.join(chain)}) "
                "to fit available graphics memory."
            )
        emit(
            JobCompleted(
                job_id,
                elapsed_seconds=time.monotonic() - started,
                output_path=str(output),
                notes=placement_note(model, plan, device)
                + (f" Lightning: {steps} steps." if addon and not expanding else "")
                + (
                    f" {len(user_loras)} LoRA{'s' if len(user_loras) != 1 else ''} applied."
                    if user_loras
                    else ""
                )
                + (
                    " The new area is AI generated; the file is marked as a composite with "
                    "trained algorithmic media."
                    if expanding
                    else ""
                )
                + step_down_suffix,
                # Where it ran is a fact, not a fix that was left out.
                notes_are_info=True,
                output_sha256=published_sha256 or "",
            )
        )
