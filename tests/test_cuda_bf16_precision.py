"""Unit tests for native CUDA/ROCm BF16 detection, per-engine fallback policy, and output guards."""

from __future__ import annotations

import os
from contextlib import contextmanager
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core import kandinsky_sr, vosr_sr
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.image_models.kandinsky_i2i import engine as ki2i_engine
from localsr.image_models.kandinsky_sr import engine as ksr_engine
from localsr.video_models.flashvsr import engine as flashvsr_engine
from localsr.video_models.kandinsky_vsr import engine as kvsr_engine

GIB = 1024**3
KSR_Q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
KSR_BF16 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_bf16"]


def _patch_fake_gpu(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hip: str | None = None,
    devices: dict[int, SimpleNamespace] | None = None,
    emulated_bf16_devices: set[int] | None = None,
    default_index: int = 0,
) -> dict[str, int]:
    """Patch torch.cuda/torch.version to simulate specific CUDA or ROCm GPU capabilities.

    Leaves PyTorch's real ``torch.cuda.is_bf16_supported`` logic intact where possible by
    controlling ``is_available``, ``current_device``, ``get_device_properties``, ``device``,
    and ``_check_bf16_tensor_supported``.
    """
    if devices is None:
        devices = {0: SimpleNamespace(major=8, minor=9, name="NVIDIA L4")}
    emulated = set() if emulated_bf16_devices is None else set(emulated_bf16_devices)
    state = {"current": default_index}

    @contextmanager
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

    monkeypatch.setattr(torch.version, "hip", hip, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device_count", lambda: len(devices))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: state["current"])
    monkeypatch.setattr(torch.cuda, "device", _on_device)
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda idx=None: devices[
            state["current"]
            if idx is None
            else torch.device(idx).index
            if not isinstance(idx, int)
            else idx
        ],
    )
    monkeypatch.setattr(
        torch.cuda,
        "_check_bf16_tensor_supported",
        lambda idx: idx in emulated,
        raising=False,
    )
    return state


# ----- shared helper -------------------------------------------------------------------------


def test_shared_helper_detects_native_bf16_on_cuda_and_rocm(monkeypatch):
    from localsr.core.cuda_precision import (
        choose_cuda_bf16_dtype,
        cuda_supports_native_bf16,
        rocm_arch_has_native_bf16,
    )

    # Pure ROCm architecture classification.
    assert rocm_arch_has_native_bf16("gfx1200") is True
    assert rocm_arch_has_native_bf16("gfx1100:xnack-") is True
    assert rocm_arch_has_native_bf16("gfx1151") is True
    assert rocm_arch_has_native_bf16("gfx908") is True
    assert rocm_arch_has_native_bf16("gfx90a") is True
    assert rocm_arch_has_native_bf16("gfx942") is True
    assert rocm_arch_has_native_bf16("gfx950") is True
    assert rocm_arch_has_native_bf16("gfx906") is False
    assert rocm_arch_has_native_bf16("gfx906:sramecc+:xnack-") is False
    assert rocm_arch_has_native_bf16("gfx900") is False
    assert rocm_arch_has_native_bf16("gfx1030") is False
    assert rocm_arch_has_native_bf16("gfx1010") is False
    assert rocm_arch_has_native_bf16(None) is None

    # Turing sm_75 (T4 / RTX 2060): torch reports emulated bf16=True, native=False.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    assert torch.cuda.is_bf16_supported() is True
    assert torch.cuda.is_bf16_supported(including_emulation=False) is False
    assert cuda_supports_native_bf16("cuda:0") is False
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True) == torch.float16
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=False) == torch.float32
    assert (
        choose_cuda_bf16_dtype("cuda:0", fp16_safe=False, allow_emulated_bf16=True)
        == torch.bfloat16
    )

    # Pascal sm_61 (GTX 1080): neither native nor emulated bf16.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=1, name="GTX 1080")},
        emulated_bf16_devices=set(),
    )
    assert cuda_supports_native_bf16("cuda:0") is False
    # Its FP16 rate is 1/64 of FP32 (cuda_policy.fp16_is_fast): FP32 even for FP16-safe models.
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True) == torch.float32
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=False) == torch.float32
    assert (
        choose_cuda_bf16_dtype("cuda:0", fp16_safe=False, allow_emulated_bf16=True) == torch.float32
    )

    # Ampere sm_80 / Ada sm_89: native bf16.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=8, minor=0, name="A100")},
    )
    assert cuda_supports_native_bf16("cuda:0") is True
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True) == torch.bfloat16
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=False) == torch.bfloat16

    # ROCm Radeon VII (gfx906): torch.cuda.is_bf16_supported(including_emulation=False) lies
    # and returns True on HIP; our helper checks gcnArchName, reports False, and refuses
    # emulated bf16 (8-85x slower and broken on gfx906) even when allow_emulated_bf16=True.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    assert torch.cuda.is_bf16_supported(including_emulation=False) is True
    assert cuda_supports_native_bf16("cuda:0") is False
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True) == torch.float16
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=False) == torch.float32
    assert (
        choose_cuda_bf16_dtype("cuda:0", fp16_safe=False, allow_emulated_bf16=True) == torch.float32
    )

    # ROCm RX 9060 XT (gfx1200): native bf16.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200")},
    )
    assert cuda_supports_native_bf16("cuda:0") is True
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=True) == torch.bfloat16
    assert choose_cuda_bf16_dtype("cuda:0", fp16_safe=False) == torch.bfloat16


