"""CPU-runnable unit tests for per-model NVIDIA CUDA tuning defaults and off-switches."""

from __future__ import annotations

import json
import types
from pathlib import Path
from unittest.mock import patch

import pytest
import torch

import localsr.core.inference as inference
from localsr.core import kandinsky_sr, model_catalog
from localsr.core.cuda_tuning import (
    DISABLE_CUDA_TUNING_ENV,
    FACES_BATCH_SWITCH,
    FIXED_TILE_COMPILE_SWITCH,
    FLASHVSR_FLEX_SWITCH,
    FLASHVSR_FP16_SWITCH,
    FLASHVSR_LQ_BATCHED_SWITCH,
    FLASHVSR_LQ_CONV2D_SWITCH,
    HAT_TILE_SWITCH,
    IMAGESR_STREAM_Q8_SWITCH,
    PINNED_TRANSFER_SWITCH,
    RESTORE_TILE_SWITCH,
    RIFE_FP32_SWITCH,
    SEEDVR2_FP8_RESIDENT_SWITCH,
    SPAN_ORT_SWITCH,
    VIDEO_TILE_SWITCH,
    CudaDeviceInfo,
    classify_cuda_arch,
    detect_cuda_device_info,
    safe_compile_fixed_tile,
    select_cuda_compile_mode,
    select_cuda_face_batch,
    select_cuda_flashvsr_dtype,
    select_cuda_flashvsr_lq_batched,
    select_cuda_flashvsr_lq_conv2d,
    select_cuda_flashvsr_sparse_attention,
    select_cuda_frame_transfer,
    select_cuda_imagesr_prefer_stream_q8,
    select_cuda_onnx_provider,
    select_cuda_rife_half,
    select_cuda_seedvr2_resident,
    select_cuda_tile_queue,
    select_cuda_tile_size,
)
from localsr.core.inference import GPU_QUEUE_CUDA_SWITCH, InferenceEngine

GIB = 1024**3
MIB = 1024**2
REPO_ROOT = Path(__file__).resolve().parents[1]


def _gpu(
    capability: tuple[int, int],
    *,
    free_gib: float = 16.0,
    total_gib: float = 24.0,
    index: int = 0,
) -> CudaDeviceInfo:
    return CudaDeviceInfo(
        capability=capability,
        arch_class=classify_cuda_arch(capability),
        free_vram_bytes=int(free_gib * GIB),
        total_vram_bytes=int(total_gib * GIB),
        device_index=index,
    )


def _mock_nvidia_cuda(
    monkeypatch: pytest.MonkeyPatch,
    capability: tuple[int, int],
    *,
    free_gib: float = 16.0,
    total_gib: float = 24.0,
) -> None:
    monkeypatch.setattr(torch.version, "hip", None, raising=False)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(torch.cuda, "get_device_capability", lambda _idx=None: capability)
    monkeypatch.setattr(
        torch.cuda,
        "mem_get_info",
        lambda _idx=None: (int(free_gib * GIB), int(total_gib * GIB)),
    )
    monkeypatch.setattr(torch.cuda, "set_per_process_memory_fraction", lambda *_a, **_kw: None)


@pytest.mark.parametrize(
    ("capability", "expected"),
    [
        ((6, 0), "older"),
        ((7, 0), "older"),
        ((7, 5), "turing"),
        ((8, 0), "ampere"),
        ((8, 6), "ampere"),
        ((8, 7), "ampere"),
        ((8, 9), "ada"),
        ((9, 0), "hopper_blackwell"),
        ((10, 0), "hopper_blackwell"),
        ((12, 0), "hopper_blackwell"),
        (None, "unknown"),
    ],
)
def test_classify_cuda_arch_classes(capability, expected):
    assert classify_cuda_arch(capability) == expected


def test_detect_cuda_device_info_rejects_non_cuda_and_rocm(monkeypatch):
    assert detect_cuda_device_info(torch.device("cpu")) is None
    assert detect_cuda_device_info(torch.device("mps")) is None
    assert detect_cuda_device_info("directml:0") is None

    monkeypatch.setattr(torch.version, "hip", "6.4.0", raising=False)
    assert detect_cuda_device_info(torch.device("cuda:0"), capability=(8, 9)) is None


