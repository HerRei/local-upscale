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

    # Calibrated to both Radeon VII measured reserved peaks (RESULTS-vii18-20.md):
    # tile 14 -> 10.18 GiB, tile 20 -> 13.94 GiB (each within 0.2 GiB).
    staged_14 = replace(plans.STAGED, decode_tile=14)
    staged_14_gib = plans.plan_need_bytes(staged_14, "cuda", 2, native_conv3d_decode=True) / GIB
    staged_20_gib = plans.plan_need_bytes(plans.STAGED, "cuda", 2, native_conv3d_decode=True) / GIB
    assert abs(staged_14_gib - 10.18) <= 0.2, f"tile 14 model {staged_14_gib:.3f} GiB != 10.18"
    assert abs(staged_20_gib - 13.94) <= 0.2, f"tile 20 model {staged_20_gib:.3f} GiB != 13.94"

    # Non-gfx906 estimate for STAGED is unchanged.
    assert plans.plan_need_bytes(plans.STAGED, "cuda", 2) < 10.0 * GIB


@pytest.mark.parametrize("scale", [2, 4])
def test_16gb_gfx906_keeps_decode_tile_20_at_15_965_gib_free(scale, caplog):
    # 10 GiB target is dropped in favour of tile-20 + 1.0 GiB margin.
    assert not hasattr(plans, "GFX906_NATIVE_DECODE_TARGET_BYTES")
    assert plans.GFX906_NATIVE_DECODE_MARGIN_BYTES == GIB

    vii_free = int(15.965 * GIB)
    with caplog.at_level(logging.WARNING, logger=plans.__name__):
        adapted = plans.choose_native_decode_tile(plans.STAGED, scale, vii_free)
        picked, picked_need = plans.choose_plan(
            vii_free,
            "cuda",
            scale,
            host_free_bytes=int(1.5 * GIB),
            native_conv3d_decode=True,
        )

    assert adapted is not None
    assert adapted.decode_tile == 20
    assert picked is not None
    assert picked.name == "staged"
    assert picked.decode_tile == 20
    assert picked_need + plans.GFX906_NATIVE_DECODE_MARGIN_BYTES <= vii_free
    assert caplog.records == []


@pytest.mark.parametrize("scale", [2, 4])
def test_gfx906_steps_down_decode_tile_and_logs_once_at_12_gib_free(scale, caplog):
    tight_free = 12 * GIB
    margin = plans.GFX906_NATIVE_DECODE_MARGIN_BYTES

    with caplog.at_level(logging.WARNING, logger=plans.__name__):
        adapted = plans.choose_native_decode_tile(plans.STAGED, scale, tight_free)

    assert adapted is not None
    assert 0 < adapted.decode_tile < 20
    need = plans.plan_need_bytes(adapted, "cuda", scale, native_conv3d_decode=True)
    assert need + margin <= tight_free
    # Next larger tile candidate above the chosen tile must exceed the free - margin budget.
    larger_candidates = [t for t in plans._NATIVE_CONV3D_DECODE_TILES if t > adapted.decode_tile]
    assert larger_candidates
    next_larger = min(larger_candidates)
    larger_plan = replace(plans.STAGED, decode_tile=next_larger, decode_short_side=0)
    assert (
        plans.plan_need_bytes(larger_plan, "cuda", scale, native_conv3d_decode=True) + margin
        > tight_free
    )
    assert len(caplog.records) == 1
    assert f"decode_tile={adapted.decode_tile}" in caplog.records[0].message

    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=plans.__name__):
        picked, picked_need = plans.choose_plan(
            tight_free,
            "cuda",
            scale,
            host_free_bytes=int(1.5 * GIB),
            native_conv3d_decode=True,
        )
    assert picked is not None
    assert picked.name == "staged"
    assert picked.decode_tile == adapted.decode_tile
    assert picked_need + margin <= tight_free
    assert len(caplog.records) == 1
    assert f"decode_tile={picked.decode_tile}" in caplog.records[0].message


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


