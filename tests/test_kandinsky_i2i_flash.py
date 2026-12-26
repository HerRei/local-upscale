"""Failing-first tests for Kandinsky 5.0 I2I Lite ROCm flash default and memory release (lane 43b)."""

from __future__ import annotations

import json
import os
import struct
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core import image_edit
from localsr.core.edit_memory import GIB, EditMemory, plan_edit
from localsr.image_models.kandinsky_i2i import engine as ki2i_engine


def _fake_rocm_torch(
    *,
    hip: str | None = "7.2.0",
    arch: str = "gfx1200",
    torch_file: Path | None = None,
) -> SimpleNamespace:
    props = SimpleNamespace(gcnArchName=arch, major=12, minor=0)
    ns = SimpleNamespace(
        version=SimpleNamespace(hip=hip),
        cuda=SimpleNamespace(
            is_available=lambda: True,
            current_device=lambda: 0,
            device_count=lambda: 1,
            get_device_properties=lambda _idx=0: props,
        ),
    )
    if torch_file is not None:
        ns.__file__ = str(torch_file)
    return ns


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
        raw = (
            t.view(torch.uint16).numpy().tobytes()
            if t.dtype == torch.bfloat16
            else t.numpy().tobytes()
        )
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


def _build_tiny_i2i_bundle(tmp_path: Path) -> dict:
    """Create tiny valid safetensors + vocab files for fast CPU-only two-phase edit tests."""
    from diffusers.models import AutoencoderKL
    from diffusers.models.transformers import Kandinsky5Transformer3DModel

    from localsr.image_models.kandinsky_i2i.text_encoders import (
        CLIPTextConfig,
        CLIPTextEncoder,
        Qwen2_5_VLConfig,
        Qwen2_5_VLTextEncoder,
        bytes_to_unicode,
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
    for idx, ch in enumerate(
        "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 .,:\n()", start=6
    ):
        qwen_vocab[ch] = idx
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
    clip_sf = tmp_path / "clip.safetensors"
    _write_safetensors(clip_sf, clip_sd)
    del clip_model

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
    Image.fromarray(np.full((64, 64, 3), 128, dtype=np.uint8)).save(src)

    return {
        "src": src,
        "files": {
            "diffusion": dit_sf,
            "text_encoder_shards": [qwen_sf],
            "qwen_vocab": qwen_vocab_path,
            "qwen_merges": qwen_merges_path,
            "clip_text_encoder": clip_sf,
            "clip_vocab": clip_vocab_path,
            "clip_merges": clip_merges_path,
            "vae": vae_sf,
        },
        "qwen_cfg": qwen_cfg,
        "clip_cfg": clip_cfg,
        "dit_cfg": dit_cfg,
        "vae_cfg": vae_cfg,
    }


# ---------------------------------------------------------------------------
# 1. Default selection matrix (reuses lane 56's rocm_env helper; no duplicate rule)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("arch", "backend", "user_value", "expected_flash"),
    [
        # ROCm AOTriton arches default to flash when env is unset
        ("gfx1200", "rocm", None, True),
        ("gfx1201:sramecc+:xnack-", "rocm", None, True),
        ("gfx1100", "rocm", None, True),
        ("gfx1150", "rocm", None, True),
        ("gfx90a", "rocm", None, True),
        ("gfx942", "rocm", None, True),
        ("gfx950", "rocm", None, True),
        # gfx906 and unsupported ROCm arches stay on math
        ("gfx906", "rocm", None, False),
        ("gfx906:sramecc+:xnack-", "rocm", None, False),
        ("gfx1030", "rocm", None, False),
        ("gfx908", "rocm", None, False),
        (None, "rocm", None, False),
        ("", "rocm", None, False),
        # Non-ROCm backends never enable ROCm AOTriton flash
        ("gfx1200", "cuda", None, False),
        ("gfx1200", "mps", None, False),
        ("gfx1200", "directml", None, False),
        ("gfx1200", "cpu", None, False),
        ("gfx1200", "xpu", None, False),
        # User env wins in BOTH directions on ROCm
        ("gfx1200", "rocm", "0", False),
        ("gfx1200", "rocm", "", False),
        ("gfx1200", "rocm", "1", True),
        ("gfx906", "rocm", "1", True),
        ("gfx1030", "rocm", "1", True),
        # Non-ROCm stays off even if the ROCm env var is set
        ("gfx1200", "cuda", "1", False),
        ("gfx1200", "mps", "1", False),
        ("gfx1200", "cpu", "1", False),
    ],
)
def test_default_flash_selection_matrix_uses_lane56_helper(
    arch, backend, user_value, expected_flash
):
    from localsr.core.rocm_env import should_use_rocm_flash_attention

    assert should_use_rocm_flash_attention(arch, backend, user_value) is expected_flash


