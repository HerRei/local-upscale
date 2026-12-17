"""Regression tests for Kandinsky I2I on non-native-BF16 CUDA GPUs (Task 181).

Covers:
1. Default compute dtype: FP32 on CUDA GPUs without native BF16 (Turing sm_75, Volta sm_70,
   Pascal sm_61), never FP16; env override LOCALSR_KANDINSKY_I2I_CUDA_DTYPE still selects
   bf16; native-BF16 CUDA (sm_80+), ROCm, MPS, CPU, and Kandinsky SR stay unchanged.
2. Dtype- and SDPA-aware memory planner: estimates follow compute dtype and SDPA kind
   (math vs efficient/flash), cover measured T4 FP32 resident (10.24 GiB) and stream_banded
   (3.93 GiB) peaks with margins, keep T4 FP32 on resident, stream on 8 GB Turing, and avoid
   resident for BF16 + math SDPA on 16 GB T4.
3. CUDA OOM step-down safety net: frees memory, retries once on the next lighter plan in the
   ladder, reports the plan actually used and step_downs.
4. Truthful SDPA kernel label: reports cuda-sdpa-efficient / cuda-sdpa-math /
   cuda-sdpa-flash / cuda-sdpa-auto instead of always cuda-sdpa-flash.
"""

from __future__ import annotations

import contextlib
from types import SimpleNamespace

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core import edit_memory, kandinsky_sr
from localsr.core.kandinsky_i2i_memory import (
    GIB,
    choose_plan,
    plan_ladder,
    stage_live_bytes,
)
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID
from localsr.image_models.kandinsky_i2i import engine as ki2i_engine
from scripts.bench_kandinsky_i2i_caps import _random_bundle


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