def test_shared_helper_honours_multi_gpu_device_index(monkeypatch):
    from localsr.core.cuda_precision import cuda_supports_native_bf16

    # Mixed NVIDIA: cuda:0 is sm_89 (native), cuda:1 is sm_75 (emulated only).
    state = _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={
            0: SimpleNamespace(major=8, minor=9, name="L4"),
            1: SimpleNamespace(major=7, minor=5, name="Tesla T4"),
        },
        emulated_bf16_devices={1},
        default_index=0,
    )
    assert cuda_supports_native_bf16("cuda:0") is True
    assert cuda_supports_native_bf16("cuda:1") is False
    assert state["current"] == 0

    # Mixed ROCm: cuda:0 is gfx1200 (native), cuda:1 is gfx906 (no native bf16).
    state = _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
        },
        default_index=0,
    )
    assert cuda_supports_native_bf16("cuda:0") is True
    assert cuda_supports_native_bf16("cuda:1") is False
    assert state["current"] == 0


def test_shared_helper_env_switches_and_fp16_refusal(monkeypatch):
    from localsr.core.cuda_precision import NON_NATIVE_BF16_ENV, choose_cuda_bf16_dtype

    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    # Global switch flips fp16_safe=True back to emulated bf16 or fp32 for torch 2.15 testing.
    assert (
        choose_cuda_bf16_dtype("cuda:0", fp16_safe=True, env={NON_NATIVE_BF16_ENV: "emulated"})
        == torch.bfloat16
    )
    assert (
        choose_cuda_bf16_dtype("cuda:0", fp16_safe=True, env={NON_NATIVE_BF16_ENV: "fp32"})
        == torch.float32
    )
    # Global switch flips Kandinsky (allow_emulated_bf16=True) to fp32 for streamed testing.
    assert (
        choose_cuda_bf16_dtype(
            "cuda:0",
            fp16_safe=False,
            allow_emulated_bf16=True,
            env={NON_NATIVE_BF16_ENV: "fp32"},
        )
        == torch.float32
    )
    # Per-engine env var overrides global switch.
    assert (
        choose_cuda_bf16_dtype(
            "cuda:0",
            fp16_safe=True,
            env_var="LOCALSR_FLASHVSR_TORCH_DTYPE",
            env={
                NON_NATIVE_BF16_ENV: "emulated",
                "LOCALSR_FLASHVSR_TORCH_DTYPE": "float16",
            },
        )
        == torch.float16
    )
    # Forcing fp16 on a non-fp16-safe model is refused loudly.
    with pytest.raises(ValueError, match="not safe in float16"):
        choose_cuda_bf16_dtype(
            "cuda:0",
            fp16_safe=False,
            env={NON_NATIVE_BF16_ENV: "fp16"},
        )


# ----- per-engine capability matrix ----------------------------------------------------------


