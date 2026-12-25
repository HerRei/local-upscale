"""Lane C failing-first and regression tests for photo generative memory gates (SPEC Delivery C)."""

from __future__ import annotations

from types import SimpleNamespace

import psutil
import pytest
import torch
from test_kandinsky_sr import BF16, GIB, Q8, StubPipeline

from localsr.core import kandinsky_sr
from localsr.core.inference import InferenceEngine
from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr import lowmem

RESIDENT = lowmem.LowMemoryPlan()
MAPPED_WHOLE_VAE = lowmem.LowMemoryPlan(
    stream_blocks=True, attention_chunk=1024, direct_q8=True, mapped=True
)
WHOLE_VAE = lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)


def _make_engine() -> InferenceEngine:
    adapter = SimpleNamespace(
        load=lambda *_a, **_k: pytest.fail("a bundle is not loaded as a checkpoint"),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
    )
    return InferenceEngine(adapter)


def test_stream_host_ram_constant_is_named_and_bf16_adds_block_delta():
    """The unmeasured Q8 streaming host-RAM floor is one named constant, and BF16 adds
    only the extra pinned block bytes (no double counting)."""
    q8_floor = kandinsky_sr.STREAM_Q8_HOST_RAM_BYTES
    assert q8_floor > int(5.6 * GIB)  # blocks reference 8 GB RAM PC (70% free = 5.6 GiB)
    assert q8_floor <= int(11.2 * GIB)  # admits reference 16 GB RAM PC (70% free = 11.2 GiB)
    assert kandinsky_sr.stream_host_need_bytes(quantized=True) == q8_floor
    bf16_delta = (lowmem._TRANSFORMER_MIB[False] - lowmem._TRANSFORMER_MIB[True]) * lowmem._MIB
    assert kandinsky_sr.stream_host_need_bytes(quantized=False) == q8_floor + bf16_delta


def test_same_nominal_8gb_card_resident_passes_while_streamed_checks_host_ram():
    """SPEC Delivery C: compare resident and streamed paths on the same nominal 8 GB card.
    A resident job does not inherit the stream host-RAM charge; a streamed job refuses an
    8 GB RAM PC (5.6 GiB free) with numbers and admits a 16 GB RAM PC (11.2 GiB free)."""
    # Q8.peak_vram_bytes free VRAM -> resident plan -> admitted even with 5.6 GiB host RAM free.
    resident = kandinsky_sr.admit(
        Q8,
        "cuda:0",
        "auto",
        cuda_free=Q8.peak_vram_bytes,
        cuda_total=10 * GIB,
        ram_free=int(5.6 * GIB),
        total_ram=8 * GIB,
        cuda_bf16=True,
    )
    assert resident.device == torch.device("cuda:0")

    # 7.2 GiB free VRAM -> streamed whole_vae -> refused on 8 GB RAM PC (5.6 GiB free) with numbers.
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free RAM.*5\.6 GB"):
        kandinsky_sr.admit(
            Q8,
            "cuda:0",
            "auto",
            cuda_free=int(7.2 * GIB),
            cuda_total=8 * GIB,
            ram_free=int(5.6 * GIB) + 1,
            total_ram=8 * GIB,
            cuda_bf16=True,
        )

    # Same 8 GB card, 7.2 GiB free VRAM, 16 GB RAM PC (11.2 GiB free) -> admitted.
    streamed = kandinsky_sr.admit(
        Q8,
        "cuda:0",
        "auto",
        cuda_free=int(7.2 * GIB),
        cuda_total=8 * GIB,
        ram_free=int(11.2 * GIB),
        total_ram=16 * GIB,
        cuda_bf16=True,
    )
    assert streamed.device == torch.device("cuda:0")


