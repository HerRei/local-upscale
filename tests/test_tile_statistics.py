"""A group norm must not give every tile its own tone (RealPLKSR has one in each block)."""

import threading

import numpy as np
import pytest
import torch
from torch import nn

from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.core.tile_statistics import STATISTICS_TILES, TileStatistics, sample_tiles


class GroupNormNet(nn.Module):
    """Two 3x3 convolutions around a group norm: a receptive field of 2 pixels, so a halo of
    4 makes every tile exact except for the group norm's statistics."""

    def __init__(self):
        super().__init__()
        torch.manual_seed(3)
        self.first = nn.Conv2d(3, 8, 3, padding=1)
        self.norm = nn.GroupNorm(2, 8)
        self.last = nn.Conv2d(8, 3, 3, padding=1)

    def forward(self, x):
        return (x + 1.0 * self.last(torch.relu(self.norm(self.first(x))))).clamp(0, 1)


class Adapter:
    model_info = NormalizedModelInfo(
        architecture="RealPLKSR",
        scale=1,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=False,
        size_requirements_min=1,
        size_requirements_mult=1,
        filename="net.pth",
        warnings=[],
        shared_tile_statistics=True,
    )

    def __init__(self):
        self.net = GroupNormNet()

    def load(self, path, device, precision):
        return self.net.to(device).to(precision).eval(), None

    def release(self):
        pass


def _photo() -> torch.Tensor:
    """A flat, smooth left half and a noisy right half: tiles of the two halves have very
    different statistics."""
    generator = torch.Generator().manual_seed(5)
    picture = torch.linspace(0.3, 0.5, 96).view(1, 1, 96).expand(3, 96, 96).clone()
    picture[:, :, 48:] += 0.25 * torch.rand(3, 96, 48, generator=generator) - 0.1
    return picture.clamp(0, 1)


def _run(adapter, tile_size, halo=4):
    engine = InferenceEngine(adapter)
    writer = engine.process_image(
        img_data={"tensor": _photo()},
        model_info=adapter.model_info,
        model_path="net.pth",
        device_str="cpu",
        precision_str="fp32",
        tile_size=tile_size,
        halo=halo,
        cancel_event=threading.Event(),
        progress_callback=lambda *_: None,
        safe_memory=False,
    )
    try:
        return np.array(writer.get_array()).astype(int)
    finally:
        writer.cleanup()


def test_tiles_get_the_tone_of_the_whole_photo():
    whole = _run(Adapter(), 4096)
    tiled = _run(Adapter(), 32)
    # Eight-bit rounding and the statistics of overlapping windows: a level or two.
    assert np.abs(tiled - whole).max() <= 2
    # The tile borders carry no step: the jump across a border is the jump elsewhere.
    jump = np.abs(np.diff(tiled.mean(axis=0), axis=1)).mean(axis=0)
    assert jump[31] < 2 * np.median(jump) and jump[63] < 2 * np.median(jump)


def test_without_the_photo_statistics_the_tiles_show_steps():
    """The fault being fixed: with each tile on its own statistics the same run is off by
    many levels. Guards the test above against passing for the wrong reason."""
    adapter = Adapter()
    adapter.model_info = NormalizedModelInfo(
        **{**vars(adapter.model_info), "shared_tile_statistics": False}
    )
    whole = _run(adapter, 4096)
    tiled = _run(adapter, 32)
    assert np.abs(tiled - whole).max() > 6


def test_the_layers_use_their_own_statistics_again_after_a_job():
    adapter = Adapter()
    _run(adapter, 32)
    probe = torch.rand(1, 3, 20, 20)
    plain = GroupNormNet()
    assert torch.allclose(adapter.net(probe), plain(probe), atol=1e-6)
    assert all(layer.stat_mode == "local" for layer in TileStatistics(adapter.net).layers)


def test_a_stop_while_reading_the_statistics_leaves_the_layers_local():
    adapter = Adapter()
    engine = InferenceEngine(adapter)
    stop = threading.Event()
    stop.set()
    with pytest.raises(InterruptedError):
        engine.process_image(
            img_data={"tensor": _photo()},
            model_info=adapter.model_info,
            model_path="net.pth",
            device_str="cpu",
            precision_str="fp32",
            tile_size=32,
            halo=4,
            cancel_event=stop,
            progress_callback=lambda *_: None,
            safe_memory=False,
        )
    assert all(layer.stat_mode == "local" for layer in TileStatistics(adapter.net).layers)


def test_the_statistics_come_from_tiles_spread_over_the_photo():
    tiles = list(range(120))
    picked = sample_tiles(tiles)
    assert len(picked) == STATISTICS_TILES == len(set(picked))
    assert picked == sorted(picked)
    # Not one row or column of a 10-wide grid.
    assert len({tile % 10 for tile in picked}) > 5 and len({tile // 10 for tile in picked}) > 5
    assert sample_tiles(tiles[:5]) == tiles[:5]


def test_only_the_model_with_measured_seams_shares_statistics():
    """The 1x denoiser showed tile steps; the x4 RealPLKSR upscalers did not and keep their
    Core ML route and their output."""
    shared = [model.model_id for model in CATALOG_BY_ID.values() if model.shared_tile_statistics]
    assert shared == ["denoise_realplksr_1x"]


def test_the_denoise_halo_stays_small_because_the_statistics_carry_the_tone():
    """Measured on an M1 Pro (strawberries ISO 12800, 1400 x 1050, tile 256, RealPLKSR Denoise):
    without the photo's statistics the mean step across tile borders was 1.8 to 2.6 times that
    of other columns at every halo from 8 to 64, so no halo fixed it. With them it is 0.7 to 1.3
    times (the untiled picture's own 0.6 to 1.3) at halo 8 and at halo 64. Halo 8 is enough."""
    assert CATALOG_BY_ID["denoise_realplksr_1x"].recommended_halo == 8
    assert CATALOG_BY_ID["denoise_realplksr_1x"].architecture == "RealPLKSR"


def test_a_model_on_an_onnx_or_core_ml_program_keeps_its_own_statistics():
    adapter = Adapter()
    engine = InferenceEngine(adapter)
    engine._torch_route = False
    assert engine._group_statistics(adapter.net, adapter.model_info) is None
    engine._torch_route = True
    assert engine._group_statistics(adapter.net, adapter.model_info) is not None