def test_engine_has_no_duplicate_aotriton_arch_list_and_resolves_device_matrix():
    # Lane 56's rocm_env is the sole owner of the AOTriton arch set.
    assert not hasattr(ki2i_engine, "SUPPORTED_AOTRITON_ARCH_PREFIXES")

    fake_9060 = _fake_rocm_torch(hip="7.2.0", arch="gfx1200")
    fake_vii = _fake_rocm_torch(hip="7.2.0", arch="gfx906")
    fake_cuda = _fake_rocm_torch(hip=None, arch="")

    # ROCm AOTriton arch -> flash; user env "0" overrides to math.
    assert (
        ki2i_engine.resolve_i2i_flash_attention(
            torch.device("cuda:0"), env={}, torch_module=fake_9060
        )
        is True
    )
    assert (
        ki2i_engine.resolve_i2i_flash_attention(
            torch.device("cuda:0"),
            env={"TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "0"},
            torch_module=fake_9060,
        )
        is False
    )
    # gfx906 -> math; user env "1" overrides to flash.
    assert (
        ki2i_engine.resolve_i2i_flash_attention(
            torch.device("cuda:0"), env={}, torch_module=fake_vii
        )
        is False
    )
    assert (
        ki2i_engine.resolve_i2i_flash_attention(
            torch.device("cuda:0"),
            env={"TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "1"},
            torch_module=fake_vii,
        )
        is True
    )
    # CUDA, MPS, CPU -> never ROCm flash.
    assert (
        ki2i_engine.resolve_i2i_flash_attention(
            torch.device("cuda:0"), env={}, torch_module=fake_cuda
        )
        is False
    )
    assert (
        ki2i_engine.resolve_i2i_flash_attention(torch.device("mps"), env={}, torch_module=fake_9060)
        is False
    )
    assert (
        ki2i_engine.resolve_i2i_flash_attention(torch.device("cpu"), env={}, torch_module=fake_9060)
        is False
    )
    # Explicit use_flash_attention=False always pins math.
    assert (
        ki2i_engine.resolve_i2i_flash_attention(
            torch.device("cuda:0"),
            use_flash_attention=False,
            env={"TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL": "1"},
            torch_module=fake_9060,
        )
        is False
    )


def test_catalog_and_plan_enable_flash_default_on_discrete_gpu_and_keep_mac_mps_unchanged():
    entry = next(
        m for m in image_edit.edit_catalog() if m["model_id"] == "kandinsky_5_i2i_lite_int8"
    )
    assert entry["use_flash_attention"] is True

    # 16 GB discrete GPU: flash allowed by default, and VAE tiling is NOT forced at plan time
    # (decided at runtime from free VRAM after the pre-VAE release).
    gpu_16 = EditMemory(16 * GIB, 12 * GIB, gpu_total=16 * GIB - 64 * 1024**2, gpu_free=15 * GIB)
    plan_gpu = plan_edit(entry, gpu_16, 1024)
    assert plan_gpu.use_flash_attention is True
    assert plan_gpu.vae_tiling is False

    # 24 GB Mac (unified MPS): unchanged (math, tiled VAE).
    mac_24 = EditMemory(
        24 * GIB, int(24 * 0.70 * GIB), unified=True, obtainable_ram=int(24 * 0.70 * GIB)
    )
    plan_mac = plan_edit(entry, mac_24, 512)
    assert plan_mac.use_flash_attention is False
    assert plan_mac.vae_tiling is True


# ---------------------------------------------------------------------------
# 2. Two edits in one worker process with fake ROCm allocator (memory release + VAE tiling)
# ---------------------------------------------------------------------------


def test_two_flash_edits_in_one_process_release_memory_and_stay_untiled(monkeypatch, tmp_path):
    """Two edits in one worker process on a 16 GiB fake ROCm AOTriton GPU.

    The fake allocator simulates ROCm flash attention retaining a 2.16 GiB reserved-but-unused
    block (and an additional 2.50 GiB block across edit end) until torch.cuda.empty_cache()
    runs. Without both pre-VAE and end-of-edit releases (and deciding VAE tiling from free VRAM
    after release), the second edit takes the OOM/tiling path; with the fix, both edits run with
    flash attention and decode untiled (vae_tiled is False).
    """
    bundle = _build_tiny_i2i_bundle(tmp_path)
    total_vram = 16 * GIB
    dit_resident = int(7.64 * GIB)
    vae_resident = int(0.49 * GIB)
    flash_reserved_block = int(2.16 * GIB)
    # 9.51 GiB allocated + 2.16 GiB reserved = 11.67 GiB before release, leaving 4.33 GiB < 5.88 GiB
    # untiled decode need (matching the 99a1k-kb_0h measurement on the 16 GB RX 9060 XT).
    untiled_decode_need = int(5.88 * GIB)
    tiled_decode_need = int(1.80 * GIB)

    alloc_state = {
        "allocated": 0,
        "reserved_unused": 0,
        "leaked_from_prior_edit": 0,
        "peak_allocated": 0,
        "peak_reserved": 0,
        "empty_cache_calls": 0,
        "edit_index": 0,
    }

    def _update_peaks() -> None:
        alloc_state["peak_allocated"] = max(alloc_state["peak_allocated"], alloc_state["allocated"])
        alloc_state["peak_reserved"] = max(
            alloc_state["peak_reserved"],
            alloc_state["allocated"] + alloc_state["reserved_unused"],
        )

    def fake_empty_cache() -> None:
        alloc_state["empty_cache_calls"] += 1
        alloc_state["reserved_unused"] = 0
        alloc_state["leaked_from_prior_edit"] = 0

    def fake_mem_get_info(_dev=None) -> tuple[int, int]:
        used = (
            alloc_state["allocated"]
            + alloc_state["reserved_unused"]
            + alloc_state["leaked_from_prior_edit"]
        )
        return max(0, total_vram - used), total_vram

    class _NullCtx:
        def __enter__(self):
            return None

        def __exit__(self, *args):
            return False

    fake_props = SimpleNamespace(gcnArchName="gfx1200", major=12, minor=0)
    monkeypatch.setattr(torch.version, "hip", "7.2.0", raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: 1)
    monkeypatch.setattr(torch.cuda, "get_device_properties", lambda _idx=0: fake_props)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: False)
    monkeypatch.setattr(torch.cuda, "empty_cache", fake_empty_cache)
    monkeypatch.setattr(torch.cuda, "mem_get_info", fake_mem_get_info)
    monkeypatch.setattr(
        torch.cuda,
        "memory_allocated",
        lambda _dev=None: alloc_state["allocated"] + alloc_state["leaked_from_prior_edit"],
    )
    monkeypatch.setattr(
        torch.cuda,
        "memory_reserved",
        lambda _dev=None: (
            alloc_state["allocated"]
            + alloc_state["reserved_unused"]
            + alloc_state["leaked_from_prior_edit"]
        ),
    )
    monkeypatch.setattr(
        torch.cuda, "max_memory_allocated", lambda _dev=None: alloc_state["peak_allocated"]
    )
    monkeypatch.setattr(
        torch.cuda, "max_memory_reserved", lambda _dev=None: alloc_state["peak_reserved"]
    )
    monkeypatch.setattr(
        torch.cuda,
        "reset_peak_memory_stats",
        lambda _dev=None: alloc_state.update(peak_allocated=0, peak_reserved=0),
    )
    monkeypatch.setattr(torch.cuda, "device", lambda _idx=0: _NullCtx())
    monkeypatch.delenv("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL", raising=False)

    # Keep actual tensor compute on CPU while simulating a ROCm cuda:0 device and allocator.
    monkeypatch.setattr(ki2i_engine, "_choose_compute_dtype", lambda _dev: torch.float32)

    orig_encode_phase1 = ki2i_engine.encode_prompts_phase1

    def cpu_encode_phase1(**kwargs):
        free_now, _ = torch.cuda.mem_get_info()
        if free_now < int(11.42 * GIB):
            raise RuntimeError("HIP out of memory in Phase 1 text encoder")
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_encode_phase1(**kwargs)

    class _FakeGPUVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False
            alloc_state["allocated"] += vae_resident
            _update_peaks()

        def enable_tiling(self):
            self.use_tiling = True

        def encode(self, image_tensor):
            # Keep CPU tensors; record flash mid-block reserved cache.
            h, w = image_tensor.shape[-2] // 8, image_tensor.shape[-1] // 8
            mean = torch.zeros(1, 4, h, w, dtype=torch.float32)
            std = torch.ones(1, 4, h, w, dtype=torch.float32) * 0.01
            alloc_state["reserved_unused"] = max(
                alloc_state["reserved_unused"], flash_reserved_block
            )
            _update_peaks()
            return SimpleNamespace(latent_dist=SimpleNamespace(mean=mean, std=std))

        def decode(self, final_latents):
            need = tiled_decode_need if self.use_tiling else untiled_decode_need
            free_now, _ = fake_mem_get_info()
            # If the prior edit leaked blocks (no end-of-edit release) or flash reserved blocks
            # weren't released before decode, untiled decode OOMs on 16 GiB.
            if need > free_now:
                raise RuntimeError("HIP out of memory. Tried to allocate 4.50 GiB")
            # Decode mid-block flash attention leaves a reserved block that persists across edits
            # until the end-of-edit empty_cache() runs.
            alloc_state["leaked_from_prior_edit"] = int(9.51 * GIB) - vae_resident
            alloc_state["reserved_unused"] = flash_reserved_block
            _update_peaks()
            h, w = final_latents.shape[-2] * 8, final_latents.shape[-1] * 8
            return SimpleNamespace(sample=torch.zeros(1, 3, h, w, dtype=torch.float32))

        def __del__(self):
            alloc_state["allocated"] = max(0, alloc_state["allocated"] - vae_resident)

    class _FakeGPUDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])
            alloc_state["allocated"] += dit_resident
            _update_peaks()

        def forward(self, hidden_states, **_kwargs):
            # Flash attention retains 2.16 GiB reserved-but-unused VRAM.
            alloc_state["reserved_unused"] = flash_reserved_block
            _update_peaks()
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

        def __del__(self):
            alloc_state["allocated"] = max(0, alloc_state["allocated"] - dit_resident)

    # Patch tensor/device placement inside run_two_phase_edit to stay on CPU tensors while
    # torch_device remains cuda:0 so all ROCm arch/allocator/empty_cache paths run verbatim.
    orig_tensor_to = torch.Tensor.to

    def cpu_safe_to(self, *args, **kwargs):
        new_args = tuple(
            torch.device("cpu")
            if isinstance(a, torch.device) and a.type == "cuda"
            else ("cpu" if isinstance(a, str) and a.startswith("cuda") else a)
            for a in args
        )
        if "device" in kwargs:
            dev = kwargs["device"]
            if (isinstance(dev, torch.device) and dev.type == "cuda") or (
                isinstance(dev, str) and dev.startswith("cuda")
            ):
                kwargs["device"] = torch.device("cpu")
        return orig_tensor_to(self, *new_args, **kwargs)

    orig_arange = torch.arange

    def cpu_safe_arange(*args, **kwargs):
        dev = kwargs.get("device")
        if (isinstance(dev, torch.device) and dev.type == "cuda") or (
            isinstance(dev, str) and dev.startswith("cuda")
        ):
            kwargs["device"] = torch.device("cpu")
        return orig_arange(*args, **kwargs)

    monkeypatch.setattr(torch.Tensor, "to", cpu_safe_to)
    monkeypatch.setattr(torch, "arange", cpu_safe_arange)
    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", cpu_encode_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FakeGPUVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", lambda *a, **kw: _FakeGPUDiT())
    # Force estimate_vae_decode_bytes for 64x64 test image to match 1024^2 decode need (5.88 GiB)
    # so the test exercises the exact 16 GiB threshold.
    monkeypatch.setattr(
        ki2i_engine,
        "estimate_vae_decode_bytes",
        lambda _w, _h: untiled_decode_need,
        raising=False,
    )

    # Run TWO edits back-to-back in the SAME worker process.
    results = []
    cache_phases_per_edit: list[list[str]] = []
    for edit_idx in range(2):
        phases: list[str] = []
        out_path = tmp_path / f"out_{edit_idx}.png"
        res = ki2i_engine.run_two_phase_edit(
            image_path=bundle["src"],
            output_path=out_path,
            prompt=f"edit {edit_idx}",
            files=bundle["files"],
            device="cuda:0",
            steps=2,
            cfg_scale=3.5,
            seed=1137 + edit_idx,
            width=64,
            height=64,
            on_empty_cache=phases.append,
            qwen_config=bundle["qwen_cfg"],
            clip_config=bundle["clip_cfg"],
            dit_config=bundle["dit_cfg"],
            vae_config=bundle["vae_cfg"],
        )
        assert out_path.is_file()
        # Immediately after edit ends (before the next edit starts), the allocator is clean.
        assert alloc_state["allocated"] == 0
        assert alloc_state["reserved_unused"] == 0
        assert alloc_state["leaked_from_prior_edit"] == 0
        results.append(res)
        cache_phases_per_edit.append(phases)

    for idx, (res, phases) in enumerate(zip(results, cache_phases_per_edit, strict=True)):
        assert res["used_flash_attention"] is True, f"edit {idx} should default to flash on gfx1200"
        assert res["vae_tiled"] is False, f"edit {idx} must decode untiled after memory release"
        assert "before_vae_decode" in phases
        assert "after_edit" in phases
        assert res["memory_allocated_after_bytes"] == 0
        assert res["memory_reserved_after_bytes"] == 0


