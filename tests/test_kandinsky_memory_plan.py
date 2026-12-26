"""Kandinsky ImageSR picks its memory plan (lowmem.py) from the memory the job's device has.

Every test runs on the CPU with tiny models; the readings of CUDA, ROCm and Apple GPUs are
replaced where a test needs them.
"""

from __future__ import annotations

import threading
import weakref
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch
from test_kandinsky_lowmem import tiny_transformer as tiny_q8_transformer
from test_kandinsky_lowmem import tiny_vae as tiny_lowmem_vae
from test_kandinsky_sr import (
    BF16,
    GIB,
    Q8,
    TINY,
    StubPipeline,
    job_data,
    tiny_transformer,
    tiny_vae,
    write_photo,
    write_tiny_gguf,
)

from localsr.core import kandinsky_sr
from localsr.core.inference import InferenceEngine
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr import lowmem
from localsr.protocol.messages import JobCompleted, LogMessage
from localsr.worker.image_job import ImageJobRunner

RESIDENT = lowmem.LowMemoryPlan()
SAVERS = lowmem.LowMemoryPlan(attention_chunk=1024, vae_band_rows=128, direct_q8=True)
LOSSLESS = lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)
STREAM = lowmem.LowMemoryPlan(True, 1024, 128, True)
SMALL = lowmem.LowMemoryPlan(True, 512, 64, True)
CPU_Q8 = replace(Q8, gpu_only=False)


def admission(kind: str, dtype=torch.bfloat16) -> kandinsky_sr.Admission:
    device = {"cuda": "cuda:0"}.get(kind, kind)
    return kandinsky_sr.Admission(torch.device(device), dtype, dtype, f"kandinsky-{kind}")


def make_engine() -> InferenceEngine:
    adapter = SimpleNamespace(
        load=lambda *_a, **_k: pytest.fail("a bundle is not loaded as a checkpoint"),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
    )
    return InferenceEngine(adapter)


@pytest.fixture
def bundles(monkeypatch, tmp_path):
    """``load_bundle`` replaced by a recorder; the device reading says ``free`` (64 GiB)."""
    import psutil

    calls: list[dict] = []
    reading = {"free": 64 * GIB}

    def load_bundle(*_args, **kwargs):
        calls.append(kwargs)
        pipeline = StubPipeline()
        pipeline.low_memory = kwargs.get("plan")
        pipeline.vae_dtype = kwargs.get("vae_dtype", pipeline.vae_dtype)
        return pipeline

    def memory_reading(device, *, held_bytes=0):
        free = reading["free"] + held_bytes
        return free, f"{free / GIB:.1f} GB free on {device}"

    monkeypatch.setattr(E, "load_bundle", load_bundle)
    monkeypatch.setattr(kandinsky_sr, "memory_reading", memory_reading)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=64 * GIB, available=64 * GIB)
    )
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    directory = tmp_path / "bundle"
    directory.mkdir()
    return SimpleNamespace(calls=calls, reading=reading, directory=directory)


# ----- the plan for each simulated budget ------------------------------------------------------