def test_engine_init_on_mocked_gfx906_uses_native_plan_while_gfx1200_keeps_default(
    monkeypatch, caplog
):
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

    # Mocked 16 GB gfx906 (15.965 GiB free) with tight host RAM keeps staged decode_tile=20.
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    with caplog.at_level(logging.WARNING, logger=plans.__name__):
        eng_906 = KandinskyVSREngine(
            "",
            "cuda:0",
            "bf16",
            files=files,
            model_scale=2,
            free_bytes=int(15.965 * GIB),
            host_free_bytes=int(1.5 * GIB),
        )
    assert eng_906.plan.name == "staged"
    assert eng_906.plan.decode_tile == 20
    assert caplog.records == []

    # At 12 GiB free on gfx906, engine steps down decode_tile and logs once.
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger=plans.__name__):
        eng_906_tight = KandinskyVSREngine(
            "",
            "cuda:0",
            "bf16",
            files=files,
            model_scale=2,
            free_bytes=12 * GIB,
            host_free_bytes=int(1.5 * GIB),
        )
    assert eng_906_tight.plan.name == "staged"
    assert 0 < eng_906_tight.plan.decode_tile < 20
    assert len(caplog.records) == 1

    # Explicit STAGED (decode_tile=20) on gfx906 refuses when free VRAM is below its 13.94 GiB need.
    with pytest.raises(TemporalEngineUnavailable, match=r"needs about 13\.9"):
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


@pytest.mark.parametrize("initial_tile", [20, 14])
def test_gfx906_decode_oom_retries_once_with_smaller_tile_and_keeps_cudnn_disabled(
    monkeypatch, caplog, initial_tile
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
            decode_tile=initial_tile,
            tick=lambda *_a: None,
        )

    assert out.shape == (5, 256, 256, 3)
    assert len(attempts) == 2
    first_tile, first_cudnn = attempts[0]
    retry_tile, retry_cudnn = attempts[1]
    assert first_tile == initial_tile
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


# ----- 4. Bad-output guard on gfx906 native decode path only --------------------------------

_EXPECTED_INVALID_MSG = (
    "Kandinsky VSR decode produced an invalid frame on this AMD card; "
    "try again or choose another model"
)


def _varying_latents(h: int = 8, w: int = 8) -> torch.Tensor:
    g = torch.Generator("cpu").manual_seed(7)
    return torch.randn(1, 4, 2, h, w, generator=g)


def _varying_pixels(count: int = 5, h: int = 8, w: int = 8) -> torch.Tensor:
    g = torch.Generator("cpu").manual_seed(11)
    return torch.empty(1, 3, count, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR).uniform_(
        -0.8, 0.8, generator=g
    )


@pytest.mark.parametrize("bad_kind", ["nan", "constant"])
def test_gfx906_bad_output_guard_retries_once_and_recovers(monkeypatch, caplog, bad_kind):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)
    monkeypatch.setattr(kp, "release_cached", lambda _dev: None)

    good = _varying_pixels()
    calls: list[bool] = []

    def flaky_decode_tiled(_vae, latents, _segment, _piece):
        calls.append(bool(torch.backends.cudnn.enabled))
        if len(calls) == 1:
            h, w = latents.shape[-2:]
            out = torch.full((1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR), -1.0)
            if bad_kind == "nan":
                out[0, 0, 0, 0, 0] = float("nan")
            return out
        return good.clone()

    monkeypatch.setattr(kp, "decode_tiled", flaky_decode_tiled)
    with caplog.at_level(logging.WARNING, logger=kp.__name__):
        out = kp.decode_window(
            vae=None,
            refined=[_CpuTile(_varying_latents())],
            window=_prepared_window(count=5, h=8, w=8),
            device=torch.device("cuda:0"),
            segment=4,
            decode_tile=20,
            tick=lambda *_a: None,
        )

    assert calls == [False, False]
    assert len(caplog.records) == 1
    assert out.shape == (5, 128, 128, 3)
    assert int(out.max()) > int(out.min())
    assert torch.backends.cudnn.enabled is True


@pytest.mark.parametrize("bad_kind", ["nan", "constant"])
def test_gfx906_bad_output_guard_retries_once_then_raises(monkeypatch, caplog, bad_kind):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)
    monkeypatch.setattr(kp, "release_cached", lambda _dev: None)

    calls: list[bool] = []

    def always_bad(_vae, latents, _segment, _piece):
        calls.append(bool(torch.backends.cudnn.enabled))
        h, w = latents.shape[-2:]
        out = torch.full((1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR), -1.0)
        if bad_kind == "nan":
            out[0, 0, 0, 0, 0] = float("nan")
        return out

    monkeypatch.setattr(kp, "decode_tiled", always_bad)
    with (
        caplog.at_level(logging.WARNING, logger=kp.__name__),
        pytest.raises(RuntimeError, match=f"^{_EXPECTED_INVALID_MSG}$"),
    ):
        kp.decode_window(
            vae=None,
            refined=[_CpuTile(_varying_latents())],
            window=_prepared_window(count=5, h=8, w=8),
            device=torch.device("cuda:0"),
            segment=4,
            decode_tile=20,
            tick=lambda *_a: None,
        )

    assert calls == [False, False]
    assert len(caplog.records) == 1
    assert torch.backends.cudnn.enabled is True


