"""CPU-runnable tests for per-architecture AMD ROCm FP16, tile, queue, FlashVSR TCD, and MIOpen rules."""

from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace

import pytest
import torch

import localsr.core.inference as inference
from localsr.core.cuda_tuning import (
    DISABLE_CUDA_TUNING_ENV,
    DISABLE_ROCM_TUNING_ENV,
    FLASHVSR_TCD_DTYPE_ENV,
    GPU_QUEUE_CUDA_SWITCH,
    ROCM_AUTO_FP16_SWITCH,
    ROCM_TILE_SIZE_SWITCH,
    ROCM_TUNING_TABLE,
    RocmDeviceInfo,
    detect_rocm_device_info,
    rocm_auto_fp16_enabled,
    select_cuda_tile_queue,
    select_cuda_tile_size,
    select_rocm_flashvsr_tcd_dtype,
)
from localsr.core.rocm_env import (
    ROCM_MIOPEN_FIND_MODE_BY_ARCH,
    rocm_env_decisions,
    select_rocm_miopen_find_mode,
)

GIB = 1024**3


def _rocm(
    arch: str,
    *,
    free_gib: float = 14.0,
    total_gib: float = 16.0,
    index: int = 0,
) -> RocmDeviceInfo:
    return RocmDeviceInfo(
        arch=arch,
        free_vram_bytes=int(free_gib * GIB),
        total_vram_bytes=int(total_gib * GIB),
        device_index=index,
    )