def _patch_cpu_backed_cuda_run(
    monkeypatch: pytest.MonkeyPatch,
    *,
    free_bytes: int,
    total_bytes: int,
    major: int | None = 7,
    minor: int | None = 5,
    emulated_bf16: bool = True,
) -> None:
    if major is not None and minor is not None:
        _patch_fake_gpu(
            monkeypatch,
            hip=None,
            devices={0: SimpleNamespace(major=major, minor=minor, name=f"Fake sm_{major}{minor}")},
            emulated_bf16_devices={0} if emulated_bf16 else set(),
        )
    else:
        monkeypatch.setattr(torch.version, "hip", None, raising=False)
        monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
        monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
        monkeypatch.setattr(torch.cuda, "device", lambda _d=None: contextlib.nullcontext())

        def _raise_cap(_idx=None):
            raise RuntimeError("capability unavailable")

        monkeypatch.setattr(torch.cuda, "get_device_properties", _raise_cap)
        monkeypatch.setattr(torch.cuda, "get_device_capability", _raise_cap)

    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d=None: (free_bytes, total_bytes))
    monkeypatch.setattr(torch.cuda, "memory_allocated", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "memory_reserved", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_allocated", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "max_memory_reserved", lambda _d=None: 0)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda _d=None: None)
    monkeypatch.setattr(
        edit_memory,
        "read_host_memory",
        lambda _u=False: edit_memory.EditMemory(32 * GIB, 24 * GIB),
    )

    orig_to = torch.Tensor.to
    orig_arange = torch.arange

    def cpu_to(self, *args, **kwargs):
        args = tuple(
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
        return orig_to(self, *args, **kwargs)

    def cpu_arange(*args, **kwargs):
        dev = kwargs.get("device")
        if (isinstance(dev, torch.device) and dev.type == "cuda") or (
            isinstance(dev, str) and dev.startswith("cuda")
        ):
            kwargs["device"] = torch.device("cpu")
        return orig_arange(*args, **kwargs)

    monkeypatch.setattr(torch.Tensor, "to", cpu_to)
    monkeypatch.setattr(torch, "arange", cpu_arange)


# ---------------------------------------------------------------------------
# 1. Default compute dtype & overrides
# ---------------------------------------------------------------------------


def test_default_dtype_sm75_volta_pascal_fp32_and_overrides_and_unchanged_backends(monkeypatch):
    # Turing sm_75 (T4 / RTX 20xx / GTX 16xx): FP32 by default, never FP16.
    _patch_fake_gpu(
        monkeypatch,
        hip=None,
        devices={0: SimpleNamespace(major=7, minor=5, name="Tesla T4")},
        emulated_bf16_devices={0},
    )
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0"), env={}) == torch.float32
    # Explicit env override still selects bf16 on purpose.
    assert (
        ki2i_engine._choose_compute_dtype(
            torch.device("cuda:0"), env={"LOCALSR_KANDINSKY_I2I_CUDA_DTYPE": "bf16"}
        )
        == torch.bfloat16
    )
    # FP16 override is still refused loudly.
    with pytest.raises(ValueError, match="not safe in float16"):
        ki2i_engine._choose_compute_dtype(
            torch.device("cuda:0"), env={"LOCALSR_KANDINSKY_I2I_CUDA_DTYPE": "fp16"}
        )
    # Kandinsky SR stays untouched (still keeps emulated bf16 on sm_75).
    ksr_q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
    adm_sr = kandinsky_sr.admit(ksr_q8, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB)
    assert (adm_sr.compute_dtype, adm_sr.vae_dtype) == (torch.bfloat16, torch.bfloat16)

    # Volta sm_70 and Pascal sm_61: FP32 by default.
    for major, minor, name in ((7, 0, "Tesla V100"), (6, 1, "GTX 1080")):
        _patch_fake_gpu(
            monkeypatch,
            hip=None,
            devices={0: SimpleNamespace(major=major, minor=minor, name=name)},
            emulated_bf16_devices={0} if major == 7 else set(),
        )
        assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0"), env={}) == torch.float32

    # Native-BF16 CUDA (sm_80+): bfloat16 unchanged.
    for major, minor, name in ((8, 0, "A100"), (8, 9, "NVIDIA L4")):
        _patch_fake_gpu(
            monkeypatch,
            hip=None,
            devices={0: SimpleNamespace(major=major, minor=minor, name=name)},
        )
        assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0"), env={}) == torch.bfloat16

    # ROCm unchanged: gfx1200 -> bf16, gfx906 -> fp32, gfx1030 -> emulated bf16 as before.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906"),
            2: SimpleNamespace(major=10, minor=3, gcnArchName="gfx1030"),
        },
        emulated_bf16_devices={0, 1, 2},
    )
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:0"), env={}) == torch.bfloat16
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:1"), env={}) == torch.float32
    assert ki2i_engine._choose_compute_dtype(torch.device("cuda:2"), env={}) == torch.bfloat16

    # MPS and CPU unchanged.
    assert ki2i_engine._choose_compute_dtype(torch.device("mps"), env={}) == torch.bfloat16
    assert ki2i_engine._choose_compute_dtype(torch.device("cpu"), env={}) == torch.float32


# ---------------------------------------------------------------------------
# 2. Dtype- and SDPA-aware memory planner
# ---------------------------------------------------------------------------


