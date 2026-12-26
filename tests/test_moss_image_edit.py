"""MOSS-Image + MOSS-Image-Edit native sd-cli adapter, runtime gating, and memory admission."""

from __future__ import annotations

import io
import json
import subprocess
import threading
from pathlib import Path

import pytest
from PIL import Image

from localsr.core import edit_conditioning_cache, edit_memory, image_edit
from localsr.core.edit_memory import (
    GIB,
    EditAdmissionError,
    EditMemory,
    EditPlan,
    estimate_edit_memory,
    lora_footprint,
    lora_size,
    minimum_unified_memory_gb,
    minimum_vram_gb,
    plan_edit,
    with_addon,
)

# Exact byte sizes from Hugging Face LFS metadata (OpenMOSS-Team, Unsloth, Comfy-Org).
MOSS_SFT_UD_Q4_K_XL_BYTES = 3_419_844_768
MOSS_SFT_Q8_0_BYTES = 5_482_213_536
QWEN35_9B_Q4_K_M_BYTES = 5_680_522_464
QWEN35_9B_Q8_0_BYTES = 9_527_502_048
QWEN35_9B_MMPROJ_BF16_BYTES = 921_705_024
MOSS_TOKENIZER_BYTES = 19_989_325
FLUX2_VAE_BYTES = 336_211_292
MOSS_EDIT_HQ_LORA_BYTES = 495_529_280
MOSS_DMD_SPEED_LORA_BYTES = 1_189_176_800


def _moss_bundle(
    *,
    diffusion_bytes: int = MOSS_SFT_UD_Q4_K_XL_BYTES,
    te_bytes: int = QWEN35_9B_Q4_K_M_BYTES,
    include_vision: bool = True,
    include_edit_lora: bool = True,
    family: str = "moss-image-sft",
) -> dict:
    files = [
        {
            "role": "diffusion",
            "filename": "MOSS-Image-SFT-UD-Q4_K_XL.gguf",
            "size_bytes": diffusion_bytes,
        },
        {
            "role": "text_encoder",
            "filename": "Qwen3.5-9B-Q4_K_M.gguf",
            "size_bytes": te_bytes,
        },
        {
            "role": "tokenizer",
            "filename": "tokenizer.json",
            "size_bytes": MOSS_TOKENIZER_BYTES,
        },
        {
            "role": "vae",
            "filename": "flux2-vae.safetensors",
            "size_bytes": FLUX2_VAE_BYTES,
        },
    ]
    if include_vision:
        files.append(
            {
                "role": "vision",
                "filename": "mmproj-BF16.gguf",
                "size_bytes": QWEN35_9B_MMPROJ_BF16_BYTES,
            }
        )
    if include_edit_lora:
        files.append(
            {
                "role": "edit_lora",
                "filename": "armV5-moss-edit-lora.safetensors",
                "size_bytes": MOSS_EDIT_HQ_LORA_BYTES,
            }
        )
    return {
        "model_id": "moss_image_sft_q4",
        "name": "MOSS-Image SFT - Q4",
        "family": family,
        "quantization": "UD-Q4_K_XL",
        "files": files,
        "default_steps": 50,
        "cfg_scale": 3.0,
        "max_references": 2,
        "terms_acceptance_required": False,
    }


