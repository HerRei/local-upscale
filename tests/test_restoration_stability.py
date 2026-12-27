"""A descriptor's range clipping must not conceal an unstable restoration."""

import threading
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from torch import nn

from localsr.core.inference import (
    InferenceEngine,
    UnstableRestorationError,
    _introduced_periodic_signal,
    _nafnet_unstable,
    _span_output_is_unstable,
)
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.tiling import generate_tiles


class CropSensitiveNetwork(nn.Module):
    def __init__(self, mode="recover", cancel=None):
        super().__init__()
        self.shapes = []
        self.mode, self.cancel = mode, cancel

    def forward(self, value):
        self.shapes.append(tuple(value.shape[-2:]))
        if self.cancel is not None:
            self.cancel.set()
        if value.shape[-1] < 300 or self.mode == "fail":
            if self.mode == "colour":
                output = value * 0 + 0.4
                output[:, 0] = 0.9
                return output  # inside [0, 1], but invents colour on a neutral scan
            if self.mode == "correction":
                return value * 0 + 0.05
            if self.mode == "checker":
                output = value.clone()
                output[..., ::2, ::2] += 0.04
                output[..., 1::2, 1::2] += 0.04
                output[..., ::2, 1::2] -= 0.04
                output[..., 1::2, ::2] -= 0.04
                return output
            return value * 0 + 30  # finite; a descriptor would silently clip to white
        if self.mode == "oom":
            raise RuntimeError("out of memory")
        return value


class ClippingDescriptor:
    def __init__(self, model):
        self.model = model

    def __call__(self, value):
        return self.model(value).clamp(0, 1)


INFO = NormalizedModelInfo(
    architecture="NAFNet",
    scale=1,
    in_channels=3,
    out_channels=3,
    tiling_supported=True,
    half_supported=False,
    size_requirements_min=0,
    size_requirements_mult=1,
    filename="denoiser.pth",
    warnings=[],
)


def render(network, *, width=1982, height=1361, cancel=None):
    # Regression: final narrow column, same position and shape as the real scan.
    tile = list(generate_tiles(width, height, 256, 16, 1))[-9]
    source = torch.linspace(0, 1, width * height).reshape(1, height, width).repeat(3, 1, 1)
    output = InferenceEngine(None).run_tile(
        tile,
        source,
        INFO,
        torch.device("cpu"),
        torch.float32,
        16,
        ClippingDescriptor(network),
        cancel_event=cancel,
        float_output=True,
    )
    expected = source[
        :, tile.core_y : tile.core_y + tile.core_h, tile.core_x : tile.core_x + tile.core_w
    ]
    np.testing.assert_allclose(output, expected.numpy(), atol=1e-7)
    return tile


def test_unstable_edge_is_recomputed_with_aligned_context_and_exact_output_coordinates():
    network = CropSensitiveNetwork()
    tile = render(network)
    assert (tile.core_x, tile.core_y) == (1792, 1024)
    assert network.shapes == [(288, 222), (369, 478)]
    assert not network._forward_hooks


@pytest.mark.parametrize("mode", ["colour", "correction", "checker"])
def test_in_range_colour_blocks_also_require_stable_context(mode):
    network = CropSensitiveNetwork(mode)
    render(network)
    assert len(network.shapes) == 2
    assert not network._forward_hooks


def test_existing_periodic_texture_and_normal_noise_reduction_are_not_rejected():
    source = torch.full((1, 3, 67, 93), 0.5)
    source[..., ::2, ::2] += 0.1
    source[..., 1::2, 1::2] += 0.1
    assert _introduced_periodic_signal(source, source) == 0
    denoised = source * 0.5 + 0.25
    assert _introduced_periodic_signal(denoised, source) <= 1e-6
    assert _introduced_periodic_signal(source[..., :7, :9], source[..., :7, :9]) == 0


@pytest.mark.parametrize("mode", ["fail", "oom"])
def test_unrecoverable_region_fails_instead_of_saving_clipped_garbage(mode):
    network = CropSensitiveNetwork(mode)
    with pytest.raises(UnstableRestorationError, match="No damaged output was saved"):
        render(network)
    # The first try, up to four wider contexts, then the mirrored and the rotated copy.
    assert 1 < len(network.shapes) <= 7
    assert not network._forward_hooks


def test_cancellation_stops_before_expanding_the_context():
    cancel = threading.Event()
    network = CropSensitiveNetwork(cancel=cancel)
    with pytest.raises(InterruptedError):
        render(network, cancel=cancel)
    assert len(network.shapes) == 1
    assert not network._forward_hooks