@pytest.mark.parametrize(
    ("model", "kind", "budget_gib", "expected"),
    [
        (Q8, "cuda", 12, RESIDENT),
        (Q8, "cuda", 8.8, RESIDENT),  # the catalog's measured 8.8 GiB peak
        (Q8, "cuda", 8, LOSSLESS),
        (Q8, "cuda", 6, LOSSLESS),
        (Q8, "cuda", 4, LOSSLESS),
        (Q8, "cuda", 3, STREAM),
        (Q8, "cuda", 2, SMALL),
        (BF16, "cuda", 12, RESIDENT),
        (BF16, "cuda", 8, LOSSLESS),
        (BF16, "cuda", 4, LOSSLESS),
        (Q8, "mps", 12, RESIDENT),
        (Q8, "mps", 8, replace(LOSSLESS, mapped=True)),
        (Q8, "mps", 6, replace(LOSSLESS, mapped=True)),
        (Q8, "mps", 4, replace(SMALL, mapped=True)),
        (CPU_Q8, "cpu", 12, RESIDENT),
        (CPU_Q8, "cpu", 8, SAVERS),
    ],
)
def test_each_simulated_budget_picks_its_plan(bundles, model, kind, budget_gib, expected):
    lines: list[str] = []
    pipeline = kandinsky_sr.load(
        make_engine(),
        model,
        bundles.directory,
        admission(kind, torch.float32 if kind == "cpu" else torch.bfloat16),
        memory_budget=int(budget_gib * GIB),
        log=lines.append,
    )
    (call,) = bundles.calls
    # The resident plan loads exactly as RC1 did: no plan at all.
    assert call["plan"] == (None if expected.is_resident else expected)
    assert (pipeline.low_memory or RESIDENT) == expected
    (line,) = lines
    assert f"memory plan: {expected}" in line
    assert f"memory budget of {budget_gib:.1f} GB" in line
    assert "no plan fits" not in line


def test_a_gpu_budget_under_the_smallest_plan_is_refused(bundles):
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="needs about 1.9 GB"):
        kandinsky_sr.load(
            make_engine(), Q8, bundles.directory, admission("cuda"), memory_budget=1 * GIB
        )
    assert bundles.calls == []


@pytest.mark.parametrize(
    ("model", "kind", "budget_gib"),
    [(Q8, "mps", 3), (CPU_Q8, "cpu", 6)],
)
def test_a_mac_or_cpu_below_every_plan_is_refused(bundles, model, kind, budget_gib):
    """When no plan fits the measured budget, Apple GPUs and CPU refuse rather than forcing
    the smallest plan (SPEC §8)."""
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.load(
            make_engine(),
            model,
            bundles.directory,
            admission(kind, torch.float32 if kind == "cpu" else torch.bfloat16),
            memory_budget=budget_gib * GIB,
        )
    assert bundles.calls == []


def test_the_budget_only_caps_what_the_device_has(bundles):
    bundles.reading["free"] = 5 * GIB
    lines: list[str] = []
    kandinsky_sr.load(
        make_engine(),
        Q8,
        bundles.directory,
        admission("cuda"),
        memory_budget=12 * GIB,
        log=lines.append,
    )
    assert bundles.calls[0]["plan"] == LOSSLESS
    assert "5.0 GB free on cuda:0" in lines[0] and "budget" not in lines[0]
    assert "resident needs about 8.8 GB" in lines[0]