def test_planner_covers_t4_fp32_peaks_and_picks_resident_on_t4_streamed_on_8gb():
    plans = {p.name: p for p in plan_ladder()}

    # Measured Kaggle T4 (sm_75, FP32, efficient SDPA, 1024 px, 20 steps, RC2 0186641452a1):
    # - resident: 10.23828125 GiB reserved (9.925 GiB allocated)
    # - stream_banded: 3.931640625 GiB reserved (3.684 GiB allocated)
    fp32_res = plans["resident"].need_bytes(
        1024, backend="cuda", compute_dtype=torch.float32, sdpa_kind="efficient"
    )
    fp32_banded = plans["stream_banded"].need_bytes(
        1024, backend="cuda", compute_dtype=torch.float32, sdpa_kind="efficient"
    )
    fp32_tiled = plans["stream_tiled"].need_bytes(
        1024, backend="cuda", compute_dtype=torch.float32, sdpa_kind="efficient"
    )

    # Covers measured peaks with existing CUDA safety margins (1.15x reserved + 0.25 GiB).
    assert fp32_res >= int((10.23828125 * 1.15 + 0.25) * GIB)
    assert fp32_banded >= int((3.931640625 * 1.15 + 0.25) * GIB)
    assert fp32_res > fp32_banded > fp32_tiled

    # On a 16 GB T4 (~14.46 GiB free), FP32 stays resident.
    t4_free = int(14.46 * GIB)
    assert (
        choose_plan(
            t4_free, 1024, backend="cuda", compute_dtype=torch.float32, sdpa_kind="efficient"
        ).name
        == "resident"
    )
    # On an 8 GB Turing card (~7.2 GiB free), FP32 chooses stream_banded.
    assert (
        choose_plan(
            int(7.2 * GIB),
            1024,
            backend="cuda",
            compute_dtype=torch.float32,
            sdpa_kind="efficient",
        ).name
        == "stream_banded"
    )
    # On a 6 GB Turing card (~5.2 GiB free), FP32 chooses stream_tiled.
    assert (
        choose_plan(
            int(5.2 * GIB),
            1024,
            backend="cuda",
            compute_dtype=torch.float32,
            sdpa_kind="efficient",
        ).name
        == "stream_tiled"
    )

    # On a 16 GB T4 with forced emulated BF16 + math SDPA, resident OOM'd at 14.28 GiB + 640 MiB,
    # so the planner must estimate resident above 14.91 GiB and pick stream_banded on 14.46 GiB.
    bf16_math_res = plans["resident"].need_bytes(
        1024, backend="cuda", compute_dtype=torch.bfloat16, sdpa_kind="math"
    )
    assert bf16_math_res > int(14.91 * GIB)
    assert (
        choose_plan(
            t4_free, 1024, backend="cuda", compute_dtype=torch.bfloat16, sdpa_kind="math"
        ).name
        == "stream_banded"
    )

    # Stage live bytes reflect compute dtype (FP32 > BF16 for weights & activations).
    bf16_stages = stage_live_bytes(
        plans["stream_banded"], 1024, compute_dtype=torch.bfloat16, sdpa_kind="math"
    )
    fp32_stages = stage_live_bytes(
        plans["stream_banded"], 1024, compute_dtype=torch.float32, sdpa_kind="efficient"
    )
    assert fp32_stages["phase1"] > bf16_stages["phase1"]
    assert fp32_stages["dit"] > bf16_stages["dit"]
    assert fp32_stages["vae"] > bf16_stages["vae"]

    # Ladder stepping order and monotonicity across edges/dtypes/SDPA kinds.
    from localsr.core.kandinsky_i2i_memory import next_smaller_plan

    assert next_smaller_plan(plans["resident"]).name == "stream_banded"
    assert next_smaller_plan(plans["stream_banded"]).name == "stream_tiled"
    assert next_smaller_plan(plans["stream_tiled"]) is None

    ladder = plan_ladder()
    for backend, dtype, sdpa in (
        ("cuda", torch.float32, "efficient"),
        ("cuda", torch.float32, "math"),
        ("cuda", torch.bfloat16, "math"),
        ("cuda", torch.bfloat16, "flash"),
        ("rocm", torch.bfloat16, "flash"),
        ("rocm", torch.float32, "math"),
    ):
        for edge in (512, 768, 1024):
            needs = [
                p.need_bytes(edge, backend=backend, compute_dtype=dtype, sdpa_kind=sdpa)
                for p in ladder
            ]
            assert needs[0] > needs[1] > needs[2], (backend, dtype, sdpa, edge, needs)