def test_gfx906_bad_output_guard_allows_constant_tile_from_constant_latents(monkeypatch, caplog):
    _patch_fake_gpu(
        monkeypatch,
        hip="7.2.0",
        devices={0: SimpleNamespace(major=9, minor=0, gcnArchName="gfx906:sramecc+:xnack-")},
    )
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    calls = 0

    def const_decode_tiled(_vae, latents, _segment, _piece):
        nonlocal calls
        calls += 1
        h, w = latents.shape[-2:]
        return torch.full((1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR), -1.0)

    monkeypatch.setattr(kp, "decode_tiled", const_decode_tiled)
    with caplog.at_level(logging.WARNING, logger=kp.__name__):
        out = kp.decode_window(
            vae=None,
            refined=[_CpuTile(torch.full((1, 4, 2, 8, 8), 0.25))],
            window=_prepared_window(count=5, h=8, w=8),
            device=torch.device("cuda:0"),
            segment=4,
            decode_tile=20,
            tick=lambda *_a: None,
        )

    assert calls == 1
    assert caplog.records == []
    assert out.shape == (5, 128, 128, 3)


@pytest.mark.parametrize(
    ("label", "device_str", "hip", "props"),
    [
        (
            "rocm-gfx1200",
            "cuda:0",
            "7.2.0",
            SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200"),
        ),
        ("cuda-sm89", "cuda:0", None, SimpleNamespace(major=8, minor=9, name="NVIDIA L4")),
        ("mps", "mps", None, None),
        ("cpu", "cpu", None, None),
    ],
)
def test_non_gfx906_never_runs_bad_output_guard(monkeypatch, caplog, label, device_str, hip, props):
    if props is not None:
        _patch_fake_gpu(monkeypatch, hip=hip, devices={0: props})
    monkeypatch.setattr(torch.backends.cudnn, "enabled", True)

    guard_calls: list[object] = []
    if hasattr(kp, "_gfx906_bad_decoded_tile_reason"):
        orig_guard = kp._gfx906_bad_decoded_tile_reason

        def spy_guard(*args, **kwargs):
            guard_calls.append(args)
            return orig_guard(*args, **kwargs)

        monkeypatch.setattr(kp, "_gfx906_bad_decoded_tile_reason", spy_guard)

    decode_calls = 0

    def bad_decode_tiled(_vae, latents, _segment, _piece):
        nonlocal decode_calls
        decode_calls += 1
        h, w = latents.shape[-2:]
        out = torch.full((1, 3, 5, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR), -1.0)
        out[0, 0, 0, 0, 0] = float("nan")
        return out

    monkeypatch.setattr(kp, "decode_tiled", bad_decode_tiled)
    with caplog.at_level(logging.WARNING, logger=kp.__name__):
        out = kp.decode_window(
            vae=None,
            refined=[_CpuTile(_varying_latents())],
            window=_prepared_window(count=5, h=8, w=8),
            device=torch.device(device_str),
            segment=4,
            decode_tile=20,
            tick=lambda *_a: None,
        )

    assert decode_calls == 1, label
    assert guard_calls == [], label
    assert caplog.records == [], label
    assert out.shape == (5, 128, 128, 3)


@pytest.mark.parametrize(
    ("arch", "hip", "enabled", "expected"),
    [
        ("gfx906", "7.2", "1", True),
        ("gfx906", "7.2", "0", False),
        ("gfx906", "7.2", None, False),
        ("gfx1200", "7.2", "1", False),
        ("gfx906", None, "1", False),
    ],
)
def test_banded_native_decode_requires_explicit_opt_in_and_gfx906(
    monkeypatch, arch, hip, enabled, expected
):
    _patch_fake_gpu(
        monkeypatch, hip=hip, devices={0: SimpleNamespace(gcnArchName=arch, major=9, minor=0)}
    )
    if enabled is None:
        monkeypatch.delenv("LOCALSR_KVSR_GFX906_BANDED_DECODE", raising=False)
    else:
        monkeypatch.setenv("LOCALSR_KVSR_GFX906_BANDED_DECODE", enabled)
    assert kp.gfx906_banded_decode_enabled(torch.device("cuda:0")) is expected
    assert not kp.gfx906_banded_decode_enabled(torch.device("cpu"))