def test_4gb_card_streamed_q8_blocks_8gb_ram_and_admits_16gb_ram():
    """4 GB card (3.5 GiB free): streamed Q8 blocks 8 GB RAM PC and passes 16 GB RAM PC."""
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free RAM"):
        kandinsky_sr.admit(
            Q8,
            "cuda:0",
            "auto",
            cuda_free=int(3.5 * GIB),
            cuda_total=4 * GIB,
            ram_free=int(5.6 * GIB),
            total_ram=8 * GIB,
            cuda_bf16=True,
        )
    admitted = kandinsky_sr.admit(
        Q8,
        "cuda:0",
        "auto",
        cuda_free=int(3.5 * GIB),
        cuda_total=4 * GIB,
        ram_free=int(11.2 * GIB),
        total_ram=16 * GIB,
        cuda_bf16=True,
    )
    assert admitted.device == torch.device("cuda:0")


def test_bf16_streamed_uses_larger_host_ram_floor():
    """Busy 16 GB card streaming BF16 needs more host RAM than Q8 (pinned 7,563 vs 4,047 MiB)."""
    q8_floor = kandinsky_sr.stream_host_need_bytes(quantized=True)
    # Just enough for Q8 streaming is NOT enough for BF16 streaming.
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free RAM"):
        kandinsky_sr.admit(
            BF16,
            "cuda:0",
            "auto",
            cuda_free=8 * GIB,
            cuda_total=16 * GIB,
            ram_free=q8_floor + 128 * 1024**2,
            total_ram=16 * GIB,
            cuda_bf16=True,
        )
    bf16_floor = kandinsky_sr.stream_host_need_bytes(quantized=False)
    admitted = kandinsky_sr.admit(
        BF16,
        "cuda:0",
        "auto",
        cuda_free=8 * GIB,
        cuda_total=16 * GIB,
        ram_free=bf16_floor,
        total_ram=16 * GIB,
        cuda_bf16=True,
    )
    assert admitted.device == torch.device("cuda:0")


def test_mps_memory_reading_caps_by_available_ram_without_duplicate_credit(monkeypatch):
    """VERIFIED #5 + SPEC §8: memory_reading('mps') caps by psutil available RAM and never
    double-credits held_bytes beyond driver_allocated or total RAM."""
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", lambda: int(11.84 * GIB), raising=False
    )
    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 0, raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=6 * GIB)
    )
    free, reason = kandinsky_sr.memory_reading("mps")
    assert free == 6 * GIB
    assert "RAM" in reason

    # No duplicate credit: held_bytes > driver_allocated cannot push Metal above recommended.
    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 1 * GIB, raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=14 * GIB)
    )
    free_capped, _ = kandinsky_sr.memory_reading("mps", held_bytes=4 * GIB)
    assert free_capped == int(11.84 * GIB)


def test_busy_mac_16_at_6gb_picks_mapped_whole_vae_and_below_4_5gb_refuses(tmp_path, monkeypatch):
    """SPEC Delivery C: Cap busy Mac 16 at 6 free -> mapped Q8 whole-VAE; below 4.5 -> no
    forced plan (refused)."""
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", lambda: int(11.84 * GIB), raising=False
    )
    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 0, raising=False)

    calls: list[dict] = []

    def fake_load(*_args, **kwargs):
        calls.append(kwargs)
        p = StubPipeline()
        p.low_memory = kwargs.get("plan")
        p.vae_dtype = torch.bfloat16
        return p

    monkeypatch.setattr(E, "load_bundle", fake_load)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()

    # 6.0 GiB available on 16 GB Mac -> mapped Q8 whole-VAE.
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=6 * GIB)
    )
    adm = kandinsky_sr.admit(Q8, "mps", "auto")
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm)
    assert len(calls) == 1
    assert calls[0]["plan"] == MAPPED_WHOLE_VAE

    # 4.0 GiB available (< 4.5 GiB, >= 4.0 GiB) -> mapped 64-row banded plan (small).
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=4 * GIB)
    )
    adm_small = kandinsky_sr.admit(Q8, "mps", "auto")
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_small)
    assert len(calls) == 2
    assert calls[1]["plan"] == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        vae_band_rows=64,
        direct_q8=True,
        mapped=True,
    )

    # 3.6 GiB available (< 4.0 GiB, >= 3.5 GiB) -> proactive 512 px tiled-VAE + staged-VAE plan.
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=int(3.6 * GIB))
    )
    adm_tiled = kandinsky_sr.admit(Q8, "mps", "auto")
    kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm_tiled)
    assert len(calls) == 3
    assert calls[2]["plan"] == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        direct_q8=True,
        mapped=True,
        vae_tile=512,
        stage_vae=True,
    )

    # 3.0 GiB available (< 3.5 GiB) -> refused (no forced smallest plan).
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=3 * GIB)
    )
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free memory on this Mac"):
        kandinsky_sr.admit(Q8, "mps", "auto")
    with pytest.raises(kandinsky_sr.KandinskyRefused, match=r"free memory on this Mac"):
        kandinsky_sr.load(_make_engine(), Q8, bundle_dir, adm)
    assert len(calls) == 3