@pytest.mark.parametrize(("hip", "gemm"), [("7.2", None), ("7.2", "0"), (None, None)])
@pytest.mark.parametrize("model", [Q8, BF16, PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_int8"]])
def test_4b_im2col_resident_and_streaming_floors(monkeypatch, hip, gemm, model):
    monkeypatch.setattr(torch.version, "hip", hip)
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    if gemm:
        monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", gemm)
    active = bool(hip and not gemm)
    device = "cuda:0"
    mib = 2**20
    int8 = kandinsky_sr.resident_only(model)
    resident = model.peak_vram_bytes
    if active:
        resident = (13824 + (0 if model.quantized else 7563 - 4047)) * mib
    assert kandinsky_sr.bundle_peak_bytes(model, "cuda", compute_dtype="bf16") == resident
    assert kandinsky_sr.bundle_peak_bytes(model, "cuda") == resident
    smallest = kandinsky_sr._smallest_cuda_plan_need_bytes(model, "bf16", None)
    if int8:
        assert smallest == resident
        if active:
            assert resident >= 12.4 * GIB
        if not hip:
            with pytest.raises(kandinsky_sr.KandinskyRefused, match="AMD"):
                kandinsky_sr.admit(model, device, "auto", cuda_free=16 * GIB)
            return
        expected = [(RESIDENT, resident)]
    else:
        if active:
            extra = 0 if model.quantized else 2 * (151 - 80.7)
            streamed = [int((base + extra) * mib) for base in (8806, 3072, 2560)]
            assert streamed[1] >= 2.72 * GIB and streamed[2] >= 2.19 * GIB
            for plan, key in lowmem.PLAN_LADDER[:2]:
                math_need = lowmem.plan_need_bytes(
                    plan, key, quantized=model.quantized, sdpa_kind="math"
                )
                assert math_need >= (streamed[0] if plan.stream_blocks else resident)
        else:
            block = 80.7 if model.quantized else 151
            streamed = [
                int((10.4 + 2 * block + 160 + live) * 1.17 * mib) for live in (2562, 1547, 1291)
            ]
        assert smallest == streamed[-1]
        expected = [(RESIDENT, resident), *zip((LOSSLESS, STREAM, SMALL), streamed, strict=True)]
    for plan, need in expected:
        choice = kandinsky_sr.choose_memory_plan(
            model, device, need, "test", host_free=32 * GIB, compute_dtype="bf16"
        )
        assert (choice.plan, choice.need_bytes, choice.resident_need_bytes) == (
            plan,
            need,
            resident,
        )
        (entry,) = kandinsky_sr.preview_photo_plans(
            device,
            model_ids=[model.model_id],
            device_total=24 * GIB,
            device_free=need,
            ram_free=32 * GIB,
            total_ram=48 * GIB,
        )
        assert entry["admitted"] and entry["plan"] == str(plan)
        assert entry["required_bytes"] == need
        assert entry["runs_in_parts"] == plan.stream_blocks
        assert entry["may_change_seams"] == bool(plan.vae_band_rows)
        kandinsky_sr.admit(
            model,
            device,
            "auto",
            cuda_total=24 * GIB,
            cuda_free=need,
            cuda_bf16=True,
            ram_free=32 * GIB,
        )
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="free graphics memory"):
        kandinsky_sr.admit(
            model,
            device,
            "auto",
            cuda_total=24 * GIB,
            cuda_free=smallest - 1,
            cuda_bf16=True,
            ram_free=32 * GIB,
        )
    headroom = resident - kandinsky_sr.bundle_weights_bytes(model)
    keep = dict(loaded_device=torch.device(device), cuda_bf16=True, empty_cache=lambda _: None)
    assert kandinsky_sr.can_keep_resident(model, device, "auto", free_memory=headroom, **keep)
    assert not kandinsky_sr.can_keep_resident(
        model, device, "auto", free_memory=headroom - 1, **keep
    )


def test_flash_im2col_load_switches_cached_plan_and_logs_the_patch_size(monkeypatch, bundles):
    monkeypatch.setattr(torch.version, "hip", "7.2")
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    model = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_flash_q8"]
    engine = make_engine()
    lines = []
    args = (engine, model, bundles.directory, admission("cuda"))
    pipeline = kandinsky_sr.load(*args, output_shape=(1024, 1024), log=lines.append)
    assert bundles.calls[0]["flash"] and pipeline.low_memory == lowmem.LowMemoryPlan(vae_tile=512)
    assert "vae_tile:512" in lines[0]
    assert kandinsky_sr.load(*args, output_shape=(4096, 4096)) is pipeline
    assert len(bundles.calls) == 1
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    assert kandinsky_sr.load(*args, output_shape=(1024, 1024)) is not pipeline
    assert bundles.calls[1]["plan"] is None


def test_4b_im2col_fp32_counts_the_larger_workspace(monkeypatch):
    monkeypatch.setattr(torch.version, "hip", "7.2")
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    for model, whole_gib in ((Q8, 15.5), (BF16, 16)):
        choice = kandinsky_sr.choose_memory_plan(
            model, "cuda:0", 17 * GIB, "test", compute_dtype="fp32", host_free=32 * GIB
        )
        assert choice.resident_need_bytes >= 20 * GIB
        assert choice.plan == LOSSLESS
        assert whole_gib * GIB < choice.need_bytes < (whole_gib + 0.5) * GIB
        smaller = kandinsky_sr.choose_memory_plan(
            model, "cuda:0", 12 * GIB, "test", compute_dtype="fp32", host_free=32 * GIB
        )
        assert smaller.plan == STREAM
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    choice = kandinsky_sr.choose_memory_plan(
        Q8, "cuda:0", 12 * GIB, "test", compute_dtype="fp32", host_free=32 * GIB
    )
    assert choice.plan == RESIDENT


def test_the_plan_is_chosen_from_the_reading_without_a_budget(bundles):
    bundles.reading["free"] = int(4.6 * GIB)
    kandinsky_sr.load(make_engine(), Q8, bundles.directory, admission("mps"))
    assert bundles.calls[0]["plan"] == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        direct_q8=True,
        mapped=True,
        vae_decode_band_rows=128,
    )


