"""Regression tests for ROCm integrated APU memory, gfx906 im2col floors, and SeedVR2 state."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import psutil
import pytest
import torch

from localsr.core import kandinsky_sr, seedvr2_photo, video_memory, vosr_sr
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.image_models.kandinsky_sr import lowmem
from localsr.video_models.flashvsr import engine as flashvsr_engine
from localsr.video_models.kandinsky_vsr import engine as kvsr_engine
from localsr.video_models.seedvr2 import engine as seedvr2_engine
from localsr.video_models.seedvr2.vendor.optimization import memory_manager as seedvr2_mem

GIB = 1024**3
MIB = 1024**2
Q8_ID = "kandinsky_imagesr_2_q8"
FLASH_ID = "kandinsky_imagesr_2_flash_q8"


def _patch_rocm_devices(
    monkeypatch: pytest.MonkeyPatch,
    *,
    devices: dict[int, SimpleNamespace],
    mem_by_index: dict[int, tuple[int, int]],
    ram_total: int = 32 * GIB,
    ram_available: int = 24 * GIB,
    hip: str | None = "7.2",
) -> None:
    state = {"current": 0}

    @contextmanager
    def _on_device(idx: int):
        prev = state["current"]
        state["current"] = idx
        try:
            yield
        finally:
            state["current"] = prev

    def _index(dev=None) -> int:
        if dev is None:
            return state["current"]
        if isinstance(dev, int):
            return dev
        parsed = torch.device(dev)
        return state["current"] if parsed.index is None else parsed.index

    monkeypatch.setattr(torch.version, "hip", hip, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: len(devices))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: state["current"])
    monkeypatch.setattr(torch.cuda, "device", _on_device)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _d=0: 0)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _d=0: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _d=0: 0)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda dev=None: mem_by_index[_index(dev)])
    monkeypatch.setattr(torch.cuda, "get_device_properties", lambda dev=None: devices[_index(dev)])
    monkeypatch.setattr(
        torch.cuda,
        "get_device_capability",
        lambda dev=None: (devices[_index(dev)].major, devices[_index(dev)].minor),
    )
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda **_kw: True, raising=False)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(
            total=ram_total, available=ram_available, used=ram_total - ram_available
        ),
    )


def test_integrated_rocm_apu_effective_mem_get_info_and_video_planners(monkeypatch):
    _patch_rocm_devices(
        monkeypatch,
        devices={
            0: SimpleNamespace(
                name="AMD Radeon 890M",
                gcnArchName="gfx1150",
                major=11,
                minor=5,
                is_integrated=True,
            ),
            1: SimpleNamespace(
                name="AMD Radeon RX 9060 XT",
                gcnArchName="gfx1200",
                major=12,
                minor=0,
                is_integrated=False,
            ),
        },
        mem_by_index={
            0: (400 * MIB, 512 * MIB),
            1: (12 * GIB, 16 * GIB),
        },
        ram_total=32 * GIB,
        ram_available=20 * GIB,
    )

    assert video_memory.cuda_effective_mem_get_info(0) == (10 * GIB, 32 * GIB)
    assert video_memory.cuda_effective_mem_get_info("cuda:0") == (10 * GIB, 32 * GIB)
    assert video_memory.cuda_effective_mem_get_info("cuda:1") == (12 * GIB, 16 * GIB)

    reading = video_memory.read_memory("cuda:0")
    assert reading["device_total_memory"] == 32 * GIB
    assert reading["device_free_memory"] == 10 * GIB

    assert seedvr2_photo.device_memory("cuda:0") == (32 * GIB, 10 * GIB)

    vram_info = seedvr2_mem.get_basic_vram_info(torch.device("cuda:0"))
    assert vram_info == {"free_gb": 10.0, "total_gb": 32.0}

    assert flashvsr_engine.rocm_free_memory_bytes("cuda:0") == 10 * GIB
    assert kvsr_engine.free_memory(torch.device("cuda:0"))[0] == 10 * GIB


def test_integrated_rocm_apu_admits_photo_generative_planners(monkeypatch, tmp_path):
    _patch_rocm_devices(
        monkeypatch,
        devices={
            0: SimpleNamespace(
                name="AMD Radeon 890M",
                gcnArchName="gfx1150",
                major=11,
                minor=5,
                is_integrated=True,
            )
        },
        mem_by_index={0: (400 * MIB, 512 * MIB)},
        ram_total=32 * GIB,
        ram_available=24 * GIB,
    )
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")

    q8 = PHOTO_CATALOG_BY_ID[Q8_ID]
    free, reason = kandinsky_sr.memory_reading("cuda:0")
    assert free == 12 * GIB and "cuda:0" in reason

    admission = kandinsky_sr.admit(q8, "cuda:0", "auto")
    assert admission.device == torch.device("cuda:0")

    assert kandinsky_sr.can_keep_resident(
        q8,
        "cuda:0",
        "auto",
        loaded_device=torch.device("cuda:0"),
        cuda_bf16=True,
        empty_cache=lambda _: None,
    )

    entries = {
        item["model_id"]: item
        for item in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            model_ids=[Q8_ID, vosr_sr.MODEL_ID],
            output_shape=(2048, 2048),
        )
    }
    assert entries[Q8_ID]["admitted"] is True
    assert entries[Q8_ID]["available_bytes"] == 12 * GIB
    assert entries[vosr_sr.MODEL_ID]["admitted"] is True

    loaded_calls: list[dict] = []
    vosr_model = PHOTO_CATALOG_BY_ID[vosr_sr.MODEL_ID]
    monkeypatch.setattr(vosr_sr, "runtime_issue", lambda: None)
    monkeypatch.setattr(vosr_sr, "configure_device", lambda _dev: (torch.bfloat16, False))
    monkeypatch.setattr(
        "localsr.image_models.vosr.engine.load_bundle",
        lambda paths, target, dtype, **kw: loaded_calls.append(dict(kw, target=target)) or object(),
    )
    fake_engine = SimpleNamespace(
        release_gpu_memory_limit=lambda _dev: None,
        loaded_entry=lambda _key: None,
        release_model=lambda _key: None,
        keep_loaded=lambda *_args: None,
    )
    vosr_sr.load(fake_engine, vosr_model, tmp_path, "cuda:0", 2048, 2048)
    assert len(loaded_calls) == 1
    assert loaded_calls[0]["offload"] is False


def test_gfx906_disables_im2col_floors_when_miopen_gemm_env_is_unset(monkeypatch):
    _patch_rocm_devices(
        monkeypatch,
        devices={
            0: SimpleNamespace(
                name="AMD Radeon RX 9060 XT",
                gcnArchName="gfx1200",
                major=12,
                minor=0,
                is_integrated=False,
            ),
            1: SimpleNamespace(
                name="AMD Radeon VII",
                gcnArchName="gfx906:sramecc+:xnack-",
                major=9,
                minor=0,
                is_integrated=False,
            ),
        },
        mem_by_index={
            0: (15 * GIB, 16 * GIB),
            1: (15 * GIB, 16 * GIB),
        },
    )
    monkeypatch.setattr(
        torch.cuda,
        "_check_bf16_tensor_supported",
        lambda idx=0: idx == 1,
        raising=False,
    )
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)

    # Current device is cuda:0 (gfx1200): im2col stays active on cuda:0, inactive on cuda:1 (gfx906).
    assert lowmem._rocm_im2col_active("cuda:0") is True
    assert lowmem._rocm_im2col_active("cuda", 0) is True
    assert lowmem._rocm_im2col_active("cuda:1") is False
    assert lowmem._rocm_im2col_active("cuda", 1) is False

    # Explicit user override MIOPEN_DEBUG_CONV_GEMM=1 still turns im2col on even on gfx906.
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "1")
    assert lowmem._rocm_im2col_active("cuda:1") is True
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    assert lowmem._rocm_im2col_active("cuda:0") is False
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)

    q8 = PHOTO_CATALOG_BY_ID[Q8_ID]
    flash = PHOTO_CATALOG_BY_ID[FLASH_ID]

    entries_vii = {
        item["model_id"]: item
        for item in kandinsky_sr.preview_photo_plans(
            "cuda:1",
            model_ids=[Q8_ID, FLASH_ID],
            output_shape=(1024, 1024),
        )
    }
    assert entries_vii[FLASH_ID]["admitted"] is True
    assert entries_vii[FLASH_ID]["plan"] == "resident"
    assert entries_vii[FLASH_ID]["runs_in_parts"] is False
    assert entries_vii[FLASH_ID]["may_change_seams"] is False
    assert entries_vii[FLASH_ID]["required_bytes"] < 8 * GIB

    assert entries_vii[Q8_ID]["admitted"] is True
    assert "vae:" not in entries_vii[Q8_ID]["plan"]

    # Meanwhile cuda:0 (gfx1200) on the same host still keeps the im2col floor and 512 px Flash tiles.
    (flash_9060,) = kandinsky_sr.preview_photo_plans(
        "cuda:0",
        model_ids=[FLASH_ID],
        output_shape=(1024, 1024),
    )
    assert flash_9060["plan"] == "vae_tile:512"
    assert flash_9060["required_bytes"] >= int(9.75 * GIB)

    choice_q8_vii = kandinsky_sr.choose_memory_plan(
        q8, "cuda:1", 15 * GIB, "test", compute_dtype="fp32"
    )
    assert choice_q8_vii.plan.vae_band_rows is None
    choice_vii = kandinsky_sr.choose_memory_plan(
        flash, "cuda:1", 8 * GIB, "test", compute_dtype="fp16", output_shape=(1024, 1024)
    )
    assert choice_vii.plan.is_resident
    kandinsky_sr.admit(
        flash,
        "cuda:1",
        "auto",
        cuda_total=16 * GIB,
        cuda_free=8 * GIB,
        ram_free=16 * GIB,
        output_shape=(1024, 1024),
    )


@pytest.mark.skipif(
    video_memory.GIB <= 0 or seedvr2_photo.runtime_issue() is not None,
    reason="SeedVR2 runtime dependencies unavailable",
)
def test_seedvr2_process_frames_clears_transient_ctx_after_cancelled_preview(monkeypatch):
    engine = seedvr2_engine.SeedVR2Engine.__new__(seedvr2_engine.SeedVR2Engine)
    engine.device = "cpu"
    engine._mlx_vae_enabled = False
    engine._mlx_dit_enabled = False
    engine.ctx = {
        "dit_device": torch.device("cpu"),
        "vae_device": torch.device("cpu"),
        "compute_dtype": torch.float32,
        "text_embeds": {"pos": True},
    }
    engine.runner = object()
    engine.debug = seedvr2_engine.Debug(enabled=False)

    cancel = threading.Event()

    def cancelling_encode(_runner, **kwargs):
        ctx = kwargs["ctx"]
        ctx["all_latents"] = [torch.ones((1, 16, 1, 8, 8))]
        ctx["all_upscaled_latents"] = [torch.ones((1, 16, 1, 8, 8))]
        ctx["all_ori_lengths"] = [1]
        ctx["all_alpha_channels"] = [torch.ones((1, 64, 64, 1))]
        ctx["all_input_rgb"] = [torch.ones((1, 64, 64, 3))]
        ctx["decode_batch_info"] = [(0, 1)]
        ctx["total_padding_removed"] = 0
        ctx["batch_metadata"] = [(0, 1, 0)]
        ctx["input_images"] = kwargs["images"]
        cancel.set()
        raise seedvr2_engine.SeedVR2CancelledError("preview cancelled")

    monkeypatch.setattr(seedvr2_engine, "encode_all_batches", cancelling_encode)

    landscape = np.zeros((36, 64, 3), dtype=np.uint8)
    with pytest.raises(seedvr2_engine.SeedVR2CancelledError):
        engine.process_frames([landscape], resolution=72, batch_size=1, cancel_event=cancel)

    stale_keys = (
        "video_transform",
        "true_target_dims",
        "all_latents",
        "all_upscaled_latents",
        "all_ori_lengths",
        "all_alpha_channels",
        "all_input_rgb",
        "decode_batch_info",
        "total_padding_removed",
        "batch_metadata",
        "input_images",
    )
    for key in stale_keys:
        assert key not in engine.ctx, f"leaked transient key {key!r} after cancelled preview"
    assert engine.ctx["final_video"] is None

    observed_dims: list[tuple[int, int]] = []
    observed_transformed_shapes: list[tuple[int, ...]] = []

    def ok_encode(_runner, **kwargs):
        ctx = kwargs["ctx"]
        observed_dims.append(ctx["true_target_dims"])
        sample = kwargs["images"].permute(0, 3, 1, 2)
        observed_transformed_shapes.append(tuple(ctx["video_transform"](sample).shape))
        return ctx

    monkeypatch.setattr(seedvr2_engine, "encode_all_batches", ok_encode)
    monkeypatch.setattr(seedvr2_engine, "upscale_all_batches", lambda _r, **kw: kw["ctx"])
    monkeypatch.setattr(seedvr2_engine, "decode_all_batches", lambda _r, **kw: kw["ctx"])

    def ok_post(**kwargs):
        ctx = kwargs["ctx"]
        h, w = ctx["true_target_dims"]
        ctx["final_video"] = torch.full((1, h, w, 3), 0.5, dtype=torch.float32)
        return ctx

    monkeypatch.setattr(seedvr2_engine, "postprocess_all_batches", ok_post)

    portrait = np.zeros((64, 32, 3), dtype=np.uint8)
    result = engine.process_frames([portrait], resolution=32, batch_size=1)
    assert observed_dims == [(64, 32)]
    assert observed_transformed_shapes == [(3, 1, 64, 32)]
    assert result[0].shape == (64, 32, 3)


def test_seedvr2_photo_untiled_panorama_passes_full_output_dimensions():
    seen: list[dict] = []

    class FakeEngine:
        def __init__(self, bundle_dir, device, precision, **kwargs):
            seen.append(dict(kwargs, calls=[]))

        def process_frames(self, frames, **kwargs):
            seen[-1]["calls"].append(frames[0].shape[:2])
            return [frames[0]]

        def close(self):
            pass

    # 300 x 4000 landscape panorama at 1x = 1.2 MP, which fits in one untiled pass on 16 GiB VRAM.
    panorama = np.zeros((300, 4000, 3), dtype=np.uint8)
    out = seedvr2_photo.recover_photo(
        panorama,
        1,
        bundle_dir="/bundle",
        device="cuda:0",
        engine_factory=FakeEngine,
        memory=(16 * GIB, 15 * GIB),
    )
    assert out.shape == (300, 4000, 3)
    assert seen[0]["calls"] == [(300, 4000)]
    assert seen[0]["output_size"] == (4000, 300)

    # 4000 x 300 tall portrait at 1x = 1.2 MP untiled pass -> (width, height) = (300, 4000).
    seen.clear()
    tall = np.zeros((4000, 300, 3), dtype=np.uint8)
    out_tall = seedvr2_photo.recover_photo(
        tall,
        1,
        bundle_dir="/bundle",
        device="cuda:0",
        engine_factory=FakeEngine,
        memory=(16 * GIB, 15 * GIB),
    )
    assert out_tall.shape == (4000, 300, 3)
    assert seen[0]["calls"] == [(4000, 300)]
    assert seen[0]["output_size"] == (300, 4000)