def test_vae_tiling_decision_uses_free_memory_after_release(monkeypatch):
    """VAE tiling decision checks free VRAM after release, not allocated+reserved."""
    # 16 GiB card: 7.64 GiB resident + 2.16 GiB flash reserved = 9.80 GiB -> only 6.20 GiB free.
    # If another 1.0 GiB is held (free = 5.20 GiB < 6.20 GiB needed for 1024^2), tile proactively.
    assert (
        ki2i_engine.should_tile_vae_after_release(
            torch.device("cuda:0"), 1024, 1024, free_bytes=int(5.20 * GIB)
        )
        is True
    )
    # After release frees DiT + flash cache (free = 15.50 GiB >= 6.20 GiB), stay untiled.
    assert (
        ki2i_engine.should_tile_vae_after_release(
            torch.device("cuda:0"), 1024, 1024, free_bytes=int(15.50 * GIB)
        )
        is False
    )
    # Explicit forced_tiling=True (e.g. unified Mac or over-minimum GPU) stays tiled.
    assert (
        ki2i_engine.should_tile_vae_after_release(
            torch.device("cuda:0"), 1024, 1024, forced_tiling=True, free_bytes=int(15.50 * GIB)
        )
        is True
    )


# ---------------------------------------------------------------------------
# 3. Flash failure mid-edit falls back to math for that job and records why
# ---------------------------------------------------------------------------