def test_kandinsky_imagesr_q8_stream_rule_and_switch(monkeypatch):
    l4 = _gpu((8, 9), free_gib=20.0)
    t4 = _gpu((7, 5), free_gib=14.0)
    ampere = _gpu((8, 6), free_gib=10.0)
    blackwell = _gpu((12, 0), free_gib=24.0)

    assert select_cuda_imagesr_prefer_stream_q8(quantized=True, info=l4, free_host_bytes=16 * GIB)
    assert select_cuda_imagesr_prefer_stream_q8(
        quantized=True, info=ampere, free_host_bytes=16 * GIB
    )
    assert select_cuda_imagesr_prefer_stream_q8(
        quantized=True, info=blackwell, free_host_bytes=16 * GIB
    )
    # Not measured as a win on Turing or non-quantized BF16, and needs >= 7.5 GiB host RAM.
    assert not select_cuda_imagesr_prefer_stream_q8(
        quantized=True, info=t4, free_host_bytes=16 * GIB
    )
    assert not select_cuda_imagesr_prefer_stream_q8(
        quantized=False, info=l4, free_host_bytes=16 * GIB
    )
    assert not select_cuda_imagesr_prefer_stream_q8(
        quantized=True, info=l4, free_host_bytes=6 * GIB
    )

    monkeypatch.setenv(IMAGESR_STREAM_Q8_SWITCH, "0")
    assert not select_cuda_imagesr_prefer_stream_q8(
        quantized=True, info=l4, free_host_bytes=16 * GIB
    )


def test_seedvr2_fp8_resident_rule_and_switch(monkeypatch):
    l4 = _gpu((8, 9), free_gib=20.0)
    tight = _gpu((8, 9), free_gib=6.0)
    t4 = _gpu((7, 5), free_gib=14.0)

    assert select_cuda_seedvr2_resident("seedvr2_3b_fp8", info=l4) is True
    assert select_cuda_seedvr2_resident("seedvr2_ema_3b_fp8_e4m3fn.safetensors", info=l4) is True
    assert select_cuda_seedvr2_resident("seedvr2_3b_fp8", info=tight) is False
    assert select_cuda_seedvr2_resident("seedvr2_3b_fp8", info=t4) is False
    assert select_cuda_seedvr2_resident("seedvr2_3b_q4", info=l4) is False

    monkeypatch.setenv(SEEDVR2_FP8_RESIDENT_SWITCH, "0")
    assert select_cuda_seedvr2_resident("seedvr2_3b_fp8", info=l4) is False


def test_flashvsr_precision_flex_and_lq_batched_rules_and_switches(monkeypatch):
    t4 = _gpu((7, 5), free_gib=14.0)
    l4 = _gpu((8, 9), free_gib=20.0)
    tight_l4 = _gpu((8, 9), free_gib=4.0)

    assert select_cuda_flashvsr_dtype(info=t4) == torch.float16
    assert select_cuda_flashvsr_dtype(info=l4) == torch.bfloat16

    assert select_cuda_flashvsr_sparse_attention(info=l4) == "flex"
    assert select_cuda_flashvsr_sparse_attention(info=t4) == "gather"

    assert select_cuda_flashvsr_lq_batched(info=l4) is True
    assert select_cuda_flashvsr_lq_batched(info=t4) is False
    assert select_cuda_flashvsr_lq_batched(info=tight_l4) is False

    monkeypatch.setenv(FLASHVSR_FP16_SWITCH, "0")
    assert select_cuda_flashvsr_dtype(info=t4) == torch.bfloat16
    monkeypatch.setenv(FLASHVSR_FLEX_SWITCH, "0")
    assert select_cuda_flashvsr_sparse_attention(info=l4) == "gather"
    monkeypatch.setenv(FLASHVSR_LQ_BATCHED_SWITCH, "0")
    assert select_cuda_flashvsr_lq_batched(info=l4) is False


