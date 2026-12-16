"""Tests for Kandinsky 5.0 I2I Lite prompt-editing integration (lane 43-ki2i)."""

from __future__ import annotations

import json
import struct
import threading
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core import image_edit
from localsr.core.edit_memory import GIB, EditMemory, plan_edit

ROOT = Path(__file__).resolve().parents[1]
CATALOG_PATH = ROOT / "src" / "localsr" / "core" / "edit_catalog.json"
NOTICES_PATH = ROOT / "THIRD_PARTY_NOTICES.md"
LICENSES_DOC_PATH = ROOT / "docs" / "model-licenses.md"
BENCH_SCRIPT_PATH = ROOT / "scripts" / "bench_kandinsky_i2i.py"


def _kandinsky_entry() -> dict:
    matches = [m for m in image_edit.edit_catalog() if m["model_id"] == "kandinsky_5_i2i_lite_int8"]
    assert len(matches) == 1, "kandinsky_5_i2i_lite_int8 must be in edit_catalog.json"
    return matches[0]


# ---------------------------------------------------------------------------
# 1. Catalog entries and licences
# ---------------------------------------------------------------------------


def test_catalog_has_kandinsky_int8_only_labs_with_28_default_and_20_fast_steps():
    catalog = image_edit.edit_catalog()
    kandinsky_entries = [m for m in catalog if m["family"] == "kandinsky-5-i2i-lite"]
    # Coordinator decision: DiT int8 is the default and the only shipped DiT quantisation;
    # int4 measured 19-21 dB vs bf16 and must not be offered.
    assert [m["model_id"] for m in kandinsky_entries] == ["kandinsky_5_i2i_lite_int8"]
    entry = kandinsky_entries[0]
    assert entry["quantization"] == "INT8"
    assert entry["support_tier"] == "labs"
    assert entry["runtime"] == "kandinsky5_i2i"
    assert entry["default_steps"] == 28
    assert entry["fast_steps"] == 20
    assert entry["cfg_scale"] == pytest.approx(3.5)
    # Coordinator decision (43b): flash attention default on ROCm AOTriton GPUs, switchable via flag.
    assert entry["use_flash_attention"] is True
    assert entry["max_references"] == 0
    assert entry["automated_download_allowed"] is True
    assert entry["commercial_use_allowed"] is True
    assert entry["terms_acceptance_required"] is False
    assert entry["attribution_required"] is True


def test_catalog_pins_all_kandinsky_components_with_permissive_licences_and_schnell_vae():
    entry = _kandinsky_entry()
    by_role = {f["role"]: f for f in entry["files"]}
    # Unique roles so verify_bundle maps every file unambiguously.
    assert len(by_role) == len(entry["files"])
    expected_roles = {
        "diffusion",
        "text_encoder_1",
        "text_encoder_2",
        "text_encoder_3",
        "text_encoder_4",
        "qwen_vocab",
        "qwen_merges",
        "clip_text_encoder",
        "clip_vocab",
        "clip_merges",
        "vae",
    }
    assert set(by_role) == expected_roles
    for file in entry["files"]:
        assert file["size_bytes"] > 0
        assert len(file["sha256"]) == 64
        assert file["download_url"].startswith("https://huggingface.co/")
        assert "/resolve/main/" not in file["download_url"]
    # Must NOT download the I2I repo's vae/ (whose config names FLUX.1-dev); must pin the
    # Apache-2.0 FLUX.1-schnell VAE already shipped with ImageSR.
    vae = by_role["vae"]
    assert vae["filename"] == "flux1_schnell_vae.safetensors"
    assert vae["size_bytes"] == 167_666_902
    assert vae["sha256"] == "f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3"
    assert "Kandinsky-5.0-I2I-Lite-sft-Diffusers" not in vae["download_url"]
    # Unused shard 5 (lm_head.weight, 1.09 GB) must not be downloaded.
    assert not any("00005-of-00005" in f["download_url"] for f in entry["files"])

    # Every component licence is recorded with holder and URL.
    licenses = {item["part"]: item for item in entry["licenses"]}
    assert set(licenses) == {"transformer", "text_encoder", "text_encoder_2", "vae"}
    assert licenses["transformer"]["license_name"] == "MIT"
    assert licenses["text_encoder"]["license_name"] == "Apache-2.0"
    assert licenses["text_encoder_2"]["license_name"] == "MIT"
    assert licenses["vae"]["license_name"] == "Apache-2.0"
    for item in licenses.values():
        assert item["holder"].strip()
        assert item["url"].startswith("https://")


def test_notices_and_model_licenses_document_every_kandinsky_i2i_component():
    notices = NOTICES_PATH.read_text(encoding="utf-8")
    doc = LICENSES_DOC_PATH.read_text(encoding="utf-8")
    for needle in (
        "Kandinsky 5.0 I2I Lite",
        "Kandinsky-5.0-I2I-Lite-sft-Diffusers",
        "Qwen2.5-VL-7B-Instruct",
        "clip-vit-large-patch14",
        "FLUX.1-schnell",
    ):
        assert needle in notices, f"THIRD_PARTY_NOTICES.md missing {needle}"
        assert needle in doc, f"docs/model-licenses.md missing {needle}"
    assert "e473205cc4b002a7daa5e43720966b0b0297ca05" in doc
    assert "cc594898137f460bfe9f0759e9844b3ce807cfb5" in doc
    assert "32bd64288804d66eefd0ccbe215aa642df71cc41" in doc
    assert "f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3" in doc


