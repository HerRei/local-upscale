"""Uncompressed grey TIFFs with an axis-swapping orientation."""

import base64
import io

import numpy as np
import pytest
import tifffile
from PIL import Image

from localsr.core.image_edit import _open_oriented_srgb
from localsr.core.image_io import ImageManager, probe_image_preview
from localsr.core.image_io_16bit import apply_exif_orientation
from localsr.core.image_sequence import read_frame
from localsr.worker.result_preview import PreviewReady, render_result_preview


@pytest.mark.parametrize("orientation", [5, 6, 7, 8])
@pytest.mark.parametrize("photometric", ["minisblack", "miniswhite"])
def test_rotated_8bit_grey_tiff_loads_oriented(tmp_path, orientation, photometric):
    y, x = np.mgrid[0:20, 0:40]
    stored = ((x * 6 + y) % 256).astype(np.uint8)
    path = tmp_path / "grey.tif"
    reference = tmp_path / "oriented.tif"
    tifffile.imwrite(
        path, stored, photometric=photometric, extratags=[(274, "H", 1, orientation, False)]
    )
    expected = apply_exif_orientation(stored, orientation)
    if photometric == "miniswhite":
        expected = 255 - expected
    tifffile.imwrite(reference, expected, photometric="minisblack")
    loaded = ImageManager().load(str(path), bit_depth=8)["tensor"].numpy()[0] * 255.0
    np.testing.assert_allclose(loaded, expected, atol=1e-4)
    probe = probe_image_preview(str(path), 256)
    assert (probe["width"], probe["height"], probe["bits"]) == (20, 40, 8)
    np.testing.assert_array_equal(probe["pixels"][..., 0], expected)
    np.testing.assert_array_equal(read_frame(path)[..., 0], expected)
    np.testing.assert_array_equal(np.asarray(_open_oriented_srgb(str(path)).convert("L")), expected)
    previews = [
        render_result_preview({"image_path": str(p), "max_dimension": 256})
        for p in (path, reference)
    ]
    for preview in previews:
        assert isinstance(preview, PreviewReady)
        assert (preview.width, preview.height) == (20, 40)
    rendered = [
        np.asarray(Image.open(io.BytesIO(base64.b64decode(p.jpeg_base64)))) for p in previews
    ]
    np.testing.assert_array_equal(*rendered)
