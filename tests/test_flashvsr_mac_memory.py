"""FlashVSR's shared-memory admission."""

from __future__ import annotations

import numpy as np
import pytest

from localsr.video_models.flashvsr import engine

GIB = 1024**3


@pytest.mark.parametrize("device", ["mps", "mlx"])
@pytest.mark.parametrize(
    ("available_gib", "working_gib", "window", "bits"),
    [(12, 11.84, 61, None), (5, 11.84, 13, 4), (12, 5.3, 13, 4)],
)
def test_mac_plan_uses_live_memory(device, available_gib, working_gib, window, bits):
    plan = engine.plan_mac_memory(
        device, available_bytes=int(available_gib * GIB), working_set_bytes=int(working_gib * GIB)
    )
    assert (plan.max_temporal_window, plan.quantization_bits) == (window, bits)


@pytest.mark.parametrize("device", ["mps", "mlx"])
def test_busy_mac_names_free_memory_and_alternative(device):
    with pytest.raises(RuntimeError) as refused:
        engine.plan_mac_memory(device, available_bytes=4 * GIB, working_set_bytes=int(11.84 * GIB))
    assert str(refused.value) == (
        "FlashVSR v1.1 needs 5 GB of free memory on this Mac. "
        "4 GB is free now. Use Per frame with Real-ESRGAN."
    )


@pytest.mark.parametrize(
    ("width", "height", "maximum"), [(854, 480, 2160), (1280, 720, 1440), (720, 1280, 1440)]
)
def test_compact_output_refusal_names_an_admitted_target(width, height, maximum):
    assert engine.compact_mac_output_issue(width, height, 1080) is None
    assert engine.compact_mac_output_issue(width, height, 1440) is None
    assert engine.compact_mac_output_issue(width, height, 2880) == (
        f"2880 px won’t fit right now. Use {maximum} px."
    )


def test_compact_output_accepts_2160p_for_480p_input():
    assert engine.compact_mac_output_issue(854, 480, 2160) is None


def test_compact_output_refuses_2160p_for_720p_input():
    assert engine.compact_mac_output_issue(1280, 720, 2160) == (
        "2160 px won’t fit right now. Use 1440 px."
    )


@pytest.mark.parametrize(
    ("width", "height", "resolution", "expected_tile"),
    [
        (1280, 720, 1080, (512, 384)),
        (720, 1280, 1080, (384, 512)),
        (854, 480, 1440, (384, 384)),
        (854, 480, 2160, (384, 384)),
        (1280, 720, 1440, (384, 384)),
        (720, 1280, 1440, (384, 384)),
    ],
)
def test_compact_engine_uses_measured_tiles(monkeypatch, width, height, resolution, expected_tile):
    class TilePlanReached(Exception):
        pass

    def visit_plan(*args, tile_size_override, **kwargs):
        assert tile_size_override == expected_tile
        raise TilePlanReached

    model = engine.FlashVSREngine.__new__(engine.FlashVSREngine)
    model.pipeline = object()
    model._mac_plan = engine.plan_mac_memory(
        "mlx", available_bytes=5 * GIB, working_set_bytes=int(5.3 * GIB)
    )
    monkeypatch.setattr(engine, "plan_tiles", visit_plan)

    with pytest.raises(TilePlanReached):
        model.process_frames([np.zeros((height, width, 3), dtype=np.uint8)], resolution=resolution)
