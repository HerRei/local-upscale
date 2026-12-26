"""Regression tests for Kandinsky ImageSR 2.0 on non-native-BF16 CUDA GPUs (Task 182).

Covers:
1. Default compute dtype: FP32 on CUDA GPUs without native BF16 (Turing sm_75, Volta sm_70,
   Pascal sm_61), never FP16; LOCALSR_KANDINSKY_SR_CUDA_DTYPE=bf16 and
   LOCALSR_CUDA_NON_NATIVE_BF16=emulated overrides still work; sm_80+, ROCm, MPS, CPU, and
   Kandinsky VSR remain unchanged.
2. Dtype- and SDPA-aware memory planning: FP32 estimates cover the measured T4 FP32 reserved
   peak (9.932 GiB at 1024 px) with margins while keeping T4 16 GB on resident; emulated BF16
   on Turing covers the measured 12.934 GiB peak; 8 GB Turing cards get a lighter streamed plan
   or a clear refusal; sm_80+, ROCm, and MPS plans are unchanged.
3. CUDA OOM step-down safety net: frees GPU memory outside the except frame, checks host RAM
   before stepping into a streamed plan, retries once on the next lighter plan during both load
   and run_into, and reports the step-down.
"""

from __future__ import annotations

import contextlib
import threading
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest
import torch
from test_kandinsky_sr import BF16, GIB, Q8, StubPipeline, job_data, write_photo

from localsr.core import kandinsky_sr
from localsr.core.inference import InferenceEngine
from localsr.image_models.kandinsky_sr import engine as ksr_engine
from localsr.image_models.kandinsky_sr import lowmem
from localsr.protocol.messages import JobCompleted, LogMessage
from localsr.video_models.kandinsky_vsr import engine as kvsr_engine
from localsr.worker.image_job import ImageJobRunner

RESIDENT = lowmem.LowMemoryPlan()
WHOLE_VAE = lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)
SAVERS = lowmem.LowMemoryPlan(True, 1024, 128, True)
SMALL = lowmem.LowMemoryPlan(True, 512, 64, True)

# Measured Kaggle T4 (16 GB, sm_75, torch 2.15.0+cu132, ImageSR 2.0 Q8, 512 -> 1024 x2,
# creativity 4) peaks:
# - RC2 018664145 (resident): FP32 9.932 GiB reserved / 10303 MiB smi; emulated BF16 12.934 GiB reserved.
# - l/080-rc2 382a272ac forced plans (FP32, efficient SDPA) and emulated-BF16 whole_vae re-check.
MIB = 2**20
T4_FP32_RESERVED_BYTES = int(9.932 * GIB)
T4_EMULATED_BF16_RESERVED_BYTES = int(12.934 * GIB)
T4_FP32_SMI_BYTES = {
    "resident": 10303 * MIB,
    "whole_vae": 6211 * MIB,
    "savers": 4369 * MIB,
    "small": 4011 * MIB,
}
T4_FP32_PLAN_RESERVED_BYTES = {
    "resident": int(9.932 * GIB),
    "whole_vae": int(5.906 * GIB),
    "savers": int(4.107 * GIB),
    "small": int(3.773 * GIB),
}
T4_EMULATED_BF16_WHOLE_VAE_RESERVED_BYTES = int(8.959 * GIB)
T4_EMULATED_BF16_WHOLE_VAE_SMI_BYTES = 9335 * MIB
MIN_SMI_MARGIN_BYTES = int(0.15 * GIB)


def _patch_fake_gpu(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hip: str | None = None,
    devices: dict[int, SimpleNamespace],
    emulated_bf16_devices: set[int] | None = None,
) -> None:
    emulated = set() if emulated_bf16_devices is None else set(emulated_bf16_devices)
    state = {"current": 0}

    @contextlib.contextmanager
    def _on_device(dev):
        previous = state["current"]
        if isinstance(dev, int):
            idx = dev
        else:
            parsed = torch.device(dev)
            idx = previous if parsed.index is None else parsed.index
        state["current"] = idx
        try:
            yield
        finally:
            state["current"] = previous

    def _lookup(idx=None):
        if idx is None:
            return devices[state["current"]]
        if isinstance(idx, int):
            return devices[idx]
        parsed = torch.device(idx)
        return devices[state["current"] if parsed.index is None else parsed.index]

    monkeypatch.setattr(torch.version, "hip", hip, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: len(devices))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: state["current"])
    monkeypatch.setattr(torch.cuda, "device", _on_device)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "get_device_properties", _lookup)
    monkeypatch.setattr(
        torch.cuda,
        "get_device_capability",
        lambda idx=None: (_lookup(idx).major, _lookup(idx).minor),
    )
    monkeypatch.setattr(
        torch.cuda,
        "_check_bf16_tensor_supported",
        lambda idx: idx in emulated,
        raising=False,
    )