def test_auto_plan_1024_wiring_on_t4_and_8gb_turing(monkeypatch, tmp_path):
    """End-to-end auto-plan selection inside run_two_phase_edit at 1024 px."""
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    src = tmp_path / "src.png"
    rng = np.random.default_rng(181)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(src)

    def fake_phase1(**kwargs):
        return {
            "prompt_embeds_qwen": torch.zeros(1, 4, 64, dtype=torch.float32),
            "prompt_embeds_clip": torch.zeros(1, 32, dtype=torch.float32),
            "prompt_cu_seqlens": torch.tensor([0, 4], dtype=torch.int32),
            "negative_prompt_embeds_qwen": None,
            "negative_prompt_embeds_clip": None,
            "negative_prompt_cu_seqlens": None,
        }

    class _FastVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False
            self.encoder = SimpleNamespace(mid_block=None)
            self.decoder = SimpleNamespace(mid_block=None)

        def encode(self, x):
            h, w = x.shape[-2] // 8, x.shape[-1] // 8
            return SimpleNamespace(
                latent_dist=SimpleNamespace(
                    mean=torch.zeros(1, 4, h, w), std=torch.ones(1, 4, h, w) * 0.01
                )
            )

        def decode(self, z):
            h, w = z.shape[-2] * 8, z.shape[-1] * 8
            gradient = torch.linspace(-0.5, 0.5, w).view(1, 1, 1, w)
            return SimpleNamespace(sample=gradient.expand(1, 3, h, w))

    class _FastDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", fake_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FastVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", lambda *a, **kw: _FastDiT())
    monkeypatch.setattr(
        "localsr.image_models.kandinsky_sr.lowmem.use_banded_vae", lambda *_a, **_kw: None
    )

    cases = [
        # (free_gib, total_gib, env_dtype, expected_plan, expected_dtype, expected_kernel)
        (14.46, 14.56, None, "resident", "float32", "cuda-sdpa-efficient"),
        (14.46, 14.56, "bf16", "stream_banded", "bfloat16", "cuda-sdpa-math"),
        (7.2, 8.0, None, "stream_banded", "float32", "cuda-sdpa-efficient"),
    ]
    for idx, (free_gib, total_gib, env_dtype, exp_plan, exp_dtype, exp_kernel) in enumerate(cases):
        _patch_cpu_backed_cuda_run(
            monkeypatch,
            free_bytes=int(free_gib * GIB),
            total_bytes=int(total_gib * GIB),
            major=7,
            minor=5,
            emulated_bf16=True,
        )
        if env_dtype is None:
            monkeypatch.delenv("LOCALSR_KANDINSKY_I2I_CUDA_DTYPE", raising=False)
        else:
            monkeypatch.setenv("LOCALSR_KANDINSKY_I2I_CUDA_DTYPE", env_dtype)
        res = ki2i_engine.run_two_phase_edit(
            image_path=src,
            output_path=tmp_path / f"auto_{idx}.png",
            prompt="add warm evening light",
            files=files,
            device="cuda:0",
            steps=1,
            cfg_scale=1.0,
            seed=42,
            width=1024,
            height=1024,
            memory_plan="auto",
            use_flash_attention=True,
            **configs,
        )
        assert res["memory_plan"] == exp_plan
        assert res["compute_dtype"] == exp_dtype
        assert res["attention_kernel"] == exp_kernel
        assert res["step_downs"] == []


# ---------------------------------------------------------------------------
# 3. OOM step-down safety net
# ---------------------------------------------------------------------------