def test_moss_image_unified_memory_accounts_for_9b_text_encoder_and_edit_lora() -> None:
    q4_bundle = _moss_bundle()
    assert lora_size(q4_bundle) == MOSS_EDIT_HQ_LORA_BYTES
    assert lora_footprint(q4_bundle, True) == int(
        MOSS_EDIT_HQ_LORA_BYTES * edit_memory.LORA_UNIFIED_SHARE
    )
    assert lora_footprint(q4_bundle, False) == MOSS_EDIT_HQ_LORA_BYTES

    # With Qwen3.5-9B Q4_K_M (5.29 GiB) + mmproj-BF16 (0.86 GiB) + tokenizer (19.1 MiB) = 6.17 GiB,
    # conditioning outweighs 512 px DiT sampling (3.18 + 0.99 + 0.31 + 1.50 = 5.99 GiB).
    conditioning = QWEN35_9B_Q4_K_M_BYTES + QWEN35_9B_MMPROJ_BF16_BYTES + MOSS_TOKENIZER_BYTES
    expected_q4_peak = int(conditioning * 1.1)
    assert estimate_edit_memory(q4_bundle, True, 512) == expected_q4_peak
    assert minimum_unified_memory_gb(q4_bundle) == 16

    # Refused on an 8 GB Mac; admitted at 512 px on an idle 16 GB Mac with te/vae on CPU.
    with pytest.raises(EditAdmissionError, match="16 GB of memory on this Mac"):
        plan_edit(q4_bundle, EditMemory(8 * GIB, 6 * GIB, unified=True))
    mac16_plan = plan_edit(q4_bundle, EditMemory(16 * GIB, int(11.2 * GIB), unified=True))
    assert (mac16_plan.text_encoder, mac16_plan.vae, mac16_plan.offload) == ("cpu", "cpu", True)
    assert mac16_plan.required_ram == expected_q4_peak

    # Q8_0 DiT + Q8_0 Qwen3.5-9B pushes conditioning above 16 GB Mac idle headroom -> 24 GB Mac.
    q8_bundle = _moss_bundle(
        diffusion_bytes=MOSS_SFT_Q8_0_BYTES,
        te_bytes=QWEN35_9B_Q8_0_BYTES,
    )
    expected_q8_peak = int(
        (QWEN35_9B_Q8_0_BYTES + QWEN35_9B_MMPROJ_BF16_BYTES + MOSS_TOKENIZER_BYTES) * 1.1
    )
    assert estimate_edit_memory(q8_bundle, True, 512) == expected_q8_peak
    assert minimum_unified_memory_gb(q8_bundle) == 24
    with pytest.raises(EditAdmissionError, match="24 GB of memory on this Mac"):
        plan_edit(q8_bundle, EditMemory(16 * GIB, int(11.2 * GIB), unified=True))


def test_moss_image_discrete_vram_tiers_and_component_placement() -> None:
    q4_bundle = _moss_bundle()
    q8_bundle = _moss_bundle(diffusion_bytes=MOSS_SFT_Q8_0_BYTES, te_bytes=QWEN35_9B_Q8_0_BYTES)

    # 3.18 GiB UD-Q4_K_XL + 0.46 GiB edit LoRA = 3.65 GiB (> 87% of 4 GiB) -> 6 GB minimum VRAM.
    # 5.11 GiB Q8_0 + 0.46 GiB edit LoRA = 5.57 GiB (> 87% of 6 GiB) -> 8 GB minimum VRAM.
    assert minimum_vram_gb(q4_bundle) == 6
    assert minimum_vram_gb(q8_bundle) == 8

    with pytest.raises(EditAdmissionError, match="Needs 6 GB GPU"):
        plan_edit(q4_bundle, EditMemory(32 * GIB, 24 * GIB, gpu_total=4 * GIB, gpu_free=4 * GIB))

    # 6 GB GPU (budget 5.4 GiB): DiT + LoRA + VAE + 512 px buffers = 4.96 GiB fits VAE on GPU,
    # while 6.15 GiB Qwen3.5-9B + vision stays on CPU with --offload-to-cpu.
    plan_6gb = plan_edit(
        q4_bundle, EditMemory(32 * GIB, 24 * GIB, gpu_total=6 * GIB, gpu_free=6 * GIB), 512
    )
    assert (plan_6gb.text_encoder, plan_6gb.vae, plan_6gb.offload) == ("cpu", "gpu", True)

    # 12 GB GPU (budget 10.8 GiB): summed DiT + LoRA + VAE + 9B TE + buffers = 11.11 GiB > 10.8 GiB,
    # so automatic placement keeps the 9B text encoder on CPU rather than forcing reloads.
    plan_12gb = plan_edit(
        q4_bundle, EditMemory(32 * GIB, 24 * GIB, gpu_total=12 * GIB, gpu_free=12 * GIB), 512
    )
    assert (plan_12gb.text_encoder, plan_12gb.vae, plan_12gb.offload) == ("cpu", "gpu", True)

    # 16 GB GPU (budget 14.4 GiB): DiT + LoRA + VAE + 9B TE + buffers all fit on GPU (offload=False),
    # dropping host RAM requirement to 1.1 GiB + 4 GiB reserve (admissible on an 8 GB RAM PC).
    plan_16gb = plan_edit(
        q4_bundle, EditMemory(8 * GIB, 6 * GIB, gpu_total=16 * GIB, gpu_free=16 * GIB), 512
    )
    assert (plan_16gb.text_encoder, plan_16gb.vae, plan_16gb.offload) == ("gpu", "gpu", False)
    assert plan_16gb.required_ram == int(1.0 * GIB * 1.1)