def _make_engine() -> InferenceEngine:
    adapter = SimpleNamespace(
        load=lambda *_a, **_k: pytest.fail("a bundle is not loaded as a checkpoint"),
        inspect=lambda *_a, **_k: pytest.fail("a bundle is not inspected as a checkpoint"),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
    )
    return InferenceEngine(adapter)


# Default compute dtype & overrides


def test_turing_volta_pascal_default_fp32_override_bf16_and_unchanged_backends(monkeypatch):
    # Turing sm_75 (T4 / RTX 20xx / GTX 16xx): FP32 by default, never FP16.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    adm_t4 = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert (adm_t4.compute_dtype, adm_t4.vae_dtype) == (torch.float32, torch.float32)

    # Per-engine override selects bf16 on purpose.
    monkeypatch.setenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE", "bf16")
    adm_override = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert (adm_override.compute_dtype, adm_override.vae_dtype) == (torch.bfloat16, torch.bfloat16)

    # FP16 override is still refused loudly.
    monkeypatch.setenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE", "fp16")
    with pytest.raises(ValueError, match="not safe in float16"):
        kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    monkeypatch.delenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE")

    # Global non-native BF16 override still selects emulated bf16 on sm_75.
    monkeypatch.setenv("LOCALSR_CUDA_NON_NATIVE_BF16", "emulated")
    adm_global = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert (adm_global.compute_dtype, adm_global.vae_dtype) == (torch.bfloat16, torch.bfloat16)
    monkeypatch.delenv("LOCALSR_CUDA_NON_NATIVE_BF16")

    # Kandinsky VSR is untouched: still fp16 on sm_75.
    assert kvsr_engine.compute_dtype(torch.device("cuda:0"), "bf16") == torch.float16

    # Volta sm_70 and Pascal sm_61: FP32 by default.
    for major, minor, name in ((7, 0, "Tesla V100"), (6, 1, "GTX 1080")):
        _patch_fake_gpu(
            monkeypatch,
            hip=None,
            devices={0: SimpleNamespace(major=major, minor=minor, name=name)},
            emulated_bf16_devices={0} if major == 7 else set(),
        )
        adm = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
        assert (adm.compute_dtype, adm.vae_dtype) == (torch.float32, torch.float32)

    # Ampere sm_80 and Ada sm_89: native BF16 unchanged.
    for major, minor, name in ((8, 0, "A100"), (8, 9, "NVIDIA L4")):
        _patch_fake_gpu(
            monkeypatch,
            hip=None,
            devices={0: SimpleNamespace(major=major, minor=minor, name=name)},
        )
        adm = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=8 * GIB, ram_free=16 * GIB)
        assert (adm.compute_dtype, adm.vae_dtype) == (torch.bfloat16, torch.bfloat16)

    # ROCm gfx1200 (native BF16) and gfx906 (FP32, never FP16): unchanged.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
        },
    )
    adm_1200 = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=8 * GIB, ram_free=16 * GIB)
    assert (adm_1200.compute_dtype, adm_1200.vae_dtype) == (torch.bfloat16, torch.bfloat16)
    adm_906 = kandinsky_sr.admit(Q8, "cuda:1", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert (adm_906.compute_dtype, adm_906.vae_dtype) == (torch.float32, torch.float32)

    # MPS unchanged -> bfloat16.
    adm_mps = kandinsky_sr.admit(Q8, "mps", "auto", total_ram=16 * GIB, mps_free=10 * GIB)
    assert (adm_mps.compute_dtype, adm_mps.vae_dtype) == (torch.bfloat16, torch.bfloat16)


# Dtype-aware memory estimates & 8 GB / 12 GB / 16 GB Turing behaviour


def test_fp32_and_emulated_bf16_estimates_cover_measured_t4_peaks_and_shrink():
    # FP32 resident estimate covers the measured T4 FP32 reserved peak (9.932 GiB) with margins
    # (1.17x existing overhead -> 11.62 GiB) while staying under T4's 14.5 GiB free budget.
    fp32_resident = lowmem.plan_need_bytes(
        RESIDENT, "resident", quantized=True, device_kind="cuda", compute_dtype="fp32"
    )
    assert fp32_resident >= int(T4_FP32_RESERVED_BYTES * lowmem._OVERHEAD)
    assert fp32_resident < int(14.5 * GIB)

    # Emulated BF16 (math SDPA) resident estimate covers the measured T4 BF16 reserved peak
    # (12.934 GiB) with margins so forced bf16 on 11-12 GB / 16 GB Turing steps down instead of OOMing.
    emulated_bf16_resident = lowmem.plan_need_bytes(
        RESIDENT,
        "resident",
        quantized=True,
        device_kind="cuda",
        compute_dtype="bf16",
        sdpa_kind="math",
    )
    assert emulated_bf16_resident >= int(T4_EMULATED_BF16_RESERVED_BYTES * lowmem._OVERHEAD)

    # Native BF16 steps 8.0 GiB free down to whole_vae and admits resident at Q8.peak_vram_bytes.
    bf16_8g_plan, _ = lowmem.choose_plan(
        8 * GIB,
        quantized=True,
        resident_peak_bytes=Q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
        sdpa_kind="flash",
    )
    assert bf16_8g_plan == WHOLE_VAE
    bf16_resident_plan, bf16_need = lowmem.choose_plan(
        Q8.peak_vram_bytes,
        quantized=True,
        resident_peak_bytes=Q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
        sdpa_kind="flash",
    )
    assert bf16_resident_plan == RESIDENT
    assert bf16_need == Q8.peak_vram_bytes

    # Unquantized BF16 bundle in FP32 doubles transformer weights (~14.75 GiB alone), so a 16 GB
    # T4 steps down to streamed whole_vae instead of assuming the native BF16 11.5 GiB resident peak.
    bf16_fp32_plan, bf16_fp32_need = lowmem.choose_plan(
        int(14.5 * GIB),
        quantized=False,
        resident_peak_bytes=BF16.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="fp32",
    )
    assert bf16_fp32_plan == WHOLE_VAE
    assert bf16_fp32_need <= int(14.5 * GIB)

    # Ladder needs shrink monotonically in FP32 for both Q8 and BF16 bundles.
    for quantized in (True, False):
        needs = [
            lowmem.plan_need_bytes(
                plan, activations, quantized=quantized, device_kind="cuda", compute_dtype="fp32"
            )
            for plan, activations in lowmem.PLAN_LADDER
        ]
        assert needs == sorted(needs, reverse=True)
        assert len(set(needs)) == len(needs)


def test_turing_memory_plan_t4_16gb_resident_12gb_and_8gb_step_down_or_refuse(
    monkeypatch, tmp_path
):
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    monkeypatch.setattr(kandinsky_sr, "runtime_issue", lambda: None)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=12 * GIB)
    )
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")

    calls: list[dict] = []

    def fake_load(*_args, **kwargs):
        calls.append(kwargs)
        p = StubPipeline()
        p.low_memory = kwargs.get("plan")
        p.vae_dtype = kwargs["vae_dtype"]
        return p

    monkeypatch.setattr(ksr_engine, "load_bundle", fake_load)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()

    # T4 16 GB (14.5 GiB free): default FP32 stays resident with >= 11.6 GB need (not 8.0 GB).
    adm_t4 = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=int(14.5 * GIB), ram_free=12 * GIB)
    assert adm_t4.compute_dtype == torch.float32
    lines: list[str] = []
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(14.5 * GIB), "14.5 GB free on cuda:0"),
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_t4, log=lines.append)
    assert calls[-1]["plan"] is None
    assert "memory plan: resident" in lines[-1]
    assert "needs about 8.0 GB" not in lines[-1]

    # 11-12 GB Turing (10.5 GiB free): below FP32 resident peak + margin -> streams whole_vae.
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(10.5 * GIB), "10.5 GB free on cuda:0"),
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_t4)
    assert calls[-1]["plan"] == WHOLE_VAE

    # 8 GB Turing (7.2 GiB free) + 16 GB RAM (11.2 GiB free): lighter streamed plan (whole_vae).
    adm_8gb = kandinsky_sr.admit(
        Q8, "cuda:0", "auto", cuda_free=int(7.2 * GIB), cuda_total=8 * GIB, ram_free=int(11.2 * GIB)
    )
    assert adm_8gb.compute_dtype == torch.float32
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(7.2 * GIB), "7.2 GB free on cuda:0"),
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_8gb)
    assert calls[-1]["plan"] == WHOLE_VAE

    # Busy 8 GB Turing (6.0 GiB free) + 16 GB RAM: steps further down to savers (vae:128).
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(6.0 * GIB), "6.0 GB free on cuda:0"),
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_8gb)
    assert calls[-1]["plan"] == SAVERS

    # 8 GB Turing (7.2 GiB free) + 8 GB RAM (5.6 GiB free): clear host-RAM refusal.
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free RAM"):
        kandinsky_sr.admit(
            Q8,
            "cuda:0",
            "auto",
            cuda_free=int(7.2 * GIB),
            cuda_total=8 * GIB,
            ram_free=int(5.6 * GIB),
            total_ram=8 * GIB,
        )

    # Turing GPU below smallest FP32 plan (2.5 GiB free): clear GPU-memory refusal.
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free graphics memory"):
        kandinsky_sr.admit(
            Q8, "cuda:0", "auto", cuda_free=int(2.5 * GIB), cuda_total=8 * GIB, ram_free=16 * GIB
        )

    # preview_photo_plans matches the exact FP32 Turing plan on 16 GB, 8 GB, and 8 GB+8 GB RAM.
    prev_t4 = {
        r["model_id"]: r
        for r in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=12 * GIB,
            device_total=16 * GIB,
            device_free=int(14.5 * GIB),
        )
    }
    assert prev_t4["kandinsky_imagesr_2_q8"]["admitted"] is True
    assert prev_t4["kandinsky_imagesr_2_q8"]["plan"] == "resident"
    assert prev_t4["kandinsky_imagesr_2_q8"]["required_bytes"] >= int(
        T4_FP32_RESERVED_BYTES * lowmem._OVERHEAD
    )

    prev_8_16 = {
        r["model_id"]: r
        for r in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=8 * GIB,
            device_free=int(7.2 * GIB),
        )
    }
    assert prev_8_16["kandinsky_imagesr_2_q8"]["admitted"] is True
    assert prev_8_16["kandinsky_imagesr_2_q8"]["plan"] == str(WHOLE_VAE)
    assert prev_8_16["kandinsky_imagesr_2_q8"]["runs_in_parts"] is True
    assert prev_8_16["kandinsky_imagesr_2_q8"]["uses_host_ram"] is True

    prev_8_8 = {
        r["model_id"]: r
        for r in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=8 * GIB,
            ram_free=int(5.6 * GIB),
            device_total=8 * GIB,
            device_free=int(7.2 * GIB),
        )
    }
    assert prev_8_8["kandinsky_imagesr_2_q8"]["admitted"] is False
    assert prev_8_8["kandinsky_imagesr_2_q8"]["reason_code"] == "host_shortage"

    # Forced emulated BF16 on T4 16 GB (14.5 GiB free) steps down to whole_vae instead of risking OOM.
    monkeypatch.setenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE", "bf16")
    adm_bf16 = kandinsky_sr.admit(
        Q8, "cuda:0", "auto", cuda_free=int(14.5 * GIB), ram_free=12 * GIB
    )
    assert adm_bf16.compute_dtype == torch.bfloat16
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(14.5 * GIB), "14.5 GB free on cuda:0"),
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_bf16)
    assert calls[-1]["plan"] == WHOLE_VAE
    monkeypatch.delenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE")

    # Ampere sm_80 with Q8.peak_vram_bytes free gets native BF16 resident, while 8.0 GiB steps
    # down to whole_vae (disable the sm_80+ stream-Q8 speed preference to verify the threshold).
    monkeypatch.setenv("LOCALSR_CUDA_IMAGESR_STREAM_Q8", "0")
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=0, name="A100")}
    )
    adm_sm80_8g = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=8 * GIB, ram_free=12 * GIB)
    assert adm_sm80_8g.compute_dtype == torch.bfloat16
    monkeypatch.setattr(
        kandinsky_sr, "memory_reading", lambda _d, held_bytes=0: (8 * GIB, "8.0 GB free on cuda:0")
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_sm80_8g)
    assert calls[-1]["plan"] == WHOLE_VAE

    adm_sm80 = kandinsky_sr.admit(
        Q8, "cuda:0", "auto", cuda_free=Q8.peak_vram_bytes, ram_free=12 * GIB
    )
    assert adm_sm80.compute_dtype == torch.bfloat16
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (Q8.peak_vram_bytes, "8.8 GB free on cuda:0"),
    )
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_sm80)
    assert calls[-1]["plan"] is None
    monkeypatch.delenv("LOCALSR_CUDA_IMAGESR_STREAM_Q8")