def test_unknown_free_memory_refuses_instead_of_assuming_resident(monkeypatch):
    """SPEC §8 & Delivery C: missing/unreadable free memory refuses rather than assuming
    the resident plan."""
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)

    def broken():
        raise RuntimeError("Metal telemetry unavailable")

    monkeypatch.setattr(torch.mps, "recommended_max_memory", broken, raising=False)
    free, reason = kandinsky_sr.memory_reading("mps")
    assert free is None
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.choose_memory_plan(Q8, "mps", None, reason)
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.admit(Q8, "mps", "auto", total_ram=16 * GIB)


def test_cached_load_and_changing_reading_on_mac(tmp_path, monkeypatch):
    """SPEC Delivery C: cached resident load reuses its own bytes without evicting, steps
    down when another app takes RAM, and refuses if available drops below 4.5 GiB."""
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", lambda: int(11.84 * GIB), raising=False
    )

    state = {"driver": 0, "available": int(10.5 * GIB), "held": 0}
    monkeypatch.setattr(
        torch.mps, "driver_allocated_memory", lambda: state["driver"], raising=False
    )
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=16 * GIB, available=state["available"]),
    )
    monkeypatch.setattr(kandinsky_sr, "held_device_bytes", lambda _p, _d: state["held"])

    loads: list[dict] = []

    def fake_load(*_args, **kwargs):
        loads.append(kwargs)
        p = StubPipeline()
        p.low_memory = kwargs.get("plan")
        p.vae_dtype = torch.bfloat16
        return p

    monkeypatch.setattr(E, "load_bundle", fake_load)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    engine = _make_engine()
    adm = kandinsky_sr.Admission(
        torch.device("mps"), torch.bfloat16, torch.bfloat16, "kandinsky-mps"
    )

    # Job 1: 10.5 GiB free -> resident.
    first = kandinsky_sr.load(engine, Q8, bundle_dir, adm)
    assert len(loads) == 1 and loads[0]["plan"] is None

    # After loading resident (~4.1 GiB), driver_allocated rises and available drops by 4.1 GiB.
    state["driver"] = int(4.1 * GIB)
    state["held"] = int(4.1 * GIB)
    state["available"] = int(6.4 * GIB)
    second = kandinsky_sr.load(engine, Q8, bundle_dir, adm)
    assert second is first and len(loads) == 1

    # Another app takes 4.5 GiB -> available drops so total reusable = 6.0 GiB -> mapped whole_vae.
    state["available"] = 6 * GIB - state["held"]
    third = kandinsky_sr.load(engine, Q8, bundle_dir, adm)
    assert third is not first and len(loads) == 2
    assert loads[1]["plan"] == MAPPED_WHOLE_VAE

    # Mapped whole_vae holds only ~0.3 GiB on Metal; if available drops to 3.0 GiB (3.3 GiB
    # reusable < 3.5 GiB tiled floor) -> refused.
    state["driver"] = int(0.3 * GIB)
    state["held"] = int(0.3 * GIB)
    state["available"] = int(3.0 * GIB)
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.load(engine, Q8, bundle_dir, adm)
    assert len(loads) == 2