def test_kandinsky_sr_dtype_matrix_never_picks_fp16_on_cuda(monkeypatch):
    from localsr.core.cuda_precision import cuda_supports_native_bf16

    # sm_80 native CUDA -> bfloat16
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=0, name="A100")}
    )
    assert cuda_supports_native_bf16("cuda:0") is True
    adm = kandinsky_sr.admit(KSR_Q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB)
    assert (adm.compute_dtype, adm.vae_dtype) == (torch.bfloat16, torch.bfloat16)

    # sm_75 Turing (emulated bf16 only): never fp16; FP32 by default (emulated bf16 uses 3 GiB
    # more VRAM and is 1.6x slower on T4), bf16 still selectable via env override.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    assert cuda_supports_native_bf16("cuda:0") is False
    adm_t4 = kandinsky_sr.admit(KSR_Q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB)
    assert adm_t4.compute_dtype != torch.float16
    assert (adm_t4.compute_dtype, adm_t4.vae_dtype) == (torch.float32, torch.float32)
    monkeypatch.setenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE", "bf16")
    adm_t4_bf16 = kandinsky_sr.admit(
        KSR_Q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB
    )
    assert (adm_t4_bf16.compute_dtype, adm_t4_bf16.vae_dtype) == (torch.bfloat16, torch.bfloat16)
    monkeypatch.delenv("LOCALSR_KANDINSKY_SR_CUDA_DTYPE")
    monkeypatch.setenv("LOCALSR_CUDA_NON_NATIVE_BF16", "emulated")
    adm_t4_emulated = kandinsky_sr.admit(
        KSR_Q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB
    )
    assert (adm_t4_emulated.compute_dtype, adm_t4_emulated.vae_dtype) == (
        torch.bfloat16,
        torch.bfloat16,
    )
    monkeypatch.delenv("LOCALSR_CUDA_NON_NATIVE_BF16")

    # sm_61 Pascal (no bf16 at all): falls back to fp32, NEVER fp16
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=1, name="GTX 1080")},
        emulated_bf16_devices=set(),
    )
    adm_p100 = kandinsky_sr.admit(KSR_Q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB)
    assert (adm_p100.compute_dtype, adm_p100.vae_dtype) == (torch.float32, torch.float32)

    # Explicit cuda_bf16=False -> fp32, NEVER fp16
    adm_flag = kandinsky_sr.admit(
        KSR_BF16, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB, cuda_bf16=False
    )
    assert (adm_flag.compute_dtype, adm_flag.vae_dtype) == (torch.float32, torch.float32)

    # ROCm gfx906 (Radeon VII): native bf16 is False, never fp16
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906")},
    )
    assert cuda_supports_native_bf16("cuda:0") is False
    adm_vii = kandinsky_sr.admit(KSR_Q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB)
    assert adm_vii.compute_dtype != torch.float16

    # MPS unchanged -> bfloat16
    adm_mps = kandinsky_sr.admit(KSR_Q8, "mps", "auto", total_ram=16 * GIB, mps_free=10 * GIB)
    assert adm_mps.compute_dtype == torch.bfloat16


def test_kandinsky_i2i_dtype_matrix_never_picks_fp16(monkeypatch):
    # sm_80 native CUDA -> bfloat16
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=0, name="A100")}
    )
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.bfloat16

    # sm_75 Turing (emulated bf16 only): never fp16; FP32 by default (emulated bf16 loses
    # fused SDPA and OOMs at 1024 px on T4), bf16 still selectable via env override.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.float32
    monkeypatch.setenv("LOCALSR_KANDINSKY_I2I_CUDA_DTYPE", "bf16")
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.bfloat16
    monkeypatch.delenv("LOCALSR_KANDINSKY_I2I_CUDA_DTYPE")
    monkeypatch.setenv("LOCALSR_CUDA_NON_NATIVE_BF16", "emulated")
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.bfloat16
    monkeypatch.delenv("LOCALSR_CUDA_NON_NATIVE_BF16")

    # sm_61 Pascal (no bf16 at all): falls back to fp32, NEVER fp16
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=1, name="GTX 1080")},
        emulated_bf16_devices=set(),
    )
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.float32

    # ROCm gfx1200 (native) -> bfloat16; ROCm gfx906 (emulated) -> never fp16
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
        },
    )
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0")) == torch.bfloat16
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:1")) != torch.float16
    monkeypatch.setenv("LOCALSR_CUDA_NON_NATIVE_BF16", "fp32")
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:1")) == torch.float32
    monkeypatch.delenv("LOCALSR_CUDA_NON_NATIVE_BF16")

    # MPS & CPU unchanged
    assert ki2i_engine._choose_compute_dtype(torch.device("mps")) == torch.bfloat16
    assert ki2i_engine._choose_compute_dtype(torch.device("cpu")) == torch.float32