def test_can_keep_resident_uses_fp32_peak_headroom_on_turing(monkeypatch):
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    cuda0 = torch.device("cuda:0")
    bf16_headroom = Q8.peak_vram_bytes - kandinsky_sr.bundle_weights_bytes(Q8)
    # On sm_75 FP32, the old BF16 8.0 GiB headroom is NOT enough to keep the bundle resident.
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "cuda:0",
        "auto",
        loaded_device=cuda0,
        loaded_compute_dtype=torch.float32,
        loaded_vae_dtype=torch.float32,
        preprocess_peak_bytes=1000 * 1024**2,
        free_memory=bf16_headroom,
        empty_cache=lambda _d: None,
    )
    # With enough free VRAM above the FP32 resident peak, it can stay resident.
    assert kandinsky_sr.can_keep_resident(
        Q8,
        "cuda:0",
        "auto",
        loaded_device=cuda0,
        loaded_compute_dtype=torch.float32,
        loaded_vae_dtype=torch.float32,
        preprocess_peak_bytes=1000 * 1024**2,
        free_memory=10 * GIB,
        empty_cache=lambda _d: None,
    )


# CUDA OOM step-down safety net


def test_next_smaller_plan_walks_cuda_ladder():
    assert lowmem.next_smaller_plan(RESIDENT, device_kind="cuda", quantized=True) == WHOLE_VAE
    assert lowmem.next_smaller_plan(WHOLE_VAE, device_kind="cuda", quantized=True) == SAVERS
    assert lowmem.next_smaller_plan(SAVERS, device_kind="cuda", quantized=True) == SMALL
    assert lowmem.next_smaller_plan(SMALL, device_kind="cuda", quantized=True) is None