# ----- a loaded bundle --------------------------------------------------------------------------


def test_a_loaded_bundle_stays_while_its_plan_still_fits_and_reloads_when_not(bundles, monkeypatch):
    engine = make_engine()
    lines: list[str] = []
    cuda = admission("cuda", torch.bfloat16)
    first = kandinsky_sr.load(engine, Q8, bundles.directory, cuda, log=lines.append)
    # The loaded bundle's own memory counts as free: it is what the plan decides about.
    held: list = []

    def held_device_bytes(pipeline, device):
        held.append((pipeline, device))
        return int(7.8 * GIB)

    monkeypatch.setattr(kandinsky_sr, "held_device_bytes", held_device_bytes)
    bundles.reading["free"] = 1 * GIB
    again = kandinsky_sr.load(engine, Q8, bundles.directory, cuda, log=lines.append)
    assert again is first and len(bundles.calls) == 1
    assert held == [(first, torch.device("cuda:0"))]
    assert "memory plan: resident" in lines[1] and "8.8 GB free" in lines[1]
    smaller = kandinsky_sr.load(
        engine,
        Q8,
        bundles.directory,
        cuda,
        memory_budget=4 * GIB,
        log=lines.append,
    )
    assert smaller is not first and bundles.calls[1]["plan"] == LOSSLESS
    assert engine.loaded_entry(str(bundles.directory))[0] is smaller


def test_a_plan_change_frees_the_previous_bundle_before_loading(bundles, monkeypatch):
    engine = make_engine()
    cuda = admission("cuda", torch.bfloat16)
    previous = weakref.ref(kandinsky_sr.load(engine, Q8, bundles.directory, cuda))
    assert previous() is not None
    original_load = E.load_bundle

    def load_bundle(*args, **kwargs):
        assert previous() is None
        return original_load(*args, **kwargs)

    monkeypatch.setattr(E, "load_bundle", load_bundle)
    kandinsky_sr.load(engine, Q8, bundles.directory, cuda, memory_budget=4 * GIB)


def test_held_device_bytes_count_the_tensors_on_the_device_only():
    pipeline = E.KandinskyImageSR(
        tiny_transformer(), tiny_vae(), torch.device("cpu"), torch.float32, torch.float32
    )
    everything = sum(
        t.numel() * t.element_size() for t in list(pipeline.parameters()) + list(pipeline.buffers())
    )
    assert kandinsky_sr.held_device_bytes(pipeline, torch.device("cpu")) == everything
    assert kandinsky_sr.held_device_bytes(pipeline, torch.device("mps")) == 0
    assert kandinsky_sr.held_device_bytes(StubPipeline(), torch.device("cpu")) == 0


# ----- reading the device's memory ---------------------------------------------------------------


def test_cuda_reads_the_free_memory_of_the_selected_device_after_emptying_its_cache(monkeypatch):
    calls: list = []

    @contextmanager
    def on_device(index):
        calls.append(("device", index))
        yield

    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(torch.cuda, "device", on_device)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: calls.append("empty_cache"))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 2)

    def mem_get_info(device):
        calls.append(("mem_get_info", device))
        return 5 * GIB, 16 * GIB

    monkeypatch.setattr(torch.cuda, "mem_get_info", mem_get_info)
    free, reason = kandinsky_sr.memory_reading("cuda:1", held_bytes=GIB)
    assert free == 6 * GIB and "cuda:1" in reason
    assert calls == [("device", 1), "empty_cache", ("mem_get_info", 1)]
    calls.clear()
    # Without an index: the current device's index, never the string "cuda".
    kandinsky_sr.memory_reading("cuda")
    assert calls[-1] == ("mem_get_info", 2)