def _mock_rocm_gpu(
    monkeypatch: pytest.MonkeyPatch,
    gcn_arch_name: str,
    *,
    free_gib: float = 14.0,
    total_gib: float = 16.0,
    major: int = 12,
    minor: int = 0,
) -> None:
    monkeypatch.setattr(torch.version, "hip", "7.2.53211", raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(
        torch.cuda,
        "get_device_properties",
        lambda _idx=None: SimpleNamespace(gcnArchName=gcn_arch_name, major=major, minor=minor),
    )
    monkeypatch.setattr(
        torch.cuda,
        "mem_get_info",
        lambda _idx=None: (int(free_gib * GIB), int(total_gib * GIB)),
    )


def test_committed_fp16_gate_has_verified_rocm_gfx1200_and_gfx906_entries(monkeypatch):
    monkeypatch.delenv(DISABLE_ROCM_TUNING_ENV, raising=False)
    monkeypatch.delenv(DISABLE_CUDA_TUNING_ENV, raising=False)
    monkeypatch.delenv(ROCM_AUTO_FP16_SWITCH, raising=False)

    table = inference.load_fp16_gate()
    assert {"mps-apple", "rocm-gfx1200", "rocm-gfx906"} <= set(table)

    # Every passing ROCm entry must meet the >= 50 dB real-image quality gate.
    for backend in ("rocm-gfx1200", "rocm-gfx906"):
        for arch, entry in table[backend].items():
            if entry["passed"]:
                assert entry["nan_inf"] is False, (backend, arch)
                assert entry["min_psnr"] >= 50.0, (backend, arch, entry["min_psnr"])
                assert entry["max_abs_error"] <= inference.FP16_PASS_MAX_ABS_ERROR, (backend, arch)
                assert entry["speedup"] >= inference.FP16_PASS_SPEEDUP, (backend, arch)

    # RX 9060 XT (gfx1200): PULSE & SPAN auto-FP16 ON; ESRGAN OFF (46.1 dB / max 25 on real photos).
    assert inference.resolve_precision("auto", "cuda", "PULSE", True, backend="rocm-gfx1200") == (
        torch.float16,
        True,
    )
    assert inference.resolve_precision("auto", "cuda", "SPAN", True, backend="rocm-gfx1200") == (
        torch.float16,
        True,
    )
    assert inference.resolve_precision("auto", "cuda", "ESRGAN", True, backend="rocm-gfx1200") == (
        torch.float32,
        False,
    )
    assert inference.resolve_precision(
        "auto", "cuda", "RealESRGAN", True, backend="rocm-gfx1200"
    ) == (torch.float32, False)

    # Radeon VII (gfx906): PULSE & SPAN auto-FP16 ON; NAFNet/FBCNN/PLKSR/BiRefNet/ESRGAN/CIDNet OFF.
    assert inference.resolve_precision("auto", "cuda", "PULSE", True, backend="rocm-gfx906") == (
        torch.float16,
        True,
    )
    assert inference.resolve_precision("auto", "cuda", "SPAN", True, backend="rocm-gfx906") == (
        torch.float16,
        True,
    )
    for excluded in ("NAFNet", "FBCNN", "PLKSR", "RealPLKSR", "BiRefNet", "HVI-CIDNet", "ESRGAN"):
        assert inference.resolve_precision(
            "auto", "cuda", excluded, True, backend="rocm-gfx906"
        ) == (torch.float32, False), excluded

    # Unmeasured ROCm arch stays FP32.
    assert inference.resolve_precision("auto", "cuda", "PULSE", True, backend="rocm-gfx1100") == (
        torch.float32,
        False,
    )


def test_rocm_auto_fp16_off_switches(monkeypatch):
    assert rocm_auto_fp16_enabled() is True
    assert inference.resolve_precision("auto", "cuda", "PULSE", True, backend="rocm-gfx1200") == (
        torch.float16,
        True,
    )

    monkeypatch.setenv(ROCM_AUTO_FP16_SWITCH, "0")
    assert rocm_auto_fp16_enabled() is False
    assert inference.resolve_precision("auto", "cuda", "PULSE", True, backend="rocm-gfx1200") == (
        torch.float32,
        False,
    )
    assert inference.resolve_precision("auto", "cuda", "SPAN", True, backend="rocm-gfx906") == (
        torch.float32,
        False,
    )
    # Apple MPS is unaffected by the ROCm switch.
    assert inference.resolve_precision("auto", "mps", "PULSE", True) == (torch.float16, True)
    monkeypatch.delenv(ROCM_AUTO_FP16_SWITCH)

    monkeypatch.setenv(DISABLE_ROCM_TUNING_ENV, "1")
    assert inference.resolve_precision("auto", "cuda", "PULSE", True, backend="rocm-gfx1200") == (
        torch.float32,
        False,
    )


def test_detect_rocm_device_info_accepts_hip_and_rejects_nvidia_and_cpu(monkeypatch):
    assert detect_rocm_device_info(torch.device("cpu")) is None
    assert detect_rocm_device_info(torch.device("mps")) is None

    monkeypatch.setattr(torch.version, "hip", None, raising=False)
    assert detect_rocm_device_info(torch.device("cuda:0")) is None

    _mock_rocm_gpu(monkeypatch, "gfx906:sramecc+:xnack-", free_gib=13.5, total_gib=16.0, major=9)
    info = detect_rocm_device_info(torch.device("cuda:0"))
    assert info == RocmDeviceInfo(
        arch="gfx906",
        free_vram_bytes=int(13.5 * GIB),
        total_vram_bytes=int(16.0 * GIB),
        device_index=0,
    )


def test_rocm_transfer_queue_defaults_on_gfx906_and_gfx1200(monkeypatch):
    monkeypatch.delenv(GPU_QUEUE_CUDA_SWITCH, raising=False)
    monkeypatch.delenv(DISABLE_ROCM_TUNING_ENV, raising=False)
    monkeypatch.delenv(DISABLE_CUDA_TUNING_ENV, raising=False)

    vii = _rocm("gfx906")
    rx9060 = _rocm("gfx1200")
    # RDNA2 is outside the RDNA3/4 family the queue extends to (lane 502).
    rdna2 = _rocm("gfx1030")

    assert select_cuda_tile_queue(rocm_info=vii) is True
    assert select_cuda_tile_queue(rocm_info=rx9060) is True
    assert select_cuda_tile_queue(rocm_info=rdna2) is False

    # Explicit env switch overrides in both directions.
    monkeypatch.setenv(GPU_QUEUE_CUDA_SWITCH, "0")
    assert select_cuda_tile_queue(rocm_info=vii) is False
    assert select_cuda_tile_queue(rocm_info=rx9060) is False
    monkeypatch.setenv(GPU_QUEUE_CUDA_SWITCH, "1")
    assert select_cuda_tile_queue(rocm_info=rdna2) is True
    monkeypatch.delenv(GPU_QUEUE_CUDA_SWITCH)

    # Master disable switches turn off the gfx906 default.
    monkeypatch.setenv(DISABLE_ROCM_TUNING_ENV, "1")
    assert select_cuda_tile_queue(rocm_info=vii) is False
    monkeypatch.delenv(DISABLE_ROCM_TUNING_ENV)

    # Live _queue_backend integration on mocked gfx906.
    _mock_rocm_gpu(monkeypatch, "gfx906:sramecc+:xnack-", major=9)
    assert inference._queue_backend(torch.device("cuda", 0)) is not None
    monkeypatch.setenv(GPU_QUEUE_CUDA_SWITCH, "0")
    assert inference._queue_backend(torch.device("cuda", 0)) is None


def test_rocm_tile_size_rules_bounds_and_switches(monkeypatch):
    monkeypatch.delenv(ROCM_TILE_SIZE_SWITCH, raising=False)
    monkeypatch.delenv(DISABLE_ROCM_TUNING_ENV, raising=False)
    monkeypatch.delenv(DISABLE_CUDA_TUNING_ENV, raising=False)

    vii = _rocm("gfx906", free_gib=14.0)
    vii_tight = _rocm("gfx906", free_gib=1.0)
    rx9060 = _rocm("gfx1200", free_gib=14.0)

    # VII: PULSE & SPAN default 256 -> 384 with >= 2 GiB free VRAM.
    assert select_cuda_tile_size("PULSE", 256, rocm_info=vii) == 384
    assert select_cuda_tile_size("SPAN", 256, rocm_info=vii) == 384
    assert select_cuda_tile_size("PULSE", 256, rocm_info=vii_tight) == 256
    assert select_cuda_tile_size("PULSE", 256, rocm_info=vii, max_tile_size=320) == 320
    assert select_cuda_tile_size("PULSE", 256, rocm_info=vii, safe_memory=True) == 256

    # Explicit non-default tile sizes are never overridden.
    assert select_cuda_tile_size("PULSE", 128, rocm_info=vii) == 128
    assert select_cuda_tile_size("PULSE", 512, rocm_info=vii) == 512

    # Unmeasured / non-promoted models stay at 256 (ESRGAN OOM'd at 512 on gfx1200).
    assert select_cuda_tile_size("ESRGAN", 256, rocm_info=vii) == 256
    assert select_cuda_tile_size("ESRGAN", 256, rocm_info=rx9060) == 256
    assert select_cuda_tile_size("NAFNet", 256, rocm_info=vii) == 256

    # gfx1200 stays 256 by default pending MIOPEN_FIND_MODE=FAST confirmation, with opt-in override.
    assert select_cuda_tile_size("PULSE", 256, rocm_info=rx9060) == 256
    assert select_cuda_tile_size("SPAN", 256, rocm_info=rx9060) == 256
    monkeypatch.setenv(ROCM_TILE_SIZE_SWITCH, "512")
    assert select_cuda_tile_size("PULSE", 256, rocm_info=rx9060) == 512
    assert select_cuda_tile_size("SPAN", 256, rocm_info=rx9060) == 512
    assert select_cuda_tile_size("ESRGAN", 256, rocm_info=rx9060) == 256

    # Off switch and master disable.
    monkeypatch.setenv(ROCM_TILE_SIZE_SWITCH, "0")
    assert select_cuda_tile_size("PULSE", 256, rocm_info=vii) == 256
    monkeypatch.delenv(ROCM_TILE_SIZE_SWITCH)
    monkeypatch.setenv(DISABLE_ROCM_TUNING_ENV, "1")
    assert select_cuda_tile_size("PULSE", 256, rocm_info=vii) == 256


def test_rocm_flashvsr_mixed_tcd_fp16_defaults_on_gfx1200_and_switches(monkeypatch, tmp_path):
    from localsr.video_models.flashvsr import engine as flashvsr_engine
    from localsr.video_models.flashvsr.torch_flashvsr.pipeline import FlashVSRTinyPipeline

    monkeypatch.delenv(FLASHVSR_TCD_DTYPE_ENV, raising=False)
    monkeypatch.delenv(DISABLE_ROCM_TUNING_ENV, raising=False)
    monkeypatch.delenv(DISABLE_CUDA_TUNING_ENV, raising=False)

    rx9060 = _rocm("gfx1200")
    vii = _rocm("gfx906")
    rdna3 = _rocm("gfx1100")

    # On by default on gfx1200 (lane 410 real-weight run); explicit float16 still works.
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=rx9060) == (
        torch.float16
    )
    monkeypatch.setenv(FLASHVSR_TCD_DTYPE_ENV, "float16")
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=rx9060) == (
        torch.float16
    )
    monkeypatch.delenv(FLASHVSR_TCD_DTYPE_ENV)
    # When DiT is already float16 (e.g. VII), no separate TCD override is needed.
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.float16, rocm_info=vii) is None
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=rdna3) is None

    monkeypatch.setenv(FLASHVSR_TCD_DTYPE_ENV, "same")
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=rx9060) is None
    monkeypatch.setenv(FLASHVSR_TCD_DTYPE_ENV, "bfloat16")
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=rx9060) == (
        torch.bfloat16
    )
    monkeypatch.setenv(FLASHVSR_TCD_DTYPE_ENV, "auto")
    monkeypatch.setenv(DISABLE_ROCM_TUNING_ENV, "1")
    assert select_rocm_flashvsr_tcd_dtype(dit_dtype=torch.bfloat16, rocm_info=rx9060) is None
    monkeypatch.delenv(DISABLE_ROCM_TUNING_ENV)
    monkeypatch.delenv(FLASHVSR_TCD_DTYPE_ENV)

    # Engine wiring on mocked RX 9060 XT (gfx1200).
    tcd_dtypes: list[torch.dtype] = []

    class _FakePipe:
        def __init__(self, dtype: torch.dtype):
            self.torch_dtype = dtype
            self.batched_lq_proj = False
            self.tcd_channels_last = False
            self.dit = SimpleNamespace(clear_cross_kv=lambda: None, LQ_proj_in=None)
            self.TCDecoder = SimpleNamespace(
                to=lambda *, dtype: tcd_dtypes.append(dtype),
                set_rocm_cache_release=lambda _v: None,
                clean_mem=lambda: None,
            )

    monkeypatch.setattr(
        FlashVSRTinyPipeline,
        "from_pretrained",
        classmethod(lambda cls, _dir, *, device, dtype, layout="v11": _FakePipe(dtype)),
    )
    _mock_rocm_gpu(monkeypatch, "gfx1200", major=12, minor=0)
    monkeypatch.setattr(torch.cuda, "device", lambda _dev: nullcontext())
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda *, including_emulation=True: True)

    monkeypatch.setenv(FLASHVSR_TCD_DTYPE_ENV, "float16")
    eng = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert eng.dtype == torch.bfloat16
    assert eng.tcd_dtype == torch.float16
    assert tcd_dtypes == [torch.float16]
    eng.close()

    tcd_dtypes.clear()
    monkeypatch.delenv(FLASHVSR_TCD_DTYPE_ENV)
    eng_auto = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert eng_auto.dtype == torch.bfloat16
    assert eng_auto.tcd_dtype == torch.float16
    assert tcd_dtypes == [torch.float16]
    eng_auto.close()

    tcd_dtypes.clear()
    monkeypatch.setenv(FLASHVSR_TCD_DTYPE_ENV, "same")
    eng_same = flashvsr_engine.FlashVSREngine(str(tmp_path), device="cuda:0")
    assert eng_same.dtype == torch.bfloat16
    assert eng_same.tcd_dtype == torch.bfloat16
    assert tcd_dtypes == []
    eng_same.close()