def test_load_oom_steps_down_once_flushes_cache_and_checks_host_ram(monkeypatch, tmp_path):
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    host = {"available": 12 * GIB}
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=16 * GIB, available=host["available"]),
    )
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(14.5 * GIB), "14.5 GB free on cuda:0"),
    )
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d=0: (int(14.5 * GIB), 16 * GIB))
    flushes: list[str] = []
    monkeypatch.setattr(kandinsky_sr, "empty_device_cache", flushes.append)

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    adm = kandinsky_sr.Admission(
        torch.device("cuda:0"), torch.float32, torch.float32, "kandinsky-cuda"
    )

    attempts: list[object] = []

    def oom_once(*_args, **kwargs):
        attempts.append(kwargs.get("plan"))
        if len(attempts) == 1:
            raise RuntimeError("CUDA out of memory. Tried to allocate 512.00 MiB")
        p = StubPipeline()
        p.low_memory = kwargs.get("plan")
        p.vae_dtype = kwargs["vae_dtype"]
        return p

    monkeypatch.setattr(ksr_engine, "load_bundle", oom_once)
    lines: list[str] = []
    pipeline = kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm, log=lines.append)
    assert attempts == [None, WHOLE_VAE]
    assert flushes == ["cuda:0"]
    assert pipeline.low_memory == WHOLE_VAE
    assert getattr(pipeline, "step_downs", None) == [
        {"from_plan": "resident", "to_plan": str(WHOLE_VAE), "reason": "out_of_memory"}
    ]
    assert any("ran out of graphics memory" in line and "stepping down" in line for line in lines)

    # Single-retry cap: if the stepped-down attempt also OOMs, re-raise without looping further.
    attempts.clear()

    def always_oom(*_args, **kwargs):
        attempts.append(kwargs.get("plan"))
        raise RuntimeError("CUDA out of memory.")

    monkeypatch.setattr(ksr_engine, "load_bundle", always_oom)
    with pytest.raises(RuntimeError, match="CUDA out of memory"):
        kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm)
    assert attempts == [None, WHOLE_VAE]

    # Insufficient host RAM blocks stepping from resident into a streamed plan.
    attempts.clear()
    host["available"] = 4 * GIB
    with pytest.raises(RuntimeError, match="CUDA out of memory"):
        kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm)
    assert attempts == [None]