def test_cached_streamed_cuda_load_credits_its_own_pinned_host_blocks(tmp_path, monkeypatch):
    """A cached streamed CUDA pipeline's pinned host blocks count toward host_free so the
    next photo in a batch does not falsely refuse itself."""
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(
        kandinsky_sr, "memory_reading", lambda _d, held_bytes=0: (3.5 * GIB, "test")
    )

    state = {"available": 11.2 * GIB, "held_host": 0}
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(total=16 * GIB, available=int(state["available"])),
    )
    monkeypatch.setattr(kandinsky_sr, "held_host_bytes", lambda _p: int(state["held_host"]))

    loads: list[dict] = []

    def fake_load(*_args, **kwargs):
        loads.append(kwargs)
        p = StubPipeline()
        p.low_memory = kwargs.get("plan")
        p.vae_dtype = torch.bfloat16
        return p

    monkeypatch.setattr(E, "load_bundle", fake_load)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    engine = _make_engine()
    adm = kandinsky_sr.Admission(
        torch.device("cuda:0"), torch.bfloat16, torch.bfloat16, "kandinsky-cuda"
    )

    first = kandinsky_sr.load(engine, Q8, bundle_dir, adm)
    assert len(loads) == 1 and loads[0]["plan"] == WHOLE_VAE

    # After pinning ~4.0 GiB of Q8 blocks, available RAM drops to 5.0 GiB (below 7.5 GiB alone),
    # but 5.0 + 4.0 = 9.0 GiB reusable keeps the cached streamed model running.
    state["available"] = 5.0 * GIB
    state["held_host"] = 4.0 * GIB
    second = kandinsky_sr.load(engine, Q8, bundle_dir, adm)
    assert second is first and len(loads) == 1


