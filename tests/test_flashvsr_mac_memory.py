"""FlashVSR's shared-memory admission."""

from __future__ import annotations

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


@pytest.mark.parametrize("width,height", [(854, 480), (1280, 720), (720, 1280)])
def test_compact_output_refusal_names_an_admitted_target(width, height):
    assert engine.compact_mac_output_issue(width, height, 1080) is None
    assert engine.compact_mac_output_issue(width, height, 1440) == (
        "1440 px won’t fit right now. Use 1080 px."
    )
