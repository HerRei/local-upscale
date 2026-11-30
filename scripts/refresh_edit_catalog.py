#!/usr/bin/env python3
"""Generate the pinned editing catalog from upstream metadata, never model weights."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from localsr.core.edit_memory import (  # noqa: E402
    GIB,
    MEASURED_UNIFIED_PEAKS,
    activation_memory,
    estimate_edit_memory,
    reserve_for,
    with_addon,
)

# Memory sizes Apple sells and common graphics-card sizes, in GiB.
MAC_TIERS = (16, 24, 32, 36, 48, 64, 96, 128)
GPU_TIERS = (8, 12, 16, 20, 24, 32, 48)


def unified_tier(model: dict, addon: dict | None = None) -> int:
    """Smallest Mac whose idle memory admits the bundle at 512 px.

    Roughly 70% of unified memory is free on an idle Mac, and the transformer
    with its working buffers must stay under 60% of it so Metal never wires
    more than Apple's recommended working set. An estimated bundle keeps a 4 GiB
    reserve; a bundle with a measured peak gets the worker's own Mac reserve, and
    must fit with its speed add-on as well.
    """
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


def gpu_tier(model: dict) -> int:
    """Smallest card that holds the transformer with the usual driver overhead."""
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
    "Qwen/Qwen3-VL-4B-Instruct-GGUF": "1cd86afb9a95c410a6038ab3b40d8b578c892266",
    "Comfy-Org/Mage-Flow": "6ff68fbf3c667325e961d551691b246791d5eec0",
    "lightx2v/Qwen-Image-Edit-2511-Lightning": "107d238d68b8387e32843d0b4a2e24ceb0d3ad86",
}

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


def localsr_file(role: str, name: str, size: int, sha256: str) -> dict:
    return {
        "role": role,
        "filename": name,
        "size_bytes": size,
        "sha256": sha256,
        "download_url": (
            f"https://huggingface.co/{LOCALSR_MODELS_REPO}/resolve/{LOCALSR_MODELS_REVISION}/"
            f"{WINDOWSEAT_FOLDER}/{name}"
        ),
    }


def windowseat_entries(vae: dict) -> list[dict]:
    """The three sizes of Reflections (step `dereflect`), each with the Qwen VAE of the edit
    bundles and the conditioning file; entries of kind `step_model`, never models to edit with.
    """
    from localsr.core.dereflect import UNIFIED_PEAKS, unified_memory_gb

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
        if model_id in UNIFIED_PEAKS:
            entry["min_unified_memory_gb"] = unified_memory_gb(model_id)
        entries.append(entry)
    return entries


def main():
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
                "license_url": "https://huggingface.co/Qwen/Qwen-Image-Edit-2511/blob/main/LICENSE",
                "source_url": "https://huggingface.co/Qwen/Qwen-Image-Edit-2511",
                "commercial_use_allowed": True,
                "attribution_required": True,
                "terms_acceptance_required": False,
                "automated_download_allowed": True,
            }
        )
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
        models.append(
            {
                "model_id": f"flux2_klein_4b_{quant.lower()}",
                "name": f"FLUX.2 klein 4B · {quant}",
                "family": "flux2-klein-4b",
                "quantization": quant,
                "files": files,
                "default_steps": 4,
                "cfg_scale": 1.0,
                "author": "Black Forest Labs",
                "license_name": "Apache-2.0",
                "license_url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B/blob/main/LICENSE.md",
                "source_url": "https://huggingface.co/black-forest-labs/FLUX.2-klein-4B",
                "commercial_use_allowed": True,
                "attribution_required": True,
                "terms_acceptance_required": False,
                "automated_download_allowed": True,
            }
        )
    # Mage-Flow-Edit-Turbo: 4B, 4-step editor (MIT via Comfy-Org repack and community
    # Q6_K GGUF; Q5_K and lower produce lattice artifacts). Uses Qwen3-VL-4B-Instruct
    # (Apache-2.0) for text and reference image conditioning.
    models.append(
        {
            "model_id": "mage_flow_edit_turbo_q6_k",
            "name": "Mage-Flow-Edit-Turbo · Q6_K",
            "family": "mage-flow-edit-turbo",
            "quantization": "Q6_K",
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
            "commercial_use_allowed": True,
            "attribution_required": False,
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
        }
    ]
    for model in models:
        addon = next((a for a in addons if a["family"] == model["family"]), None)
        model["min_unified_memory_gb"] = unified_tier(model, addon)
        model["min_vram_gb"] = gpu_tier(model)
    vae = next(f for f in models[0]["files"] if f["role"] == "vae")
    step_models = windowseat_entries(vae)
    if LOCALSR_MODELS_REVISION != UNSET_REVISION:
        # The uploaded files must be the ones the catalog pins.
        url = (
            f"https://huggingface.co/api/models/{LOCALSR_MODELS_REPO}/revision/"
            f"{LOCALSR_MODELS_REVISION}?blobs=true"
        )
        with urllib.request.urlopen(url, timeout=45) as response:
            info = json.load(response)
        uploaded = {f["rfilename"]: f.get("lfs") or {} for f in info["siblings"]}
        for name, size, sha256 in WINDOWSEAT_FILES.values():
            lfs = uploaded.get(f"{WINDOWSEAT_FOLDER}/{name}")
            if not lfs or (lfs.get("size"), lfs.get("sha256")) != (size, sha256):
                raise ValueError(f"{LOCALSR_MODELS_REPO}: {name} differs from the pinned file")
    path = ROOT / "src/localsr/core/edit_catalog.json"
    path.write_text(json.dumps(models + addons + step_models, indent=2) + "\n", encoding="utf-8")
    print(
        f"Pinned {len(models)} editing bundles, {len(addons)} add-ons and {len(step_models)} "
        "step models; downloaded metadata only."
    )


if __name__ == "__main__":
    main()