# ---------------------------------------------------------------------------
# 2. Memory plan selection, 16 GB Mac refusal, and 16 GB discrete GPU admission
# ---------------------------------------------------------------------------


def test_kandinsky_refused_on_16gb_mac_with_measured_reason_and_admitted_on_24gb():
    entry = _kandinsky_entry()
    assert entry["min_unified_memory_gb"] >= 24
    mac_16 = EditMemory(
        16 * GIB, int(16 * 0.70 * GIB), unified=True, obtainable_ram=int(16 * 0.70 * GIB)
    )
    with pytest.raises(MemoryError, match=r"(?i)24 GB|16 GB|smaller") as exc:
        plan_edit(entry, mac_16, 512)
    assert "smaller" in str(exc.value).lower()

    tier = entry["min_unified_memory_gb"]
    mac_ok = EditMemory(
        tier * GIB, int(tier * 0.70 * GIB), unified=True, obtainable_ram=int(tier * 0.70 * GIB)
    )
    plan = plan_edit(entry, mac_ok, 512)
    assert plan.max_dimension == 512
    assert plan.vae_tiling is True
    assert plan.stream_text_encoder is True
    assert plan.use_flash_attention is False


def test_kandinsky_admits_resident_on_16gb_and_streams_on_12gb():
    entry = _kandinsky_entry()
    assert entry["min_vram_gb"] == 16
    # 16 GB discrete GPU with 16 GB host RAM (pread streaming keeps host RAM <= 3.3 GB).
    gpu_16 = EditMemory(
        16 * GIB,
        12 * GIB,
        gpu_total=16 * GIB - 64 * 1024**2,
        gpu_free=15 * GIB,
    )
    plan = plan_edit(entry, gpu_16, 1024)
    assert plan.max_dimension == 1024
    assert plan.text_encoder == "gpu"
    assert plan.vae == "gpu"
    assert plan.offload is False
    assert plan.use_flash_attention is True
    assert plan.vae_tiling is False
    assert plan.required_ram <= 4 * GIB

    # Backend admission uses measured free VRAM. The catalog still advertises the 16 GB tier.
    gpu_12 = EditMemory(32 * GIB, 28 * GIB, gpu_total=12 * GIB, gpu_free=11 * GIB)
    assert plan_edit(entry, gpu_12, 1024).kandinsky_memory_plan == "stream_banded"

    # Single catalog flag toggles flash attention off in the plan.
    math_entry = {**entry, "use_flash_attention": False}
    math_plan = plan_edit(math_entry, gpu_16, 1024)
    assert math_plan.use_flash_attention is False


# ---------------------------------------------------------------------------
# 3. Child process command and guarded invocation
# ---------------------------------------------------------------------------


def test_kandinsky_edit_job_invokes_disposable_child_under_edit_guard_without_sd_cli(
    monkeypatch, tmp_path
):
    entry = _kandinsky_entry()
    src = tmp_path / "photo.png"
    out = tmp_path / "out.png"
    Image.new("RGB", (64, 64), (120, 80, 40)).save(src)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    fake_files = {}
    for file in entry["files"]:
        path = bundle_dir / file["filename"]
        path.write_bytes(b"stub")
        fake_files[file["role"]] = path

    monkeypatch.setattr(
        image_edit, "check_runtime", lambda _p: pytest.fail("sd-cli check_runtime must not run")
    )
    monkeypatch.setattr(image_edit, "verify_bundle", lambda *_a, **_kw: fake_files)

    captured: dict = {}

    def fake_run_guarded(command, plan, memory, work, cancel, *, on_line, on_wait, **kwargs):
        captured["command"] = list(command)
        captured["plan"] = plan
        spec_path = Path(command[-1])
        captured["spec"] = json.loads(spec_path.read_text(encoding="utf-8"))
        on_line("loading tensors completed")
        on_line("get_learned_condition completed")
        on_line("encode_first_stage completed")
        on_line("sampling started:")
        on_line("| 20/20 - 1.00s/it")
        on_line("sampling completed")
        on_line("decode_first_stage completed")
        Image.new("RGB", (64, 64), (10, 20, 30)).save(captured["spec"]["output_path"])

    monkeypatch.setattr(image_edit, "run_guarded", fake_run_guarded)

    gpu_16 = EditMemory(32 * GIB, 24 * GIB, gpu_total=16 * GIB, gpu_free=15 * GIB)
    messages = []
    image_edit.run_edit_job(
        {
            "job_id": "ki2i-test",
            "image_path": str(src),
            "output_path": str(out),
            "model_id": "kandinsky_5_i2i_lite_int8",
            "bundle_dir": str(bundle_dir),
            "runtime_path": "kandinsky5_i2i",
            "prompt": "Make it snowy.",
            "device": "cuda:0",
            "max_dimension": 512,
            "steps": 20,
            "seed": 1137,
        },
        threading.Event(),
        messages.append,
        sampler=lambda _dev: gpu_16,
    )
    assert out.is_file()
    assert "--kandinsky-i2i" in captured["command"]
    spec = captured["spec"]
    assert spec["steps"] == 20
    assert spec["cfg_scale"] == pytest.approx(3.5)
    assert spec["seed"] == 1137
    assert spec["use_flash_attention"] is True
    assert spec["vae_tiling"] is False
    assert spec["memory_plan"] == "auto"
    assert spec["device"] == "cuda:0"


# ---------------------------------------------------------------------------
# 4. Pread streaming loader, Q8 quantisation, ROCm attention, and tiny E2E
# ---------------------------------------------------------------------------