def test_moss_image_stacked_edit_and_speed_loras_sum_footprints() -> None:
    q4_bundle = _moss_bundle()
    speed = {
        "files": [
            {
                "role": "lora",
                "filename": "moss-dmd-8step.safetensors",
                "size_bytes": MOSS_DMD_SPEED_LORA_BYTES,
            }
        ]
    }
    stacked = with_addon(q4_bundle, speed)
    expected_lora_bytes = MOSS_EDIT_HQ_LORA_BYTES + MOSS_DMD_SPEED_LORA_BYTES
    assert lora_size(stacked) == expected_lora_bytes
    assert lora_footprint(stacked, False) == expected_lora_bytes
    assert lora_footprint(stacked, True) == int(
        expected_lora_bytes * edit_memory.LORA_UNIFIED_SHARE
    )


def test_build_edit_command_emits_moss_image_flags_tokenizer_and_lora(monkeypatch) -> None:
    monkeypatch.delenv("LOCALSR_EDIT_VAE_TILE_OVERLAP", raising=False)
    bundle = _moss_bundle()
    files = {entry["role"]: Path("/models/moss") / entry["filename"] for entry in bundle["files"]}
    plan = EditPlan(7 * GIB, 2 * GIB, 6 * GIB, 512, 12 * GIB, text_encoder="cpu", vae="gpu")

    cmd = image_edit.build_edit_command(
        "/runtime/sd-cli",
        bundle,
        files,
        "/work/ref.png",
        "/work/out.png",
        "Change 'flux.cpp' to 'moss.cpp' <lora:untrusted:99>",
        plan,
        "cuda:0",
        bundle["default_steps"],
        42,
        (512, 384),
        backend="VULKAN",
        gpu_override="Vulkan0",
        extra_references=("/work/ref2.png",),
    )

    assert cmd[cmd.index("--diffusion-model") + 1] == str(files["diffusion"])
    assert cmd[cmd.index("--llm") + 1] == str(files["text_encoder"])
    assert cmd[cmd.index("--tokenizer") + 1] == str(files["tokenizer"])
    assert cmd[cmd.index("--llm_vision") + 1] == str(files["vision"])
    assert cmd[cmd.index("--vae") + 1] == str(files["vae"])
    assert cmd[cmd.index("-p") + 1] == (
        "Change 'flux.cpp' to 'moss.cpp'  <lora:armV5-moss-edit-lora.safetensors:1>"
    )
    assert cmd[cmd.index("--steps") + 1] == "50"
    assert cmd[cmd.index("--cfg-scale") + 1] == "3"
    assert cmd[cmd.index("--sampling-method") + 1] == "euler"
    assert cmd[cmd.index("--flow-shift") + 1] == "5"
    assert cmd[cmd.index("--lora-model-dir") + 1] == str(Path("/models/moss"))
    assert cmd[cmd.index("--lora-apply-mode") + 1] == "auto"
    assert cmd[cmd.index("--backend") + 1] == "diffusion=Vulkan0,te=cpu,vae=Vulkan0"
    assert "--model-args" not in cmd
    ref_indices = [i for i, token in enumerate(cmd) if token == "-r"]
    assert [cmd[i + 1] for i in ref_indices] == ["/work/ref.png", "/work/ref2.png"]