@pytest.mark.parametrize(
    ("capability", "free_gib", "expected"),
    [
        ((6, 1), 60.0, False),
        ((7, 5), 60.0, False),
        ((8, 6), 60.0, False),
        ((8, 9), 60.0, False),
        ((9, 0), 60.0, True),
        ((12, 0), 15.0, False),
    ],
)
def test_flashvsr_lq_conv2d_only_where_it_was_measured_faster(
    monkeypatch, capability, free_gib, expected
):
    gpu = _gpu(capability, free_gib=free_gib)
    assert select_cuda_flashvsr_lq_conv2d(info=gpu) is expected
    monkeypatch.setenv(FLASHVSR_LQ_CONV2D_SWITCH, "0")
    assert select_cuda_flashvsr_lq_conv2d(info=gpu) is False
    monkeypatch.delenv(FLASHVSR_LQ_CONV2D_SWITCH)
    monkeypatch.setenv(DISABLE_CUDA_TUNING_ENV, "1")
    assert select_cuda_flashvsr_lq_conv2d(info=gpu) is False


@pytest.mark.parametrize(
    ("capability", "dtype", "expected"),
    [
        ((9, 0), torch.bfloat16, True),
        ((9, 0), torch.float16, False),
        ((8, 9), torch.bfloat16, False),
    ],
)
def test_flashvsr_engine_sets_lq_conv2d_for_bf16(
    monkeypatch, tmp_path, capability, dtype, expected
):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from localsr.video_models.flashvsr import engine as fvsr_engine
    from localsr.video_models.flashvsr.torch_flashvsr import pipeline as torch_pipe
    from localsr.video_models.flashvsr.torch_flashvsr.lq_proj import Causal_LQ4x_Proj

    with torch.device("meta"):
        projector = Causal_LQ4x_Proj(in_dim=3, out_dim=8, layer_num=1)

    class FakePipe:
        @classmethod
        def from_pretrained(cls, _dir, *, device, dtype, layout="v11"):
            pipe = cls()
            pipe.dit = SimpleNamespace(LQ_proj_in=projector)
            return pipe

    monkeypatch.setattr(torch_pipe, "FlashVSRTinyPipeline", FakePipe)
    monkeypatch.setattr(fvsr_engine, "_resolve_device_and_backend", lambda _d: ("cuda:0", "cuda"))
    monkeypatch.setattr(torch.cuda, "device", lambda _device: nullcontext())
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda *, including_emulation=True: True)
    _mock_nvidia_cuda(monkeypatch, capability, free_gib=60.0)

    fvsr_engine.FlashVSREngine(str(tmp_path), "cuda:0", cuda_dtype=dtype)
    assert projector.conv1.as_conv2d is expected
    assert projector.conv2.as_conv2d is expected


def test_rife_fp32_rule_and_switch(monkeypatch):
    l4 = _gpu((8, 9), free_gib=20.0)
    tight = _gpu((8, 9), free_gib=0.25)
    t4 = _gpu((7, 5), free_gib=14.0)

    assert select_cuda_rife_half(info=l4) is False
    assert select_cuda_rife_half(info=t4) is True
    assert select_cuda_rife_half(info=tight) is True

    monkeypatch.setenv(RIFE_FP32_SWITCH, "0")
    assert select_cuda_rife_half(info=l4) is True


def test_faces_batch_rule_and_switch(monkeypatch):
    l4 = _gpu((8, 9), free_gib=20.0)
    t4 = _gpu((7, 5), free_gib=14.0)

    assert select_cuda_face_batch(info=l4) == 2
    assert select_cuda_face_batch(info=t4) == 4

    monkeypatch.setenv(FACES_BATCH_SWITCH, "0")
    assert select_cuda_face_batch(info=l4) == 4