def _write_safetensors(path: Path, tensors: dict[str, torch.Tensor]) -> None:
    dtype_map = {
        torch.float32: "F32",
        torch.float16: "F16",
        torch.bfloat16: "BF16",
        torch.int8: "I8",
        torch.uint8: "U8",
    }
    header = {}
    chunks = []
    offset = 0
    for name, tensor in tensors.items():
        t = tensor.detach().cpu().contiguous()
        if t.dtype == torch.bfloat16:
            raw = t.view(torch.uint16).numpy().tobytes()
        else:
            raw = t.numpy().tobytes()
        header[name] = {
            "dtype": dtype_map[t.dtype],
            "shape": list(t.shape),
            "data_offsets": [offset, offset + len(raw)],
        }
        chunks.append(raw)
        offset += len(raw)
    header_bytes = json.dumps(header).encode("utf-8")
    with path.open("wb") as handle:
        handle.write(struct.pack("<Q", len(header_bytes)))
        handle.write(header_bytes)
        for chunk in chunks:
            handle.write(chunk)


def test_pread_loader_matches_safe_open_and_q8_quantisation_is_accurate(tmp_path):
    from safetensors import safe_open

    from localsr.image_models.kandinsky_i2i.pread_loader import (
        PreadSafetensorsReader,
        quantize_linear_q8,
        should_quantize_dit_linear,
    )

    torch.manual_seed(0)
    tensors = {
        "a": torch.randn(64, 64, dtype=torch.bfloat16),
        "b": torch.randn(32, 128, dtype=torch.float32),
        "c": torch.randn(16, dtype=torch.float16),
    }
    sf = tmp_path / "weights.safetensors"
    _write_safetensors(sf, tensors)

    with (
        PreadSafetensorsReader(sf) as reader,
        safe_open(str(sf), framework="pt", device="cpu") as ref,
    ):
        assert set(reader.keys()) == set(ref.keys())
        for name in reader.keys():
            got = reader.get_tensor(name)
            want = ref.get_tensor(name)
            assert got.dtype == want.dtype and got.shape == want.shape
            assert torch.equal(got, want)

    # Row-chunked Q8 quantisation accuracy check (per-weight error and relative output error).
    weight = torch.randn(96, 128, dtype=torch.float32)
    layer = quantize_linear_q8(
        weight, device=torch.device("cpu"), compute_dtype=torch.float32, chunk_rows=32
    )
    weight_err = (layer.dequantize() - weight).abs().max().item()
    assert weight_err < 0.025
    x = torch.randn(4, 128, dtype=torch.float32)
    ref_out = torch.nn.functional.linear(x, weight)
    rel_rmse = (layer(x) - ref_out).pow(2).mean().sqrt().item() / ref_out.pow(
        2
    ).mean().sqrt().item()
    assert rel_rmse < 0.01

    # DiT quantisation scope: block attention/FF Linears quantised; modulations, embeddings,
    # and final out_layer stay unquantised.
    assert should_quantize_dit_linear("visual_transformer_blocks.0.self_attention.to_query.weight")
    assert should_quantize_dit_linear("visual_transformer_blocks.0.self_attention.out_layer.weight")
    assert should_quantize_dit_linear("visual_transformer_blocks.0.feed_forward.in_layer.weight")
    assert should_quantize_dit_linear("text_transformer_blocks.0.self_attention.to_key.weight")
    assert not should_quantize_dit_linear(
        "visual_transformer_blocks.0.visual_modulation.out_layer.weight"
    )
    assert not should_quantize_dit_linear(
        "text_transformer_blocks.0.text_modulation.out_layer.weight"
    )
    assert not should_quantize_dit_linear("time_embeddings.in_layer.weight")
    assert not should_quantize_dit_linear("out_layer.out_layer.weight")
    assert not should_quantize_dit_linear("out_layer.modulation.out_layer.weight")
    assert not should_quantize_dit_linear("visual_embeddings.in_layer.weight")


def test_rocm_attention_defaults_to_math_and_excludes_gfx906():
    from localsr.image_models.kandinsky_i2i.engine import rocm_arch_supports_aotriton

    assert rocm_arch_supports_aotriton("gfx1200") is True
    assert rocm_arch_supports_aotriton("gfx1100:sramecc+:xnack-") is True
    assert rocm_arch_supports_aotriton("gfx906") is False
    assert rocm_arch_supports_aotriton("gfx906:sramecc+:xnack-") is False
    assert rocm_arch_supports_aotriton("") is False