def test_build_edit_command_validates_moss_tokenizer_and_lora_edges() -> None:
    bundle = _moss_bundle(include_vision=False, include_edit_lora=False)
    files = {entry["role"]: Path("/models/moss") / entry["filename"] for entry in bundle["files"]}
    plan = EditPlan(7 * GIB, 2 * GIB, 6 * GIB, 512, 12 * GIB)

    without_tokenizer = {k: v for k, v in files.items() if k != "tokenizer"}
    with pytest.raises(ValueError, match="tokenizer.json"):
        image_edit.build_edit_command(
            "/runtime/sd-cli",
            bundle,
            without_tokenizer,
            "ref.png",
            "out.png",
            "Relight",
            plan,
            "mps",
            50,
            42,
            (512, 512),
        )

    bad_lora_files = {**files, "edit_lora": Path("/models/moss/bad>name.safetensors")}
    with pytest.raises(ValueError, match="LoRA filename"):
        image_edit.build_edit_command(
            "/runtime/sd-cli",
            bundle,
            bad_lora_files,
            "ref.png",
            "out.png",
            "Relight",
            plan,
            "mps",
            50,
            42,
            (512, 512),
        )

    split_dir_files = {
        **files,
        "edit_lora": Path("/dir_a/edit.safetensors"),
        "lora": Path("/dir_b/speed.safetensors"),
    }
    with pytest.raises(ValueError, match="share one directory"):
        image_edit.build_edit_command(
            "/runtime/sd-cli",
            bundle,
            split_dir_files,
            "ref.png",
            "out.png",
            "Relight",
            plan,
            "mps",
            50,
            42,
            (512, 512),
        )


def test_runtime_tokenizer_and_lora_gating_for_moss_image(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(image_edit, "_CHECKED_RUNTIMES", set())
    monkeypatch.setattr(image_edit, "_LORA_RUNTIMES", set())
    monkeypatch.setattr(image_edit, "_TOKENIZER_RUNTIMES", set())
    runtime = tmp_path / "sd-cli"
    runtime.write_bytes(b"v1")

    help_text = [" ".join((*image_edit.REQUIRED_FLAGS, *image_edit.LORA_FLAGS))]
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda path, option: subprocess.CompletedProcess([str(path), option], 0, help_text[0], ""),
    )
    checked = image_edit.check_runtime(str(runtime))
    with pytest.raises(ValueError, match="external tokenizer"):
        image_edit.require_tokenizer_support(checked)

    # Custom moss-image preview is refused with reason="runtime" when --tokenizer is absent.
    weights = {}
    for role, name in (
        ("diffusion", "moss.gguf"),
        ("text_encoder", "qwen35.gguf"),
        ("tokenizer", "tokenizer.json"),
        ("vae", "flux2-vae.safetensors"),
    ):
        p = tmp_path / name
        p.write_bytes(b"weights")
        weights[role] = str(p)

    candidate = {"model_id": "__custom__", "family": "moss-image", "custom_files": weights}
    memory = EditMemory(32 * GIB, 24 * GIB, unified=True)
    refused = image_edit.preview_edits(
        "mps", [candidate], sampler=lambda _: memory, runtime_path=str(runtime)
    )
    assert refused[0]["plan"] is None
    assert refused[0]["reason"] == "runtime"

    # Once --tokenizer is advertised in --help, check_runtime and preview_edits admit it.
    runtime.write_bytes(b"v2-with-tokenizer")
    help_text[0] += " --tokenizer"
    checked = image_edit.check_runtime(str(runtime))
    image_edit.require_tokenizer_support(checked)
    admitted = image_edit.preview_edits(
        "mps", [candidate], sampler=lambda _: memory, runtime_path=str(runtime)
    )
    assert admitted[0]["plan"] is not None
    assert admitted[0]["reason"] == ""