def test_other_architectures_keep_their_existing_range_handling():
    network = CropSensitiveNetwork("fail")
    tile = next(generate_tiles(17, 19, 256, 16, 1))
    output = InferenceEngine(None).run_tile(
        tile,
        torch.zeros(3, 19, 17),
        replace(INFO, architecture="Other"),
        torch.device("cpu"),
        torch.float32,
        16,
        ClippingDescriptor(network),
    )
    assert output.shape == (3, 19, 17)
    assert (output == 255).all()
    assert len(network.shapes) == 1


def test_span_rejects_extreme_raw_values_before_a_descriptor_can_hide_them():
    network = CropSensitiveNetwork("fail")
    tile = next(generate_tiles(33, 35, 256, 16, 1))
    with pytest.raises(UnstableRestorationError, match="SPAN.*No damaged output was saved"):
        InferenceEngine(None).run_tile(
            tile,
            torch.zeros(3, 35, 33),
            replace(INFO, architecture="SPAN"),
            torch.device("cpu"),
            torch.float32,
            16,
            ClippingDescriptor(network),
        )
    assert not network._forward_hooks
    assert not _span_output_is_unstable(torch.tensor([-0.2, 0.5, 1.2]))
    assert _span_output_is_unstable(torch.tensor([float("nan")]))
    assert _span_output_is_unstable(torch.tensor([-1356.4, 1139.1]))


class OrientationSensitiveNetwork(nn.Module):
    """Fails on a region in its original orientation, whatever the context around it.

    The source rises along x and y, so a mirrored copy falls along x and a rotated one along
    both. ``stable`` names the orientations it accepts. A stable result is not mirror
    symmetric (a ramp along x is added), so a result put back at the wrong place shows.
    ``raises`` fails by exception instead of by an extreme value, which scaled models need:
    the NAFNet range check compares the output with the input pixel by pixel.
    """

    def __init__(self, stable, scale=1, raises=False):
        super().__init__()
        self.stable, self.scale, self.raises = stable, scale, raises
        self.orientations = []

    def forward(self, value):
        along_x = float(value[..., :, -1].mean() - value[..., :, 0].mean())
        along_y = float(value[..., -1, :].mean() - value[..., 0, :].mean())
        orientation = ("rotated" if along_y < 0 else "mirrored") if along_x < 0 else "original"
        self.orientations.append(orientation)
        if orientation not in self.stable:
            if self.raises:
                raise UnstableRestorationError("test: unstable in this orientation")
            return value * 0 + 30
        return self.result(value)

    def result(self, value):
        value = F.interpolate(value, scale_factor=self.scale) if self.scale > 1 else value
        return value + 0.02 * torch.linspace(0, 1, value.shape[-1])


MIRROR_IMAGE = (1000, 700)  # tiles of 256: interior, last (cut and padded), first (padded)
MIRROR_TILES = {"interior": (256, 256), "last": (768, 512), "first": (0, 0)}


def mirror_case(network, tile_name, *, scale=1):
    width, height = MIRROR_IMAGE
    tile = next(
        tile
        for tile in generate_tiles(width, height, 256, 16, scale)
        if (tile.core_x, tile.core_y) == MIRROR_TILES[tile_name]
    )
    source = 0.9 * torch.linspace(0, 1, width * height).reshape(1, height, width).repeat(3, 1, 1)
    output = InferenceEngine(None).run_tile(
        tile,
        source,
        # The NAFNet range check is for the scale 1 model; a scaled one fails by exception.
        replace(INFO, scale=scale, architecture="NAFNet" if scale == 1 else "Other"),
        torch.device("cpu"),
        torch.float32,
        16,
        ClippingDescriptor(network),
        float_output=True,
    )
    return tile, source, output


def reference(network, tile, source, axes, scale):
    """The tile cut out with its halo and edge padding, mirrored, run, and mirrored back."""
    window = source[
        :, tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
    ]
    padded = F.pad(
        window, (tile.pad_left, tile.pad_right, tile.pad_top, tile.pad_bottom), mode="reflect"
    )
    with torch.no_grad():
        result = network.result(padded.flip(axes).unsqueeze(0)).clamp(0, 1)[0].flip(axes)
    top, left = 16 * scale, 16 * scale
    return result[:, top : top + tile.out_h, left : left + tile.out_w].numpy()