def test_end_to_end_two_phase_edit_with_tiny_random_weights(tmp_path, monkeypatch):
    """End-to-end two-phase edit (text encoders -> free -> int8 DiT + VAE + empty_cache -> PNG)."""
    from diffusers.models import AutoencoderKL
    from diffusers.models.transformers import Kandinsky5Transformer3DModel

    from localsr.image_models.kandinsky_i2i.engine import run_two_phase_edit
    from localsr.image_models.kandinsky_i2i.text_encoders import (
        CLIPTextConfig,
        CLIPTextEncoder,
        Qwen2_5_VLConfig,
        Qwen2_5_VLTextEncoder,
        _QwenVisionTower,
    )

    torch.manual_seed(42)
    vision_calls = []
    vision_forward = _QwenVisionTower.forward

    def count_vision(self, pixels, grid):
        vision_calls.append(pixels.shape)
        return vision_forward(self, pixels, grid)

    monkeypatch.setattr(_QwenVisionTower, "forward", count_vision)

    # 1. Tiny vocab / merges files for both tokenizers.
    qwen_vocab = {
        "<|endoftext|>": 0,
        "<|im_start|>": 1,
        "<|im_end|>": 2,
        "<|vision_start|>": 3,
        "<|vision_end|>": 4,
        "<|image_pad|>": 5,
    }
    for idx, ch in enumerate(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,:\n()", start=6
    ):
        qwen_vocab[ch] = idx
    # Add byte-level fallback characters for bytes 0..255
    from localsr.image_models.kandinsky_i2i.text_encoders import bytes_to_unicode

    b2u = bytes_to_unicode()
    next_id = max(qwen_vocab.values()) + 1
    for sym in b2u.values():
        if sym not in qwen_vocab:
            qwen_vocab[sym] = next_id
            next_id += 1
    qwen_vocab_path = tmp_path / "qwen_vocab.json"
    qwen_merges_path = tmp_path / "qwen_merges.txt"
    qwen_vocab_path.write_text(json.dumps(qwen_vocab), encoding="utf-8")
    qwen_merges_path.write_text("#version: 0.2\n", encoding="utf-8")

    clip_vocab = {"<|startoftext|>": 0, "<|endoftext|>": 1}
    cid = 2
    for sym in b2u.values():
        for suffix in ("", "</w>"):
            tok = sym + suffix
            if tok not in clip_vocab:
                clip_vocab[tok] = cid
                cid += 1
    clip_vocab_path = tmp_path / "clip_vocab.json"
    clip_merges_path = tmp_path / "clip_merges.txt"
    clip_vocab_path.write_text(json.dumps(clip_vocab), encoding="utf-8")
    clip_merges_path.write_text("#version: 0.2\n", encoding="utf-8")

    # 2. Tiny Qwen2.5-VL checkpoint (saved with upstream keys: visual.* and model.*).
    qwen_cfg = Qwen2_5_VLConfig(
        vocab_size=len(qwen_vocab),
        hidden_size=64,
        intermediate_size=128,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        vision_depth=2,
        vision_hidden_size=32,
        vision_intermediate_size=64,
        vision_num_heads=4,
        vision_out_hidden_size=64,
        vision_patch_size=14,
        vision_spatial_merge_size=2,
        vision_window_size=28,
        vision_fullatt_block_indexes=(1,),
        image_token_id=qwen_vocab["<|image_pad|>"],
        vision_start_token_id=qwen_vocab["<|vision_start|>"],
        vision_end_token_id=qwen_vocab["<|vision_end|>"],
        eos_token_id=qwen_vocab["<|im_end|>"],
        pad_token_id=qwen_vocab["<|endoftext|>"],
        prompt_template_encode_start_idx=2,
    )
    qwen_model = Qwen2_5_VLTextEncoder(qwen_cfg)
    qwen_sf = tmp_path / "qwen_00001.safetensors"
    _write_safetensors(
        qwen_sf, {k: v.to(torch.float32) for k, v in qwen_model.state_dict().items()}
    )
    del qwen_model

    # 3. Tiny CLIP checkpoint (saved with upstream text_model.* prefix + dummy vision key skipped).
    clip_cfg = CLIPTextConfig(
        vocab_size=len(clip_vocab),
        hidden_size=32,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        max_position_embeddings=77,
        bos_token_id=0,
        eos_token_id=1,
        pad_token_id=1,
    )
    clip_model = CLIPTextEncoder(clip_cfg)
    clip_sd = {f"text_model.{k}": v.to(torch.float32) for k, v in clip_model.state_dict().items()}
    clip_sd["vision_model.unused"] = torch.zeros(4, 4, dtype=torch.float32)
    clip_sf = tmp_path / "clip.safetensors"
    _write_safetensors(clip_sf, clip_sd)
    del clip_model

    # 4. Tiny Kandinsky5Transformer3DModel (dimensions divisible by 32 for Q8 blocks).
    dit_cfg = {
        "in_visual_dim": 4,
        "out_visual_dim": 4,
        "in_text_dim": 64,
        "in_text_dim2": 32,
        "time_dim": 32,
        "patch_size": [1, 2, 2],
        "model_dim": 64,
        "ff_dim": 128,
        "num_text_blocks": 1,
        "num_visual_blocks": 2,
        "axes_dims": [8, 12, 12],
        "visual_cond": True,
        "attention_type": "regular",
    }
    dit_model = Kandinsky5Transformer3DModel(**dit_cfg)
    dit_sf = tmp_path / "dit.safetensors"
    _write_safetensors(dit_sf, {k: v.to(torch.float32) for k, v in dit_model.state_dict().items()})
    del dit_model

    # 5. Tiny AutoencoderKL matching FLUX VAE structure (4 latent channels, 8x spatial).
    vae_cfg = {
        "act_fn": "silu",
        "block_out_channels": [16, 16, 16, 16],
        "down_block_types": ["DownEncoderBlock2D"] * 4,
        "up_block_types": ["UpDecoderBlock2D"] * 4,
        "in_channels": 3,
        "out_channels": 3,
        "latent_channels": 4,
        "layers_per_block": 1,
        "mid_block_add_attention": True,
        "norm_num_groups": 8,
        "scaling_factor": 0.3611,
        "shift_factor": 0.1159,
        "use_post_quant_conv": False,
        "use_quant_conv": False,
        "force_upcast": True,
    }
    vae_model = AutoencoderKL(**vae_cfg)
    vae_sf = tmp_path / "vae.safetensors"
    _write_safetensors(vae_sf, {k: v.to(torch.float32) for k, v in vae_model.state_dict().items()})
    del vae_model

    src = tmp_path / "input.png"
    out = tmp_path / "edited.png"
    Image.fromarray(np.full((64, 64, 3), 128, dtype=np.uint8)).save(src)

    progress_lines: list[str] = []
    empty_cache_calls: list[str] = []
    result_info = run_two_phase_edit(
        image_path=src,
        output_path=out,
        prompt="add snow",
        files={
            "diffusion": dit_sf,
            "text_encoder_shards": [qwen_sf],
            "qwen_vocab": qwen_vocab_path,
            "qwen_merges": qwen_merges_path,
            "clip_text_encoder": clip_sf,
            "clip_vocab": clip_vocab_path,
            "clip_merges": clip_merges_path,
            "vae": vae_sf,
        },
        device="cpu",
        steps=2,
        cfg_scale=3.5,
        seed=1137,
        width=64,
        height=64,
        quantize_dit_int8=True,
        stream_text_encoder=True,
        vae_tiling=False,
        use_flash_attention=False,
        on_log=progress_lines.append,
        on_empty_cache=lambda phase: empty_cache_calls.append(phase),
        qwen_config=qwen_cfg,
        clip_config=clip_cfg,
        dit_config=dit_cfg,
        vae_config=vae_cfg,
    )
    assert out.is_file()
    assert result_info["vae_tiled"] is False
    assert result_info["used_flash_attention"] is False
    assert len(vision_calls) == 1
    with Image.open(out) as result:
        assert result.size == (64, 64)
        assert result.mode == "RGB"
    # Verify two-phase cache flush, pre-VAE-decode cache flush, and end-of-edit flush ran.
    assert "after_text_encoders" in empty_cache_calls
    assert "before_vae_decode" in empty_cache_calls
    assert "after_edit" in empty_cache_calls
    joined = "\n".join(progress_lines)
    assert "sampling started:" in joined
    assert "sampling completed" in joined
    assert "decode_first_stage completed" in joined


