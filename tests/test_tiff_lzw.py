"""LZW TIFF inputs using only the dependencies bundled with LocalSR."""

import io

import numpy as np
import pytest
import tifffile
from PIL import Image
from test_16bit_pipeline import _run_identity_job, _sample_rgb16

from localsr.core.image_io import ImageManager, probe_image_preview
from localsr.core.image_io_16bit import apply_exif_orientation, read_png_16, read_tiff_16
from localsr.core.image_sequence import open_sequence, read_frame
from localsr.core.video_io import decode_timed_frames
from localsr.protocol.messages import JobCompleted
from localsr.worker.result_preview import PreviewReady, render_result_preview


def _lzw_strip(samples):
    # Pillow can LZW-encode arbitrary bytes as 8-bit grey; TIFF LZW operates on
    # bytes, so these are also the compressed bytes for the original wide samples.
    raw = np.ascontiguousarray(samples).view(np.uint8).reshape(samples.shape[0], -1)
    buffer = io.BytesIO()
    Image.fromarray(raw).save(buffer, format="TIFF", compression="tiff_lzw")
    buffer.seek(0)
    with tifffile.TiffFile(buffer) as tiff:
        page = tiff.pages[0]
        assert len(page.dataoffsets) == 1
        buffer.seek(page.dataoffsets[0])
        return buffer.read(page.databytecounts[0])


def _write_lzw(path, pixels, *, planar=False, orientation=1, predictor=False, **kwargs):
    stored = np.moveaxis(pixels, -1, 0) if planar else pixels
    planes = stored if planar else [stored]
    strips = []
    for plane in planes:
        for start in range(0, plane.shape[0], 5):
            strip = plane[start : start + 5]
            if predictor:
                strip = np.diff(strip, axis=1, prepend=np.zeros_like(strip[:, :1]))
            strips.append(_lzw_strip(strip))
    # tifffile accepts already-compressed strips but checks for an encoder for
    # the compression tag. Use its bundled Deflate codec to write the directory,
    # then set the actual compression tag to LZW without altering the strip bytes.
    tifffile.imwrite(
        path,
        iter(strips),
        shape=stored.shape,
        dtype=stored.dtype,
        photometric="rgb",
        planarconfig="separate" if planar else "contig",
        rowsperstrip=5,
        compression="deflate",
        predictor=2 if predictor else None,
        extratags=[(274, "H", 1, orientation, False)],
        **kwargs,
    )
    with tifffile.TiffFile(path, mode="r+") as tiff:
        tiff.pages[0].tags[259].overwrite(5)


@pytest.mark.parametrize("planar", [False, True])
@pytest.mark.parametrize("predictor", [False, True])
def test_lzw_rgb_matches_deflate_at_both_depths(tmp_path, planar, predictor):
    pixels = _sample_rgb16()
    path = tmp_path / "lzw.tif"
    reference = tmp_path / "reference.tif"
    _write_lzw(path, pixels, planar=planar, predictor=predictor, orientation=6)
    tifffile.imwrite(
        reference,
        pixels,
        photometric="rgb",
        compression="deflate",
        extratags=[(274, "H", 1, 6, False)],
    )
    np.testing.assert_array_equal(read_tiff_16(path), pixels)
    np.testing.assert_array_equal(read_tiff_16(path.read_bytes()), pixels)
    for depth in (8, 16):
        actual = ImageManager().load(str(path), bit_depth=depth)["tensor"].numpy()
        expected = ImageManager().load(str(reference), bit_depth=depth)["tensor"].numpy()
        np.testing.assert_allclose(actual, expected, atol=1 / 255 if depth == 8 else 0)
    probe = probe_image_preview(str(path), 256)
    assert (probe["width"], probe["height"], probe["bits"]) == (19, 23, 16)
    expected_preview = probe_image_preview(str(reference), 256)
    np.testing.assert_allclose(probe["pixels"], expected_preview["pixels"], atol=1)
    preview = render_result_preview({"image_path": str(path), "max_dimension": 256})
    assert isinstance(preview, PreviewReady)
    assert (preview.width, preview.height) == (19, 23)


@pytest.mark.parametrize("surface", ["load", "probe", "result"])
def test_planar_lzw_opens_for_8bit_and_previews(tmp_path, surface):
    pixels = _sample_rgb16()
    source = tmp_path / "planar.tif"
    _write_lzw(source, pixels, planar=True)
    expected = np.rint(pixels.astype(np.float64) / 257).astype(np.uint8)
    if surface == "load":
        loaded = ImageManager().load(str(source), bit_depth=8)["tensor"].numpy()
        np.testing.assert_allclose(loaded, expected.transpose(2, 0, 1) / 255, atol=1e-7)
    elif surface == "probe":
        probe = probe_image_preview(str(source), 256)
        assert (probe["width"], probe["height"], probe["bits"]) == (23, 19, 16)
        np.testing.assert_array_equal(probe["pixels"], expected)
    else:
        reference = tmp_path / "reference.png"
        Image.fromarray(expected).save(reference)
        request = {"max_dimension": 256}
        result = render_result_preview({**request, "image_path": str(source)})
        assert isinstance(result, PreviewReady)
        control = render_result_preview({**request, "image_path": str(reference)})
        assert isinstance(control, PreviewReady)
        assert (result.width, result.height) == (23, 19)
        assert result.jpeg_base64 == control.jpeg_base64