def test_tile_size_table_vram_bounds_planner_cap_and_switches(monkeypatch):
    l4 = _gpu((8, 9), free_gib=20.0)
    t4 = _gpu((7, 5), free_gib=14.0)
    low_vram = _gpu((8, 9), free_gib=1.0)
    mid_vram = _gpu((8, 9), free_gib=4.2)

    # NAFNet (denoise & deblur): 192 on sm_75+ with >= 2.5 GiB free.
    assert select_cuda_tile_size("NAFNet", 128, info=l4) == 192
    assert select_cuda_tile_size("NAFNet", 128, info=t4) == 192
    assert select_cuda_tile_size("NAFNet", 128, info=low_vram) == 128
    # Respects planner cap and explicit user tile size.
    assert select_cuda_tile_size("NAFNet", 128, info=l4, max_tile_size=128) == 128
    assert select_cuda_tile_size("NAFNet", 256, info=l4) == 256
    assert select_cuda_tile_size("NAFNet", 64, info=l4) == 64

    # FBCNN: 256 with 2 GiB free, 192 with 1.5 GiB, 128 below.
    assert select_cuda_tile_size("FBCNN", 128, info=l4) == 256
    assert select_cuda_tile_size("FBCNN", 128, info=t4) == 256
    assert select_cuda_tile_size("FBCNN", 128, info=_gpu((8, 9), free_gib=1.75)) == 192
    assert select_cuda_tile_size("FBCNN", 128, info=low_vram) == 128

    # HAT: 256 with >= 5 GiB free, 192 with >= 4 GiB free, 128 below.
    assert select_cuda_tile_size("HAT", 128, info=l4) == 256
    assert select_cuda_tile_size("HAT", 128, info=t4) == 256
    assert select_cuda_tile_size("HAT", 128, info=mid_vram) == 192
    assert select_cuda_tile_size("HAT", 128, info=low_vram) == 128
    assert select_cuda_tile_size("HAT", 128, info=l4, max_tile_size=192) == 192

    # Frame-by-frame SPAN video: 192 for video, unchanged 128 for photo.
    assert select_cuda_tile_size("SPAN", 128, info=l4, workload="video") == 192
    assert select_cuda_tile_size("SPAN", 128, info=t4, workload="video") == 192
    assert select_cuda_tile_size("SPAN", 128, info=l4, workload="photo") == 128

    # Switches turn each win off.
    monkeypatch.setenv(RESTORE_TILE_SWITCH, "0")
    assert select_cuda_tile_size("NAFNet", 128, info=l4) == 128
    assert select_cuda_tile_size("FBCNN", 128, info=l4) == 128
    monkeypatch.delenv(RESTORE_TILE_SWITCH)
    monkeypatch.setenv("LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS", "1")
    assert select_cuda_tile_size("NAFNet", 128, info=l4) == 128
    assert select_cuda_tile_size("FBCNN", 128, info=l4) == 128
    monkeypatch.delenv("LOCALSR_DISABLE_CUDA_RESTORE_DEFAULTS")

    monkeypatch.setenv(HAT_TILE_SWITCH, "0")
    assert select_cuda_tile_size("HAT", 128, info=l4) == 128
    monkeypatch.setenv(VIDEO_TILE_SWITCH, "0")
    assert select_cuda_tile_size("SPAN", 128, info=l4, workload="video") == 128


def test_tile_queue_and_pinned_transfer_rules_and_switches(monkeypatch):
    t4 = _gpu((7, 5), free_gib=14.0)
    l4 = _gpu((8, 9), free_gib=20.0)
    tight = _gpu((7, 5), free_gib=0.25)

    assert select_cuda_tile_queue(info=t4) is True
    assert select_cuda_tile_queue(info=l4) is True
    assert select_cuda_tile_queue(info=_gpu((6, 0))) is False

    transfer = select_cuda_frame_transfer(info=t4)
    assert transfer.pinned is True and transfer.streams == 2
    assert select_cuda_frame_transfer(info=l4).streams == 2
    assert select_cuda_frame_transfer(info=tight).pinned is False
    assert select_cuda_frame_transfer(info=tight).streams == 1

    monkeypatch.setenv(GPU_QUEUE_CUDA_SWITCH, "0")
    assert select_cuda_tile_queue(info=l4) is False
    monkeypatch.setenv(PINNED_TRANSFER_SWITCH, "0")
    disabled_transfer = select_cuda_frame_transfer(info=t4)
    assert disabled_transfer.pinned is False and disabled_transfer.streams == 1


def test_span_onnx_cuda_ep_rule_excludes_pulse_and_respects_availability(monkeypatch):
    monkeypatch.setenv(SPAN_ORT_SWITCH, "1")
    l4 = _gpu((8, 9), free_gib=20.0)
    t4 = _gpu((7, 5), free_gib=14.0)

    assert (
        select_cuda_onnx_provider("SPAN", info=l4, ort_cuda_available=True)
        == "CUDAExecutionProvider"
    )
    assert (
        select_cuda_onnx_provider("SPAN", info=t4, ort_cuda_available=True)
        == "CUDAExecutionProvider"
    )
    # Without onnxruntime-gpu, stay on PyTorch CUDA.
    assert select_cuda_onnx_provider("SPAN", info=l4, ort_cuda_available=False) is None
    # PULSE ORT CUDA was a loss (-23% L4): never select ORT CUDA for PULSE or other models.
    assert select_cuda_onnx_provider("PULSE", info=l4, ort_cuda_available=True) is None
    assert select_cuda_onnx_provider("HAT", info=l4, ort_cuda_available=True) is None
    assert (
        select_cuda_onnx_provider("SPAN", info=l4, precision="fp16", ort_cuda_available=True)
        is None
    )

    monkeypatch.setenv(SPAN_ORT_SWITCH, "0")
    assert select_cuda_onnx_provider("SPAN", info=l4, ort_cuda_available=True) is None