def test_benchmark_script_exists_and_defines_three_fixed_edits():
    assert BENCH_SCRIPT_PATH.is_file()
    text = BENCH_SCRIPT_PATH.read_text(encoding="utf-8")
    assert "qwen_edit_2511_q4_k_m" in text
    assert "flux2_klein_4b_q8_0" in text
    assert "kandinsky_5_i2i_lite_int8" in text
    assert "arch_conjunto" in text
    assert "face_kim" in text
    assert "fur_cat" in text


def test_dit_keeps_qk_norms_in_fp32_for_fused_rms_norm():
    from localsr.image_models.kandinsky_i2i.pread_loader import dit_keeps_fp32

    assert dit_keeps_fp32("visual_transformer_blocks.0.self_attention.query_norm.weight")
    assert dit_keeps_fp32("visual_transformer_blocks.0.self_attention.key_norm.weight")
    assert dit_keeps_fp32("visual_transformer_blocks.0.cross_attention.query_norm.weight")
    assert dit_keeps_fp32("text_transformer_blocks.0.self_attention.key_norm.weight")


def test_streamed_qwen_cfg_reads_each_decoder_layer_once_and_matches_resident(
    tmp_path, monkeypatch
):
    from localsr.image_models.kandinsky_i2i.pread_loader import PreadSafetensorsReader
    from localsr.image_models.kandinsky_i2i.text_encoders import (
        CLIPTextConfig,
        CLIPTextEncoder,
        Qwen2_5_VLConfig,
        Qwen2_5_VLTextEncoder,
        bytes_to_unicode,
        encode_prompts_phase1,
    )

    torch.manual_seed(7)
    qwen_vocab = {
        "<|endoftext|>": 0,
        "<|im_start|>": 1,
        "<|im_end|>": 2,
        "<|vision_start|>": 3,
        "<|vision_end|>": 4,
        "<|image_pad|>": 5,
    }
    b2u = bytes_to_unicode()
    nid = 6
    for sym in b2u.values():
        if sym not in qwen_vocab:
            qwen_vocab[sym] = nid
            nid += 1
    qv = tmp_path / "qv.json"
    qm = tmp_path / "qm.txt"
    qv.write_text(json.dumps(qwen_vocab), encoding="utf-8")
    qm.write_text("#version: 0.2\n", encoding="utf-8")

    clip_vocab = {"<|startoftext|>": 0, "<|endoftext|>": 1}
    cid = 2
    for sym in b2u.values():
        for suf in ("", "</w>"):
            tok = sym + suf
            if tok not in clip_vocab:
                clip_vocab[tok] = cid
                cid += 1
    cv = tmp_path / "cv.json"
    cm = tmp_path / "cm.txt"
    cv.write_text(json.dumps(clip_vocab), encoding="utf-8")
    cm.write_text("#version: 0.2\n", encoding="utf-8")

    qcfg = Qwen2_5_VLConfig(
        vocab_size=len(qwen_vocab),
        hidden_size=64,
        intermediate_size=128,
        num_hidden_layers=2,
        num_attention_heads=4,
        num_key_value_heads=2,
        vision_depth=2,
        vision_hidden_size=32,
        vision_intermediate_size=64,
        vision_num_heads=4,
        vision_out_hidden_size=64,
        vision_patch_size=14,
        vision_spatial_merge_size=2,
        vision_window_size=28,
        vision_fullatt_block_indexes=(1,),
        image_token_id=qwen_vocab["<|image_pad|>"],
        vision_start_token_id=qwen_vocab["<|vision_start|>"],
        vision_end_token_id=qwen_vocab["<|vision_end|>"],
        eos_token_id=qwen_vocab["<|im_end|>"],
        pad_token_id=qwen_vocab["<|endoftext|>"],
        prompt_template_encode_start_idx=2,
    )
    qsf = tmp_path / "q.safetensors"
    _write_safetensors(
        qsf, {k: v.float() for k, v in Qwen2_5_VLTextEncoder(qcfg).state_dict().items()}
    )
    ccfg = CLIPTextConfig(
        vocab_size=len(clip_vocab),
        hidden_size=32,
        intermediate_size=64,
        num_hidden_layers=2,
        num_attention_heads=4,
        max_position_embeddings=77,
        bos_token_id=0,
        eos_token_id=1,
        pad_token_id=1,
    )
    csf = tmp_path / "c.safetensors"
    _write_safetensors(
        csf, {f"text_model.{k}": v.float() for k, v in CLIPTextEncoder(ccfg).state_dict().items()}
    )

    img = Image.fromarray(np.full((64, 64, 3), 100, dtype=np.uint8))
    kw = dict(
        image=img,
        prompt="make the sky purple with clouds",
        negative_prompt="",
        guidance_scale=3.5,
        qwen_shards=[qsf],
        qwen_vocab=qv,
        qwen_merges=qm,
        clip_path=csf,
        clip_vocab=cv,
        clip_merges=cm,
        device=torch.device("cpu"),
        compute_dtype=torch.float32,
        qwen_config=qcfg,
        clip_config=ccfg,
    )
    from localsr.image_models.kandinsky_i2i.text_encoders import (
        Qwen2BPE,
        _build_qwen_input_ids,
        load_qwen2_5_vl_encoder,
        preprocess_qwen_image,
    )

    layer_reads: list[str] = []
    orig_get = PreadSafetensorsReader.get_tensor

    def spy_get(self, name: str, *, clone: bool = True):
        if name.startswith("model.layers."):
            layer_reads.append(name)
        return orig_get(self, name, clone=clone)

    monkeypatch.setattr(PreadSafetensorsReader, "get_tensor", spy_get)
    streamed = encode_prompts_phase1(**kw, stream_text_encoder=True)

    # Every decoder layer tensor must be read from disk once, not twice (once per CFG branch).
    assert len(layer_reads) > 0
    assert len(layer_reads) == len(set(layer_reads))

    # Compare bit-exact against unquantised resident Qwen2.5-VL encoder.
    monkeypatch.setattr(PreadSafetensorsReader, "get_tensor", orig_get)
    enc, readers = load_qwen2_5_vl_encoder(
        [qsf],
        device=torch.device("cpu"),
        compute_dtype=torch.float32,
        stream_layers=False,
        quantize_int8=False,
        config=qcfg,
    )
    try:
        px, grid = preprocess_qwen_image(img)
        n_tok = int(grid[0].prod().item()) // (qcfg.vision_spatial_merge_size**2)
        qtok = Qwen2BPE(
            qv,
            qm,
            special_tokens={
                "<|endoftext|>": qcfg.pad_token_id,
                "<|im_end|>": qcfg.eos_token_id,
                "<|vision_start|>": qcfg.vision_start_token_id,
                "<|vision_end|>": qcfg.vision_end_token_id,
                "<|image_pad|>": qcfg.image_token_id,
            },
        )
        pos_ids = _build_qwen_input_ids(qtok, kw["prompt"], n_tok, cfg=qcfg)
        neg_ids = _build_qwen_input_ids(qtok, "", n_tok, cfg=qcfg)
        with torch.inference_mode():
            ref_pos = enc(pos_ids, px, grid)[:, qcfg.prompt_template_encode_start_idx :]
            ref_neg = enc(neg_ids, px, grid)[:, qcfg.prompt_template_encode_start_idx :]
    finally:
        for r in readers:
            r.close()
    assert torch.equal(streamed["prompt_embeds_qwen"], ref_pos)
    assert torch.equal(streamed["negative_prompt_embeds_qwen"], ref_neg)