def test_oom_step_down_retries_once_on_next_lighter_plan_and_reports_it(monkeypatch, tmp_path):
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    src = tmp_path / "src.png"
    rng = np.random.default_rng(181)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(src)

    _patch_cpu_backed_cuda_run(
        monkeypatch,
        free_bytes=int(14.46 * GIB),
        total_bytes=int(14.56 * GIB),
        major=7,
        minor=5,
        emulated_bf16=True,
    )

    orig_phase1 = ki2i_engine.encode_prompts_phase1

    def fake_phase1(**kwargs):
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_phase1(**kwargs)

    class _FakeVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False
            self.encoder = SimpleNamespace(mid_block=None)
            self.decoder = SimpleNamespace(mid_block=None)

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
            gradient = torch.linspace(-0.5, 0.5, w).view(1, 1, 1, w)
            return SimpleNamespace(sample=gradient.expand(1, 3, h, w))

    oom_plans: set[str] = {"resident"}
    dit_attempts: list[dict] = []

    class _OomOnPlanDiT(torch.nn.Module):
        def __init__(self, should_oom: bool):
            super().__init__()
            self.should_oom = should_oom
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            if self.should_oom:
                raise torch.OutOfMemoryError("CUDA out of memory. Tried to allocate 640.00 MiB.")
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

    def fake_load_dit(*_args, **kwargs):
        plan_guess = (
            "resident"
            if not kwargs["stream_blocks"]
            else ("stream_tiled" if kwargs["block_slots"] == 1 else "stream_banded")
        )
        dit_attempts.append({"plan": plan_guess, "stream_blocks": kwargs["stream_blocks"]})
        return _OomOnPlanDiT(should_oom=plan_guess in oom_plans)

    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", fake_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FakeVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", fake_load_dit)
    monkeypatch.setattr(
        "localsr.image_models.kandinsky_sr.lowmem.use_banded_vae", lambda *_a, **_kw: None
    )

    # 1. resident -> OOM -> frees memory -> retries once on stream_banded -> succeeds and reports it.
    logs: list[str] = []
    cache_phases: list[str] = []
    res = ki2i_engine.run_two_phase_edit(
        image_path=src,
        output_path=tmp_path / "stepdown_banded.png",
        prompt="add warm evening light",
        files=files,
        device="cuda:0",
        steps=1,
        cfg_scale=1.0,
        seed=42,
        width=64,
        height=64,
        memory_plan="auto",
        use_flash_attention=True,
        on_log=logs.append,
        on_empty_cache=cache_phases.append,
        **configs,
    )
    assert res["memory_plan"] == "stream_banded"
    assert res["step_downs"] == [
        {"from_plan": "resident", "to_plan": "stream_banded", "reason": "out_of_memory"}
    ]
    assert [a["plan"] for a in dit_attempts] == ["resident", "stream_banded"]
    assert "oom_step_down" in cache_phases
    assert any("stepping down to stream_banded" in line for line in logs)

    # 2. stream_banded -> OOM -> retries once on stream_tiled -> succeeds and reports it.
    dit_attempts.clear()
    oom_plans = {"stream_banded"}
    res2 = ki2i_engine.run_two_phase_edit(
        image_path=src,
        output_path=tmp_path / "stepdown_tiled.png",
        prompt="add warm evening light",
        files=files,
        device="cuda:0",
        steps=1,
        cfg_scale=1.0,
        seed=42,
        width=64,
        height=64,
        memory_plan="stream_banded",
        use_flash_attention=True,
        **configs,
    )
    assert res2["memory_plan"] == "stream_tiled"
    assert res2["step_downs"] == [
        {"from_plan": "stream_banded", "to_plan": "stream_tiled", "reason": "out_of_memory"}
    ]
    assert [a["plan"] for a in dit_attempts] == ["stream_banded", "stream_tiled"]

    # 3. Retries AT MOST ONCE: if both resident and stream_banded OOM, raises instead of looping.
    dit_attempts.clear()
    oom_plans = {"resident", "stream_banded", "stream_tiled"}
    with pytest.raises(torch.OutOfMemoryError):
        ki2i_engine.run_two_phase_edit(
            image_path=src,
            output_path=tmp_path / "stepdown_fail.png",
            prompt="add warm evening light",
            files=files,
            device="cuda:0",
            steps=1,
            cfg_scale=1.0,
            seed=42,
            width=64,
            height=64,
            memory_plan="resident",
            use_flash_attention=True,
            **configs,
        )
    assert [a["plan"] for a in dit_attempts] == ["resident", "stream_banded"]

    # 4. Smallest plan (stream_tiled) has no lighter plan: raises after 1 attempt.
    dit_attempts.clear()
    with pytest.raises(torch.OutOfMemoryError):
        ki2i_engine.run_two_phase_edit(
            image_path=src,
            output_path=tmp_path / "stepdown_smallest.png",
            prompt="add warm evening light",
            files=files,
            device="cuda:0",
            steps=1,
            cfg_scale=1.0,
            seed=42,
            width=64,
            height=64,
            memory_plan="stream_tiled",
            use_flash_attention=True,
            **configs,
        )
    assert [a["plan"] for a in dit_attempts] == ["stream_tiled"]

    # 5. Insufficient host RAM prevents stepping down into a streamed plan.
    dit_attempts.clear()
    monkeypatch.setattr(
        edit_memory,
        "read_host_memory",
        lambda _u=False: edit_memory.EditMemory(8 * GIB, 5 * GIB),
    )
    with pytest.raises(torch.OutOfMemoryError):
        ki2i_engine.run_two_phase_edit(
            image_path=src,
            output_path=tmp_path / "stepdown_low_host.png",
            prompt="add warm evening light",
            files=files,
            device="cuda:0",
            steps=1,
            cfg_scale=1.0,
            seed=42,
            width=64,
            height=64,
            memory_plan="resident",
            use_flash_attention=True,
            **configs,
        )
    assert [a["plan"] for a in dit_attempts] == ["resident"]


