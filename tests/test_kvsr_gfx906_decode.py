"""Tests for Kandinsky VSR 2.0 native-Conv3d VAE decode and memory planning on ROCm gfx906."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import torch

from localsr.core.video_engines import TemporalEngineUnavailable
from localsr.video_models.kandinsky_vsr import engine as kvsr_engine
from localsr.video_models.kandinsky_vsr import pipeline as kp
from localsr.video_models.kandinsky_vsr import plans
from localsr.video_models.kandinsky_vsr.engine import KandinskyVSREngine

GIB = 2**30


def _patch_fake_gpu(
    monkeypatch: pytest.MonkeyPatch,
    *,
    hip: str | None = None,
    devices: dict[int, SimpleNamespace] | None = None,
    default_index: int = 0,
) -> None:
    if devices is None:
        devices = {0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")}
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


def _prepared_window(count: int = 5, h: int = 32, w: int = 48) -> kp.PreparedWindow:
    grid = kp.TileGrid(
        scale=2,
        base_height=h * kp.SPATIAL_FACTOR,
        base_width=w * kp.SPATIAL_FACTOR,
        tile_height=(h * kp.SPATIAL_FACTOR) // 2,
        tile_width=(w * kp.SPATIAL_FACTOR) // 2,
        padded_height=(h * kp.SPATIAL_FACTOR) // 2,
        padded_width=(w * kp.SPATIAL_FACTOR) // 2,
        tops=(0,),
        lefts=(0,),
    )
    return kp.PreparedWindow(
        video=None,
        grid=grid,
        count=count,
        padded=count,
        out_height=h * kp.SPATIAL_FACTOR,
        out_width=w * kp.SPATIAL_FACTOR,
    )


class _CpuTile:
    """Fake latent tile whose ``.to(device)`` stays on CPU so mocked CUDA/ROCm decode runs offline."""

    def __init__(self, tensor: torch.Tensor) -> None:
        self._tensor = tensor
        self.shape = tensor.shape

    def to(self, _device) -> torch.Tensor:
        return self._tensor


# ----- 1. cuDNN / MIOpen disabled during KVAE decode on gfx906 only --------------------------


def test_decode_window_disables_cudnn_on_gfx906_and_restores_after(monkeypatch):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    seen_cudnn: list[bool] = []
    seen_tiles: list[int | tuple[int, int]] = []

    def fake_decode_tiled(_vae, latents, _segment, piece):
        seen_cudnn.append(bool(torch.backends.cudnn.enabled))
        seen_tiles.append(piece)
        h, w = latents.shape[-2:]
        return torch.zeros(1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR)

    monkeypatch.setattr(kp, "decode_tiled", fake_decode_tiled)
    window = _prepared_window(count=5, h=8, w=8)
    out = kp.decode_window(
        vae=None,
        refined=[_CpuTile(torch.zeros(1, 4, 2, 8, 8))],
        window=window,
        device=torch.device("cuda:0"),
        segment=4,
        decode_tile=14,
        tick=lambda *_a: None,
    )

    assert out.shape == (5, 128, 128, 3)
    assert seen_cudnn == [False]
    assert seen_tiles == [14]
    assert torch.backends.cudnn.enabled is True


@pytest.mark.parametrize(
    ("label", "device_str", "hip", "props"),
    [
        (
            "rocm-gfx1200",
            "cuda:0",
            "7.2.0",
            SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
        ),
        (
            "rocm-gfx1100",
            "cuda:0",
            "7.2.0",
            SimpleNamespace(major=11, minor=0, gcnArchName="gfx1100"),
        ),
        ("cuda-sm89", "cuda:0", None, SimpleNamespace(major=8, minor=9, name="NVIDIA L4")),
        ("cuda-sm75", "cuda:0", None, SimpleNamespace(major=7, minor=5, name="Tesla T4")),
        ("mps", "mps", None, None),
        ("cpu", "cpu", None, None),
    ],
)
def test_decode_window_leaves_cudnn_untouched_on_non_gfx906(
    monkeypatch, label, device_str, hip, props
):
    if props is not None:
        _patch_fake_gpu(monkeypatch, hip=hip, devices={0: props})
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    flags_calls: list[dict[str, object]] = []
    real_flags = torch.backends.cudnn.flags

    def spy_flags(*args, **kwargs):
        flags_calls.append({"args": args, "kwargs": kwargs})
        return real_flags(*args, **kwargs)

    monkeypatch.setattr(torch.backends.cudnn, "flags", spy_flags)

    seen_cudnn: list[bool] = []

    def fake_decode_tiled(_vae, latents, _segment, _piece):
        seen_cudnn.append(bool(torch.backends.cudnn.enabled))
        h, w = latents.shape[-2:]
        return torch.zeros(1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR)

    monkeypatch.setattr(kp, "decode_tiled", fake_decode_tiled)
    window = _prepared_window(count=5, h=8, w=8)
    kp.decode_window(
        vae=None,
        refined=[_CpuTile(torch.zeros(1, 4, 2, 8, 8))],
        window=window,
        device=torch.device(device_str),
        segment=4,
        decode_tile=20,
        tick=lambda *_a: None,
    )

    assert seen_cudnn == [True], label
    assert flags_calls == [], label
    assert torch.backends.cudnn.enabled is True


def test_decode_window_mixed_rocm_host_disables_cudnn_only_on_gfx906_index(monkeypatch):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={
            0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
            1: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-"),
        },
        default_index=0,
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    seen: dict[int, bool] = {}
    for idx in (0, 1):
        captured: list[bool] = []

        def fake_decode_tiled(_vae, latents, _segment, _piece, _cap=captured):
            _cap.append(bool(torch.backends.cudnn.enabled))
            h, w = latents.shape[-2:]
            return torch.zeros(1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR)

        monkeypatch.setattr(kp, "decode_tiled", fake_decode_tiled)
        kp.decode_window(
            vae=None,
            refined=[_CpuTile(torch.zeros(1, 4, 2, 8, 8))],
            window=_prepared_window(count=5, h=8, w=8),
            device=torch.device(f"cuda:{idx}"),
            segment=4,
            decode_tile=14,
            tick=lambda *_a: None,
        )
        seen[idx] = captured[0]

    assert seen == {0: True, 1: False}
    assert torch.backends.cudnn.enabled is True


# ----- 2. Native-Conv3d scratch model and 16 GB gfx906 decode-tile planning -----------------


def test_native_conv3d_vol2col_model_matches_radeon_vii_calibration():
    # Radeon VII HIPCachingAllocator log at decode_tile=20, vae_segment=4 (bf16/fp16):
    # up.0.block.0.conv1 (256 -> 16, k=3x3x3, D_out=3, H=320, W=320, 2 B) = 4,246,732,800 B.
    assert plans.native_conv3d_vol2col_bytes(20, 5) == 4_246_732_800
    assert plans.native_conv3d_vol2col_bytes(14, 5) < plans.native_conv3d_vol2col_bytes(16, 5)
    assert plans.native_conv3d_vol2col_bytes(16, 5) < plans.native_conv3d_vol2col_bytes(20, 5)

    # Calibrated to Radeon VII's 13.94 GiB reserved at STAGED (decode_tile=20).
    staged_20_need = plans.plan_need_bytes(plans.STAGED, "cuda", 2, native_conv3d_decode=True)
    assert 13.9 * GIB <= staged_20_need <= 14.5 * GIB

    # Non-gfx906 estimate for STAGED is unchanged.
    assert plans.plan_need_bytes(plans.STAGED, "cuda", 2) < 10.0 * GIB


@pytest.mark.parametrize("scale", [2, 4])
def test_16gb_gfx906_decode_tile_choice_stays_under_target_and_picks_largest_fitting(scale):
    budget_16gb = int(14.5 * GIB)
    target = plans.GFX906_NATIVE_DECODE_TARGET_BYTES
    assert target <= 10 * GIB

    adapted = plans.choose_native_decode_tile(plans.STAGED, scale, budget_16gb)
    assert adapted is not None
    assert 0 < adapted.decode_tile < plans.STAGED.decode_tile
    need = plans.plan_need_bytes(adapted, "cuda", scale, native_conv3d_decode=True)
    assert need <= target

    # Next larger tile candidate above the chosen tile must exceed the target.
    larger_candidates = [t for t in plans._NATIVE_CONV3D_DECODE_TILES if t > adapted.decode_tile]
    assert larger_candidates
    next_larger = min(larger_candidates)
    larger_plan = replace(plans.STAGED, decode_tile=next_larger, decode_short_side=0)
    assert plans.plan_need_bytes(larger_plan, "cuda", scale, native_conv3d_decode=True) > target

    # Under tight host RAM where stream plans do not fit, choose_plan on 16 GB gfx906 picks
    # the smaller-tile staged plan (<= 10 GiB) instead of 14 GiB short-tiled or dt=20 staged.
    picked, picked_need = plans.choose_plan(
        budget_16gb,
        "cuda",
        scale,
        host_free_bytes=int(1.5 * GIB),
        native_conv3d_decode=True,
    )
    assert picked is not None
    assert picked.name == "staged"
    assert picked.decode_tile == adapted.decode_tile
    assert picked_need <= target


@pytest.mark.parametrize("scale", [2, 4])
def test_non_gfx906_plans_and_needs_are_snapshot_identical(scale):
    """Leave gfx1200, CUDA, and MPS memory plans and byte estimates completely untouched."""
    expected_cuda_needs = {
        2: {
            "resident": 23_331_502_877,
            "lean": 21_085_102_877,
            "stream-8": 6_000_444_702,
            "stream-4": 3_564_157_009,
            "stream-3": 2_756_491_345,
            "short": 19_844_902_877,
            "short-tiled": 12_076_564_767,
            "staged": 10_139_254_985,
            "staged-small": 7_715_764_102,
            "offload": 15_542_602_212,
        },
        4: {
            "resident": 24_925_275_155,
            "lean": 22_678_875_155,
            "stream-8": 6_000_444_702,
            "stream-4": 3_564_157_009,
            "stream-3": 2_756_491_345,
            "short": 21_438_675_155,
            "short-tiled": 13_670_337_045,
            "staged": 10_139_254_985,
            "staged-small": 7_715_764_102,
            "offload": 15_542_602_212,
        },
    }
    expected_mps_needs = {
        "staged": 6_445_673_016,
        "staged-small": 6_304_266_766,
    }
    for plan in plans.NAMED_PLANS["cuda"]:
        assert plans.plan_need_bytes(plan, "cuda", scale) == expected_cuda_needs[scale][plan.name]
    for plan in plans.NAMED_PLANS["mps"]:
        assert plans.plan_need_bytes(plan, "mps", 2) == expected_mps_needs[plan.name]

    assert plans.choose_plan(int(14.5 * GIB), "cuda", scale)[0] is plans.STREAM_8
    assert (
        plans.choose_plan(int(14.5 * GIB), "cuda", scale, host_free_bytes=int(1.5 * GIB))[0]
        is plans.SHORT_TILED
    )
    assert plans.choose_plan(int(24.0 * GIB), "cuda", scale)[0] is plans.RESIDENT
    assert plans.choose_plan(7 * 10**9, "mps", 2)[0] is plans.MAC_STAGED


def test_engine_init_on_mocked_gfx906_uses_native_plan_while_gfx1200_keeps_default(monkeypatch):
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    monkeypatch.setattr(kvsr_engine, "resolve_device", lambda d: torch.device(d))
    monkeypatch.setattr(
        KandinskyVSREngine,
        "_load",
        lambda self, plan: SimpleNamespace(
            device=self.device,
            dtype=self.dtype,
            transformer=None,
            vae=None,
            upscalers={},
            tile_sizes=((512, 768),),
            release=lambda: None,
        ),
    )

    # Mocked 16 GB gfx906 with tight host RAM picks staged with smaller decode_tile (<= 10 GiB).
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    eng_906 = KandinskyVSREngine(
        "",
        "cuda:0",
        "bf16",
        files=files,
        model_scale=2,
        free_bytes=int(14.5 * GIB),
        host_free_bytes=int(1.5 * GIB),
    )
    assert eng_906.plan.name == "staged"
    assert 0 < eng_906.plan.decode_tile < plans.STAGED.decode_tile
    assert (
        plans.plan_need_bytes(eng_906.plan, "cuda", 2, native_conv3d_decode=True)
        <= plans.GFX906_NATIVE_DECODE_TARGET_BYTES
    )

    # Explicit STAGED (decode_tile=20) on gfx906 refuses when free VRAM is below its ~14 GiB need.
    with pytest.raises(TemporalEngineUnavailable, match="needs about 14"):
        KandinskyVSREngine(
            "",
            "cuda:0",
            "bf16",
            files=files,
            plan=plans.STAGED,
            model_scale=2,
            free_bytes=12 * GIB,
            host_free_bytes=32 * GIB,
        )

    # Same tight-host 16 GB budget on gfx1200 keeps SHORT_TILED untouched.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200")},
    )
    eng_1200 = KandinskyVSREngine(
        "",
        "cuda:0",
        "bf16",
        files=files,
        model_scale=2,
        free_bytes=int(14.5 * GIB),
        host_free_bytes=int(1.5 * GIB),
    )
    assert eng_1200.plan is plans.SHORT_TILED


# ----- 3. OOM fallback on gfx906 retries once with a smaller tile, never silent MIOpen -------


def test_gfx906_decode_oom_retries_once_with_smaller_tile_and_keeps_cudnn_disabled(
    monkeypatch, caplog
):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    attempts: list[tuple[int | tuple[int, int], bool]] = []
    released: list[torch.device] = []
    monkeypatch.setattr(kp, "release_cached", lambda dev: released.append(dev))

    def flaky_decode_tiled(_vae, latents, _segment, piece):
        attempts.append((piece, bool(torch.backends.cudnn.enabled)))
        if len(attempts) == 1:
            raise torch.OutOfMemoryError("HIP out of memory. Tried to allocate 2.53 GiB")
        h, w = latents.shape[-2:]
        return torch.zeros(1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR)

    monkeypatch.setattr(kp, "decode_tiled", flaky_decode_tiled)
    window = _prepared_window(count=5, h=16, w=16)

    with caplog.at_level(logging.WARNING, logger=kp.__name__):
        out = kp.decode_window(
            vae=None,
            refined=[_CpuTile(torch.zeros(1, 4, 2, 16, 16))],
            window=window,
            device=torch.device("cuda:0"),
            segment=4,
            decode_tile=14,
            tick=lambda *_a: None,
        )

    assert out.shape == (5, 256, 256, 3)
    assert len(attempts) == 2
    first_tile, first_cudnn = attempts[0]
    retry_tile, retry_cudnn = attempts[1]
    assert first_tile == 14
    assert isinstance(retry_tile, int) and 0 < retry_tile < first_tile
    # Both initial attempt and retry stay on native Conv3d (cudnn disabled); never silent MIOpen.
    assert first_cudnn is False and retry_cudnn is False
    assert released == [torch.device("cuda:0")]
    assert any(
        "decode_tile" in rec.message and str(retry_tile) in rec.message for rec in caplog.records
    )
    assert torch.backends.cudnn.enabled is True


def test_gfx906_decode_oom_retries_only_once_and_does_not_fall_back_to_miopen(monkeypatch, caplog):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    attempts: list[tuple[int | tuple[int, int], bool]] = []
    monkeypatch.setattr(kp, "release_cached", lambda _dev: None)

    def always_oom(_vae, _latents, _segment, piece):
        attempts.append((piece, bool(torch.backends.cudnn.enabled)))
        raise torch.OutOfMemoryError("HIP out of memory")

    monkeypatch.setattr(kp, "decode_tiled", always_oom)

    with (
        caplog.at_level(logging.WARNING, logger=kp.__name__),
        pytest.raises(torch.OutOfMemoryError),
    ):
        kp.decode_window(
            vae=None,
            refined=[_CpuTile(torch.zeros(1, 4, 2, 16, 16))],
            window=_prepared_window(count=5, h=16, w=16),
            device=torch.device("cuda:0"),
            segment=4,
            decode_tile=14,
            tick=lambda *_a: None,
        )

    assert len(attempts) == 2
    assert attempts[0][0] == 14 and attempts[1][0] < 14
    assert all(cudnn_on is False for _, cudnn_on in attempts)
    assert torch.backends.cudnn.enabled is True


def test_non_gfx906_decode_oom_propagates_without_native_retry(monkeypatch):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    calls: list[int | tuple[int, int]] = []

    def always_oom(_vae, _latents, _segment, piece):
        calls.append(piece)
        raise torch.OutOfMemoryError("HIP out of memory")

    monkeypatch.setattr(kp, "decode_tiled", always_oom)
    with pytest.raises(torch.OutOfMemoryError):
        kp.decode_window(
            vae=None,
            refined=[_CpuTile(torch.zeros(1, 4, 2, 16, 16))],
            window=_prepared_window(count=5, h=16, w=16),
            device=torch.device("cuda:0"),
            segment=4,
            decode_tile=20,
            tick=lambda *_a: None,
        )

    assert calls == [20]


def test_gfx906_next_smaller_plan_steps_down_decode_tile_when_ladder_exhausted():
    staged_14 = replace(plans.STAGED, decode_tile=14)
    stepped = plans.next_smaller_plan(
        staged_14,
        "cuda",
        2,
        host_free_bytes=int(1.5 * GIB),
        native_conv3d_decode=True,
    )
    assert stepped is not None
    assert stepped.name == "staged"
    assert 0 < stepped.decode_tile < 14
    assert (
        plans.stage_needs(stepped, 2, "cuda", native_conv3d_decode=True)["decode"]
        < plans.stage_needs(staged_14, 2, "cuda", native_conv3d_decode=True)["decode"]
    )

    # Non-gfx906 still returns None from STAGED under tight host RAM (unchanged).
    assert plans.next_smaller_plan(plans.STAGED, "cuda", 2, host_free_bytes=int(1.5 * GIB)) is None