def test_image_job_run_into_cuda_oom_steps_down_reloads_and_adds_note(monkeypatch, tmp_path):
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=12 * GIB)
    )
    monkeypatch.setattr(
        kandinsky_sr,
        "memory_reading",
        lambda _d, held_bytes=0: (int(14.5 * GIB), "14.5 GB free on cuda:0"),
    )
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d=0: (int(14.5 * GIB), 16 * GIB))
    monkeypatch.setattr(kandinsky_sr, "verify_bundle", lambda _m, supplied, **_: Path(supplied))
    monkeypatch.setattr(
        kandinsky_sr,
        "admit",
        lambda *_a, **_k: kandinsky_sr.Admission(
            torch.device("cuda:0"), torch.float32, torch.float32, "kandinsky-cuda"
        ),
    )

    flushes: list[str] = []
    monkeypatch.setattr(kandinsky_sr, "empty_device_cache", flushes.append)

    loaded_plans: list[object] = []

    def fake_load_bundle(*_args, **kwargs):
        plan = kwargs.get("plan")
        loaded_plans.append(plan)
        if plan is None:
            p = StubPipeline(fail_at=1, error=RuntimeError("CUDA out of memory."))
        else:
            p = StubPipeline()
        p.low_memory = plan
        p.vae_dtype = kwargs["vae_dtype"]
        return p

    monkeypatch.setattr(ksr_engine, "load_bundle", fake_load_bundle)

    source = tmp_path / "in.png"
    write_photo(source)
    emitted: list = []
    engine = _make_engine()
    runner = ImageJobRunner(
        engine=engine,
        model_adapter=engine.model_adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _p: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False, flush=lambda: None
        ),
    )
    data = job_data(tmp_path, source, scale=2)
    data["device"] = "cuda:0"
    runner.run("ksr-oom", data)

    assert loaded_plans == [None, WHOLE_VAE]
    assert "cuda:0" in flushes
    completed = [m for m in emitted if isinstance(m, JobCompleted)]
    assert len(completed) == 1
    assert "stepped down" in completed[0].notes.lower()
    assert str(WHOLE_VAE) in completed[0].notes
    logs = [m.message for m in emitted if isinstance(m, LogMessage)]
    assert any("ran out of graphics memory" in line and "stepping down" in line for line in logs)