def test_kandinsky_vsr_dtype_matrix_routes_non_native_cuda_and_gfx906_to_fp16(monkeypatch):
    # sm_80 native CUDA -> bfloat16
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=0, name="A100")}
    )
    assert kvsr_engine.compute_dtype(torch.device("cuda:0"), "bf16") == torch.bfloat16

    # sm_75 Turing (emulated bf16) -> float16
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    assert kvsr_engine.compute_dtype(torch.device("cuda:0"), "bf16") == torch.float16

    # sm_61 Pascal (GTX 1080, FP16 at 1/64 of FP32) -> float32
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=1, name="GTX 1080")},
        emulated_bf16_devices=set(),
    )
    assert kvsr_engine.compute_dtype(torch.device("cuda:0"), "bf16") == torch.float32

    # ROCm gfx1200 -> bfloat16; ROCm gfx906 (Radeon VII) -> float16
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
        },
    )
    assert kvsr_engine.compute_dtype(torch.device("cuda:0"), "bf16") == torch.bfloat16
    assert kvsr_engine.compute_dtype(torch.device("cuda:1"), "bf16") == torch.float16

    # MPS macOS 14+ -> bfloat16, <14 -> float16
    monkeypatch.setattr(torch.backends.mps, "is_macos_or_newer", lambda *_a: True)
    assert kvsr_engine.compute_dtype(torch.device("mps"), "bf16") == torch.bfloat16
    monkeypatch.setattr(torch.backends.mps, "is_macos_or_newer", lambda *_a: False)
    assert kvsr_engine.compute_dtype(torch.device("mps"), "bf16") == torch.float16


def test_vosr_configure_device_routes_sm75_and_gfx906_to_fp16(monkeypatch):
    # sm_80 native CUDA -> bfloat16
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=0, name="A100")}
    )
    dtype, math = vosr_sr.configure_device(torch.device("cuda:0"))
    assert dtype == torch.bfloat16 and math is False

    # sm_75 Turing (emulated bf16 only) -> float16
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    dtype, math = vosr_sr.configure_device(torch.device("cuda:0"))
    assert dtype == torch.float16 and math is False

    # sm_61 Pascal (GTX 1080, FP16 at 1/64 of FP32) -> float32
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=1, name="GTX 1080")},
        emulated_bf16_devices=set(),
    )
    dtype, _ = vosr_sr.configure_device(torch.device("cuda:0"))
    assert dtype == torch.float32

    # ROCm gfx1200 -> bfloat16; ROCm gfx906 -> float16 + math
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
        },
    )
    # gfx906 turns TorchDynamo off for the process; record the unset value so the switch
    # does not stay on for the rest of the suite.
    monkeypatch.setenv("TORCHDYNAMO_DISABLE", "0")
    monkeypatch.delenv("TORCHDYNAMO_DISABLE")
    dtype_1200, _ = vosr_sr.configure_device(torch.device("cuda:0"))
    dtype_906, math_906 = vosr_sr.configure_device(torch.device("cuda:1"))
    assert dtype_1200 == torch.bfloat16
    assert dtype_906 == torch.float16 and math_906 is True
    assert os.environ["TORCHDYNAMO_DISABLE"] == "1"