def test_an_apple_gpu_has_its_working_set_less_what_the_process_holds(monkeypatch):
    import psutil

    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(torch.mps, "recommended_max_memory", lambda: 12 * GIB, raising=False)
    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 5 * GIB, raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=24 * GIB, total=32 * GIB)
    )
    free, reason = kandinsky_sr.memory_reading("mps", held_bytes=4 * GIB)
    assert free == 11 * GIB and "mps" in reason


def test_a_cached_bundle_only_offsets_its_share_of_an_overfull_working_set(monkeypatch):
    import psutil

    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(torch.mps, "recommended_max_memory", lambda: 8 * GIB, raising=False)
    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 10 * GIB, raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=24 * GIB, total=32 * GIB)
    )
    assert kandinsky_sr.memory_reading("mps", held_bytes=5 * GIB)[0] == 3 * GIB


def test_the_cpu_has_the_available_ram(monkeypatch):
    import psutil

    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=9 * GIB, total=32 * GIB)
    )
    free, reason = kandinsky_sr.memory_reading("cpu", held_bytes=GIB)
    assert free == 10 * GIB and "RAM" in reason


def test_a_device_that_cannot_say_is_refused(monkeypatch):
    def broken():
        raise RuntimeError("MPS backend is not available")

    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(torch.mps, "recommended_max_memory", broken, raising=False)
    free, _ = kandinsky_sr.memory_reading("mps")
    assert free is None
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.choose_memory_plan(Q8, "mps", None, "no reading")
    # An explicit budget still decides.
    assert kandinsky_sr.choose_memory_plan(Q8, "mps", 6 * GIB, "budget").plan.stream_blocks


# ----- admission ------------------------------------------------------------------------------


def test_a_gpu_is_admitted_with_room_for_the_smallest_plan():
    admitted = kandinsky_sr.admit(
        Q8, "cuda:0", "auto", cuda_free=4 * GIB, ram_free=16 * GIB, cuda_bf16=True
    )
    assert admitted.device == torch.device("cuda:0")
    bf16 = kandinsky_sr.admit(
        BF16, "cuda:0", "auto", cuda_free=5 * GIB, ram_free=16 * GIB, cuda_bf16=False
    )
    # Kandinsky overflows in FP16, so CUDA without BF16 falls back to FP32.
    assert bf16.compute_dtype == torch.float32
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="about 1.9 GB of free graphics"):
        kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=GIB, ram_free=16 * GIB, cuda_bf16=True)
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="free graphics memory.*Q8"):
        kandinsky_sr.admit(BF16, "cuda:0", "auto", cuda_free=GIB, ram_free=16 * GIB, cuda_bf16=True)


def test_auto_detects_bf16_support_on_the_selected_cuda_device(monkeypatch):
    selected = 0

    @contextmanager
    def on_device(index):
        nonlocal selected
        previous, selected = selected, torch.device(index).index
        try:
            yield
        finally:
            selected = previous

    monkeypatch.setattr(torch.cuda, "device", on_device)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: selected == 0)
    older = kandinsky_sr.admit(Q8, "cuda:1", "auto", cuda_free=5 * GIB, ram_free=16 * GIB)
    assert older.compute_dtype == torch.float32
    assert selected == 0


# ----- the resident plan is RC1's pipeline; the others stay close -------------------------------