# Task 184: decode-stage allocator headroom, emulated-BF16 whole_vae, 6/4 GB Turing planning


def test_fp32_cuda_estimates_cover_t4_smi_peaks_with_margin():
    for plan, activations in lowmem.PLAN_LADDER:
        est = lowmem.plan_need_bytes(
            plan,
            activations,
            quantized=True,
            device_kind="cuda",
            compute_dtype="fp32",
            sdpa_kind="efficient",
        )
        assert est >= T4_FP32_SMI_BYTES[activations] + MIN_SMI_MARGIN_BYTES, (
            f"{activations}: estimate {est / GIB:.3f} GiB does not cover "
            f"smi {T4_FP32_SMI_BYTES[activations] / GIB:.3f} GiB + 0.15 GiB"
        )
        assert est >= T4_FP32_PLAN_RESERVED_BYTES[activations]

    # Resident estimate stays at 11.67 GiB (not inflated by a global factor).
    resident_est = lowmem.plan_need_bytes(
        RESIDENT,
        "resident",
        quantized=True,
        device_kind="cuda",
        compute_dtype="fp32",
        sdpa_kind="efficient",
    )
    assert resident_est == int((4086 + 320 + 5810) * lowmem._OVERHEAD * MIB)


def test_emulated_bf16_estimates_cover_t4_whole_vae_and_scale_monotonically():
    emulated_needs = {
        activations: lowmem.plan_need_bytes(
            plan,
            activations,
            quantized=True,
            device_kind="cuda",
            compute_dtype="bf16",
            sdpa_kind="math",
        )
        for plan, activations in lowmem.PLAN_LADDER
    }
    assert emulated_needs["resident"] == int((4047 + 160 + 9038) * lowmem._OVERHEAD * MIB)
    assert emulated_needs["whole_vae"] >= T4_EMULATED_BF16_WHOLE_VAE_RESERVED_BYTES
    assert (
        emulated_needs["whole_vae"] >= T4_EMULATED_BF16_WHOLE_VAE_SMI_BYTES + MIN_SMI_MARGIN_BYTES
    )
    # T4 16 GB (14.5 GiB free) still fits whole_vae when bf16 is forced.
    assert emulated_needs["whole_vae"] < int(14.5 * GIB)

    ordered = [emulated_needs[act] for _, act in lowmem.PLAN_LADDER]
    assert ordered == sorted(ordered, reverse=True)
    assert len(set(ordered)) == len(ordered)

    # Emulated-BF16 savers/small are scaled well above native-BF16 estimates.
    for plan, activations in lowmem.PLAN_LADDER[1:]:
        native = lowmem.plan_need_bytes(
            plan,
            activations,
            quantized=True,
            device_kind="cuda",
            compute_dtype="bf16",
            sdpa_kind="flash",
        )
        assert emulated_needs[activations] > native

    # Unquantized BF16 bundle under emulated BF16 also shrinks monotonically.
    bf16_ordered = [
        lowmem.plan_need_bytes(
            plan,
            activations,
            quantized=False,
            device_kind="cuda",
            compute_dtype="bf16",
            sdpa_kind="math",
        )
        for plan, activations in lowmem.PLAN_LADDER
    ]
    assert bf16_ordered == sorted(bf16_ordered, reverse=True)
    assert len(set(bf16_ordered)) == len(bf16_ordered)