def test_flashvsr_dtype_matrix_routes_sm75_and_gfx906_to_fp16(monkeypatch):
    # sm_80 native CUDA -> bfloat16
    _patch_fake_gpu(
        monkeypatch, hip=None, devices={0: SimpleNamespace(major=8, minor=0, name="A100")}
    )
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.bfloat16

    # sm_75 Turing (T4 / RTX 2060) -> float16 (4.3x faster, 45.76 dB verified on T4)
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.float16

    # sm_61 Pascal (GTX 1080, FP16 at 1/64 of FP32) -> float32; sm_60 (Tesla P100) -> float16
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=1, name="GTX 1080")},
        emulated_bf16_devices=set(),
    )
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.float32
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=6, minor=0, name="Tesla P100-PCIE-16GB")},
        emulated_bf16_devices=set(),
    )
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.float16

    # ROCm gfx1200 -> bfloat16; ROCm gfx906 (Radeon VII) -> float16
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
        },
    )
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.bfloat16
    assert flashvsr_engine.resolve_torch_dtype("cuda:1", "bf16") == torch.float16

    # Env switch allows flipping back to bfloat16 on sm_75 (torch 2.15 rollback switch).
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    monkeypatch.setenv("LOCALSR_FLASHVSR_TORCH_DTYPE", "bfloat16")
    assert flashvsr_engine.resolve_torch_dtype("cuda:0", "bf16") == torch.bfloat16
    monkeypatch.delenv("LOCALSR_FLASHVSR_TORCH_DTYPE")


def test_flashvsr_engine_passes_resolved_dtype_to_pipeline_and_input(monkeypatch, tmp_path):
    """FlashVSREngine must load the PyTorch pipeline and cast LQ frames in self.dtype."""
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    monkeypatch.setattr(
        flashvsr_engine, "_resolve_device_and_backend", lambda _d: ("cuda:0", "cuda")
    )
    captured: dict[str, object] = {}

    class _FakePipe:
        def __call__(self, *, LQ_video, num_frames, height, width, **_kw):
            captured["lq_dtype"] = LQ_video.dtype
            # Return a non-constant finite tensor so the output guard accepts it.
            out = torch.linspace(-0.5, 0.5, 3 * num_frames * height * width, dtype=LQ_video.dtype)
            return out.reshape(3, num_frames, height, width)

    def _fake_from_pretrained(cls, bundle_dir, *, device, dtype, **_kw):
        captured["load_dtype"] = dtype
        captured["load_device"] = device
        return _FakePipe()

    from localsr.video_models.flashvsr.torch_flashvsr import pipeline as torch_pipe

    monkeypatch.setattr(
        torch_pipe.FlashVSRTinyPipeline, "from_pretrained", classmethod(_fake_from_pretrained)
    )
    engine = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0", precision="bf16")
    assert engine.dtype == torch.float16
    assert captured["load_dtype"] == torch.float16

    # Also verify _run_tile casts LQ_video using engine.dtype (not hardcoded bfloat16).
    engine.device = "cpu"
    tile = flashvsr_engine.FlashVSRTile(
        x=0, y=0, width=16, height=16, weights=np.ones((16, 16), dtype=np.float32)
    )
    rng = np.random.default_rng(0)
    lq = rng.integers(0, 256, size=(2, 16, 16, 3), dtype=np.uint8)
    out = engine._run_tile(lq, n_in=2, n_pad=2, tile=tile, seed=0, step_callback=lambda *_: None)
    assert captured["lq_dtype"] == torch.float16
    assert out.shape == (2, 16, 16, 3)


# ----- constant / non-finite output guards ---------------------------------------------------


def test_output_guard_rejects_non_finite_and_constant_outputs():
    from localsr.core.cuda_precision import validate_model_output

    source = np.linspace(0, 255, 16 * 16 * 3, dtype=np.uint8).reshape(16, 16, 3)

    # NaN rejected unconditionally
    with pytest.raises(RuntimeError, match="non-finite"):
        validate_model_output(torch.tensor([float("nan"), 0.0, 0.5]), label="test")

    # Inf rejected unconditionally
    with pytest.raises(RuntimeError, match="non-finite"):
        validate_model_output(torch.tensor([float("inf"), 0.0, 0.5]), label="test")

    # Constant all-black output rejected for non-constant input
    with pytest.raises(RuntimeError, match="constant"):
        validate_model_output(torch.zeros(1, 3, 16, 16), source=source, label="test")

    # Constant all-black output rejected even when input is constant non-black (grey -> black)
    grey_source = np.full((16, 16, 3), 128, dtype=np.uint8)
    with pytest.raises(RuntimeError, match="constant"):
        validate_model_output(
            np.zeros((16, 16, 3), dtype=np.uint8), source=grey_source, label="test"
        )

    # Constant output with no source provided rejected
    with pytest.raises(RuntimeError, match="constant"):
        validate_model_output(torch.full((1, 3, 16, 16), -1.0), label="test")

    # Valid non-constant finite output passes
    valid = torch.linspace(-0.8, 0.8, 3 * 16 * 16).reshape(1, 3, 16, 16)
    validate_model_output(valid, source=source, label="test")