def test_custom_moss_image_validation_and_job_lifecycle(tmp_path, monkeypatch) -> None:
    diff = tmp_path / "secret-moss-sft.gguf"
    te = tmp_path / "secret-qwen35-9b.gguf"
    tok = tmp_path / "secret-tokenizer.json"
    vis = tmp_path / "secret-mmproj.gguf"
    vae = tmp_path / "secret-flux2-vae.safetensors"
    lora = tmp_path / "secret-moss-edit-lora.safetensors"
    for path in (diff, te, tok, vis, vae, lora):
        path.write_bytes(b"weights")

    # Missing required tokenizer is rejected.
    with pytest.raises(ValueError, match="required editing model files"):
        image_edit.validate_request(
            {
                "model_id": "__custom__",
                "family": "moss-image",
                "custom_files": {
                    "diffusion": str(diff),
                    "text_encoder": str(te),
                    "vae": str(vae),
                },
                "prompt": "Warm sunset light.",
            }
        )

    # Conditioning cache must stay off for MOSS-Image (CFG 3.0 + SLG layer 22 + vision).
    validated = image_edit.validate_request(
        {
            "model_id": "__custom__",
            "family": "moss-image",
            "custom_files": {
                "diffusion": str(diff),
                "text_encoder": str(te),
                "tokenizer": str(tok),
                "vae": str(vae),
            },
            "prompt": "Warm sunset light.",
        }
    )
    assert validated["default_steps"] == 50
    assert validated["cfg_scale"] == 3.0
    assert not edit_conditioning_cache.can_use_conditioning_cache(
        tmp_path / "sd-cli",
        validated,
        {"diffusion": diff, "text_encoder": te, "tokenizer": tok, "vae": vae},
        1.0,
        runtime_supports_cond_file=True,
    )

    # Full run_edit_job with optional vision + edit_lora passes all flags and hides filenames.
    runtime = tmp_path / "sd-cli"
    runtime.write_bytes(b"sd-cli")
    monkeypatch.setattr(image_edit, "_CHECKED_RUNTIMES", set())
    monkeypatch.setattr(image_edit, "_LORA_RUNTIMES", set())
    monkeypatch.setattr(image_edit, "_TOKENIZER_RUNTIMES", set())
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda path, option: subprocess.CompletedProcess(
            [str(path), option],
            0,
            " ".join((*image_edit.REQUIRED_FLAGS, *image_edit.LORA_FLAGS, "--tokenizer")),
            "",
        ),
    )

    source = tmp_path / "source.png"
    output = tmp_path / "output.png"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    Image.new("RGB", (128, 96), "white").save(source)

    captured: list[list[str]] = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            captured.append(native)
            Image.new("RGB", (128, 96), "green").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    messages = []
    memory = EditMemory(32 * GIB, 24 * GIB, unified=True)
    image_edit.run_edit_job(
        {
            "job_id": "moss-custom-job",
            "model_id": "__custom__",
            "family": "moss-image",
            "custom_files": {
                "diffusion": str(diff),
                "text_encoder": str(te),
                "tokenizer": str(tok),
                "vision": str(vis),
                "vae": str(vae),
                "edit_lora": str(lora),
            },
            "prompt": "Replace the mug with a teapot.",
            "device": "mps",
            "runtime_path": str(runtime),
            "bundle_dir": "",
            "image_path": str(source),
            "output_path": str(output),
            "scratch_directory": str(scratch),
        },
        threading.Event(),
        messages.append,
        sampler=lambda _: memory,
    )

    assert output.is_file()
    native = captured[0]
    assert native[native.index("--diffusion-model") + 1] == str(diff)
    assert native[native.index("--llm") + 1] == str(te)
    assert native[native.index("--tokenizer") + 1] == str(tok)
    assert native[native.index("--llm_vision") + 1] == str(vis)
    assert native[native.index("--vae") + 1] == str(vae)
    assert native[native.index("--lora-model-dir") + 1] == str(lora.parent)
    assert native[native.index("--lora-apply-mode") + 1] == "auto"
    assert native[native.index("-p") + 1] == f"Replace the mug with a teapot. <lora:{lora.name}:1>"
    assert native[native.index("--cfg-scale") + 1] == "3"
    assert native[native.index("--steps") + 1] == "50"
    assert native[native.index("--flow-shift") + 1] == "5"
    serialized = json.dumps([json.loads(m.to_json()) for m in messages])
    assert "secret-" not in serialized