@pytest.mark.parametrize("scale", [1, 2, 4])
@pytest.mark.parametrize("tile_name", ["interior", "last", "first"])
@pytest.mark.parametrize(
    ("stable", "axes", "last"),
    [("mirrored", (-1,), "mirrored"), ("rotated", (-2, -1), "rotated")],
)
def test_region_unstable_at_every_context_is_recovered_mirrored_or_rotated(
    stable, axes, last, tile_name, scale
):
    network = OrientationSensitiveNetwork({stable}, scale=scale, raises=scale > 1)
    tile, source, output = mirror_case(network, tile_name, scale=scale)
    assert network.orientations[0] == "original"
    assert network.orientations.count("original") >= 2  # wider contexts were tried first
    assert network.orientations[-1] == last
    assert output.shape == (3, tile.core_h * scale, tile.core_w * scale)
    np.testing.assert_allclose(output, reference(network, tile, source, axes, scale), atol=1e-6)
    # Not the same picture as the unmirrored result, so a wrong place would show.
    unmirrored = reference(network, tile, source, (), scale)
    assert np.abs(output - unmirrored).max() > 1e-3
    assert not network._forward_hooks


def test_mirrored_copy_is_tried_before_the_rotated_one_and_a_failure_is_unchanged():
    network = OrientationSensitiveNetwork({"mirrored"})
    mirror_case(network, "interior")
    assert "rotated" not in network.orientations
    network = OrientationSensitiveNetwork(set())
    with pytest.raises(UnstableRestorationError, match="No damaged output was saved"):
        mirror_case(network, "interior")
    assert network.orientations[-2:] == ["mirrored", "rotated"]
    assert not network._forward_hooks


def test_mirrored_retry_is_logged(caplog):
    network = OrientationSensitiveNetwork({"mirrored"})
    with caplog.at_level("WARNING", logger="localsr.core.inference"):
        mirror_case(network, "interior")
    assert any(
        "Recovered NAFNet region (256, 256) mirrored left-right" in record.getMessage()
        for record in caplog.records
    )


REPRO_CROPS = Path(__file__).parent / "fixtures" / "nafnet_guard_repro_crops.npz"


@pytest.mark.parametrize(
    "case",
    [
        "fp_gauss_s10_face_256_0",
        "fp_gauss_s10_face_512_0",
        "fp_cam_low_face_256_0",
        "fp_jpeg_q30_anime_512_0",
        "fp_jpeg_q30_anime_768_0",
    ],
)
def test_real_chroma_only_refused_tiles_pass_nafnet_guard(case):
    """Real GD-3 repro crops where single noisy pixels regained >0.35 chroma must pass."""
    with np.load(REPRO_CROPS) as data:
        source = torch.from_numpy(data[f"{case}_src"].astype(np.float32))
        output = torch.from_numpy(data[f"{case}_out"].astype(np.float32))
    assert not bool(_nafnet_unstable(output, source))


def test_isolated_noisy_pixel_colour_recovery_passes_but_colour_blotch_is_refused():
    """Single-pixel noise chroma spikes pass; coherent 4x4 invented colour blotches fail."""
    source = torch.full((1, 3, 32, 32), 0.4)
    isolated = source.clone()
    # One pixel recovers saturated colour (added chroma 0.40, maxdiff 0.40, in range).
    isolated[0, 0, 16, 16] = 0.80
    assert not bool(_nafnet_unstable(isolated, source))

    # A coherent 4x4 coloured blotch on a neutral scan (in range, maxdiff 0.45 <= 0.5,
    # periodic 0) must still be caught by the chroma term.
    blotch = source.clone()
    blotch[0, 0, 10:14, 13:17] = 0.85
    assert bool(_nafnet_unstable(blotch, source))


@pytest.mark.parametrize(
    "case",
    [
        "exp_gauss_s25_face_0_0",
        "exp_jpeg_q50_glass_0_0",
        "exp_cam_mid_twilight_retry1024",
    ],
)
def test_real_exploded_tiles_and_retry_windows_are_still_refused(case):
    """Real normal-tile and retry-window explosions from GD-3 stay refused."""
    with np.load(REPRO_CROPS) as data:
        source = torch.from_numpy(data[f"{case}_src"].astype(np.float32))
        output = torch.from_numpy(data[f"{case}_out"].astype(np.float32))
    assert bool(_nafnet_unstable(output, source))