def test_flash_failure_mid_edit_falls_back_to_math_per_job_and_records_why(monkeypatch, tmp_path):
    """A mid-edit flash error retries under math SDPA, remembers math for the rest of THAT job,
    records why, and does NOT strip TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL for subsequent jobs."""
    bundle = _build_tiny_i2i_bundle(tmp_path)
    fake_props = SimpleNamespace(gcnArchName="gfx1200", major=12, minor=0)

    class _NullCtx:
        def __enter__(self):
            return None

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(torch.version, "hip", "7.2.0", raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: 1)
    monkeypatch.setattr(torch.cuda, "get_device_properties", lambda _idx=0: fake_props)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: False)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _dev=None: (15 * GIB, 16 * GIB))
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_reserved", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _dev=None: None)
    monkeypatch.setattr(torch.cuda, "device", lambda _idx=0: _NullCtx())
    monkeypatch.setenv("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL", "1")
    monkeypatch.setattr(ki2i_engine, "_choose_compute_dtype", lambda _dev: torch.float32)

    orig_encode_phase1 = ki2i_engine.encode_prompts_phase1

    def cpu_encode_phase1(**kwargs):
        free_now, _ = torch.cuda.mem_get_info()
        if free_now < int(11.42 * GIB):
            raise RuntimeError("HIP out of memory in Phase 1 text encoder")
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_encode_phase1(**kwargs)

    orig_tensor_to = torch.Tensor.to

    def cpu_safe_to(self, *args, **kwargs):
        new_args = tuple(
            torch.device("cpu")
            if isinstance(a, torch.device) and a.type == "cuda"
            else ("cpu" if isinstance(a, str) and a.startswith("cuda") else a)
            for a in args
        )
        if "device" in kwargs:
            dev = kwargs["device"]
            if (isinstance(dev, torch.device) and dev.type == "cuda") or (
                isinstance(dev, str) and dev.startswith("cuda")
            ):
                kwargs["device"] = torch.device("cpu")
        return orig_tensor_to(self, *new_args, **kwargs)

    orig_arange = torch.arange

    def cpu_safe_arange(*args, **kwargs):
        dev = kwargs.get("device")
        if (isinstance(dev, torch.device) and dev.type == "cuda") or (
            isinstance(dev, str) and dev.startswith("cuda")
        ):
            kwargs["device"] = torch.device("cpu")
        return orig_arange(*args, **kwargs)

    class _FakeVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False

        def enable_tiling(self):
            self.use_tiling = True

        def encode(self, x):
            h, w = x.shape[-2] // 8, x.shape[-1] // 8
            return SimpleNamespace(
                latent_dist=SimpleNamespace(
                    mean=torch.zeros(1, 4, h, w), std=torch.ones(1, 4, h, w) * 0.01
                )
            )

        def decode(self, z):
            h, w = z.shape[-2] * 8, z.shape[-1] * 8
            return SimpleNamespace(sample=torch.zeros(1, 3, h, w))

    call_log = {"flash_calls": 0, "math_calls": 0}

    class _FlakyFlashDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            # Inside sdpa_kernel(SDPBackend.MATH), flash_sdp_enabled() is False.
            in_flash = bool(torch.backends.cuda.flash_sdp_enabled())
            if in_flash:
                call_log["flash_calls"] += 1
                if call_log["flash_calls"] == 2:
                    raise RuntimeError("AOTriton flash kernel failed: invalid workspace")
            else:
                call_log["math_calls"] += 1
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

    monkeypatch.setattr(torch.Tensor, "to", cpu_safe_to)
    monkeypatch.setattr(torch, "arange", cpu_safe_arange)
    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", cpu_encode_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FakeVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", lambda *a, **kw: _FlakyFlashDiT())

    logs: list[str] = []
    out_path = tmp_path / "fallback.png"
    res = ki2i_engine.run_two_phase_edit(
        image_path=bundle["src"],
        output_path=out_path,
        prompt="add snow",
        files=bundle["files"],
        device="cuda:0",
        steps=3,
        cfg_scale=1.0,  # 1 transformer call per step so step count == call count
        seed=42,
        width=64,
        height=64,
        on_log=logs.append,
        qwen_config=bundle["qwen_cfg"],
        clip_config=bundle["clip_cfg"],
        dit_config=bundle["dit_cfg"],
        vae_config=bundle["vae_cfg"],
    )

    assert out_path.is_file()
    # Step 1 ran flash (call 1), step 2 raised in flash (call 2) and retried in math (math 1),
    # step 3 went straight to math (math 2) without retrying flash.
    assert call_log["flash_calls"] == 2
    assert call_log["math_calls"] == 2
    assert res["used_flash_attention"] is False
    assert res["attention_kernel"] == "math (fallback)"
    assert "AOTriton flash kernel failed: invalid workspace" in (res["flash_fallback_reason"] or "")
    assert any("invalid workspace" in line for line in logs)
    assert res["vae_tiled"] is False
    # Per-job fallback must NOT delete the user/worker ROCm env variable for future jobs.
    assert os.environ.get("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL") == "1"