def test_fixed_tile_compile_default_off_and_guarded_opt_in(monkeypatch):
    from localsr.core import triton_runtime

    l4 = _gpu((8, 9), free_gib=20.0)
    t4 = _gpu((7, 5), free_gib=14.0)
    # The policy test simulates a usable CUDA compile runtime as well as device info.
    _mock_nvidia_cuda(monkeypatch, (8, 9))
    monkeypatch.setattr(triton_runtime, "installed_triton_version", lambda: "3.7.1")
    monkeypatch.setattr(triton_runtime, "find_c_compiler", lambda **_kw: "/usr/bin/cc")
    from torch.utils import _triton

    monkeypatch.setattr(_triton, "has_triton", lambda: True)

    # PyTorch 2.15: eager beats compile on Real-ESRGAN -> default OFF.
    assert select_cuda_compile_mode("ESRGAN", info=l4, fixed_shape=True, expected_calls=32) is None

    # Opt-in reduce-overhead requires sm_80+, fixed shape, and enough calls to amortise warmup.
    monkeypatch.setenv(FIXED_TILE_COMPILE_SWITCH, "reduce-overhead")
    assert (
        select_cuda_compile_mode("ESRGAN", info=l4, fixed_shape=True, expected_calls=16)
        == "reduce-overhead"
    )
    assert select_cuda_compile_mode("ESRGAN", info=t4, fixed_shape=True, expected_calls=16) is None
    assert select_cuda_compile_mode("ESRGAN", info=l4, fixed_shape=False, expected_calls=16) is None
    assert select_cuda_compile_mode("ESRGAN", info=l4, fixed_shape=True, expected_calls=2) is None

    # Clean fallback when torch.compile raises.
    module = torch.nn.Conv2d(3, 3, 3, padding=1)
    with patch.object(torch, "compile", side_effect=RuntimeError("triton missing")) as compiler:
        compiled, used = safe_compile_fixed_tile(
            module,
            info=l4,
            fixed_shape=True,
            expected_calls=16,
            mode="reduce-overhead",
        )
    assert compiled is module
    assert used is False
    compiler.assert_called_once()


def test_master_switch_disables_all_cuda_tuning(monkeypatch):
    l4 = _gpu((8, 9), free_gib=20.0)
    t4 = _gpu((7, 5), free_gib=14.0)
    monkeypatch.setenv(DISABLE_CUDA_TUNING_ENV, "1")

    assert not select_cuda_imagesr_prefer_stream_q8(
        quantized=True, info=l4, free_host_bytes=16 * GIB
    )
    assert not select_cuda_seedvr2_resident("seedvr2_3b_fp8", info=l4)
    assert select_cuda_flashvsr_dtype(info=t4) == torch.bfloat16
    assert select_cuda_flashvsr_sparse_attention(info=l4) == "gather"
    assert select_cuda_flashvsr_lq_batched(info=l4) is False
    assert select_cuda_rife_half(info=l4) is True
    assert select_cuda_face_batch(info=l4) == 4
    assert select_cuda_tile_size("NAFNet", 128, info=l4) == 128
    assert select_cuda_tile_size("FBCNN", 128, info=l4) == 128
    assert select_cuda_tile_size("HAT", 128, info=l4) == 128
    assert select_cuda_tile_size("SPAN", 128, info=l4, workload="video") == 128
    assert select_cuda_tile_queue(info=l4) is False
    assert select_cuda_frame_transfer(info=t4).pinned is False
    assert select_cuda_onnx_provider("SPAN", info=l4, ort_cuda_available=True) is None