def test_batched_cfg_matches_sequential_with_different_prompt_lengths_and_halves_q8_dequant(
    monkeypatch,
):
    from diffusers.models.transformers import Kandinsky5Transformer3DModel

    from localsr.image_models.kandinsky_i2i import engine
    from localsr.image_models.kandinsky_i2i.pread_loader import Q8Linear, replace_linear_with_q8

    torch.manual_seed(11)
    cfg = {
        "in_visual_dim": 4,
        "out_visual_dim": 4,
        "in_text_dim": 64,
        "in_text_dim2": 32,
        "time_dim": 32,
        "patch_size": [1, 2, 2],
        "model_dim": 64,
        "ff_dim": 128,
        "num_text_blocks": 1,
        "num_visual_blocks": 2,
        "axes_dims": [8, 12, 12],
        "visual_cond": True,
        "attention_type": "regular",
    }
    dit = Kandinsky5Transformer3DModel(**cfg).eval()
    for name in [n for n, _ in dit.named_parameters() if engine.should_quantize_dit_linear(n)]:
        replace_linear_with_q8(
            dit,
            name,
            dit.get_parameter(name),
            device=torch.device("cpu"),
            compute_dtype=torch.float32,
        )

    latents = torch.randn(1, 1, 8, 8, 9)
    pos_qwen = torch.randn(1, 17, 64)
    neg_qwen = torch.randn(1, 9, 64)
    pos_clip = torch.randn(1, 32)
    neg_clip = torch.randn(1, 32)
    ts = torch.tensor([0.5])
    vis_rope = [torch.arange(1), torch.arange(4), torch.arange(4)]
    pos_rope = torch.arange(17)
    neg_rope = torch.arange(9)

    seq_dequants = 0
    orig_deq = Q8Linear.dequantize

    def count_deq(self):
        nonlocal seq_dequants
        seq_dequants += 1
        return orig_deq(self)

    monkeypatch.setattr(Q8Linear, "dequantize", count_deq)
    with torch.inference_mode():
        monkeypatch.setenv("LOCALSR_KANDINSKY_BATCHED_CFG", "0")
        seq = engine._predict_velocity(
            dit,
            latents,
            pos_qwen,
            pos_clip,
            ts,
            vis_rope,
            pos_rope,
            torch.float32,
            do_cfg=True,
            cfg_scale=3.5,
            neg_qwen=neg_qwen,
            neg_clip=neg_clip,
            neg_text_rope_pos=neg_rope,
        )
        seq_count = seq_dequants
        seq_dequants = 0
        monkeypatch.delenv("LOCALSR_KANDINSKY_BATCHED_CFG", raising=False)
        cache = engine._prepare_dit_step_cache(
            dit, pos_qwen, pos_clip, neg_qwen, neg_clip, vis_rope, pos_rope, neg_rope, (1, 1, 4, 4)
        )
        batched = engine._predict_velocity(
            dit,
            latents,
            pos_qwen,
            pos_clip,
            ts,
            vis_rope,
            pos_rope,
            torch.float32,
            do_cfg=True,
            cfg_scale=3.5,
            neg_qwen=neg_qwen,
            neg_clip=neg_clip,
            neg_text_rope_pos=neg_rope,
            step_cache=cache,
        )
        batched_count = seq_dequants

    assert (seq - batched).abs().max().item() < 1e-4
    # Visual blocks have 10 Q8Linears each (2 blocks x 10 = 20): sequential runs 40, batched runs 20
    # plus text blocks (1 block x 6 x 2 = 12): 52 vs 32.
    assert batched_count < seq_count
    assert seq_count - batched_count == 2 * 10