# ---------------------------------------------------------------------------
# 4. Truthful SDPA backend reporting
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("major", "minor", "env_override", "use_flash", "expected_kernel", "expected_flash"),
    [
        (7, 5, {}, True, "cuda-sdpa-efficient", False),
        (7, 5, {"LOCALSR_KANDINSKY_I2I_CUDA_DTYPE": "bf16"}, True, "cuda-sdpa-math", False),
        (8, 0, {}, True, "cuda-sdpa-flash", True),
        (8, 0, {"LOCALSR_KANDINSKY_I2I_CUDA_DTYPE": "fp32"}, True, "cuda-sdpa-efficient", False),
        (8, 0, {}, False, "cuda-sdpa-math", False),
        (None, None, {"LOCALSR_KANDINSKY_I2I_CUDA_DTYPE": "fp32"}, True, "cuda-sdpa-auto", False),
    ],
)
def test_sdpa_backend_label_reports_actual_backend_or_auto(
    monkeypatch,
    tmp_path,
    major,
    minor,
    env_override,
    use_flash,
    expected_kernel,
    expected_flash,
):
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    files, configs = _random_bundle(bundle_dir)
    src = tmp_path / "src.png"
    rng = np.random.default_rng(7)
    Image.fromarray(rng.integers(0, 256, (64, 64, 3), dtype=np.uint8)).save(src)

    _patch_cpu_backed_cuda_run(
        monkeypatch,
        free_bytes=int(14.46 * GIB),
        total_bytes=int(14.56 * GIB),
        major=major,
        minor=minor,
        emulated_bf16=True,
    )
    monkeypatch.delenv("LOCALSR_KANDINSKY_I2I_CUDA_DTYPE", raising=False)
    for k, v in env_override.items():
        monkeypatch.setenv(k, v)

    orig_phase1 = ki2i_engine.encode_prompts_phase1

    def fake_phase1(**kwargs):
        kwargs["device"] = torch.device("cpu")
        kwargs["compute_dtype"] = torch.float32
        return orig_phase1(**kwargs)

    class _FakeVAE(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.dtype = torch.float32
            self.config = SimpleNamespace(scaling_factor=0.3611)
            self.use_tiling = False
            self.encoder = SimpleNamespace(mid_block=None)
            self.decoder = SimpleNamespace(mid_block=None)

        def encode(self, x):
            h, w = x.shape[-2] // 8, x.shape[-1] // 8
            return SimpleNamespace(
                latent_dist=SimpleNamespace(
                    mean=torch.zeros(1, 4, h, w), std=torch.ones(1, 4, h, w) * 0.01
                )
            )

        def decode(self, z):
            h, w = z.shape[-2] * 8, z.shape[-1] * 8
            gradient = torch.linspace(-0.5, 0.5, w).view(1, 1, 1, w)
            return SimpleNamespace(sample=gradient.expand(1, 3, h, w))

    class _FakeDiT(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.config = SimpleNamespace(in_visual_dim=4, patch_size=[1, 2, 2])

        def forward(self, hidden_states, **_kwargs):
            return SimpleNamespace(sample=torch.zeros_like(hidden_states[..., :4]))

    monkeypatch.setattr(ki2i_engine, "encode_prompts_phase1", fake_phase1)
    monkeypatch.setattr(ki2i_engine, "load_flux_vae", lambda *a, **kw: _FakeVAE())
    monkeypatch.setattr(ki2i_engine, "load_kandinsky_dit", lambda *a, **kw: _FakeDiT())
    monkeypatch.setattr(
        "localsr.image_models.kandinsky_sr.lowmem.use_banded_vae", lambda *_a, **_kw: None
    )

    res = ki2i_engine.run_two_phase_edit(
        image_path=src,
        output_path=tmp_path / "out.png",
        prompt="add warm evening light",
        files=files,
        device="cuda:0",
        steps=1,
        cfg_scale=1.0,
        seed=42,
        width=64,
        height=64,
        memory_plan="auto",
        use_flash_attention=use_flash,
        **configs,
    )
    assert res["attention_kernel"] == expected_kernel
    assert res["used_flash_attention"] is expected_flash


def test_image_edit_reports_kandinsky_step_down_note(monkeypatch, tmp_path):
    import json
    import threading
    from pathlib import Path

    from localsr.core import image_edit
    from localsr.protocol.messages import JobCompleted, LogMessage

    entry = next(m for m in image_edit.edit_catalog() if edit_memory.is_kandinsky_i2i(m))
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

    monkeypatch.setattr(image_edit, "verify_bundle", lambda *_a, **_kw: fake_files)

    def fake_run_guarded(command, plan, memory, work, cancel, *, on_line, on_wait, **kwargs):
        spec = json.loads(Path(command[-1]).read_text(encoding="utf-8"))
        on_line("Kandinsky I2I memory plan: resident")
        on_line("Kandinsky I2I compute dtype: float32")
        on_line(
            "Kandinsky I2I ran out of graphics memory on plan resident; "
            "stepping down to stream_banded and retrying."
        )
        on_line("Kandinsky I2I memory plan: stream_banded")
        on_line(
            "kandinsky_i2i_result: "
            + json.dumps(
                {
                    "memory_plan": "stream_banded",
                    "attention_kernel": "cuda-sdpa-efficient",
                    "compute_dtype": "float32",
                    "step_downs": [
                        {
                            "from_plan": "resident",
                            "to_plan": "stream_banded",
                            "reason": "out_of_memory",
                        }
                    ],
                }
            )
        )
        Image.new("RGB", (64, 64), (10, 20, 30)).save(spec["output_path"])

    monkeypatch.setattr(image_edit, "run_guarded", fake_run_guarded)

    gpu_16 = edit_memory.EditMemory(32 * GIB, 24 * GIB, gpu_total=16 * GIB, gpu_free=15 * GIB)
    messages = []
    image_edit.run_edit_job(
        {
            "job_id": "ki2i-stepdown",
            "image_path": str(src),
            "output_path": str(out),
            "model_id": "kandinsky_5_i2i_lite_int8",
            "bundle_dir": str(bundle_dir),
            "runtime_path": "kandinsky5_i2i",
            "prompt": "Add warm evening light.",
            "device": "cuda:0",
            "max_dimension": 1024,
            "steps": 20,
            "seed": 1137,
        },
        threading.Event(),
        messages.append,
        sampler=lambda _dev: gpu_16,
    )
    completed = [m for m in messages if isinstance(m, JobCompleted)]
    assert len(completed) == 1
    assert "resident -> stream_banded" in completed[0].notes
    log_texts = [m.message for m in messages if isinstance(m, LogMessage)]
    assert any("stepping down to stream_banded" in line for line in log_texts)
    assert any("Kandinsky I2I compute dtype: float32" in line for line in log_texts)