@pytest.mark.parametrize("extra", ["unassalpha", "assocalpha", "unspecified"])
def test_lzw_planar_alpha_matches_uncompressed(tmp_path, extra):
    pixels = np.concatenate((_sample_rgb16() // 2, np.full((19, 23, 1), 32768, np.uint16)), axis=2)
    path = tmp_path / "lzw.tif"
    reference = tmp_path / "reference.tif"
    _write_lzw(path, pixels, planar=True, predictor=True, extrasamples=[extra])
    tifffile.imwrite(reference, pixels, photometric="rgb", extrasamples=[extra])
    np.testing.assert_array_equal(read_tiff_16(path), read_tiff_16(reference))


@pytest.mark.parametrize("auto", [True, False])
@pytest.mark.parametrize("fmt", ["png", "tif"])
def test_lzw_rgb_job_exports_16bit(tmp_path, auto, fmt):
    pixels = _sample_rgb16()
    source = tmp_path / "source.tif"
    output = tmp_path / f"output.{fmt}"
    _write_lzw(source, pixels)
    events = _run_identity_job(
        tmp_path, source, output, fmt, 8 if auto else 16, photo_bit_depth="auto" if auto else "16"
    )
    assert any(isinstance(event, JobCompleted) for event in events), events
    if fmt == "png":
        decoded = read_png_16(output)
        assert decoded is not None
        saved = decoded[0]
    else:
        with tifffile.TiffFile(output) as tiff:
            assert tiff.pages[0].bitspersample == 16
        saved = read_tiff_16(output)
    np.testing.assert_allclose(saved, pixels, atol=1)


def test_lzw_sequence_preserves_16bit_frames(tmp_path):
    expected = []
    for index in range(2):
        pixels = _sample_rgb16() + index
        path = tmp_path / f"frame{index:03d}.tif"
        _write_lzw(path, pixels, planar=bool(index), orientation=6, predictor=True)
        expected.append(apply_exif_orientation(pixels, 6))
    sequence = open_sequence(str(tmp_path))
    assert len(sequence.files) == 2
    for frame, pixels in zip(sequence.files, expected, strict=True):
        np.testing.assert_array_equal(read_frame(frame), pixels)


def test_big_endian_tiled_lzw_with_predictor(tmp_path):
    pixels = _sample_rgb16()
    path = tmp_path / "tiled.tif"
    padded = np.pad(pixels, ((0, 32 - pixels.shape[0]), (0, 32 - pixels.shape[1]), (0, 0)))
    strips = []
    for top in (0, 16):
        for left in (0, 16):
            tile = padded[top : top + 16, left : left + 16]
            delta = np.diff(tile, axis=1, prepend=np.zeros_like(tile[:, :1]))
            strips.append(_lzw_strip(delta.astype(">u2")))
    tifffile.imwrite(
        path,
        iter(strips),
        shape=pixels.shape,
        dtype=np.uint16,
        byteorder=">",
        tile=(16, 16),
        photometric="rgb",
        compression="deflate",
        predictor=2,
    )
    with tifffile.TiffFile(path, mode="r+") as tiff:
        tiff.pages[0].tags[259].overwrite(5)
    np.testing.assert_array_equal(read_tiff_16(path), pixels)


def test_pillow_written_lzw_grey_with_orientation(tmp_path):
    pixels = _sample_rgb16()[..., 0]
    source = tmp_path / "grey.tif"
    Image.fromarray(pixels).save(source, compression="tiff_lzw", tiffinfo={274: 6})
    expected = apply_exif_orientation(pixels, 6)
    np.testing.assert_array_equal(read_tiff_16(source), pixels)
    loaded = ImageManager().load(str(source), bit_depth=16)["tensor"].numpy()[0]
    np.testing.assert_allclose(loaded, expected.astype(np.float32) / 65535.0, atol=0)


def test_lzw_job_can_fall_back_to_8bit_with_a_note(tmp_path, monkeypatch):
    pixels = _sample_rgb16()
    source = tmp_path / "fallback000.tif"
    output = tmp_path / "fallback.png"
    _write_lzw(source, pixels, orientation=6)

    def cannot_decode_wide(*args, **kwargs):
        raise ValueError("Full-width decoder unavailable")

    monkeypatch.setattr(tifffile.TiffPage, "asarray", cannot_decode_wide)
    events = _run_identity_job(tmp_path, source, output, "png", 16)
    done = next((event for event in events if isinstance(event, JobCompleted)), None)
    assert done is not None, events
    assert "The LZW TIFF was read at 8 bits." in done.notes
    expected = apply_exif_orientation(pixels >> 8, 6) * 257
    decoded = read_png_16(output)
    assert decoded is not None
    np.testing.assert_allclose(decoded[0], expected, atol=1)

    with pytest.warns(RuntimeWarning, match="The LZW TIFF was read at 8 bits"):
        np.testing.assert_array_equal(read_frame(source), expected)
    notes = []
    frames = list(
        decode_timed_frames(open_sequence(str(source)), high_depth=True, note_callback=notes.append)
    )
    assert notes == ["The LZW TIFF was read at 8 bits."]
    np.testing.assert_allclose(frames[0].rgb, expected.astype(np.float32) / 65535.0, atol=0)