def test_rocm_miopen_find_mode_per_arch_keeps_fast_until_multimodel_confirmation():
    assert ROCM_MIOPEN_FIND_MODE_BY_ARCH["gfx1200"] == "FAST"
    assert ROCM_MIOPEN_FIND_MODE_BY_ARCH["gfx906"] == "FAST"
    assert select_rocm_miopen_find_mode("gfx1200", "rocm") == "FAST"
    assert select_rocm_miopen_find_mode("gfx906:sramecc+:xnack-", "rocm") == "FAST"
    assert select_rocm_miopen_find_mode("gfx1100", "rocm") == "FAST"
    assert select_rocm_miopen_find_mode("gfx906", "rocm", user_value="HYBRID") is None
    assert select_rocm_miopen_find_mode("gfx1200", "cuda") is None

    assert rocm_env_decisions("gfx1200", "rocm", {})["MIOPEN_FIND_MODE"] == "FAST"
    assert rocm_env_decisions("gfx906", "rocm", {})["MIOPEN_FIND_MODE"] == "FAST"
    assert "MIOPEN_FIND_MODE" not in rocm_env_decisions(
        "gfx906", "rocm", {"MIOPEN_FIND_MODE": "HYBRID"}
    )


def test_rocm_tuning_table_is_populated_and_documented():
    assert ROCM_TUNING_TABLE
    keys = {(r.model, r.setting, r.arches) for r in ROCM_TUNING_TABLE}
    assert ("PULSE", "tile_size", ("gfx906",)) in keys
    assert ("SPAN", "tile_size", ("gfx906",)) in keys
    # Measured on gfx906 and gfx1200; bit-identical, so extended to RDNA3/4 (lane 502).
    assert (
        "tiled_gpu_queue",
        "queue_tiles",
        ("gfx906", "gfx1100", "gfx1101", "gfx1102", "gfx1150", "gfx1151", "gfx1200", "gfx1201"),
    ) in keys
    # FlashVSR FP16 TCDecoder is on for the RX 9060 XT (gfx1200) only.
    assert ("flashvsr_v11", "tcd_dtype", ("gfx1200",)) in keys