def _tiny_bundle(tmp_path, monkeypatch):
    transformer_path = tmp_path / "bundle" / "t.gguf"
    transformer_path.parent.mkdir()
    write_tiny_gguf(transformer_path, tiny_transformer(seed=5))
    vae_path = tmp_path / "bundle" / "v.safetensors"
    vae_path.write_bytes(b"")
    loader = E.load_gguf_transformer
    monkeypatch.setattr(
        E, "load_gguf_transformer", lambda *a, **k: loader(*a, **{**k, "config": TINY})
    )
    monkeypatch.setattr(E, "load_vae", lambda _path, device, dtype: tiny_vae().to(device, dtype))
    model = replace(
        Q8,
        gpu_only=False,
        files=(
            replace(Q8.files[0], filename=transformer_path.name),
            replace(Q8.files[1], filename=vae_path.name),
        ),
    )
    return model, transformer_path.parent


def _run(pipeline, image, factor=2, creativity=4) -> torch.Tensor:
    pipeline.tile_size = 64
    rows: list[torch.Tensor] = []
    with torch.no_grad():
        pipeline.run(image, factor, creativity, rows=lambda done: rows.append(done.pixels))
    return torch.cat(rows, dim=1)


def test_with_enough_memory_the_pipeline_is_rc1s_byte_for_byte(tmp_path, monkeypatch):
    import psutil

    model, directory = _tiny_bundle(tmp_path, monkeypatch)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=64 * GIB, total=64 * GIB)
    )
    plans: list = []
    load_bundle = E.load_bundle

    def recording(*args, **kwargs):
        plans.append(kwargs.get("plan", "absent"))
        return load_bundle(*args, **kwargs)

    monkeypatch.setattr(E, "load_bundle", recording)
    lines: list[str] = []
    chosen = kandinsky_sr.load(
        make_engine(), model, directory, admission("cpu", torch.float32), log=lines.append
    )
    assert plans == [None] and "memory plan: resident" in lines[0]
    # RC1's call: no plan argument at all.
    transformer_path, vae_path = kandinsky_sr.bundle_files(model, directory)
    rc1 = load_bundle(
        transformer_path,
        vae_path,
        quantized=True,
        device=torch.device("cpu"),
        compute_dtype=torch.float32,
        vae_dtype=torch.float32,
    )
    assert chosen.low_memory is None
    assert not any(isinstance(m, lowmem.StreamedBlocks) for m in chosen.modules())
    assert not any(getattr(m, "direct", False) for m in chosen.modules())
    assert "forward" not in vars(chosen.vae.encoder) and "forward" not in vars(chosen.vae.decoder)
    image = torch.rand(3, 40, 56, generator=torch.Generator().manual_seed(8))
    ours, theirs = _run(chosen, image), _run(rc1, image)
    assert ours.dtype == theirs.dtype and torch.equal(ours, theirs)


# Preserve the stronger FP32 check on the synthetic fixture. The M1 Pro's real Q8 4× crop
# measured 38.57 dB with the banded encoder. The BF16 floor allows a 0.50 dB margin, and the
# comparison with the fixture's FP32 output also checks its own BF16 rounding below.
SYNTHETIC_FP32_PSNR_DB = 58.3
REAL_WEIGHTS_PSNR_DB = 38.57
PSNR_MARGIN_DB = 0.50
# The ladder's banded plans scaled to a 64 px tile: 1024 of 4096 queries -> 16 of 64, VAE bands of
# 128 of 1024 rows -> 8 of 64.
SCALED = {
    "whole_vae": replace(LOSSLESS, attention_chunk=16),
    "savers": replace(STREAM, attention_chunk=16, vae_band_rows=8),
    "small": replace(SMALL, attention_chunk=8, vae_band_rows=4),
}


def _psnr(a: torch.Tensor, b: torch.Tensor) -> float:
    mse = torch.mean((a - b) ** 2)
    return float("inf") if mse == 0 else float(-10 * torch.log10(mse))


def _tiny_planned(dtype, plan=None):
    pipeline = E.KandinskyImageSR(
        tiny_q8_transformer(seed=2, q8=True, dtype=dtype),
        tiny_lowmem_vae().to(dtype),
        torch.device("cpu"),
        dtype,
        dtype,
        tile_size=64,
    )
    if plan is not None:
        lowmem.apply_plan(pipeline, plan)
        if plan.stream_blocks:  # apply_plan streams to a GPU only; CPU slots run the same code
            lowmem.stream_transformer_blocks(pipeline.transformer, torch.device("cpu"), pin=False)
            assert isinstance(pipeline.transformer.visual_transformer_blocks, lowmem.StreamedBlocks)
        assert ("forward" in vars(pipeline.vae.decoder)) == bool(plan.vae_band_rows)
    return pipeline