@pytest.mark.parametrize("bad_value", [float("nan"), float("inf"), -float("inf"), -0.3, 1.3, 30.0])
def test_synthetic_out_of_range_and_non_finite_values_are_still_refused(bad_value):
    source = torch.full((1, 3, 32, 32), 0.5)
    output = source.clone()
    output[0, 1, 7, 9] = bad_value
    assert bool(_nafnet_unstable(output, source))


def test_nafnet_sidd_and_reds_refusals_name_safer_alternatives():
    tile = next(generate_tiles(33, 35, 256, 16, 1))
    source = torch.zeros(3, 35, 33)
    with pytest.raises(
        UnstableRestorationError,
        match=r"No damaged output was saved\. Try Noise at Light \(SCUNet\)\.",
    ):
        InferenceEngine(None).run_tile(
            tile,
            source,
            replace(INFO, architecture="NAFNet", filename="NAFNet-SIDD-width64.pth"),
            torch.device("cpu"),
            torch.float32,
            16,
            ClippingDescriptor(CropSensitiveNetwork("fail")),
        )
    with pytest.raises(
        UnstableRestorationError,
        match=r"No damaged output was saved\. Try NAFNet GoPro Deblur",
    ):
        InferenceEngine(None).run_tile(
            tile,
            source,
            replace(INFO, architecture="NAFNet", filename="NAFNet-REDS-width64.pth"),
            torch.device("cpu"),
            torch.float32,
            16,
            ClippingDescriptor(CropSensitiveNetwork("fail")),
        )
    with pytest.raises(
        UnstableRestorationError,
        match=r"No damaged output was saved\. Try another model\.",
    ):
        InferenceEngine(None).run_tile(
            tile,
            source,
            replace(INFO, architecture="NAFNet", filename="NAFNet-GoPro-width64.pth"),
            torch.device("cpu"),
            torch.float32,
            16,
            ClippingDescriptor(CropSensitiveNetwork("fail")),
        )


class NonFp32UnstableNetwork(nn.Module):
    """Simulates a GPU/FP16 kernel defect that produces unstable output unless run in CPU FP32."""

    def __init__(self, *, also_fail_cpu_fp32: bool = False):
        super().__init__()
        self.also_fail_cpu_fp32 = also_fail_cpu_fp32
        self.weight = nn.Parameter(torch.ones(1, dtype=torch.float16))

    def forward(self, value: torch.Tensor) -> torch.Tensor:
        if value.device.type != "cpu" or value.dtype != torch.float32 or self.also_fail_cpu_fp32:
            return value * 0 + 30.0
        return value.clamp(0.0, 1.0)


def test_unstable_non_cpu_fp32_tile_recovers_via_cpu_fp32_fallback_and_records_note():
    tile = next(generate_tiles(48, 40, 256, 16, 1))
    source = torch.linspace(0.1, 0.9, 3 * 40 * 48).reshape(3, 40, 48)
    engine = InferenceEngine(None)
    engine.automatic_device = True
    descriptor = ClippingDescriptor(NonFp32UnstableNetwork())

    output = engine.run_tile(
        tile,
        source,
        replace(INFO, architecture="NAFNet", filename="NAFNet-REDS-width64.pth"),
        torch.device("cpu"),
        torch.float16,
        16,
        descriptor,
        float_output=True,
    )
    np.testing.assert_allclose(output, source.numpy(), atol=1e-6)
    assert any("CPU in FP32" in note for note in engine.notes)
    assert "cpu" in engine.automatic_actual_devices
    assert len(engine._cpu_fallbacks) == 1
    engine.release_all()
    assert len(engine._cpu_fallbacks) == 0


def test_cpu_fp32_fallback_still_refuses_when_image_is_unstable_in_cpu_fp32_too():
    tile = next(generate_tiles(48, 40, 256, 16, 1))
    source = torch.linspace(0.1, 0.9, 3 * 40 * 48).reshape(3, 40, 48)
    engine = InferenceEngine(None)
    descriptor = ClippingDescriptor(NonFp32UnstableNetwork(also_fail_cpu_fp32=True))

    with pytest.raises(
        UnstableRestorationError,
        match=r"No damaged output was saved\. Try NAFNet GoPro Deblur",
    ):
        engine.run_tile(
            tile,
            source,
            replace(INFO, architecture="NAFNet", filename="NAFNet-REDS-width64.pth"),
            torch.device("cpu"),
            torch.float16,
            16,
            descriptor,
            float_output=True,
        )
    assert engine.notes == []