def test_kandinsky_i2i_postprocess_rejects_nan_and_constant_black():
    src = Image.fromarray(
        np.linspace(0, 255, 16 * 16 * 3, dtype=np.uint8).reshape(16, 16, 3), mode="RGB"
    )
    # NaN in decoded tensor (fp16 overflow) must raise instead of silently saving black PNG
    nan_decoded = torch.full((1, 3, 16, 16), float("nan"))
    with pytest.raises(ValueError, match="Kandinsky I2I decoded non-finite output pixels"):
        ki2i_engine._postprocess_vae_image(nan_decoded, source=src)

    # Constant black (-1.0 -> 0) decoded tensor must raise
    black_decoded = torch.full((1, 3, 16, 16), -1.0)
    with pytest.raises(RuntimeError, match="constant"):
        ki2i_engine._postprocess_vae_image(black_decoded, source=src)

    # Valid varied output succeeds
    valid_decoded = torch.linspace(-0.9, 0.9, 3 * 16 * 16).reshape(1, 3, 16, 16)
    out = ki2i_engine._postprocess_vae_image(valid_decoded, source=src)
    assert out.size == (16, 16)


def test_kandinsky_sr_decode_and_run_reject_nan_and_constant_black():
    class _BrokenVAE(torch.nn.Module):
        def __init__(self, decoded_value: torch.Tensor):
            super().__init__()
            self._decoded_value = decoded_value

        def encode(self, x):
            return SimpleNamespace(
                latent_dist=SimpleNamespace(mode=lambda: torch.zeros(1, 16, 4, 4))
            )

        def decode(self, _z):
            return SimpleNamespace(sample=self._decoded_value)

    class _NoopTransformer(torch.nn.Module):
        def timestep_index(self, _t):
            return 0

        def forward(self, latent, _idx):
            return torch.zeros_like(latent)

    varied_image = torch.linspace(0.0, 1.0, 3 * 32 * 32).reshape(3, 32, 32)

    # Non-finite VAE output raises
    pipe_nan = ksr_engine.KandinskyImageSR(
        _NoopTransformer(),
        _BrokenVAE(torch.full((1, 3, 32, 32), float("nan"))),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=32,
    )
    with pytest.raises(RuntimeError, match="non-finite"):
        pipe_nan.run(varied_image, factor=1, creativity=4, rows=lambda _r: None)

    # Constant black (-1.0 -> 0.0) VAE output on a varied input raises
    pipe_black = ksr_engine.KandinskyImageSR(
        _NoopTransformer(),
        _BrokenVAE(torch.full((1, 3, 32, 32), -1.0)),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=32,
    )
    with pytest.raises(RuntimeError, match="constant"):
        pipe_black.run(varied_image, factor=1, creativity=4, rows=lambda _r: None)


def test_flashvsr_run_tile_rejects_nan_and_constant_black():
    engine = flashvsr_engine.FlashVSREngine.__new__(flashvsr_engine.FlashVSREngine)
    engine._backend = "cuda"
    engine.device = "cpu"
    engine.dtype = torch.float32
    tile = flashvsr_engine.FlashVSRTile(
        x=0, y=0, width=16, height=16, weights=np.ones((16, 16), dtype=np.float32)
    )
    rng = np.random.default_rng(1)
    lq = rng.integers(0, 256, size=(2, 16, 16, 3), dtype=np.uint8)

    engine.pipeline = lambda **kw: torch.full((3, kw["num_frames"], 16, 16), float("nan"))
    with pytest.raises(RuntimeError, match="non-finite"):
        engine._run_tile(lq, n_in=2, n_pad=2, tile=tile, seed=0, step_callback=lambda *_: None)

    engine.pipeline = lambda **kw: torch.full((3, kw["num_frames"], 16, 16), -1.0)
    with pytest.raises(RuntimeError, match="constant"):
        engine._run_tile(lq, n_in=2, n_pad=2, tile=tile, seed=0, step_callback=lambda *_: None)