def test_the_scaled_plans_are_the_ladders():
    for plan, activations in lowmem.PLAN_LADDER[1:]:
        scaled = SCALED[activations]
        assert replace(scaled, attention_chunk=None, vae_band_rows=None) == replace(
            plan, attention_chunk=None, vae_band_rows=None
        )
        assert bool(scaled.vae_band_rows) == bool(plan.vae_band_rows)


def test_streaming_with_chunked_attention_is_the_resident_output_bit_for_bit(monkeypatch):
    monkeypatch.setattr(lowmem, "BAND_MIN_ROWS", 16)
    image = torch.rand(3, 40, 56, generator=torch.Generator().manual_seed(3))
    for dtype in (torch.float32, torch.bfloat16):
        resident = _run(_tiny_planned(dtype), image)
        assert torch.equal(_run(_tiny_planned(dtype, SCALED["whole_vae"]), image), resident)


@pytest.mark.parametrize("activations", ["savers", "small"])
def test_each_banded_plan_stays_within_the_measured_psnr(monkeypatch, activations):
    """Check the Banded VAE on a small crop in both FP32 and BF16."""
    monkeypatch.setattr(lowmem, "BAND_MIN_ROWS", 16)
    scaled = SCALED[activations]
    image = torch.rand(3, 40, 56, generator=torch.Generator().manual_seed(3))
    reference = _run(_tiny_planned(torch.float32), image)
    planned = _run(_tiny_planned(torch.float32, scaled), image)
    assert planned.shape == reference.shape == (3, 80, 112)
    assert _psnr(planned, reference) >= SYNTHETIC_FP32_PSNR_DB
    resident_bf16 = _run(_tiny_planned(torch.bfloat16), image)
    planned_bf16 = _run(_tiny_planned(torch.bfloat16, scaled), image)
    assert _psnr(planned_bf16, resident_bf16) >= REAL_WEIGHTS_PSNR_DB - PSNR_MARGIN_DB
    assert _psnr(planned_bf16, reference) >= _psnr(resident_bf16, reference) - 0.5


# ----- the job log --------------------------------------------------------------------------------


def _runner(monkeypatch, kind: str):
    monkeypatch.setattr(kandinsky_sr, "verify_bundle", lambda model, supplied, **_: Path(supplied))
    dtype = torch.float32 if kind == "cpu" else torch.bfloat16
    monkeypatch.setattr(kandinsky_sr, "admit", lambda *_a, **_k: admission(kind, dtype))
    emitted: list = []
    adapter = SimpleNamespace(
        inspect=lambda _path: pytest.fail("a bundle is not inspected as a checkpoint"),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
    )
    runner = ImageJobRunner(
        engine=InferenceEngine(adapter),
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _packet: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False, flush=lambda: None
        ),
    )
    return runner, emitted


@pytest.mark.parametrize(
    ("kind", "free_gib", "expected"), [("cpu", 64, RESIDENT), ("cuda", 4, LOSSLESS)]
)
def test_the_job_log_says_which_plan_ran_and_why(
    tmp_path, monkeypatch, bundles, kind, free_gib, expected
):
    bundles.reading["free"] = free_gib * GIB
    source = tmp_path / "in.png"
    write_photo(source)
    runner, emitted = _runner(monkeypatch, kind)
    runner.run("k1", job_data(tmp_path, source, scale=2))
    assert [m for m in emitted if isinstance(m, JobCompleted)]
    logs = [m.message for m in emitted if isinstance(m, LogMessage)]
    (line,) = [message for message in logs if "memory plan" in message]
    assert f"memory plan: {expected}" in line and f"{free_gib:.1f} GB free" in line