def test_fp16_gate_real_image_loader_and_bench_rocm_tuning_evaluators(tmp_path):
    import importlib.util
    import math
    from pathlib import Path

    from PIL import Image

    root = Path(__file__).resolve().parents[1]

    def _load(name: str, rel: str):
        spec = importlib.util.spec_from_file_location(name, root / rel)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    gate_mod = _load("fp16_gate_ext", "scripts/fp16_gate.py")
    img_dir = tmp_path / "photos"
    img_dir.mkdir()
    Image.new("RGB", (64, 48), (120, 140, 160)).save(img_dir / "sample.png")
    loaded = gate_mod.load_real_images(img_dir)
    assert "real:sample" in loaded
    assert tuple(loaded["real:sample"].shape) == (3, 48, 64)

    bench_mod = _load("bench_rocm_tuning", "scripts/bench_rocm_tuning.py")
    assert bench_mod.evaluate_queue_gate(10.0, 9.2, math.inf, 0)["passed"] is True
    assert bench_mod.evaluate_queue_gate(10.0, 9.2, 60.0, 1)["passed"] is False
    assert bench_mod.evaluate_queue_gate(10.0, 9.9, math.inf, 0)["passed"] is False

    assert bench_mod.evaluate_tile_gate(10.0, 8.5, 11.0, 11.5, 58.0, 2)["passed"] is True
    assert bench_mod.evaluate_tile_gate(10.0, 8.5, 11.0, 11.5, 47.3, 54)["passed"] is False
    assert bench_mod.evaluate_tile_gate(10.0, 8.5, 11.0, 15.0, 58.0, 2)["passed"] is False

    assert bench_mod.evaluate_miopen_gate(7.0, 6.5, 7.2, 7.3, 60.0, True)["passed"] is True
    assert bench_mod.evaluate_miopen_gate(7.0, 6.5, 7.2, 10.0, 60.0, True)["passed"] is False
    assert bench_mod.evaluate_miopen_gate(7.0, 6.5, 7.2, 7.3, 40.0, True)["passed"] is False
    assert bench_mod.evaluate_miopen_gate(7.0, 6.5, 7.2, 7.3, 60.0, False)["passed"] is False