def test_q8_linear_metal_env_mode_and_parity():
    from localsr.image_models.kandinsky_i2i.pread_loader import Q8Linear, metal_q8_mode

    assert metal_q8_mode({"LOCALSR_KANDINSKY_METAL_Q8": "off"}) == "off"
    assert metal_q8_mode({"LOCALSR_KANDINSKY_METAL_Q8": "expand"}) == "expand"
    assert metal_q8_mode({"LOCALSR_KANDINSKY_METAL_Q8": "fused"}) == "fused"
    assert metal_q8_mode({}) in {"fused", "expand"}
    # CPU layer still works cleanly regardless of mode
    layer = Q8Linear(64, 64, torch.float32, has_bias=True)
    layer.qweight = torch.randint(-127, 128, (64, 64), dtype=torch.int8)
    layer.scales = torch.rand(64, 2, dtype=torch.float16) * 0.01
    layer.bias = torch.nn.Parameter(torch.randn(64), requires_grad=False)
    out = layer(torch.randn(3, 64))
    assert out.shape == (3, 64)


def test_kandinsky_torch215_env_switches_and_defaults(monkeypatch):
    import torch.nn.functional as F

    from localsr.image_models.kandinsky_i2i import pread_loader, text_encoders

    # 1. FP32 QK-norm switch: default ON, toggleable OFF.
    monkeypatch.delenv("LOCALSR_KANDINSKY_FP32_QKNORM", raising=False)
    assert pread_loader.dit_keeps_fp32(
        "visual_transformer_blocks.0.self_attention.query_norm.weight"
    )
    assert pread_loader.dit_keeps_fp32(
        "visual_transformer_blocks.0.cross_attention.key_norm.weight"
    )
    monkeypatch.setenv("LOCALSR_KANDINSKY_FP32_QKNORM", "0")
    assert not pread_loader.dit_keeps_fp32(
        "visual_transformer_blocks.0.self_attention.query_norm.weight"
    )
    assert pread_loader.dit_keeps_fp32("time_embeddings.in_layer.weight")
    monkeypatch.delenv("LOCALSR_KANDINSKY_FP32_QKNORM", raising=False)

    # 2. Patch embed Conv3d vs F.linear: default OFF (Conv3d on Torch 2.15+), opt-in =1.
    qcfg = text_encoders.Qwen2_5_VLConfig(
        hidden_size=64,
        intermediate_size=128,
        num_hidden_layers=1,
        num_attention_heads=4,
        num_key_value_heads=2,
        vision_depth=2,
        vision_hidden_size=32,
        vision_intermediate_size=64,
        vision_num_heads=4,
        vision_out_hidden_size=64,
        vision_patch_size=14,
        vision_spatial_merge_size=2,
        vision_window_size=28,
        vision_fullatt_block_indexes=(1,),
    )
    torch.manual_seed(19)
    pe = text_encoders._QwenVisionPatchEmbed(qcfg).eval()
    px = torch.randn(16, 3 * 2 * 14 * 14)
    conv_calls = 0
    orig_proj_fwd = pe.proj.forward

    def spy_proj(x):
        nonlocal conv_calls
        conv_calls += 1
        return orig_proj_fwd(x)

    monkeypatch.setattr(pe.proj, "forward", spy_proj)
    monkeypatch.delenv("LOCALSR_KANDINSKY_LINEAR_PATCH_EMBED", raising=False)
    with torch.inference_mode():
        out_default = pe(px)
    assert conv_calls == 1
    monkeypatch.setenv("LOCALSR_KANDINSKY_LINEAR_PATCH_EMBED", "1")
    with torch.inference_mode():
        out_linear = pe(px)
    assert conv_calls == 1
    assert torch.allclose(out_default, out_linear, atol=1e-5)
    monkeypatch.delenv("LOCALSR_KANDINSKY_LINEAR_PATCH_EMBED", raising=False)

    # 3. Fused F.rms_norm switch: default ON, toggleable OFF.
    norm = text_encoders._RMSNorm(32).eval()
    nx = torch.randn(4, 32)
    rms_calls = 0
    orig_rms = F.rms_norm

    def spy_rms(*a, **kw):
        nonlocal rms_calls
        rms_calls += 1
        return orig_rms(*a, **kw)

    monkeypatch.setattr(F, "rms_norm", spy_rms)
    monkeypatch.delenv("LOCALSR_KANDINSKY_FUSED_RMSNORM", raising=False)
    with torch.inference_mode():
        n_on = norm(nx)
    assert rms_calls == 1
    monkeypatch.setenv("LOCALSR_KANDINSKY_FUSED_RMSNORM", "0")
    with torch.inference_mode():
        n_off = norm(nx)
    assert rms_calls == 1
    assert torch.allclose(n_on, n_off, atol=1e-5)
    monkeypatch.delenv("LOCALSR_KANDINSKY_FUSED_RMSNORM", raising=False)

    # 4. Vision zero-sync (default ON) & batched window SDPA (default OFF) switches.
    tower = text_encoders._QwenVisionTower(qcfg).eval()
    grid = torch.tensor([[1, 4, 4]], dtype=torch.int64)
    seen_calls: list[tuple[bool, bool, bool]] = []
    orig_blk_fwd = text_encoders._QwenVisionBlock.forward

    def spy_blk(
        self, hidden_states, cu_seqlens, rotary_pos_emb, *, lengths=None, window_groups=None
    ):
        seen_calls.append((cu_seqlens is not None, lengths is not None, window_groups is not None))
        return orig_blk_fwd(
            self,
            hidden_states,
            cu_seqlens,
            rotary_pos_emb,
            lengths=lengths,
            window_groups=window_groups,
        )

    monkeypatch.setattr(text_encoders._QwenVisionBlock, "forward", spy_blk)
    monkeypatch.delenv("LOCALSR_KANDINSKY_ZERO_SYNC_VISION", raising=False)
    monkeypatch.delenv("LOCALSR_KANDINSKY_BATCHED_WINDOW_SDPA", raising=False)
    with torch.inference_mode():
        v_def = tower(px, grid)
    # Default: zero-sync ON (lengths passed, cu_seqlens None), batched window SDPA OFF.
    assert seen_calls and all(
        not has_cu and has_len and not has_wg for has_cu, has_len, has_wg in seen_calls
    )
    seen_calls.clear()
    monkeypatch.setenv("LOCALSR_KANDINSKY_BATCHED_WINDOW_SDPA", "1")
    with torch.inference_mode():
        v_bwin = tower(px, grid)
    assert seen_calls and all(has_wg for _, _, has_wg in seen_calls)
    assert torch.allclose(v_def, v_bwin, atol=1e-5)
    seen_calls.clear()
    monkeypatch.setenv("LOCALSR_KANDINSKY_BATCHED_WINDOW_SDPA", "0")
    monkeypatch.setenv("LOCALSR_KANDINSKY_ZERO_SYNC_VISION", "0")
    with torch.inference_mode():
        v_sync = tower(px, grid)
    assert seen_calls and all(
        has_cu and not has_len and not has_wg for has_cu, has_len, has_wg in seen_calls
    )
    assert torch.allclose(v_def, v_sync, atol=1e-5)
    monkeypatch.delenv("LOCALSR_KANDINSKY_ZERO_SYNC_VISION", raising=False)
    monkeypatch.delenv("LOCALSR_KANDINSKY_BATCHED_WINDOW_SDPA", raising=False)

    # 5. Language SDPA enable_gqa switch: default OFF (repeat_interleave), opt-in =1.
    attn = text_encoders._QwenAttention(qcfg).eval()
    hx = torch.randn(1, 8, 64)
    cos = torch.ones(1, 1, 8, 16)
    sin = torch.zeros(1, 1, 8, 16)
    gqa_flags: list[bool] = []
    orig_sdpa = F.scaled_dot_product_attention

    def spy_sdpa(*a, **kw):
        gqa_flags.append(bool(kw.get("enable_gqa", False)))
        return orig_sdpa(*a, **kw)

    monkeypatch.setattr(F, "scaled_dot_product_attention", spy_sdpa)
    monkeypatch.delenv("LOCALSR_KANDINSKY_SDPA_GQA", raising=False)
    with torch.inference_mode():
        a_off = attn(hx, (cos, sin))
    assert gqa_flags == [False]
    monkeypatch.setenv("LOCALSR_KANDINSKY_SDPA_GQA", "1")
    with torch.inference_mode():
        a_on = attn(hx, (cos, sin))
    assert gqa_flags == [False, True]
    assert torch.allclose(a_off, a_on, atol=1e-5)
    monkeypatch.delenv("LOCALSR_KANDINSKY_SDPA_GQA", raising=False)

    # 6. Shared CFG encode switch defaults ON and turns OFF cleanly.
    monkeypatch.delenv("LOCALSR_KANDINSKY_SHARED_CFG_ENCODE", raising=False)
    assert text_encoders._shared_cfg_encode_enabled()
    monkeypatch.setenv("LOCALSR_KANDINSKY_SHARED_CFG_ENCODE", "0")
    assert not text_encoders._shared_cfg_encode_enabled()
