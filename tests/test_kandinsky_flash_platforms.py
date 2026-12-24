"""Where Kandinsky ImageSR 2.0 Flash is offered (lane 491, every platform but the Radeon VII).

Flash runs on Apple GPUs (MLX or PyTorch MPS) of Macs with 24 GB, and on CUDA and ROCm cards of
8 GB. The Windows DirectML and CPU engines and the Linux XPU edition list its feature too (they
have PyTorch 2.15 and Diffusers), so the engine itself has to refuse the devices it has no backend
for: DirectML, Intel XPU, OpenVINO and the CPU.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from localsr.core import kandinsky_sr
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID

FLASH_ID = "kandinsky_imagesr_2_flash_q8"
GIB = 2**30


@pytest.mark.parametrize("device", ["directml:0", "xpu:0", "openvino:GPU"])
def test_flash_refuses_devices_without_a_pytorch_backend(device):
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="runs on Apple, NVIDIA and AMD"):
        kandinsky_sr.admit(model, device, "auto", output_shape=(2048, 2048))
    (entry,) = kandinsky_sr.preview_photo_plans(
        device, output_shape=(2048, 2048), model_ids=[FLASH_ID], total_ram=16 * GIB
    )
    assert not entry["admitted"] and entry["reason_code"] == "unsupported_device"


def test_flash_refuses_the_cpu():
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="too slow on the CPU"):
        kandinsky_sr.admit(model, "cpu", "auto", total_ram=64 * GIB, output_shape=(1024, 1024))
    (entry,) = kandinsky_sr.preview_photo_plans(
        "cpu", output_shape=(1024, 1024), model_ids=[FLASH_ID], total_ram=64 * GIB
    )
    assert not entry["admitted"] and entry["reason_code"] == "unsupported_cpu"


def test_flash_refuses_a_16_gb_mac_before_reading_its_memory():
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="at least 24 GB"):
        kandinsky_sr.admit(
            model, "mps", "auto", total_ram=16 * GIB, mps_free=12 * GIB, output_shape=(1024, 1024)
        )
    (entry,) = kandinsky_sr.preview_photo_plans(
        "mps",
        output_shape=(1024, 1024),
        model_ids=[FLASH_ID],
        total_ram=16 * GIB,
        ram_free=12 * GIB,
        device_free=12 * GIB,
    )
    assert not entry["admitted"] and entry["reason_code"] == "installed_mac_too_small"


# ----- NVIDIA cards without native BF16 (Turing sm_75, the oldest the CUDA engine runs on) -----

# Lane 491 xplat, Kaggle T4 (sm_75, 15 GB, torch 2.15.0+cu132), Flash Q8 at Creativity 4: the
# device-level peak (total - free, polled every 0.1 s, less the CUDA context) per result, in
# FP16 with an FP16 VAE. Against FP32 on the same card the results were 40.6-53 dB apart with the
# same LPIPS/DISTS on the 8 GD-0 photos (x2 and x4), and 2.4x as fast (1024 px 4.2 s against
# 10.3 s, 2048 px 21.7 s against 51.1 s, 4096 px 85.7 s against 205.9 s).
T4_FP16_PEAKS = {(1024, 1024): 6.48, (2048, 2048): 5.29, (4096, 4096): 9.00}


def _fake_t4(monkeypatch):
    from test_kandinsky_sr_turing_fp32 import _patch_fake_gpu

    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )


def test_flash_runs_fp16_on_nvidia_cards_without_native_bf16(monkeypatch):
    import torch

    flash = PHOTO_CATALOG_BY_ID[FLASH_ID]
    four_b = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
    _fake_t4(monkeypatch)
    admitted = kandinsky_sr.admit(
        flash, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB, output_shape=(2048, 2048)
    )
    assert (admitted.compute_dtype, admitted.vae_dtype) == (torch.float16, torch.float16)
    # The 4B keeps FP32 there (its residual stream overflows in FP16).
    four = kandinsky_sr.admit(four_b, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert (four.compute_dtype, four.vae_dtype) == (torch.float32, torch.float32)
    # The FP32 precision setting and the engine's override still choose FP32.
    fp32 = kandinsky_sr.admit(flash, "cuda:0", "fp32", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert fp32.compute_dtype == torch.float32
    monkeypatch.setenv(kandinsky_sr.KANDINSKY_SR_CUDA_DTYPE_ENV, "fp32")
    forced = kandinsky_sr.admit(flash, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert forced.compute_dtype == torch.float32

    # The test kwarg path agrees. On ROCm without native BF16 Flash computes in FP16 with an
    # FP32 VAE (flash.py lowers only the decoder); the 4B keeps FP32 there.
    def resolve(flash=True):
        return kandinsky_sr._resolve_dtypes(
            "cuda", "cuda:0", "auto", True, cuda_bf16=False, flash=flash
        )

    assert resolve() == ("fp16", "fp16")
    monkeypatch.setattr(kandinsky_sr, "_is_rocm", lambda: True)
    assert resolve() == ("fp16", "fp32")
    assert resolve(flash=False) == ("fp32", "fp32")


@pytest.mark.parametrize("arch", ["gfx906", "gfx1030", "gfx1010"])
def test_flash_runs_fp16_with_an_fp32_vae_on_amd_cards_without_native_bf16(monkeypatch, arch):
    # Radeon VII (gfx906) and RDNA1/2: never emulated BF16 for Flash (on the T4 it was 2x slower
    # than FP32 and peaked 1.7x over the BF16 charge), FP16 as measured on the VII instead.
    import torch
    from test_kandinsky_sr_turing_fp32 import _patch_fake_gpu

    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName=arch)},
        emulated_bf16_devices={0},
    )
    flash = PHOTO_CATALOG_BY_ID[FLASH_ID]
    admitted = kandinsky_sr.admit(
        flash, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB, output_shape=(2048, 2048)
    )
    assert (admitted.compute_dtype, admitted.vae_dtype) == (torch.float16, torch.float32)
    # The setting and the engine's override still choose FP32.
    fp32 = kandinsky_sr.admit(flash, "cuda:0", "fp32", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert fp32.compute_dtype == torch.float32
    monkeypatch.setenv(kandinsky_sr.KANDINSKY_SR_CUDA_DTYPE_ENV, "fp32")
    forced = kandinsky_sr.admit(flash, "cuda:0", "auto", cuda_free=14 * GIB, ram_free=16 * GIB)
    assert forced.compute_dtype == torch.float32


def test_an_8_gb_turing_card_runs_flash_up_to_2048_px(monkeypatch):
    # In FP32 the smallest Flash result needs about 10.8 GB, so an 8 GB RTX 2070/2080 was refused
    # whatever the photo; FP16 is charged the BF16 line.
    flash = PHOTO_CATALOG_BY_ID[FLASH_ID]
    card = dict(cuda_free=int(7.5 * GIB), cuda_total=8 * GIB, cuda_bf16=False, ram_free=32 * GIB)
    for shape in ((1024, 1024), (2048, 2048)):
        kandinsky_sr.admit(flash, "cuda", "auto", output_shape=shape, **card)
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="graphics memory"):
        kandinsky_sr.admit(flash, "cuda", "auto", output_shape=(4096, 4096), **card)


@pytest.mark.parametrize(("shape", "peak_gib"), sorted(T4_FP16_PEAKS.items()))
def test_flash_fp16_charge_covers_the_t4_peaks(shape, peak_gib):
    flash = PHOTO_CATALOG_BY_ID[FLASH_ID]
    assert kandinsky_sr._flash_resident_need(flash, "cuda", "fp16", shape) >= peak_gib * GIB


def _overflowing_pipeline(monkeypatch, *, compute, error="numerical overflow"):
    """A tiny Flash pipeline whose first prediction overflows while it computes in FP16."""
    import torch
    from test_kandinsky_flash import tiny_flash, tiny_flash_pipeline

    from localsr.image_models.kandinsky_sr.engine import Q8Linear

    transformer = tiny_flash(1).to(compute)
    # One Q8 layer, as a GGUF transformer has: its expansion dtype follows the run.
    transformer.q8 = Q8Linear(32, 8, compute)
    transformer.q8.qweight = torch.ones(8, 32, dtype=torch.int8)
    transformer.q8.scales = torch.ones(8, 1, dtype=torch.float16)
    pipeline = tiny_flash_pipeline(transformer, side=64)
    pipeline.compute_dtype = compute
    seen = []

    def predict(latent, index):
        dtypes = (pipeline.compute_dtype, next(transformer.parameters()).dtype)
        seen.append((*dtypes, transformer.q8.compute_dtype))
        if pipeline.compute_dtype == torch.float16:
            if error != "numerical overflow":
                raise RuntimeError(error)
            return torch.full_like(latent, float("inf"))
        return torch.zeros_like(latent)

    monkeypatch.setattr(pipeline, "_predict", predict)
    return pipeline, transformer, seen


def test_a_flash_photo_that_overflows_in_fp16_runs_again_in_fp32(monkeypatch):
    import torch

    pipeline, transformer, seen = _overflowing_pipeline(monkeypatch, compute=torch.float16)
    rows = []
    pipeline.run(torch.rand(3, 40, 56), 2, 4, rows=rows.append)
    assert seen == [
        (torch.float16, torch.float16, torch.float16),
        (torch.float32, torch.float32, torch.float32),
    ]
    out = torch.cat([r.pixels for r in sorted(rows, key=lambda r: r.top)], dim=1)
    assert out.shape == (3, 80, 112) and bool(torch.isfinite(out).all())
    # The cached bundle is back in its own dtypes, BF16 tables included.
    assert pipeline.compute_dtype == torch.float16
    assert transformer.q8.compute_dtype == torch.float16
    assert {p.dtype for p in transformer.parameters()} == {torch.float16}
    assert transformer.q8.scales.dtype == torch.float16


def test_an_fp16_overflow_with_an_fp32_encoder_retries_with_an_fp32_decoder(monkeypatch):
    # ROCm without native BF16: FP16 compute, FP32 VAE with an FP16 decoder, Q8 in pieces.
    import torch

    pipeline, transformer, seen = _overflowing_pipeline(monkeypatch, compute=torch.float16)
    pipeline.vae.decoder.half()
    pipeline.decode_dtype = torch.float16
    transformer.q8.token_chunk = 16
    decoded = []
    original = pipeline.vae.decode

    def decode(latent, *args, **kwargs):
        decoded.append((latent.dtype, next(pipeline.vae.decoder.parameters()).dtype))
        return original(latent, *args, **kwargs)

    monkeypatch.setattr(pipeline.vae, "decode", decode)
    seen_chunks = []
    predict = pipeline._predict

    def chunked(latent, index):
        seen_chunks.append(transformer.q8.token_chunk)
        return predict(latent, index)

    monkeypatch.setattr(pipeline, "_predict", chunked)
    pipeline.run(torch.rand(3, 40, 56), 2, 4, rows=lambda r: None)
    assert len(seen) == 2 and seen_chunks == [16, None]
    # The FP16 attempt decodes in FP16 before its result is checked; the retry decodes in FP32.
    first = decoded.index((torch.float32, torch.float32))
    assert first > 0 and set(decoded[:first]) == {(torch.float16, torch.float16)}
    assert set(decoded[first:]) == {(torch.float32, torch.float32)}
    assert pipeline.decode_dtype == torch.float16 and pipeline.vae_dtype == torch.float32
    assert transformer.q8.token_chunk == 16
    assert {p.dtype for p in pipeline.vae.decoder.parameters()} == {torch.float16}
    assert {p.dtype for p in pipeline.vae.encoder.parameters()} == {torch.float32}


def test_other_flash_errors_and_fp32_overflows_are_not_retried(monkeypatch):
    import torch

    pipeline, _, seen = _overflowing_pipeline(monkeypatch, compute=torch.float16, error="boom")
    with pytest.raises(RuntimeError, match="boom"):
        pipeline.run(torch.rand(3, 40, 56), 2, 4, rows=lambda r: None)
    assert len(seen) == 1
    pipeline, _, seen = _overflowing_pipeline(monkeypatch, compute=torch.float32)
    monkeypatch.setattr(
        pipeline, "_predict", lambda latent, index: torch.full_like(latent, float("nan"))
    )
    with pytest.raises(RuntimeError, match="numerical overflow"):
        pipeline.run(torch.rand(3, 40, 56), 2, 4, rows=lambda r: None)