def test_preview_photo_plans_matches_worker_planners_weight_free(monkeypatch):
    """SPEC 'One decision for every surface': weight-free preview returns Kandinsky Q8,
    BF16 and VOSR verdicts directly from the worker planners."""
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    monkeypatch.setattr(kandinsky_sr, "runtime_issue", lambda: None)
    monkeypatch.setattr(torch.version, "hip", None)

    # 4 GB GPU + 8 GB RAM (3.5 GiB GPU free, 5.6 GiB RAM free): both Q8 and VOSR block on host RAM; BF16 blocks on installed VRAM.
    entries_4_8 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=8 * GIB,
            ram_free=int(5.6 * GIB),
            device_total=4 * GIB,
            device_free=int(3.5 * GIB),
        )
    }
    assert entries_4_8["kandinsky_imagesr_2_q8"]["admitted"] is False
    assert entries_4_8["kandinsky_imagesr_2_q8"]["reason_code"] == "host_shortage"
    assert entries_4_8["kandinsky_imagesr_2_bf16"]["admitted"] is False
    assert entries_4_8["kandinsky_imagesr_2_bf16"]["reason_code"] == "installed_gpu_too_small"
    assert entries_4_8["vosr_2"]["admitted"] is False
    assert entries_4_8["vosr_2"]["reason_code"] == "host_shortage"

    # 4 GB GPU + 16 GB RAM (3.5 GiB GPU free, 11.2 GiB RAM free): Q8 and VOSR both admit with host transfer.
    entries_4_16 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=4 * GIB,
            device_free=int(3.5 * GIB),
        )
    }
    assert entries_4_16["kandinsky_imagesr_2_q8"]["admitted"] is True
    assert entries_4_16["kandinsky_imagesr_2_q8"]["runs_in_parts"] is True
    assert entries_4_16["kandinsky_imagesr_2_q8"]["uses_host_ram"] is True
    assert entries_4_16["vosr_2"]["admitted"] is True
    assert entries_4_16["vosr_2"]["plan"] == "streamed"
    assert entries_4_16["vosr_2"]["uses_host_ram"] is True
    assert entries_4_16["vosr_2"]["may_change_seams"] is False

    # CUDA recalibrated VOSR budgets: 6 GB (5.4 GiB free) fits resident (5.15 GiB, no offload RAM charge),
    # 4.5 GiB -> staged (3.90 GiB), 3.0 & 2.0 GiB -> lossless streamed (1.60 GiB), 1.5 GiB -> compact (1.30 GiB),
    # 1.0 GiB -> refused busy_gpu (needs 1.30 GiB).
    entries_cuda_6_8 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=8 * GIB,
            ram_free=int(5.6 * GIB),
            device_total=6 * GIB,
            device_free=int(5.4 * GIB),
        )
    }
    assert entries_cuda_6_8["vosr_2"]["admitted"] is True
    assert entries_cuda_6_8["vosr_2"]["plan"] == "resident"
    assert entries_cuda_6_8["vosr_2"]["uses_host_ram"] is False
    assert entries_cuda_6_8["vosr_2"]["may_change_seams"] is False
    assert entries_cuda_6_8["kandinsky_imagesr_2_q8"]["admitted"] is False
    assert entries_cuda_6_8["kandinsky_imagesr_2_q8"]["reason_code"] == "host_shortage"

    entries_cuda_staged = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=6 * GIB,
            device_free=int(4.5 * GIB),
        )
    }
    assert entries_cuda_staged["vosr_2"]["admitted"] is True
    assert entries_cuda_staged["vosr_2"]["plan"] == "staged"
    assert entries_cuda_staged["vosr_2"]["uses_host_ram"] is True
    assert entries_cuda_staged["vosr_2"]["may_change_seams"] is False

    for free_gib in (3.0, 2.0):
        entries_streamed = {
            row["model_id"]: row
            for row in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=16 * GIB,
                ram_free=int(11.2 * GIB),
                device_total=4 * GIB,
                device_free=int(free_gib * GIB),
            )
        }
        assert entries_streamed["vosr_2"]["admitted"] is True
        assert entries_streamed["vosr_2"]["plan"] == "streamed"
        assert entries_streamed["vosr_2"]["uses_host_ram"] is True
        assert entries_streamed["vosr_2"]["may_change_seams"] is False

    entries_compact = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=4 * GIB,
            device_free=int(1.5 * GIB),
        )
    }
    assert entries_compact["vosr_2"]["admitted"] is True
    assert entries_compact["vosr_2"]["plan"] == "compact"
    assert entries_compact["vosr_2"]["may_change_seams"] is True

    entries_cuda_busy = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=16 * GIB,
            ram_free=int(11.2 * GIB),
            device_total=4 * GIB,
            device_free=int(1.0 * GIB),
        )
    }
    assert entries_cuda_busy["vosr_2"]["admitted"] is False
    assert entries_cuda_busy["vosr_2"]["reason_code"] == "busy_gpu"
    assert entries_cuda_busy["vosr_2"]["required_bytes"] == int(1.30 * GIB)

    # ROCm budgets (resident 6.00 / staged 4.00 / streamed 2.50 / compact 2.00 GiB):
    # 6 GB (5.4 GiB free) stages (blocks 8 GB RAM, admits 16 GB RAM); 3.0 GiB -> streamed;
    # 2.2 GiB -> compact; 1.5 GiB -> busy_gpu reporting ROCm's 2.00 GiB minimum (not CUDA's 1.30 GiB).
    with monkeypatch.context() as rocm_ctx:
        rocm_ctx.setattr(torch.version, "hip", "6.4")
        entries_rocm_6_16 = {
            row["model_id"]: row
            for row in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=16 * GIB,
                ram_free=int(11.2 * GIB),
                device_total=6 * GIB,
                device_free=int(5.4 * GIB),
            )
        }
        assert entries_rocm_6_16["vosr_2"]["admitted"] is True
        assert entries_rocm_6_16["vosr_2"]["plan"] == "staged"
        assert entries_rocm_6_16["vosr_2"]["uses_host_ram"] is True
        assert entries_rocm_6_16["vosr_2"]["may_change_seams"] is False

        entries_rocm_6_8 = {
            row["model_id"]: row
            for row in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=8 * GIB,
                ram_free=int(5.6 * GIB),
                device_total=6 * GIB,
                device_free=int(5.4 * GIB),
            )
        }
        assert entries_rocm_6_8["vosr_2"]["admitted"] is False
        assert entries_rocm_6_8["vosr_2"]["reason_code"] == "host_shortage"

        entries_rocm_3 = {
            row["model_id"]: row
            for row in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=16 * GIB,
                ram_free=int(11.2 * GIB),
                device_total=4 * GIB,
                device_free=int(3.0 * GIB),
            )
        }
        assert entries_rocm_3["vosr_2"]["admitted"] is True
        assert entries_rocm_3["vosr_2"]["plan"] == "streamed"
        assert entries_rocm_3["vosr_2"]["may_change_seams"] is False

        entries_rocm_2_2 = {
            row["model_id"]: row
            for row in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=16 * GIB,
                ram_free=int(11.2 * GIB),
                device_total=4 * GIB,
                device_free=int(2.2 * GIB),
            )
        }
        assert entries_rocm_2_2["vosr_2"]["admitted"] is True
        assert entries_rocm_2_2["vosr_2"]["plan"] == "compact"
        assert entries_rocm_2_2["vosr_2"]["may_change_seams"] is True

        entries_rocm_1_5 = {
            row["model_id"]: row
            for row in kandinsky_sr.preview_photo_plans(
                "cuda:0",
                total_ram=16 * GIB,
                ram_free=int(11.2 * GIB),
                device_total=4 * GIB,
                device_free=int(1.5 * GIB),
            )
        }
        assert entries_rocm_1_5["vosr_2"]["admitted"] is False
        assert entries_rocm_1_5["vosr_2"]["reason_code"] == "busy_gpu"
        assert entries_rocm_1_5["vosr_2"]["required_bytes"] == 2 * GIB

    # 8 GB GPU (7.2 GiB free) + 8 GB RAM (5.6 GiB free): VOSR resident passes without offload RAM charge,
    # while streamed Q8 blocks on host RAM.
    entries_8_8 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=8 * GIB,
            ram_free=int(5.6 * GIB),
            device_total=8 * GIB,
            device_free=int(7.2 * GIB),
        )
    }
    assert entries_8_8["vosr_2"]["admitted"] is True
    assert entries_8_8["vosr_2"]["plan"] == "resident"
    assert entries_8_8["vosr_2"]["uses_host_ram"] is False
    assert entries_8_8["kandinsky_imagesr_2_q8"]["admitted"] is False
    assert entries_8_8["kandinsky_imagesr_2_q8"]["reason_code"] == "host_shortage"

    # 3 GB GPU + 8 GB RAM: installed GPU minimum (4 GB) is reported before host RAM.
    entries_3_8 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "cuda:0",
            total_ram=8 * GIB,
            ram_free=int(5.6 * GIB),
            device_total=3 * GIB,
            device_free=int(2.5 * GIB),
        )
    }
    assert entries_3_8["vosr_2"]["reason_code"] == "installed_gpu_too_small"
    assert entries_3_8["kandinsky_imagesr_2_q8"]["reason_code"] == "installed_gpu_too_small"

    # Busy 16 GB Mac: 6 GiB free admits Q8 mapped whole_vae and VOSR resident; 5 GiB free
    # steps VOSR down to lossless mapped (4096² needs 4.45 GiB); 4.1 GiB steps VOSR down to
    # mapped_compact (4096² needs 4.00 GiB); 3.6 GiB steps Q8 down to tiled and blocks VOSR at
    # 4096²; 3 GiB blocks both with busy_mac.
    entries_mac_6 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=6 * GIB,
            device_free=int(11.84 * GIB),
        )
    }
    assert entries_mac_6["kandinsky_imagesr_2_q8"]["admitted"] is True
    assert entries_mac_6["kandinsky_imagesr_2_q8"]["plan"] == str(MAPPED_WHOLE_VAE)
    assert entries_mac_6["kandinsky_imagesr_2_q8"]["runs_in_parts"] is True
    assert entries_mac_6["kandinsky_imagesr_2_q8"]["uses_host_ram"] is False
    assert entries_mac_6["vosr_2"]["admitted"] is True
    assert entries_mac_6["vosr_2"]["plan"] == "resident"

    entries_mac_5 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=5 * GIB,
            device_free=int(11.84 * GIB),
        )
    }
    assert entries_mac_5["vosr_2"]["admitted"] is True
    assert entries_mac_5["vosr_2"]["plan"] == "mapped"
    assert entries_mac_5["vosr_2"]["runs_in_parts"] is True
    assert entries_mac_5["vosr_2"]["may_change_seams"] is False

    entries_mac_2_5 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=int(2.5 * GIB),
            device_free=int(11.84 * GIB),
        )
    }
    assert entries_mac_2_5["vosr_2"]["admitted"] is False
    assert entries_mac_2_5["vosr_2"]["reason_code"] == "busy_mac"
    assert entries_mac_2_5["vosr_2"]["required_bytes"] == 4 * GIB

    entries_mac_4_1 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=int(4.1 * GIB),
            device_free=int(4.1 * GIB),
        )
    }
    assert entries_mac_4_1["vosr_2"]["admitted"] is True
    assert entries_mac_4_1["vosr_2"]["plan"] == "mapped_compact"
    assert entries_mac_4_1["vosr_2"]["may_change_seams"] is True

    entries_mac_3_6 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=int(3.6 * GIB),
            device_free=int(3.6 * GIB),
        )
    }
    assert entries_mac_3_6["kandinsky_imagesr_2_q8"]["admitted"] is True
    assert entries_mac_3_6["kandinsky_imagesr_2_q8"]["runs_in_parts"] is True
    assert entries_mac_3_6["kandinsky_imagesr_2_q8"]["may_change_seams"] is True
    assert entries_mac_3_6["vosr_2"]["admitted"] is False
    assert entries_mac_3_6["vosr_2"]["reason_code"] == "busy_mac"
    assert (
        entries_mac_3_6["vosr_2"]["required_bytes"] > entries_mac_3_6["vosr_2"]["available_bytes"]
    )

    entries_mac_3 = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=3 * GIB,
            device_free=3 * GIB,
        )
    }
    assert entries_mac_3["kandinsky_imagesr_2_q8"]["admitted"] is False
    assert entries_mac_3["kandinsky_imagesr_2_q8"]["reason_code"] == "busy_mac"
    assert entries_mac_3["vosr_2"]["admitted"] is False
    assert entries_mac_3["vosr_2"]["reason_code"] == "busy_mac"

    # Active job owning the device -> ignore temporary dip, show device_busy_job.
    entries_busy_job = {
        row["model_id"]: row
        for row in kandinsky_sr.preview_photo_plans(
            "mps",
            total_ram=16 * GIB,
            ram_free=1 * GIB,
            device_free=1 * GIB,
            busy_job=True,
        )
    }
    assert entries_busy_job["kandinsky_imagesr_2_q8"]["admitted"] is True
    assert entries_busy_job["kandinsky_imagesr_2_q8"]["reason_code"] == "device_busy_job"