def test_turing_tier_planning_16_12_8_6_4gb_and_catalog_text(monkeypatch, tmp_path):
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    monkeypatch.setattr(kandinsky_sr, "runtime_issue", lambda: None)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=12 * GIB)
    )
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")

    calls: list[dict] = []

    def fake_load(*_args, **kwargs):
        calls.append(kwargs)
        p = StubPipeline()
        p.low_memory = kwargs.get("plan")
        p.vae_dtype = kwargs["vae_dtype"]
        return p

    monkeypatch.setattr(ksr_engine, "load_bundle", fake_load)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()

    # 16 / 12 / 8 / 6 GB Turing tiers (90% free VRAM, 16 GB host RAM / 11.2 GiB free):
    # - 16 GB (14.5 GiB free) -> resident
    # - 12 GB (10.5 GiB free) -> whole_vae
    # - 8 GB (7.2 GiB free) -> whole_vae
    # - 6 GB (5.4 GiB free) -> savers
    # - busy 6 GB (4.5 GiB free) -> small
    tier_expectations = [
        (16, 14.5, RESIDENT),
        (12, 10.5, WHOLE_VAE),
        (8, 7.2, WHOLE_VAE),
        (6, 5.4, SAVERS),
        (6, 4.5, SMALL),
    ]
    for total_gb, free_gib, expected_plan in tier_expectations:
        adm = kandinsky_sr.admit(
            Q8,
            "cuda:0",
            "auto",
            cuda_total=total_gb * GIB,
            cuda_free=int(free_gib * GIB),
            ram_free=int(11.2 * GIB),
        )
        assert adm.compute_dtype == torch.float32
        monkeypatch.setattr(
            kandinsky_sr,
            "memory_reading",
            lambda _d, held_bytes=0, f=free_gib: (int(f * GIB), f"{f:.1f} GB free on cuda:0"),
        )
        kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm)
        assert calls[-1]["plan"] == (None if expected_plan.is_resident else expected_plan)

        preview = {
            r["model_id"]: r
            for r in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=16 * GIB,
                ram_free=int(11.2 * GIB),
                device_total=total_gb * GIB,
                device_free=int(free_gib * GIB),
            )
        }["kandinsky_imagesr_2_q8"]
        assert preview["admitted"] is True
        assert preview["plan"] == str(expected_plan)

    # Busy 6 GB Turing (3.5 GiB free): card is big enough overall, but currently too busy.
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"4\.4 GB.*3\.5 GB"):
        kandinsky_sr.admit(
            Q8,
            "cuda:0",
            "auto",
            cuda_total=6 * GIB,
            cuda_free=int(3.5 * GIB),
            ram_free=int(11.2 * GIB),
        )
    prev_busy_6 = {
        r["model_id"]: r
        for r in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=6 * GIB,
            device_free=int(3.5 * GIB),
        )
    }["kandinsky_imagesr_2_q8"]
    assert prev_busy_6["admitted"] is False
    assert prev_busy_6["reason_code"] == "busy_gpu"
    assert prev_busy_6["required_bytes"] >= T4_FP32_SMI_BYTES["small"] + MIN_SMI_MARGIN_BYTES
    assert prev_busy_6["available_bytes"] == int(3.5 * GIB)

    # 4 GB Turing (4 GiB total, 3.5 GiB or even 4.0 GiB free): no FP32 plan fits -> refuse up front
    # with needed vs available memory instead of starting a plan that OOMs.
    for free_gib in (3.5, 4.0):
        with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"4\.\d GB.*4 GB"):
            kandinsky_sr.admit(
                Q8,
                "cuda:0",
                "auto",
                cuda_total=4 * GIB,
                cuda_free=int(free_gib * GIB),
                ram_free=int(11.2 * GIB),
            )
    # Without cuda_total, admit still refuses via free-VRAM check with needed vs available memory.
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"4\.4 GB.*3\.5 GB"):
        kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=int(3.5 * GIB), ram_free=int(11.2 * GIB))
    prev_4gb = {
        r["model_id"]: r
        for r in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=4 * GIB,
            device_free=int(3.5 * GIB),
        )
    }["kandinsky_imagesr_2_q8"]
    assert prev_4gb["admitted"] is False
    assert prev_4gb["reason_code"] == "installed_gpu_too_small"
    assert prev_4gb["required_bytes"] >= T4_FP32_SMI_BYTES["small"] + MIN_SMI_MARGIN_BYTES
    assert prev_4gb["available_bytes"] == 4 * GIB

    # Catalog hardware description states the 6 GB requirement for older NVIDIA cards without native BF16.
    assert "6 GB" in Q8.description and "BF16" in Q8.description


