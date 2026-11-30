import numpy as np
import pytest

from localsr.core.dehalo import dehalo, reach
from localsr.core.luma_ops import with_luma
from localsr.core.natural_sharpen import natural_sharpen
from localsr.core.sharpen_steps import FrameFilter


def test_5_omitted_strength_uses_half():
    assert FrameFilter("sharpen", {}).strength == 0.5


def test_6_cut_resets_noise():
    rng = np.random.default_rng(0)
    noisy = np.clip(0.1 + rng.normal(0, 0.08, (96, 128, 3)), 0, 1).astype(np.float32)
    x = np.arange(128)
    clean = (
        np.broadcast_to((0.5 + 0.1 * np.sin(x * 2 * np.pi / 12))[None, :, None], (96, 128, 3))
        .astype(np.float32)
        .copy()
    )
    chain = FrameFilter("sharpen", {"strength": 1})
    chain(noisy)
    expected = FrameFilter("sharpen", {"strength": 1})(clean)
    for _ in range(15):
        np.testing.assert_allclose(chain(clean), expected, atol=1e-6)


def test_7_saturated_chroma():
    rgb = np.array([[[1.0, 0.3, 0.2]]], dtype=np.float32)
    result = with_luma(rgb, np.array([[0.8]], dtype=np.float32))
    np.testing.assert_allclose(
        result[..., 0] - result[..., 1], rgb[..., 0] - rgb[..., 1], atol=1e-6
    )


def test_natural_sharpen_keeps_chroma_at_a_saturated_edge():
    rgb = np.full((32, 32, 3), 0.1, dtype=np.float32)
    rgb[:, 16:] = (1.0, 0.3, 0.2)
    result = natural_sharpen(rgb)
    np.testing.assert_allclose(result[:, 16, 0] - result[:, 16, 1], 0.7, atol=1e-6)


def test_8_reach_at_radius_six():
    assert reach(6) >= 51


def test_11_uint16_frame_refused():
    with pytest.raises(ValueError):
        FrameFilter("sharpen", {"strength": 1})(np.arange(48, dtype=np.uint16).reshape(4, 4, 3))


def test_10_photo_finish_order():
    from localsr.core.pipeline import resolve_image_pipeline

    pipeline = resolve_image_pipeline(
        raw_stages=[{"kind": "sharpen"}, {"kind": "dehalo"}], model_path="", output_scale=1
    )
    assert [stage.step_id for stage in pipeline.stages] == ["dehalo", "sharpen"]


def test_dehalo_at_radius_six_uses_pixels_beyond_the_old_crop_margin():
    rgb = np.full((9, 201, 3), 0.25, dtype=np.float32)
    rgb[:, 98:] = 0.37
    rgb[:, 100] = 0.62
    rgb[:, 54:56] = 0.94
    margin = reach(6)
    whole = dehalo(rgb, radius=6)[4, 100]
    crop = dehalo(rgb[:, 100 - margin : 101 + margin], radius=6)[4, margin]
    np.testing.assert_allclose(crop, whole, atol=1e-6)