def test_kandinsky_choose_memory_plan_uses_cuda_tuning_on_sm89(monkeypatch):
    q8 = model_catalog.PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)

    choice = kandinsky_sr.choose_memory_plan(
        q8, "cuda:0", 20 * GIB, "20.0 GB free", host_free=16 * GIB
    )
    assert choice.plan.stream_blocks is True
    assert choice.plan.direct_q8 is True
    assert choice.plan.attention_chunk == 1024

    # When host RAM is below 7.5 GiB, fall back to resident rather than refusing.
    low_host = kandinsky_sr.choose_memory_plan(
        q8, "cuda:0", 20 * GIB, "20.0 GB free", host_free=5 * GIB
    )
    assert low_host.plan.is_resident is True

    monkeypatch.setenv(IMAGESR_STREAM_Q8_SWITCH, "0")
    reverted = kandinsky_sr.choose_memory_plan(
        q8, "cuda:0", 20 * GIB, "20.0 GB free", host_free=16 * GIB
    )
    assert reverted.plan.is_resident is True


def test_inference_queue_backend_defaults_on_for_nvidia_cuda(monkeypatch):
    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)
    monkeypatch.delenv(GPU_QUEUE_CUDA_SWITCH, raising=False)
    assert inference._queue_backend(torch.device("cuda", 0)) is not None

    monkeypatch.setenv(GPU_QUEUE_CUDA_SWITCH, "0")
    assert inference._queue_backend(torch.device("cuda", 0)) is None


def test_inference_load_model_routes_span_to_ort_cuda_when_available(monkeypatch, tmp_path):
    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)
    monkeypatch.setenv(SPAN_ORT_SWITCH, "1")
    monkeypatch.setattr("localsr.core.onnx_runtime.cuda_ep_available", lambda _index: True)
    seen: list[object] = []

    class DummyAdapter:
        def load(self, path, device, precision, *, onnx_route=None, coreml_units=()):
            seen.append((device, precision, onnx_route))
            return types.SimpleNamespace(), None

    engine = InferenceEngine(DummyAdapter())
    span_path = str(tmp_path / "span.pth")
    pulse_path = str(tmp_path / "pulse.pth")
    Path(span_path).write_bytes(b"0")
    Path(pulse_path).write_bytes(b"0")

    span_info = types.SimpleNamespace(architecture="SPAN", half_supported=True, scale=4)
    pulse_info = types.SimpleNamespace(architecture="PULSE", half_supported=True, scale=4)

    engine.load_model(span_path, "cuda:0", "auto", span_info)
    assert seen[-1][2] is not None
    assert seen[-1][2].provider == "CUDAExecutionProvider"

    engine.load_model(pulse_path, "cuda:0", "auto", pulse_info)
    assert seen[-1][2] is None

    monkeypatch.setenv(SPAN_ORT_SWITCH, "0")
    engine.load_model(span_path, "cuda:0", "auto", span_info)
    assert seen[-1][2] is None


def test_rife_synthesizer_uses_fp32_on_sm89_and_fp16_on_sm75(monkeypatch, tmp_path):
    from localsr.video_models.rife import engine as rife_engine

    ckpt = tmp_path / "flownet.pkl"
    ckpt.write_bytes(b"")
    dummy_model = torch.nn.Linear(2, 2)
    monkeypatch.setattr(rife_engine, "IFNet", lambda: dummy_model)
    monkeypatch.setattr(rife_engine, "_load_state", lambda _p: dummy_model.state_dict())
    moved: list[tuple[torch.device, torch.dtype]] = []

    def fake_to(device=None, dtype=None, *args, **kwargs):
        moved.append((device, dtype))
        return dummy_model

    monkeypatch.setattr(dummy_model, "to", fake_to)

    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)
    synth_l4 = rife_engine.RifeSynthesizer(ckpt, "cuda:0")
    assert synth_l4.half is False
    assert moved[-1][1] == torch.float32

    monkeypatch.setenv(RIFE_FP32_SWITCH, "0")
    synth_off = rife_engine.RifeSynthesizer(ckpt, "cuda:0")
    assert synth_off.half is True
    assert moved[-1][1] == torch.float16
    monkeypatch.delenv(RIFE_FP32_SWITCH)

    _mock_nvidia_cuda(monkeypatch, (7, 5), free_gib=14.0)
    synth_t4 = rife_engine.RifeSynthesizer(ckpt, "cuda:0")
    assert synth_t4.half is True
    assert moved[-1][1] == torch.float16