def test_native_bf16_rocm_mps_and_cpu_estimates_snapshot_unchanged(monkeypatch):
    # Exact snapshot of native-BF16 CUDA (sm_80+) and ROCm (sdpa=None) Q8 estimates.
    expected_bf16_q8 = {
        "resident": int((4047 + 160 + 2826) * 1.17 * MIB),
        "whole_vae": int((10.4 + 2 * 80.7 + 160 + 2562) * 1.17 * MIB),
        "savers": int((10.4 + 2 * 80.7 + 160 + 1547) * 1.17 * MIB),
        "small": int((10.4 + 2 * 80.7 + 160 + 1291) * 1.17 * MIB),
    }
    for sdpa_kind in ("flash", "efficient", None):
        for plan, activations in lowmem.PLAN_LADDER:
            assert (
                lowmem.plan_need_bytes(
                    plan,
                    activations,
                    quantized=True,
                    device_kind="cuda",
                    compute_dtype="bf16",
                    sdpa_kind=sdpa_kind,
                )
                == expected_bf16_q8[activations]
            )

    # Exact snapshot of MPS Q8 estimates.
    expected_mps_q8 = {
        "resident": 9737 * MIB,
        "whole_vae": 6144 * MIB,
        "vaedec128": 4608 * MIB,
        "small": 4096 * MIB,
        "tiled": 3584 * MIB,
    }
    for plan, activations in lowmem.plan_ladder("mps", quantized=True):
        assert (
            lowmem.plan_need_bytes(plan, activations, quantized=True, device_kind="mps")
            == expected_mps_q8[activations]
        )

    # Exact snapshot of CPU Q8 estimates.
    expected_cpu_q8 = {
        "resident": int((4047 + 39 + 320 + 3075) * 1.17 * MIB),
        "savers": int((4047 + 39 + 320 + 2249) * 1.17 * MIB),
    }
    for plan, activations in lowmem.plan_ladder("cpu", quantized=True):
        assert (
            lowmem.plan_need_bytes(plan, activations, quantized=True, device_kind="cpu")
            == expected_cpu_q8[activations]
        )

    # Native-BF16 4 GB card (Ampere sm_86, RTX 3050 4 GB) still admits Q8 on whole_vae (3.31 GiB).
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=6, name="RTX 3050")}
    )
    monkeypatch.setattr(kandinsky_sr, "runtime_issue", lambda: None)
    adm_3050 = kandinsky_sr.admit(
        Q8,
        "cuda:0",
        "auto",
        cuda_total=4 * GIB,
        cuda_free=int(3.5 * GIB),
        ram_free=int(11.2 * GIB),
    )
    assert adm_3050.compute_dtype == torch.bfloat16
    prev_3050 = {
        r["model_id"]: r
        for r in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=4 * GIB,
            device_free=int(3.5 * GIB),
        )
    }["kandinsky_imagesr_2_q8"]
    assert prev_3050["admitted"] is True
    assert prev_3050["plan"] == str(WHOLE_VAE)