def test_photo_plan_request_validation_and_worker_handler(monkeypatch):
    """The worker protocol accepts valid photo_plan_request envelopes, rejects malformed ones,
    and answers via WorkerServer._answer_photo_plan without loading any weights."""
    from localsr.worker import server as worker_server
    from localsr.worker.request_validation import InvalidRequest, validate_photo_plan_request

    validate_photo_plan_request({"request_id": 1, "device": "cuda:0", "precision": "auto"})
    validate_photo_plan_request(
        {
            "request_id": 2,
            "device": "mps",
            "precision": "bf16",
            "output_width": 2048,
            "output_height": 2048,
        }
    )
    for bad in (
        {"request_id": 0, "device": "mps", "precision": "auto"},
        {"request_id": 1, "device": "", "precision": "auto"},
        {"request_id": 1, "device": "mps", "precision": "fp8"},
        {"request_id": 1, "device": "mps", "precision": "auto", "extra": 1},
    ):
        with pytest.raises(InvalidRequest):
            validate_photo_plan_request(bad)

    sent: list[object] = []
    monkeypatch.setattr(worker_server, "send_message", sent.append)
    monkeypatch.setattr(
        kandinsky_sr,
        "preview_photo_plans",
        lambda device, **_kw: [{"model_id": "kandinsky_imagesr_2_q8", "admitted": True}],
    )
    srv = worker_server.WorkerServer.__new__(worker_server.WorkerServer)
    srv._engine = None
    srv._answer_photo_plan({"request_id": 7, "device": "mps", "precision": "auto"})
    assert len(sent) == 1
    msg = sent[0]
    assert msg.request_id == 7 and msg.device == "mps" and msg.busy is False
    assert msg.models == [{"model_id": "kandinsky_imagesr_2_q8", "admitted": True}]