def test_seedvr2_engine_uses_resident_fp8_on_sm89_and_respects_switch(monkeypatch, tmp_path):
    from localsr.video_models.seedvr2 import engine as seed_engine

    dit_file = tmp_path / "seedvr2_ema_3b_fp8_e4m3fn.safetensors"
    dit_file.write_bytes(b"fixture")
    ctx_calls: list[dict] = []
    prep_calls: list[dict] = []

    def fake_setup(**kwargs):
        ctx = {**kwargs, "compute_dtype": torch.bfloat16}
        ctx_calls.append(ctx)
        return ctx

    def fake_prepare(**kwargs):
        prep_calls.append(kwargs)
        return object(), {}

    monkeypatch.setattr(seed_engine, "setup_generation_context", fake_setup)
    monkeypatch.setattr(seed_engine, "prepare_runner", fake_prepare)
    monkeypatch.setattr(
        seed_engine,
        "read_memory",
        lambda device: {"device_free_memory": torch.cuda.mem_get_info(device)[0]},
    )
    monkeypatch.setattr(seed_engine, "load_text_embeddings", lambda *a, **kw: {})

    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)
    seed_engine.SeedVR2Engine(str(tmp_path), "cuda:0", "auto", model_id="seedvr2_3b_fp8")
    assert ctx_calls[-1]["dit_offload_device"] is None
    assert ctx_calls[-1]["vae_offload_device"] is None
    assert ctx_calls[-1]["tensor_offload_device"] is None
    assert prep_calls[-1]["block_swap_config"] is None

    monkeypatch.setenv(SEEDVR2_FP8_RESIDENT_SWITCH, "0")
    seed_engine.SeedVR2Engine(str(tmp_path), "cuda:0", "auto", model_id="seedvr2_3b_fp8")
    assert ctx_calls[-1]["dit_offload_device"] == "cpu"
    assert prep_calls[-1]["block_swap_config"] is not None
    monkeypatch.delenv(SEEDVR2_FP8_RESIDENT_SWITCH)

    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=5.0)
    seed_engine.SeedVR2Engine(str(tmp_path), "cuda:0", "auto", model_id="seedvr2_3b_fp8")
    assert ctx_calls[-1]["dit_offload_device"] == "cpu"
    assert prep_calls[-1]["block_swap_config"] is not None


def test_flashvsr_engine_selects_turing_fp16_and_ada_lq_batched(monkeypatch, tmp_path):
    from localsr.video_models.flashvsr import engine as fvsr_engine
    from localsr.video_models.flashvsr.torch_flashvsr import pipeline as torch_pipe

    created: list[tuple[torch.dtype, object]] = []

    class FakePipe:
        def __init__(self, dtype):
            self.torch_dtype = dtype
            self.batched_lq_proj = False

        @classmethod
        def from_pretrained(cls, _dir, *, device, dtype, layout="v11"):
            pipe = cls(dtype)
            created.append((dtype, pipe))
            return pipe

    from contextlib import nullcontext

    monkeypatch.setattr(torch.cuda, "device", lambda _device: nullcontext())
    monkeypatch.setattr(
        torch.cuda,
        "is_bf16_supported",
        lambda *, including_emulation=True: (
            including_emulation or torch.cuda.get_device_capability()[0] >= 8
        ),
    )
    monkeypatch.setattr(torch_pipe, "FlashVSRTinyPipeline", FakePipe)
    monkeypatch.setattr(fvsr_engine, "_resolve_device_and_backend", lambda _d: ("cuda:0", "cuda"))

    _mock_nvidia_cuda(monkeypatch, (7, 5), free_gib=14.0)
    eng_t4 = fvsr_engine.FlashVSREngine(str(tmp_path), "cuda:0")
    assert created[-1][0] == torch.float16
    assert eng_t4.pipeline.batched_lq_proj is False

    monkeypatch.setenv(FLASHVSR_FP16_SWITCH, "0")
    fvsr_engine.FlashVSREngine(str(tmp_path), "cuda:0")
    assert created[-1][0] == torch.bfloat16
    monkeypatch.delenv(FLASHVSR_FP16_SWITCH)

    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)
    eng_l4 = fvsr_engine.FlashVSREngine(str(tmp_path), "cuda:0")
    assert created[-1][0] == torch.bfloat16
    assert eng_l4.pipeline.batched_lq_proj is True

    monkeypatch.setenv(FLASHVSR_LQ_BATCHED_SWITCH, "0")
    eng_l4_off = fvsr_engine.FlashVSREngine(str(tmp_path), "cuda:0")
    assert eng_l4_off.pipeline.batched_lq_proj is False


