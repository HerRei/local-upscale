#!/usr/bin/env python3
"""Generate the pinned editing catalog from upstream metadata, never model weights.

``--memory`` only recomputes the catalog's memory numbers and the parity cases
(tests/fixtures/edit_memory_cases.json) from the engine's constants, offline. Run it after
changing ``edit_memory`` or ``dereflect.UNIFIED_PEAKS``:

    PYTHONPATH=src .venv/bin/python scripts/refresh_edit_catalog.py --memory
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from localsr.core.edit_memory import (  # noqa: E402
    GIB,
    GPU_TIERS,
    KANDINSKY_I2I_INT8_RESIDENT_BYTES,
    KANDINSKY_I2I_MIN_VRAM_GB,
    MAC_TIERS,
    MEASURED_UNIFIED_8GB_NEED,
    MEASURED_UNIFIED_PEAKS,
    activation_memory,
    estimate_edit_memory,
    is_kandinsky_i2i,
    minimum_unified_memory_gb,
    minimum_vram_gb,
    on_device,
    reserve_for,
    runs_on_cpu,
    unified_peak_bytes,
    with_addon,
)

CATALOG_PATH = ROOT / "src/localsr/core/edit_catalog.json"
# Cases the desktop host (Rust) and window (TypeScript) tests read, so what they recompute
# cannot drift from the engine: tests/test_edit_memory_parity.py keeps it current.
FIXTURE_PATH = ROOT / "tests/fixtures/edit_memory_cases.json"
# The window lists a model as needing most of a Mac's memory above this share
# (desktop/src/lib/editing.ts HEAVY_SHARE).
HEAVY_SHARE = 2 / 3
# Memory sizes of a computer with a dedicated GPU that the host cases cover.
HOST_RAM_GB = (8, 12, 16, 24, 32, 48, 64)


def unified_tier(model: dict, addon: dict | None = None) -> int:
    """Smallest Mac whose idle memory admits the bundle at 512 px.

    Roughly 70% of unified memory is free on an idle Mac, and the transformer
    with its working buffers must stay under 60% of it so Metal never wires
    more than Apple's recommended working set. An estimated bundle keeps a 4 GiB
    reserve; a bundle with a measured peak gets the worker's own Mac reserve, and
    must fit with its speed add-on as well.
    """
    if is_kandinsky_i2i(model):
        needed = estimate_edit_memory(model, True, 512)
        sampling = KANDINSKY_I2I_INT8_RESIDENT_BYTES + activation_memory(True, 512)
        for tier in MAC_TIERS:
            reserve = reserve_for(tier * GIB, unified=False)
            if needed + reserve <= 0.70 * tier * GIB and sampling <= 0.60 * tier * GIB:
                return tier
        raise ValueError(f"no Mac tier holds {model['model_id']}")
    need_8gb = MEASURED_UNIFIED_8GB_NEED.get(model["model_id"])
    if need_8gb is not None and need_8gb + reserve_for(8 * GIB, unified=True) <= 0.70 * 8 * GIB:
        return 8
    diffusion = next(f["size_bytes"] for f in model["files"] if f["role"] == "diffusion")
    vae = next((f["size_bytes"] for f in model["files"] if f["role"] == "vae"), 0)
    measured = model["model_id"] in MEASURED_UNIFIED_PEAKS
    runs = [model, with_addon(model, addon)] if measured and addon else [model]
    needed = max(estimate_edit_memory(run, True, 512) for run in runs)
    sampling = diffusion + vae + activation_memory(True, 512)
    for tier in MAC_TIERS:
        reserve = reserve_for(tier * GIB, unified=measured)
        if needed + reserve <= 0.70 * tier * GIB and sampling <= 0.60 * tier * GIB:
            return tier
    raise ValueError(f"no Mac tier holds {model['model_id']}")


def edit_memory_fields(model: dict, addon: dict | None) -> dict:
    """The memory numbers of an editing bundle, as the engine admits it. The peaks are the
    free memory a 512 px edit needs on a Mac, without the reserve for other apps: Best, and
    Quick where the family has a speed add-on."""
    fields = {
        "min_unified_memory_gb": unified_tier(model, addon),
        "min_vram_gb": gpu_tier(model),
        "peak_unified_bytes": unified_peak_bytes(model),
    }
    if addon:
        fields["peak_unified_quick_bytes"] = unified_peak_bytes(model, addon)
    return fields


def step_module(task: str):
    """The engine module that admits a step model of ``task``: Reflections' (core/dereflect.py)
    or Remove objects' generative fill (core/remove_generative.py). Both keep the measured Mac
    budgets in ``UNIFIED_PEAKS`` with ``unified_required`` and ``unified_memory_gb``."""
    if task == "remove":
        from localsr.core import remove_generative

        return remove_generative
    from localsr.core import dereflect

    return dereflect


def step_memory_fields(model_id: str, task: str = "dereflect") -> dict:
    """The Mac numbers of a step model: none until a Mac measured it, then the smallest Mac
    and the free memory one tile or window needs."""
    module = step_module(task)
    if model_id not in module.UNIFIED_PEAKS:
        return {}
    return {
        "min_unified_memory_gb": module.unified_memory_gb(model_id),
        "peak_unified_bytes": module.unified_required(model_id),
    }


def apply_memory(entries: list[dict]) -> None:
    """Set every entry's memory numbers from the engine, in place. A step model keeps its
    measured `min_vram_gb`; its Mac numbers come and go with `dereflect.UNIFIED_PEAKS`."""
    addons = [entry for entry in entries if entry.get("kind") == "speed_addon"]
    for entry in entries:
        kind = entry.get("kind")
        if kind is None:
            addon = next((a for a in addons if a["family"] == entry["family"]), None)
            entry.update(edit_memory_fields(entry, addon))
        elif kind == "step_model":
            for key in ("min_unified_memory_gb", "peak_unified_bytes"):
                entry.pop(key, None)
            entry.update(step_memory_fields(entry["model_id"], entry.get("task", "dereflect")))


def gpu_tier(model: dict) -> int:
    """Smallest card that holds the transformer with the usual driver overhead."""
    if is_kandinsky_i2i(model):
        return KANDINSKY_I2I_MIN_VRAM_GB
    diffusion = next(f["size_bytes"] for f in model["files"] if f["role"] == "diffusion")
    for tier in GPU_TIERS:
        if diffusion <= 0.87 * tier * GIB:
            return tier
    raise ValueError(f"no GPU tier holds {model['model_id']}")


REVISIONS = {
    "unsloth/Qwen-Image-Edit-2511-GGUF": "0d33d9692b4b26212297240d87b0d4719aa4fd06",
    "mradermacher/Qwen2.5-VL-7B-Instruct-GGUF": "cfa2baa09946b211c107e6e104948987a64dd2c1",
    "Comfy-Org/Qwen-Image_ComfyUI": "1f12b17be14c89b026c51a91d67c32f84bb047bc",
    "leejet/FLUX.2-klein-4B-GGUF": "3b1f5a9dc3abb32238b053aeb3d823c30afdacbd",
    "unsloth/Qwen3-4B-GGUF": "22c9fc8a8c7700b76a1789366280a6a5a1ad1120",
    "Comfy-Org/vae-text-encorder-for-flux-klein-4b": "5f526678002e43af5551dadb73ce2e8c91b43afe",
    "johnsor/Mage-Flow-Edit-Turbo-GGUF": "93a5c5ca0cab9021d5c251e36168725681f0c45f",
    "unsloth/flux-3-image-klein-GGUF": "12ef13ce920d53f45fe805093910c899668b9e76",
    "Qwen/Qwen3-VL-4B-Instruct-GGUF": "1cd86afb9a95c410a6038ab3b40d8b578c892266",
    "Comfy-Org/Mage-Flow": "6ff68fbf3c667325e961d551691b246791d5eec0",
    "lightx2v/Qwen-Image-Edit-2511-Lightning": "107d238d68b8387e32843d0b4a2e24ceb0d3ad86",
    "fal/flux-2-klein-4B-outpaint-lora": "b11770ac6a3cf9325dcf81742c12b1c4e257880f",
    "kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers": "e473205cc4b002a7daa5e43720966b0b0297ca05",
    "Qwen/Qwen2.5-VL-7B-Instruct": "cc594898137f460bfe9f0759e9844b3ce807cfb5",
    "openai/clip-vit-large-patch14": "32bd64288804d66eefd0ccbe215aa642df71cc41",
    "kandinskylab/Kandinsky-ImageSR-2.0": "7b97cf49816622f60b1b5282dab0e1d24b553171",
}

# Non-LFS tokenizer files pinned by exact byte size and SHA-256 (verified from the revisions above).
KANDINSKY_I2I_TOKENIZER_FILES = (
    (
        "qwen_vocab",
        "Qwen/Qwen2.5-VL-7B-Instruct",
        "vocab.json",
        "qwen2_5_vl_vocab.json",
        2_776_833,
        "ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910",
    ),
    (
        "qwen_merges",
        "Qwen/Qwen2.5-VL-7B-Instruct",
        "merges.txt",
        "qwen2_5_vl_merges.txt",
        1_671_839,
        "599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3",
    ),
    (
        "clip_vocab",
        "openai/clip-vit-large-patch14",
        "vocab.json",
        "clip_vit_large_patch14_vocab.json",
        961_143,
        "3f0c4f7d2086b61b38487075278ea9ed04edb53a03cbb045b86c27190fa8fb69",
    ),
    (
        "clip_merges",
        "openai/clip-vit-large-patch14",
        "merges.txt",
        "clip_vit_large_patch14_merges.txt",
        524_619,
        "9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a",
    ),
)

# LocalSR's own files on Hugging Face: WindowSeat (huawei-bayerlab, Apache-2.0) merged into
# Qwen-Image-Edit-2509 (Qwen, Apache-2.0) and quantised by LocalSR, with the authors' text
# embedding as a conditioning file (core/dereflect.py). The one revision every file of the
# folder `windowseat/` is fetched at: the commit of the upload. Until it is set the catalog's
# URLs name UNSET_REVISION and scripts/check_beta_readiness.py reports a BLOCKING item (the release
# train runs it with --require-beta-ready), so no release ships without it.
LOCALSR_MODELS_REPO = "HerRei/localsr-models"
UNSET_REVISION = "revision-not-set"
LOCALSR_MODELS_REVISION = "66f60902b537126451d65be9210cdbaf12131bf4"
WINDOWSEAT_FOLDER = "windowseat"
# The upstream revisions the files were made from.
WINDOWSEAT_SOURCES = {
    "base": ("Qwen/Qwen-Image-Edit-2509", "d3968ef930e841f4c73640fb8afa3b306a78167e"),
    "lora": (
        "huawei-bayerlab/windowseat-reflection-removal-v1-0",
        "c1f59ca02bff68535c976e5e17147b3d9323309e",
    ),
}
# Name, size and SHA-256 of each file as uploaded (the conditioning file is the authors'
# prompt_embeds [338 x 3584] in float32, see core/dereflect.py for its layout).
WINDOWSEAT_FILES = {
    "conditioning": (
        "windowseat_prompt_embeds.sdcond",
        4_845_592,
        "0f6d8ac1e6c26a5da3563173280ccf1b31f9e51a8f09b76f05e2bfdd29745e5b",
    ),
    "Q4_K_M mix": (
        "windowseat-2509-Q4_K_M-mix.gguf",
        13_217_361_824,
        "3f46d2562e7cc6cdd18f68d79ffd03a52d3a1237b9d691eb5210bbf784f622bc",
    ),
    "Q3_K mix": (
        "windowseat-2509-Q3_K-mix-imat.gguf",
        9_947_672_032,
        "f5e6f026a226ad77d1316b7fef0683a5dee94ccb034ac81f26e9e69328d43c68",
    ),
    "Q2_K mix": (
        "windowseat-2509-Q2_K-mix-imat.gguf",
        7_682_452_576,
        "6d039a753bbe5c5056e6de4da36e567082cd6f2b0b5404c2fc0fbe7042e42dff",
    ),
}
# The sizes and the graphics memory each needs (min_vram_gb): Q4 on cards of 16 GB, Q3 on
# 12 GB, Q2 on 8 GB, from the peaks measured at 768 px on a 16 GB RX 9060 XT (12.9, 9.9 and
# 7.8 GiB; on an 8 GB card part of Q2 streams from system memory). No Mac size is set until a
# Mac is measured (core/dereflect.UNIFIED_PEAKS).
WINDOWSEAT_SIZES = (("q4", "Q4_K_M mix", 16), ("q3", "Q3_K mix", 12), ("q2", "Q2_K mix", 8))


# Qwen Image Edit 2511 "Small": LocalSR's own Q2_K mix of the transformer, made from the
# Unsloth Q8_0 GGUF with an importance matrix (the same recipe family as WindowSeat's mixes), so
# the picture matches the Q2_K file with about 0.5 GiB less memory. It is one more size of the
# family: the text encoder, the vision projector and the VAE are the Q2_K bundle's files, never
# a second copy. The file is hosted in the folder `qwen-image-edit-2511/` of the same Hugging
# Face repository, as one file (Hugging Face has no per-file limit), at the revision of the
# commit that added it. Until that is set the catalog's URL names UNSET_REVISION and
# scripts/check_beta_readiness.py reports a BLOCKING item.
QWEN_SMALL_REVISION = "ca81970eeeff526414a127e1c9be4668ee9c9237"
QWEN_SMALL_FOLDER = "qwen-image-edit-2511"
QWEN_SMALL_FILE = (
    "qwen16-M-imat.gguf",
    6_861_712_576,
    "137c641553f851362b23871680a339540df287fe44f86321c275056058273fba",
)


def localsr_file(
    role: str,
    name: str,
    size: int,
    sha256: str,
    *,
    folder: str = WINDOWSEAT_FOLDER,
    revision: str | None = None,
) -> dict:
    return {
        "role": role,
        "filename": name,
        "size_bytes": size,
        "sha256": sha256,
        "download_url": (
            f"https://huggingface.co/{LOCALSR_MODELS_REPO}/resolve/"
            f"{revision or LOCALSR_MODELS_REVISION}/{folder}/{name}"
        ),
    }


def qwen_small_entry(base: dict) -> dict:
    """Qwen Image Edit 2511 Small, beside the Q2_K bundle it shares its text encoder, vision
    projector and VAE with. A size of the family, never its default: the Q2_K file stays what
    the app starts with, and `alternative_to` makes the engine suggest this one when the free
    memory fits it but not the Q2_K file (core/image_edit.py)."""
    name, size, sha256 = QWEN_SMALL_FILE
    shared = [f for f in base["files"] if f["role"] != "diffusion"]
    return {
        "model_id": "qwen_edit_2511_small",
        "name": "Qwen Image Edit 2511 · Small",
        "family": base["family"],
        "quantization": "Q2_K mix",
        "variant_name": "Small",
        "alternative_to": base["model_id"],
        "files": [
            localsr_file(
                "diffusion",
                name,
                size,
                sha256,
                folder=QWEN_SMALL_FOLDER,
                revision=QWEN_SMALL_REVISION,
            ),
            *shared,
        ],
        "default_steps": base["default_steps"],
        "cfg_scale": base["cfg_scale"],
        "author": "Qwen; quantised by LocalSR",
        "license_name": "Apache-2.0",
        "license_url": base["license_url"],
        "source_url": base["source_url"],
        "commercial_use_allowed": True,
        "attribution_required": True,
        "terms_acceptance_required": False,
        "automated_download_allowed": True,
    }


# How many reference images (image 2, image 3, ...) each editor family takes after the photo.
# Families not listed take none; step models (WindowSeat) take none and carry no field.
MAX_REFERENCES = {"qwen-image-edit-2511": 2, "flux2-klein-4b": 3}


def apply_reference_limits(entries: list[dict]) -> None:
    for entry in entries:
        if entry.get("kind") != "step_model":
            entry["max_references"] = MAX_REFERENCES.get(entry["family"], 0)


def windowseat_entries(vae: dict) -> list[dict]:
    """The three sizes of Reflections (step `dereflect`), each with the Qwen VAE of the edit
    bundles and the conditioning file; entries of kind `step_model`, never models to edit with.
    """
    conditioning = localsr_file("conditioning", *WINDOWSEAT_FILES["conditioning"])
    entries = []
    for suffix, quantization, vram in WINDOWSEAT_SIZES:
        model_id = f"windowseat_{suffix}"
        entry = {
            "model_id": model_id,
            "kind": "step_model",
            "task": "dereflect",
            "name": f"WindowSeat · {quantization.split('_', 1)[0]}",
            "family": "windowseat-reflection",
            "quantization": quantization,
            "files": [
                localsr_file("diffusion", *WINDOWSEAT_FILES[quantization]),
                {**vae, "role": "vae"},
                conditioning,
            ],
            "default_steps": 1,
            "cfg_scale": 1.0,
            "author": "Zakarin, Wandel, Obukhov, Dai · HUAWEI Bayer Lab (WindowSeat); Qwen; merged by LocalSR",
            "license_name": "Apache-2.0",
            "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
            "source_url": f"https://huggingface.co/{WINDOWSEAT_SOURCES['lora'][0]}",
            "commercial_use_allowed": True,
            "attribution_required": True,
            "terms_acceptance_required": False,
            "automated_download_allowed": True,
            "min_vram_gb": vram,
        }
        entry.update(step_memory_fields(model_id))
        entries.append(entry)
    return entries


def load_catalog_entries() -> list[dict]:
    raw = json.loads(CATALOG_PATH.read_text(encoding="utf-8"))
    return raw["models"] if isinstance(raw, dict) else raw


def write_catalog(entries: list[dict]) -> None:
    existing = (
        json.loads(CATALOG_PATH.read_text(encoding="utf-8")) if CATALOG_PATH.is_file() else {}
    )
    edit_kinds = existing.get("edit_kinds", []) if isinstance(existing, dict) else []
    payload = {"models": entries, "edit_kinds": edit_kinds}
    CATALOG_PATH.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    FIXTURE_PATH.write_text(fixture_text(memory_cases(entries)), encoding="utf-8")


def live_edit_cases(models: list[dict]) -> list[dict]:
    from localsr.core.edit_memory import EditMemory, plan_edit
    from localsr.core.image_edit import preview_edits

    def case(
        name,
        device,
        host,
        free,
        gpu=0,
        *,
        free_bytes=None,
        target="",
        size=0,
        quick=True,
        pressure="low",
        include_all=False,
    ):
        free_ram = int(free * GIB) if free_bytes is None else free_bytes
        memory = EditMemory(
            host * GIB,
            free_ram,
            gpu_total=gpu * GIB,
            gpu_free=int(min(gpu - 0.5, gpu * 0.90) * GIB) if gpu else 0,
            unified=device == "mps",
            pressure=pressure,
            obtainable_ram=free_ram if device == "mps" else None,
        )
        candidates = [
            {
                "model_id": model["model_id"],
                "max_dimension": size,
                "speed": "lightning"
                if quick and model["family"] == "qwen-image-edit-2511"
                else "full",
            }
            for model in models
            if include_all or not target or model["model_id"] == target
        ]
        results = preview_edits(device, candidates, sampler=lambda _: memory)
        selected = next(
            (
                row
                for row in results
                if row["plan"] and (row["model_id"] == target if target else row["automatic"])
            ),
            None,
        )
        details = [
            row
            for row in results
            if include_all
            or row["model_id"]
            in {
                target,
                (selected or {}).get("model_id"),
                "mage_flow_edit_turbo_q6_k" if not selected and device != "mps" else None,
                "flux2_klein_4b_q4_0"
                if not selected and (device.startswith("cuda") or device in {"mps", "cpu"})
                else None,
            }
        ]
        return {
            "name": name,
            "device": device,
            "preferred": target,
            "results": details,
            "selected": selected["model_id"] if selected else None,
        }

    cases = [
        case(f"GPU {gpu}", "cuda:0", 16, 11.2, gpu)
        for gpu in (2, 3, 4, 6, 8, 10, 11, 12, 16, 20, 22, 24)
    ]
    cases += [case(f"Mac {host}", "mps", host, host * 0.70) for host in (8, 16, 24, 32, 36, 48, 64)]
    cases += [case(f"CPU {host}", "cpu", host, host * 0.70) for host in (8, 16, 32)]
    cases += [
        case(device, device, 16, 11.2) for device in ("dml:0", "xpu:0", "openvino:0", "qnn:0")
    ]
    flux = next(model for model in models if model["model_id"] == "flux2_klein_4b_q4_0")
    ample = EditMemory(8 * GIB, 8 * GIB, gpu_total=4 * GIB, gpu_free=int(3.5 * GIB))
    plan = plan_edit(flux, ample)
    exact = (plan.required_ram + plan.reserve_ram) / GIB
    mac8_boundary = MEASURED_UNIFIED_8GB_NEED[flux["model_id"]] + reserve_for(8 * GIB, unified=True)
    cases.extend(
        [
            case("Mac 8 exact boundary", "mps", 8, 0, free_bytes=mac8_boundary),
            case("Mac 8 one byte short", "mps", 8, 0, free_bytes=mac8_boundary - 1),
            case("PC 8 at 70 percent", "cuda:0", 8, 5.6, 4),
            case("PC 8 one byte short", "cuda:0", 8, exact - 1 / GIB, 4, target=flux["model_id"]),
            case("PC 8 exact reserve", "cuda:0", 8, exact, 4, target=flux["model_id"]),
            case("Mac 16 Qwen Quick", "mps", 16, 11.2, target="qwen_edit_2511_q2_k"),
            case(
                "Mac 36 Qwen Balanced busy",
                "mps",
                36,
                21,
                target="qwen_edit_2511_q4_k_m",
                size=768,
                include_all=True,
            ),
            case("Mac 36 automatic", "mps", 36, 24, target="qwen_edit_2511_q6_k", quick=False),
            case(
                "Mac 36 explicit",
                "mps",
                36,
                24,
                target="qwen_edit_2511_q6_k",
                quick=False,
                size=768,
            ),
            case("Mac 48 step to 768", "mps", 48, 20, target="qwen_edit_2511_q3_k_s", quick=False),
            case("Mac 48 step to 512", "mps", 48, 17, target="qwen_edit_2511_q3_k_s", quick=False),
            case("CPU Qwen refusal", "cpu", 32, 22.4, target="qwen_edit_2511_q6_k"),
            case(
                "CPU pressure", "cpu", 32, 22.4, target="mage_flow_edit_turbo_q6_k", pressure="high"
            ),
            case("CPU readings missing", "cpu", 32, 0, target="mage_flow_edit_turbo_q6_k"),
            case(
                "Kandinsky stream 4 GB", "cuda:0", 16, 11.2, 4, target="kandinsky_5_i2i_lite_int8"
            ),
            case(
                "Kandinsky stream 8 GB", "cuda:0", 16, 11.2, 8, target="kandinsky_5_i2i_lite_int8"
            ),
            case("Kandinsky unified descent", "mps", 48, 18, target="kandinsky_5_i2i_lite_int8"),
        ]
    )
    return cases


def memory_cases(entries: list[dict]) -> dict:
    """What the host and the window recompute from the catalog, worked out by the engine."""
    models = [entry for entry in entries if "kind" not in entry]
    steps = [entry for entry in entries if entry.get("kind") == "step_model"]
    addons = [entry for entry in entries if entry.get("kind") == "speed_addon"]

    def addon_of(model: dict) -> dict | None:
        return next((a for a in addons if a["family"] == model["family"]), None)

    peaks = {}
    for model in models:
        addon = addon_of(model)
        peaks[model["model_id"]] = {
            "unified": unified_peak_bytes(model),
            "quick": unified_peak_bytes(model, addon) if addon else None,
        }
    for step in steps:
        module = step_module(step.get("task", "dereflect"))
        known = step["model_id"] in module.UNIFIED_PEAKS
        peaks[step["model_id"]] = {
            "unified": module.unified_required(step["model_id"]) if known else None,
            "quick": None,
        }

    def fit(total: int, tier: int | None, peak: int | None) -> str:
        if tier is None or peak is None or total < tier * GIB:
            return "too_heavy"
        return "heavy" if peak + reserve_for(total, True) > total * HEAVY_SHARE else "runs"

    fits = []
    for ram in MAC_TIERS:
        total = ram * GIB
        for model in models:
            addon = addon_of(model)
            tier = unified_tier(model, addon)
            for quick in (False, True) if addon else (False,):
                peak = unified_peak_bytes(model, addon if quick else None)
                fits.append(
                    {
                        "model_id": model["model_id"],
                        "ram_gb": ram,
                        "quick": quick,
                        "fit": fit(total, tier, peak),
                    }
                )
        for step in steps:
            module = step_module(step.get("task", "dereflect"))
            known = step["model_id"] in module.UNIFIED_PEAKS
            tier = module.unified_memory_gb(step["model_id"]) if known else None
            peak = module.unified_required(step["model_id"]) if known else None
            fits.append(
                {
                    "model_id": step["model_id"],
                    "ram_gb": ram,
                    "quick": False,
                    "fit": fit(total, tier, peak),
                }
            )

    # A CPU-only bundle beside a dedicated GPU, and a CPU-route bundle on a computer with no GPU
    # that can edit: the engine admits it in system memory (``edit_memory._plan_on_host``: the
    # same estimate as on a Mac, with the host's reserve).
    host_fits = []
    host_needs_gb = {}
    for model in models:
        model = on_device(model, "cpu")
        if not runs_on_cpu(model):
            continue
        required = estimate_edit_memory(model, True, 512)
        gb = -(-required // GIB)
        while gb * GIB - reserve_for(gb * GIB) < required:
            gb += 1
        host_needs_gb[model["model_id"]] = gb
        for ram in HOST_RAM_GB:
            total = ram * GIB
            reserve = reserve_for(total)
            if total - reserve < required:
                label = "too_heavy"
            else:
                label = "heavy" if required + reserve > total * HEAVY_SHARE else "runs"
            host_fits.append({"model_id": model["model_id"], "ram_gb": ram, "fit": label})

    def sized(model_id: str, **sizes: int) -> dict:
        files = [{"role": role, "size_bytes": size} for role, size in sizes.items()]
        bundle = {"files": files}
        return {
            "id": model_id,
            "files": files,
            "peak_unified_bytes": unified_peak_bytes(bundle),
            "min_unified_memory_gb": minimum_unified_memory_gb(bundle),
            "min_vram_gb": minimum_vram_gb(bundle),
        }

    # A user's own files have no catalog entry: the host estimates them itself. The catalog
    # bundles' file sizes, without their model ids, are realistic; the last two reach past
    # the largest tiers.
    custom = []
    for model in models:
        if is_kandinsky_i2i(model):
            continue
        roles: dict[str, int] = {}
        for entry in model["files"]:
            roles[entry["role"]] = roles.get(entry["role"], 0) + entry["size_bytes"]
        custom.append(sized(f"custom_{model['model_id']}", **roles))
    custom.append(sized("custom_huge", diffusion=90 * GIB, text_encoder=9 * GIB, vae=GIB))
    custom.append(sized("custom_diffusion_only", diffusion=3 * GIB))

    reserves = [
        {"total": total, "unified": unified, "reserve": reserve_for(total, unified)}
        for total in (8 * GIB, 16 * GIB, 24 * GIB, 36 * GIB, 64 * GIB, 128 * GIB, 192 * GIB)
        for unified in (True, False)
    ]
    return {
        "mac_tiers": list(MAC_TIERS),
        "gpu_tiers": list(GPU_TIERS),
        "reserves": reserves,
        "peaks": peaks,
        "custom": custom,
        "fits": fits,
        "host_needs_gb": host_needs_gb,
        "host_fits": host_fits,
        "live": live_edit_cases(models),
    }


def fixture_text(cases: dict) -> str:
    """The cases as JSON with one case to a line."""
    lines = []
    for key, value in cases.items():
        if isinstance(value, dict):
            body = ",\n".join(f"    {json.dumps(k)}: {json.dumps(v)}" for k, v in value.items())
            lines.append(f'  "{key}": {{\n{body}\n  }}')
        elif key.endswith("tiers"):
            lines.append(f'  "{key}": {json.dumps(value)}')
        else:
            body = ",\n".join(f"    {json.dumps(item)}" for item in value)
            lines.append(f'  "{key}": [\n{body}\n  ]')
    return "{\n" + ",\n".join(lines) + "\n}\n"


def refresh_memory() -> None:
    """Offline: recompute the memory numbers of the pinned catalog and the parity cases from
    the engine's constants (core/edit_memory.py, core/dereflect.py)."""
    entries = load_catalog_entries()
    apply_memory(entries)
    write_catalog(entries)
    print(f"Memory numbers of {len(entries)} catalog entries and {FIXTURE_PATH.name} refreshed.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--memory",
        action="store_true",
        help="only recompute the memory numbers from the engine's constants (no network)",
    )
    if parser.parse_args().memory:
        refresh_memory()
        return
    metadata = {}
    for repo, revision in REVISIONS.items():
        url = f"https://huggingface.co/api/models/{repo}/revision/{revision}?blobs=true"
        with urllib.request.urlopen(url, timeout=45) as response:
            info = json.load(response)
        if info["sha"] != revision:
            raise ValueError(f"revision mismatch: {repo}")
        metadata[repo] = {f["rfilename"]: f for f in info["siblings"]}

    def file(role, repo, name):
        source = metadata[repo][name]
        lfs = source["lfs"]
        return {
            "role": role,
            "filename": name.rsplit("/", 1)[-1],
            "size_bytes": lfs["size"],
            "sha256": lfs["sha256"],
            "download_url": f"https://huggingface.co/{repo}/resolve/{REVISIONS[repo]}/{name}",
        }

    models = []
    for quant in ("Q2_K", "Q3_K_S", "Q4_K_M", "Q5_K_M", "Q6_K", "Q8_0"):
        encoder = "Q2_K" if quant == "Q2_K" else "Q4_K_M"
        files = [
            file(
                "diffusion",
                "unsloth/Qwen-Image-Edit-2511-GGUF",
                f"qwen-image-edit-2511-{quant}.gguf",
            ),
            file(
                "text_encoder",
                "mradermacher/Qwen2.5-VL-7B-Instruct-GGUF",
                f"Qwen2.5-VL-7B-Instruct.{encoder}.gguf",
            ),
            file(
                "vision",
                "mradermacher/Qwen2.5-VL-7B-Instruct-GGUF",
                "Qwen2.5-VL-7B-Instruct.mmproj-Q8_0.gguf",
            ),
            file(
                "vae", "Comfy-Org/Qwen-Image_ComfyUI", "split_files/vae/qwen_image_vae.safetensors"
            ),
        ]
        models.append(
            {
                "model_id": f"qwen_edit_2511_{quant.lower()}",
                "name": f"Qwen Image Edit 2511 · {quant}",
                "family": "qwen-image-edit-2511",
                "quantization": quant,
                "files": files,
                "default_steps": 40,
                "cfg_scale": 2.5,
                "author": "Qwen",
                "license_name": "Apache-2.0",
                "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
                "source_url": "https://huggingface.co/Qwen/Qwen-Image-Edit-2511",
                "commercial_use_allowed": True,
                "attribution_required": True,
                "terms_acceptance_required": False,
                "automated_download_allowed": True,
            }
        )
    # The Small size sits right after the Q2_K bundle it is an alternative to.
    models.insert(1, qwen_small_entry(models[0]))
    # Qwen Image 2.1 is not offered: its Qwen Research License allows research and
    # evaluation only, which ordinary photo editing in a public app is not.
    # FLUX.2 klein 4B: a distilled 4-step editor with a Qwen3-4B text encoder and
    # the FLUX.2 autoencoder, all published under Apache-2.0. It is the bundle for
    # 16 GB computers, where the Qwen editors do not fit.
    for quant, encoder in (("Q4_0", "Q4_K_M"), ("Q8_0", "Q8_0")):
        files = [
            file("diffusion", "leejet/FLUX.2-klein-4B-GGUF", f"flux-2-klein-4b-{quant}.gguf"),
            file("text_encoder", "unsloth/Qwen3-4B-GGUF", f"Qwen3-4B-{encoder}.gguf"),
            file(
                "vae",
                "Comfy-Org/vae-text-encorder-for-flux-klein-4b",
                "split_files/vae/flux2-vae.safetensors",
            ),
        ]
        entry = {
            "model_id": f"flux2_klein_4b_{quant.lower()}",
            "name": f"FLUX.2 klein 4B · {quant}",
            "family": "flux2-klein-4b",
            "quantization": quant,
            "files": files,
            "default_steps": 4,
            "cfg_scale": 1.0,
            # The editor of a computer with no GPU that can edit: an edit asked for the CPU
            # runs the whole bundle there (edit_memory.on_device).
            "cpu_fallback": True,
            "author": "Black Forest Labs",
            "license_name": "Apache-2.0",
            "license_url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B/blob/main/LICENSE.md",
            "source_url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B",
            "commercial_use_allowed": True,
            "attribution_required": True,
            "terms_acceptance_required": False,
            "automated_download_allowed": True,
        }
        if quant == "Q4_0":
            entry["description"] = "8 GB Mac: 512 px when about 5.5 GB is free."
        models.append(entry)
    # Mage-Flow-Edit-Turbo: 4B, 4-step editor (MIT via Comfy-Org repack and community
    # Q6_K GGUF; Q5_K and lower produce lattice artifacts). Uses Qwen3-VL-4B-Instruct
    # (Apache-2.0) for text and reference image conditioning. Labs since 24 Dec 2026 (the
    # owner's decision): Microsoft calls it research-only and LocalSR runs it without
    # Microsoft's content screen, so it is never a default and its description says so.
    models.append(
        {
            "model_id": "mage_flow_edit_turbo_q6_k",
            "name": "Mage-Flow-Edit-Turbo · Q6_K",
            "family": "mage-flow-edit-turbo",
            "quantization": "Q6_K",
            "support_tier": "labs",
            # Microsoft's README, line 163 (https://github.com/microsoft/Mage).
            "description": (
                "Microsoft says its Mage models are “released for research purposes only and"
                " are not intended for product or service deployment”. LocalSR runs this model"
                " without Microsoft’s own content filter. LocalSR is not endorsed by Microsoft."
            ),
            "files": [
                file(
                    "diffusion",
                    "johnsor/Mage-Flow-Edit-Turbo-GGUF",
                    "mage-flow-edit-turbo-Q6_K.gguf",
                ),
                file(
                    "text_encoder",
                    "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                    "Qwen3VL-4B-Instruct-Q4_K_M.gguf",
                ),
                file(
                    "vision",
                    "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                    "mmproj-Qwen3VL-4B-Instruct-Q8_0.gguf",
                ),
                file(
                    "vae",
                    "Comfy-Org/Mage-Flow",
                    "vae/mage_flow_vae_bf16.safetensors",
                ),
            ],
            "default_steps": 4,
            "cfg_scale": 1.0,
            # Its diffusion transformer gave blank output on Metal and noise on Vulkan (RX
            # 9060 XT); CUDA and ROCm are unverified. edit_memory.runs_on_cpu reads this.
            "cpu_only": True,
            "author": "Microsoft",
            "license_name": "MIT",
            "license_url": "https://github.com/microsoft/Mage/blob/main/LICENSE",
            "source_url": "https://github.com/microsoft/Mage",
            "commercial_use_allowed": False,
            # MIT: the Model Library keeps the copyright and permission notice with it.
            "attribution_required": True,
            "terms_acceptance_required": False,
            "automated_download_allowed": True,
        }
    )
    # FLUX.3 Image Klein (5.6B, 16-step distilled editor): published by Black Forest Labs under
    # FLUX Kommunity License v1.0 (<$5M annual gross revenue cap for commercial outputs,
    # non-commercial weight distribution, mandatory licence notice). Offered behind explicit
    # licence acceptance (`terms_acceptance_required: True`) from Unsloth's ungated GGUF release
    # (which carries LICENSE.md and NOTICE.md), paired with Qwen3-VL-4B-Instruct (Apache-2.0) and
    # the FLUX.2 autoencoder (Apache-2.0); never mirrored on HerRei/localsr-models and never
    # selected automatically as a default.
    for quant, encoder in (("Q4_K_M", "Q4_K_M"), ("Q8_0", "Q8_0")):
        files = [
            file(
                "diffusion",
                "unsloth/flux-3-image-klein-GGUF",
                f"flux-3-image-klein-{quant}.gguf",
            ),
            file(
                "text_encoder",
                "Qwen/Qwen3-VL-4B-Instruct-GGUF",
                f"Qwen3VL-4B-Instruct-{encoder}.gguf",
            ),
            file(
                "vae",
                "Comfy-Org/vae-text-encorder-for-flux-klein-4b",
                "split_files/vae/flux2-vae.safetensors",
            ),
        ]
        models.append(
            {
                "model_id": f"flux3_image_klein_{quant.lower()}",
                "name": f"FLUX.3 Image Klein · {quant}",
                "family": "flux-3-image-klein",
                "quantization": quant,
                "files": files,
                "default_steps": 16,
                "cfg_scale": 1.0,
                "author": "Black Forest Labs (GGUF by Unsloth)",
                "license_name": "FLUX Kommunity License v1.0",
                "license_url": "https://huggingface.co/unsloth/flux-3-image-klein-GGUF/blob/12ef13ce920d53f45fe805093910c899668b9e76/LICENSE.md",
                "source_url": "https://huggingface.co/black-forest-labs/flux-3-image-klein",
                "commercial_use_allowed": False,
                "attribution_required": True,
                "terms_acceptance_required": True,
                "automated_download_allowed": True,
            }
        )
    # Kandinsky 5.0 Image Lite SFT (Labs, two-phase PyTorch/Diffusers worker): 6B DiT
    # quantised in-process to INT8 blocks (the only shipped quantisation; int4 drifted 19-21 dB),
    # Qwen2.5-VL-7B-Instruct shards 1-4 (Apache-2.0; shard 5 is unused lm_head), CLIP ViT-L/14
    # text tower (MIT), and FLUX.1-schnell VAE (Apache-2.0, identical to ImageSR's VAE; never
    # the I2I repo's vae/ whose config names FLUX.1-dev).
    kandinsky_files = [
        {
            **file(
                "diffusion",
                "kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers",
                "transformer/diffusion_pytorch_model.safetensors",
            ),
            "filename": "kandinsky_5_i2i_lite_transformer_bf16.safetensors",
        },
        *[
            {
                **file(
                    f"text_encoder_{idx}",
                    "Qwen/Qwen2.5-VL-7B-Instruct",
                    f"model-0000{idx}-of-00005.safetensors",
                ),
                "filename": f"qwen2_5_vl_7b_model-0000{idx}-of-00005.safetensors",
            }
            for idx in range(1, 5)
        ],
        *[
            {
                "role": role,
                "filename": local_name,
                "size_bytes": size,
                "sha256": sha256,
                "download_url": f"https://huggingface.co/{repo}/resolve/{REVISIONS[repo]}/{remote}",
            }
            for role, repo, remote, local_name, size, sha256 in KANDINSKY_I2I_TOKENIZER_FILES
        ],
        {
            **file("clip_text_encoder", "openai/clip-vit-large-patch14", "model.safetensors"),
            "filename": "clip_vit_large_patch14.safetensors",
        },
        {
            **file(
                "vae",
                "kandinskylab/Kandinsky-ImageSR-2.0",
                "vae/diffusion_pytorch_model.safetensors",
            ),
            "filename": "flux1_schnell_vae.safetensors",
        },
    ]
    models.append(
        {
            "model_id": "kandinsky_5_i2i_lite_int8",
            "name": "Kandinsky 5.0 I2I Lite · INT8",
            "family": "kandinsky-5-i2i-lite",
            "quantization": "INT8",
            "runtime": "kandinsky5_i2i",
            "support_tier": "labs",
            "files": kandinsky_files,
            "default_steps": 28,
            "fast_steps": 20,
            "cfg_scale": 3.5,
            "use_flash_attention": True,
            "author": (
                "Kandinsky Lab; Qwen (Qwen2.5-VL-7B); OpenAI (CLIP ViT-L/14); "
                "Black Forest Labs (FLUX.1-schnell VAE)"
            ),
            "license_name": "MIT AND Apache-2.0",
            "license_url": "https://huggingface.co/kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers",
            "source_url": "https://huggingface.co/kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers",
            "licenses": [
                {
                    "part": "transformer",
                    "license_name": "MIT",
                    "holder": "Kandinsky Lab",
                    "url": "https://huggingface.co/kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers",
                },
                {
                    "part": "text_encoder",
                    "license_name": "Apache-2.0",
                    "holder": "Qwen (Qwen2.5-VL-7B-Instruct)",
                    "url": "https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct",
                },
                {
                    "part": "text_encoder_2",
                    "license_name": "MIT",
                    "holder": "OpenAI (CLIP ViT-L/14)",
                    "url": "https://github.com/openai/CLIP/blob/main/LICENSE",
                },
                {
                    "part": "vae",
                    "license_name": "Apache-2.0",
                    "holder": "Black Forest Labs (FLUX.1-schnell)",
                    "url": "https://huggingface.co/black-forest-labs/FLUX.1-schnell",
                },
            ],
            "commercial_use_allowed": True,
            "attribution_required": True,
            "terms_acceptance_required": False,
            "automated_download_allowed": True,
        }
    )
    # Qwen Image Edit 2511 Lightning: LightX2V's 4-step distilled LoRA for the 2511 editor,
    # Apache-2.0 (model card front matter `license: apache-2.0`; the companion repository
    # ModelTC/Qwen-Image-Lightning carries the Apache-2.0 text). It is a speed add-on of
    # the Qwen bundles, never an edit model of its own: a Lightning edit applies it at run
    # time with its own 4 steps and guidance 1.
    addons = [
        {
            "model_id": "qwen_edit_2511_lightning_4step",
            "kind": "speed_addon",
            "speed": "lightning",
            "name": "Qwen Image Edit 2511 · Lightning 4-step",
            "family": "qwen-image-edit-2511",
            "quantization": "BF16",
            "files": [
                file(
                    "lora",
                    "lightx2v/Qwen-Image-Edit-2511-Lightning",
                    "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors",
                )
            ],
            "default_steps": 4,
            "cfg_scale": 1.0,
            "author": "LightX2V",
            "license_name": "Apache-2.0",
            "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
            "source_url": "https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning",
            "commercial_use_allowed": True,
            "attribution_required": True,
            "terms_acceptance_required": False,
            "automated_download_allowed": True,
        },
        # Expand (Labs prototype, issue #270): fal's outpaint LoRA for FLUX.2 klein 4B, Apache-2.0
        # (model card front matter). The Comfy-converted file is pinned because sd.cpp does not
        # load the main file (its keys start with base_model.model.; Step A, 22 Dec 2026). It is a
        # task add-on, never an edit model: an Expand job applies it at run time.
        {
            "model_id": "flux2_klein_4b_expand",
            "kind": "task_addon",
            "task": "expand",
            "description": "Fills the new area when a photo is expanded (Labs)",
            "name": "FLUX.2 klein 4B \u00b7 Expand",
            "family": "flux2-klein-4b",
            "quantization": "BF16",
            "files": [
                file(
                    "lora",
                    "fal/flux-2-klein-4B-outpaint-lora",
                    "LyNiaZ53Tudg0J6sT8Xbx_pytorch_lora_weights_comfy_converted.safetensors",
                )
            ],
            "default_steps": 4,
            "cfg_scale": 1.0,
            "author": "fal",
            "license_name": "Apache-2.0",
            "license_url": "https://www.apache.org/licenses/LICENSE-2.0",
            "source_url": "https://huggingface.co/fal/flux-2-klein-4B-outpaint-lora",
            "commercial_use_allowed": True,
            "attribution_required": True,
            "terms_acceptance_required": False,
            "automated_download_allowed": True,
        },
    ]
    apply_memory(models + addons)
    vae = next(f for f in models[0]["files"] if f["role"] == "vae")
    step_models = windowseat_entries(vae)
    hosted = (
        (LOCALSR_MODELS_REVISION, WINDOWSEAT_FOLDER, WINDOWSEAT_FILES.values()),
        (QWEN_SMALL_REVISION, QWEN_SMALL_FOLDER, [QWEN_SMALL_FILE]),
    )
    for revision, folder, files in hosted:
        if revision == UNSET_REVISION:
            continue
        # The uploaded files must be the ones the catalog pins.
        url = (
            f"https://huggingface.co/api/models/{LOCALSR_MODELS_REPO}/revision/"
            f"{revision}?blobs=true"
        )
        with urllib.request.urlopen(url, timeout=45) as response:
            info = json.load(response)
        uploaded = {f["rfilename"]: f.get("lfs") or {} for f in info["siblings"]}
        for name, size, sha256 in files:
            lfs = uploaded.get(f"{folder}/{name}")
            if not lfs or (lfs.get("size"), lfs.get("sha256")) != (size, sha256):
                raise ValueError(f"{LOCALSR_MODELS_REPO}: {name} differs from the pinned file")
    apply_reference_limits(models + addons)
    write_catalog(models + addons + step_models)
    print(
        f"Pinned {len(models)} editing bundles, {len(addons)} add-ons and {len(step_models)} "
        "step models; downloaded metadata only."
    )


if __name__ == "__main__":
    main()