def test_oom_error_during_flash_step_is_not_retried_as_flash_fallback(monkeypatch, tmp_path):
    """Out-of-memory errors during sampling must raise immediately, not retry as math fallback."""
    bundle = _build_tiny_i2i_bundle(tmp_path)
    fake_props = SimpleNamespace(gcnArchName="gfx1200", major=12, minor=0)

    class _NullCtx:
        def __enter__(self):
            return None

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(torch.version, "hip", "7.2.0", raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: 1)
    monkeypatch.setattr(torch.cuda, "get_device_properties", lambda _idx=0: fake_props)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: False)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _dev=None: (15 * GIB, 16 * GIB))
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_reserved", lambda _dev=None: 0)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _dev=None: None)
    monkeypatch.setattr(torch.cuda, "device", lambda _idx=0: _NullCtx())
    monkeypatch.setenv("TORCH_ROCM_AOTRITON_ENABLE_EXPERIMENTAL", "1")
    monkeypatch.setattr(ki2i_engine, "_choose_compute_dtype", lambda _dev: torch.float32)

    orig_encode_phase1 = ki2i_engine.encode_prompts_phase1

    def cpu_encode_phase1(**kwargs):
        free_now, _ = torch.cuda.mem_get_info()
        if free_now < int(11.42 * GIB):
            raise RuntimeError("HIP out of memory in Phase 1 text encoder")
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_encode_phase1(**kwargs)

    orig_tensor_to = torch.Tensor.to

    def cpu_safe_to(self, *args, **kwargs):
        new_args = tuple(
            torch.device("cpu")
            if isinstance(a, torch.device) and a.type == "cuda"
            else ("cpu" if isinstance(a, str) and a.startswith("cuda") else a)
            for a in args
        )
        if "device" in kwargs:
            dev = kwargs["device"]
            if (isinstance(dev, torch.device) and dev.type == "cuda") or (
                isinstance(dev, str) and dev.startswith("cuda")
            ):
                kwargs["device"] = torch.device("cpu")
        return orig_tensor_to(self, *new_args, **kwargs)

    orig_arange = torch.arange

    def cpu_safe_arange(*args, **kwargs):
        dev = kwargs.get("device")
        if (isinstance(dev, torch.device) and dev.type == "cuda") or (
            isinstance(dev, str) and dev.startswith("cuda")
        ):
            kwargs["device"] = torch.device("cpu")
        return orig_arange(*args, **kwargs)

    class _FakeVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)

        def encode(self, x):
            h, w = x.shape[-2] // 8, x.shape[-1] // 8
            return SimpleNamespace(
                latent_dist=SimpleNamespace(
                    mean=torch.zeros(1, 4, h, w), std=torch.ones(1, 4, h, w) * 0.01
                )
            )

    calls = 0

    class _OomDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            nonlocal calls
            calls += 1
            raise RuntimeError("HIP out of memory. Tried to allocate 2.00 GiB")

    monkeypatch.setattr(torch.Tensor, "to", cpu_safe_to)
    monkeypatch.setattr(torch, "arange", cpu_safe_arange)
    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", cpu_encode_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FakeVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", lambda *a, **kw: _OomDiT())

    cache_phases: list[str] = []
    with pytest.raises(RuntimeError, match="out of memory"):
        ki2i_engine.run_two_phase_edit(
            image_path=bundle["src"],
            output_path=tmp_path / "oom.png",
            prompt="add snow",
            files=bundle["files"],
            device="cuda:0",
            steps=2,
            cfg_scale=1.0,
            seed=42,
            width=64,
            height=64,
            on_empty_cache=cache_phases.append,
            qwen_config=bundle["qwen_cfg"],
            clip_config=bundle["clip_cfg"],
            dit_config=bundle["dit_cfg"],
            vae_config=bundle["vae_cfg"],
        )
    assert calls == 1
    # Even on error, finally releases device cache.
    assert "after_edit" in cache_phases


def test_bench_script_records_vae_tiled_and_supports_in_process_flag():
    import importlib.util
    import sys

    bench_path = Path(__file__).resolve().parents[1] / "scripts" / "bench_kandinsky_i2i.py"
    spec = importlib.util.spec_from_file_location("bench_kandinsky_i2i", bench_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["bench_kandinsky_i2i"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("bench_kandinsky_i2i", None)

    parser = mod.build_parser()
    args = parser.parse_args(["--models-root", "/tmp", "--guide-results", "/tmp", "--in-process"])
    assert args.in_process is True
    assert args.use_flash_attention is None
    args_math = parser.parse_args(
        ["--models-root", "/tmp", "--guide-results", "/tmp", "--no-flash-attention"]
    )
    assert args_math.use_flash_attention is False
    text = bench_path.read_text(encoding="utf-8")
    assert "vae_tiled" in text


def test_mps_sdpa_context_is_unchanged():
    """Mac MPS stays on its default math/MPS SDPA path and never toggles ROCm env."""
    env: dict[str, str] = {}
    with ki2i_engine.sdpa_attention_context(torch.device("mps"), env=env) as using_flash:
        assert using_flash is False
    assert env == {}