def test_flashvsr_sparse_attention_defaults_flex_on_sm89_with_gather_fallback(monkeypatch):
    from localsr.video_models.flashvsr.torch_flashvsr import rocm_attention as ra

    _mock_nvidia_cuda(monkeypatch, (8, 9), free_gib=20.0)
    monkeypatch.delenv("FLASHVSR_ATTENTION", raising=False)
    monkeypatch.delenv(FLASHVSR_FLEX_SWITCH, raising=False)

    q = torch.randn(1, 2, 128, 16)
    k = torch.randn(1, 2, 128, 16)
    v = torch.randn(1, 2, 128, 16)
    mask = torch.ones(1, 2, 1, 1, dtype=torch.bool)

    called: list[str] = []
    monkeypatch.setattr(ra, "_FAILED_DEFAULT_FLEX", set())
    monkeypatch.setattr(ra, "_CUDA_BACKEND_CACHE", {})
    monkeypatch.setattr(
        ra, "resolve_flashvsr_attention_backend", lambda *_args, **_kwargs: ("flex", "verified")
    )
    monkeypatch.setattr(
        ra,
        "gather_attention",
        lambda q, k, v, mask, precision="native": (called.append("gather"), torch.zeros_like(q))[1],
    )

    def fail_flex():
        called.append("flex")
        raise RuntimeError("flex compile failed")

    monkeypatch.setattr(ra, "_compiled_attention", fail_flex)
    # Pretend the tensor is on CUDA sm_89 while keeping data on CPU.
    monkeypatch.setattr(
        "localsr.core.cuda_tuning.detect_cuda_device_info",
        lambda _dev, **_kw: _gpu((8, 9), free_gib=20.0),
    )
    out = ra.sparse_attention(q, k, v, mask)
    assert out.shape == q.shape
    assert called == ["flex", "gather"]
    ra.sparse_attention(q, k, v, mask)
    assert called == ["flex", "gather", "gather"]


def test_cuda_kit_remeasure_manifests_exist_and_cover_defaults():
    for name, expected_cc, expected_cases in (
        (
            "l4-tuning-confirm.yaml",
            [8, 9],
            {
                "kandinsky-imagesr",
                "seedvr2-fp8-storage",
                "flashvsr-tiny",
                "rife",
                "faces-aligned",
                "restoration-denoise",
                "restoration-deblur",
                "restoration-jpeg",
                "photo-hat",
                "frame-by-frame",
                "frame-transfer",
                "photo-onnx",
            },
        ),
        (
            "t4-tuning-confirm.yaml",
            [7, 5],
            {
                "flashvsr-tiny",
                "restoration-denoise",
                "restoration-deblur",
                "restoration-jpeg",
                "photo-hat",
                "frame-by-frame",
                "frame-transfer",
                "photo-onnx",
            },
        ),
    ):
        path = REPO_ROOT / "scripts" / "cuda_kit" / "manifests" / name
        assert path.is_file(), f"Missing re-measure manifest: {path}"
        data = json.loads(path.read_text(encoding="utf-8"))
        assert data["capability"] == expected_cc
        names = {case["name"] for case in data["cases"]}
        assert expected_cases.issubset(names)


def test_span_cuda_requires_explicit_opt_in_until_packaged_quality_is_verified(monkeypatch):
    monkeypatch.delenv(SPAN_ORT_SWITCH, raising=False)
    assert select_cuda_onnx_provider("SPAN", info=_gpu((8, 9)), ort_cuda_available=True) is None
    monkeypatch.setenv(SPAN_ORT_SWITCH, "1")
    assert (
        select_cuda_onnx_provider("SPAN", info=_gpu((8, 9)), ort_cuda_available=True)
        == "CUDAExecutionProvider"
    )
