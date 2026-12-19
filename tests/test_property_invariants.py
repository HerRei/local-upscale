"""Small, reproducible properties for timing, colour, dimensions, paths, framing and tile geometry."""

from __future__ import annotations

import json
import math
import tempfile
import threading
import unicodedata
from fractions import Fraction
from unittest.mock import patch

import numpy as np
import pytest
from hypothesis import given, settings
from hypothesis import strategies as st
from PIL import Image, ImageCms

from localsr.core.frame_interpolation import InterpolationTarget, interpolate_frames
from localsr.core.image_io import ImageManager, _narrow_wide_grey
from localsr.core.output_publish import (
    DEFAULT_NAME_LIMIT,
    LONGEST_TEMPORARY_NAME,
    _fit_stem_nfd_utf16_units,
    _fit_stem_utf16_units,
    fit_output_stem,
    fit_stem_bytes,
    output_name_length,
    require_output_path_fits,
)
from localsr.core.pixel_budget import MAX_INPUT_PIXELS, require_pixel_budget
from localsr.core.target_size import (
    FORMAT_MAX_EDGE,
    MAX_EDGE,
    MAX_FACTOR,
    MAX_OUTPUT_PIXELS,
    MODEL_MIN_DENOMINATOR,
    MODEL_MIN_NUMERATOR,
    TargetSize,
    TargetSizeError,
    plan_for,
    require_format_edges,
)
from localsr.core.tiling import generate_tiles
from localsr.core.video_io import TimedVideoFrame
from localsr.protocol.messages import (
    EngineInfo,
    HandshakeRequest,
    JobCompleted,
    JobFailed,
    JobRequest,
    LogMessage,
    ProtocolError,
    WarningMessage,
)
from localsr.worker import server as worker_server_mod
from localsr.worker.request_validation import InvalidRequest, usable_job_id, validate_probe


@settings(max_examples=45, derandomize=True, deadline=None)
@given(
    intervals=st.lists(
        st.one_of(st.sampled_from((1001, 1251, 1252, 2002, 2502)), st.integers(1001, 5000)),
        min_size=1,
        max_size=8,
    ),
    target=st.sampled_from(("x2", "x4", "fps60", "fps120")),
)
def test_interpolation_property_keeps_a_monotone_grid_and_source_duration(intervals, target):
    """Covers short tails and VFR timestamps around broadcast frame rates."""
    time_base = Fraction(1, 60000)
    stamps = [0]
    for interval in intervals:
        stamps.append(stamps[-1] + interval)
    frames = [
        TimedVideoFrame(
            index,
            np.full((2, 2, 3), 40 + index, dtype=np.uint8),
            Fraction(stamp, 60000),
            Fraction(
                (stamps[index + 1] - stamp) if index + 1 < len(stamps) else intervals[-1], 60000
            ),
            time_base,
        )
        for index, stamp in enumerate(stamps)
    ]

    class PointwiseSynthesizer:
        def synthesize(self, first, second, timesteps, cancel_event=None):
            return [
                np.rint(first * (1 - step) + second * step).astype(np.uint8) for step in timesteps
            ]

    output = list(
        interpolate_frames(
            iter(frames),
            InterpolationTarget.parse(target),
            PointwiseSynthesizer(),
            threading.Event(),
        )
    )
    times = [frame.timestamp for frame in output]
    end = frames[-1].timestamp + frames[-1].duration
    assert all(left < right for left, right in zip(times, times[1:], strict=False))
    assert all(stamp <= end for stamp in times)
    assert output[-1].timestamp + output[-1].duration == end
    if target.startswith("fps"):
        rate = int(target.removeprefix("fps"))
        assert len(output) == math.ceil((end - frames[0].timestamp) * rate)
        assert all(frame.duration == Fraction(1, rate) for frame in output[:-1])
        assert 0 < output[-1].duration <= Fraction(1, rate)
    else:
        multiplier = 2 if target == "x2" else 4
        assert len(output) == len(frames) * multiplier


@settings(max_examples=24, derandomize=True, deadline=None)
@given(
    before=st.lists(st.integers(0, 1), min_size=1, max_size=4),
    after=st.lists(st.integers(254, 255), min_size=1, max_size=4),
    intervals=st.lists(st.sampled_from((1001, 1251, 2002, 2502)), min_size=1, max_size=8),
)
def test_duplicate_runs_and_scene_cuts_preserve_the_interpolation_grid(before, after, intervals):
    values = before + after
    stamps = [0]
    durations = (intervals * math.ceil((len(values) - 1) / len(intervals)))[: len(values) - 1]
    for interval in durations:
        stamps.append(stamps[-1] + interval)
    time_base = Fraction(1, 60000)
    frames = [
        TimedVideoFrame(
            index,
            np.full((32, 32, 3), value, dtype=np.uint8),
            Fraction(stamp, 60000),
            Fraction(
                stamps[index + 1] - stamp if index + 1 < len(values) else intervals[-1], 60000
            ),
            time_base,
        )
        for index, (stamp, value) in enumerate(zip(stamps, values, strict=True))
    ]

    class RecordingSynthesizer:
        pairs = []

        def synthesize(self, first, second, timesteps, cancel_event=None):
            self.pairs.extend((int(first[0, 0, 0]), int(second[0, 0, 0])) for _ in timesteps)
            return [
                np.rint(first * (1 - step) + second * step).astype(np.uint8) for step in timesteps
            ]

    synthesizer = RecordingSynthesizer()
    output = list(
        interpolate_frames(
            iter(frames),
            InterpolationTarget.parse("x2"),
            synthesizer,
            threading.Event(),
        )
    )
    assert len(output) == len(frames) * 2
    assert all(
        first.timestamp < second.timestamp
        for first, second in zip(output, output[1:], strict=False)
    )
    assert (before[-1], after[0]) not in synthesizer.pairs


@settings(max_examples=55, derandomize=True, deadline=None)
@given(
    bits=st.sampled_from((8, 12, 16)),
    samples=st.lists(st.integers(0, 65535), min_size=2, max_size=30),
)
def test_wide_grey_scaling_is_monotone_and_uses_the_full_range(bits, samples):
    maximum = (1 << bits) - 1
    values = np.sort(np.asarray([value % (maximum + 1) for value in samples], dtype=np.uint16))
    if bits == 8:
        image = Image.fromarray(values.astype(np.uint8).reshape(1, -1))
        scaled = np.asarray(image)
    else:
        image = Image.fromarray(values.reshape(1, -1))
        scaled = np.asarray(_narrow_wide_grey(image, bits))
    assert np.all(np.diff(scaled[0].astype(np.int16)) >= 0)
    endpoints = Image.fromarray(
        np.array([[0, maximum]], dtype=np.uint8 if bits == 8 else np.uint16)
    )
    endpoint_values = np.asarray(endpoints if bits == 8 else _narrow_wide_grey(endpoints, bits))
    assert int(endpoint_values[0, 0]) == 0
    assert int(endpoint_values[0, 1]) == 255


@pytest.mark.parametrize("mode", ("1", "L", "LA", "I;16", "I"))
def test_every_supported_grey_mode_loads_as_neutral_rgb(tmp_path, mode):
    if mode == "1":
        image = Image.new(mode, (4, 2))
    elif mode == "L":
        image = Image.fromarray(np.array([[0, 32, 96, 255]] * 2, dtype=np.uint8), mode)
    elif mode == "LA":
        pixels = np.zeros((2, 4, 2), dtype=np.uint8)
        pixels[..., 0] = [0, 32, 96, 255]
        pixels[..., 1] = 255
        image = Image.fromarray(pixels, mode)
    elif mode == "I;16":
        image = Image.fromarray(np.array([[0, 8192, 32768, 65535]] * 2, dtype=np.uint16))
        path = tmp_path / "grey-I-16.tiff"
        image.save(path)
    else:
        import tifffile

        # Pillow writes mode "I" as signed SampleFormat=2 TIFF, which LocalSR rejects;
        # write a supported unsigned 32-bit TIFF that Pillow still opens in mode "I".
        path = tmp_path / "grey-I.tiff"
        tifffile.imwrite(
            path,
            np.array([[0, 1 << 30, 1 << 31, (1 << 32) - 1]] * 2, dtype=np.uint32),
            photometric="minisblack",
        )
        with Image.open(path) as opened:
            assert opened.mode == "I"
    if mode not in ("I;16", "I"):
        path = tmp_path / f"grey-{mode.replace(';', '-')}.tiff"
        image.save(path)
    loaded = ImageManager().load(str(path))
    pixels = loaded["tensor"].numpy()
    np.testing.assert_array_equal(pixels[0], pixels[1])
    np.testing.assert_array_equal(pixels[1], pixels[2])


@settings(max_examples=25, derandomize=True, deadline=None)
@given(levels=st.lists(st.integers(0, 255), min_size=1, max_size=30))
def test_srgb_icc_conversion_keeps_neutral_grey_neutral(levels):
    profile = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()
    pixels = np.asarray(levels, dtype=np.uint8).reshape(1, -1)
    image = Image.fromarray(np.repeat(pixels[..., None], 3, axis=2), "RGB")
    image.info["icc_profile"] = profile
    with tempfile.TemporaryDirectory() as directory:
        path = f"{directory}/neutral-with-profile.png"
        image.save(path, icc_profile=profile)
        loaded = ImageManager().load(path)["tensor"].numpy()
    np.testing.assert_allclose(loaded[0], loaded[1], atol=1 / 255)
    np.testing.assert_allclose(loaded[1], loaded[2], atol=1 / 255)


@settings(max_examples=45, derandomize=True, deadline=None)
@given(
    width=st.integers(1, 37),
    height=st.integers(1, 31),
    tile_size=st.integers(1, 13),
    halo=st.integers(0, 6),
    scale=st.integers(1, 4),
)
def test_tiled_identity_and_pointwise_models_match_untiled(width, height, tile_size, halo, scale):
    source = np.arange(width * height, dtype=np.int32).reshape(height, width)
    reference = np.repeat(np.repeat(source, scale, axis=0), scale, axis=1) * 3 + 7
    stitched = np.empty_like(reference)
    for tile in generate_tiles(width, height, tile_size, halo, scale):
        crop = source[
            tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
        ]
        padded = np.pad(
            crop, ((tile.pad_top, tile.pad_bottom), (tile.pad_left, tile.pad_right)), mode="edge"
        )
        predicted = np.repeat(np.repeat(padded, scale, axis=0), scale, axis=1) * 3 + 7
        core_x = (tile.core_x - tile.halo_x + tile.pad_left) * scale
        core_y = (tile.core_y - tile.halo_y + tile.pad_top) * scale
        core = predicted[core_y : core_y + tile.out_h, core_x : core_x + tile.out_w]
        stitched[tile.out_y : tile.out_y + tile.out_h, tile.out_x : tile.out_x + tile.out_w] = core
    np.testing.assert_array_equal(stitched, reference)


# ---------------------------------------------------------------------------
# T8: Image dimensions, target size, and pixel budget properties
# ---------------------------------------------------------------------------


@settings(max_examples=80, derandomize=True, database=None, deadline=None)
@given(
    width=st.integers(1, 16_000),
    height=st.integers(1, 16_000),
    max_width=st.one_of(st.none(), st.integers(1, MAX_EDGE)),
    max_height=st.one_of(st.none(), st.integers(1, MAX_EDGE)),
    match_orientation=st.booleans(),
)
def test_target_size_resolve_and_plan_invariants(
    width, height, max_width, max_height, match_orientation
):
    if max_width is None and max_height is None:
        with pytest.raises(TargetSizeError):
            TargetSize.from_request(
                {"max_width": None, "max_height": None, "match_orientation": match_orientation}
            )
        return

    target = TargetSize.from_request(
        {
            "max_width": max_width,
            "max_height": max_height,
            "match_orientation": match_orientation,
        }
    )
    try:
        out_w, out_h = target.resolve(width, height)
    except TargetSizeError:
        # Exceeded MAX_EDGE or MAX_OUTPUT_PIXELS; plan_for must raise the same error.
        with pytest.raises(TargetSizeError):
            plan_for(target, width, height)
        return

    assert 1 <= out_w <= MAX_EDGE
    assert 1 <= out_h <= MAX_EDGE
    assert out_w * out_h <= MAX_OUTPUT_PIXELS

    # Verify effective box containment (accounting for match_orientation swap).
    box_w, box_h = max_width, max_height
    if match_orientation and box_w is not None and box_h is not None:
        if width == height:
            box_w = box_h = min(box_w, box_h)
        elif (width > height) != (box_w > box_h) and box_w != box_h:
            box_w, box_h = box_h, box_w
    if box_w is not None:
        assert out_w <= box_w
    if box_h is not None:
        assert out_h <= box_h
    assert (box_w is not None and out_w == box_w) or (box_h is not None and out_h == box_h)

    factor = max(out_w / width, out_h / height)
    if factor > MAX_FACTOR:
        with pytest.raises(TargetSizeError):
            plan_for(target, width, height)
    else:
        plan = plan_for(target, width, height)
        assert (plan.width, plan.height) == (out_w, out_h)
        assert plan.factor == pytest.approx(factor)
        expected_resample = (
            out_w * MODEL_MIN_DENOMINATOR < width * MODEL_MIN_NUMERATOR
            and out_h * MODEL_MIN_DENOMINATOR < height * MODEL_MIN_NUMERATOR
        )
        assert plan.resample_only is expected_resample
        if expected_resample:
            assert plan.model_scale == 1
        else:
            assert plan.model_scale == (2 if factor <= 2.0 else 4)


@settings(max_examples=60, derandomize=True, database=None, deadline=None)
@given(
    width=st.integers(1, 80_000),
    height=st.integers(1, 80_000),
    fmt=st.sampled_from(("png", "tif", "jpg", "jpeg", "webp")),
)
def test_format_edge_and_pixel_budget_boundaries(width, height, fmt):
    limit = FORMAT_MAX_EDGE.get(fmt)
    if limit is not None and max(width, height) > limit:
        with pytest.raises(TargetSizeError):
            require_format_edges(fmt, width, height)
    else:
        require_format_edges(fmt, width, height)

    if width * height > MAX_INPUT_PIXELS:
        with pytest.raises(ValueError, match="megapixels"):
            require_pixel_budget(width, height)
    else:
        require_pixel_budget(width, height)


# ---------------------------------------------------------------------------
# T8: Tile and halo boundary invariants (including odd/prime/extreme sizes)
# ---------------------------------------------------------------------------


@settings(max_examples=70, derandomize=True, database=None, deadline=None)
@given(
    width=st.one_of(st.integers(1, 64), st.sampled_from((1, 2, 3, 17, 127, 257, 513, 2000))),
    height=st.one_of(st.integers(1, 64), st.sampled_from((1, 2, 3, 19, 131, 255, 511, 2000))),
    tile_size=st.integers(1, 128),
    halo=st.integers(0, 64),
    scale=st.sampled_from((1, 2, 3, 4)),
)
def test_tile_and_halo_bounds_form_exact_partition(width, height, tile_size, halo, scale):
    tiles = list(generate_tiles(width, height, tile_size, halo, scale))
    expected_cols = math.ceil(width / tile_size)
    expected_rows = math.ceil(height / tile_size)
    assert len(tiles) == expected_cols * expected_rows

    total_core_area = 0
    total_out_area = 0
    for tile in tiles:
        # Core bounds lie strictly inside the input image.
        assert 0 <= tile.core_x < width
        assert 0 <= tile.core_y < height
        assert 1 <= tile.core_w <= tile_size
        assert 1 <= tile.core_h <= tile_size
        assert tile.core_x + tile.core_w <= width
        assert tile.core_y + tile.core_h <= height

        # Halo crop lies strictly inside the input image and contains the core.
        assert 0 <= tile.halo_x <= tile.core_x
        assert 0 <= tile.halo_y <= tile.core_y
        assert tile.halo_x + tile.halo_w >= tile.core_x + tile.core_w
        assert tile.halo_y + tile.halo_h >= tile.core_y + tile.core_h
        assert tile.halo_x + tile.halo_w <= width
        assert tile.halo_y + tile.halo_h <= height

        # Padding restores the exact core + 2*halo dimensions.
        assert tile.pad_left >= 0 and tile.pad_right >= 0
        assert tile.pad_top >= 0 and tile.pad_bottom >= 0
        assert tile.halo_w + tile.pad_left + tile.pad_right == tile.core_w + 2 * halo
        assert tile.halo_h + tile.pad_top + tile.pad_bottom == tile.core_h + 2 * halo

        # Padding is nonzero only when halo extends past an image boundary.
        assert (tile.pad_left > 0) == (tile.core_x < halo)
        assert (tile.pad_top > 0) == (tile.core_y < halo)
        assert (tile.pad_right > 0) == (tile.core_x + tile.core_w + halo > width)
        assert (tile.pad_bottom > 0) == (tile.core_y + tile.core_h + halo > height)

        # Output region matches scaled core region.
        assert tile.out_x == tile.core_x * scale
        assert tile.out_y == tile.core_y * scale
        assert tile.out_w == tile.core_w * scale
        assert tile.out_h == tile.core_h * scale
        total_core_area += tile.core_w * tile.core_h
        total_out_area += tile.out_w * tile.out_h

    assert total_core_area == width * height
    assert total_out_area == width * height * scale * scale


# ---------------------------------------------------------------------------
# T8: Path and filename length-fitting invariants (UTF-8, UTF-16, NFD, Win32)
# ---------------------------------------------------------------------------

_SAFE_NAME_CHARS = st.characters(
    blacklist_categories=("Cs", "Cc"),
    blacklist_characters=("/", "\\", "\x00"),
)


@settings(max_examples=70, derandomize=True, database=None, deadline=None)
@given(
    stem=st.text(_SAFE_NAME_CHARS, min_size=0, max_size=320),
    limit=st.integers(0, 260),
)
def test_stem_byte_and_utf16_truncation_never_splits_codepoints(stem, limit):
    by_bytes = fit_stem_bytes(stem, limit)
    assert stem.startswith(by_bytes)
    assert len(by_bytes.encode("utf-8")) <= limit

    by_utf16 = _fit_stem_utf16_units(stem, limit)
    assert stem.startswith(by_utf16)
    assert len(by_utf16.encode("utf-16-le")) // 2 <= limit

    by_nfd = _fit_stem_nfd_utf16_units(stem, limit)
    assert stem.startswith(by_nfd)
    assert len(unicodedata.normalize("NFD", by_nfd).encode("utf-16-le")) // 2 <= limit


@settings(max_examples=50, derandomize=True, database=None, deadline=None)
@given(
    stem=st.text(_SAFE_NAME_CHARS, min_size=1, max_size=300),
    ending=st.sampled_from(("_4x.png", "_upscaled_16bit.tif", "_restored.webp", ".dng")),
)
def test_fit_output_stem_always_fits_filesystem_limits(stem, ending):
    with tempfile.TemporaryDirectory() as directory:
        trimmed = fit_output_stem(directory, stem, ending)
        full_name = f"{trimmed}{ending}"
        assert stem.startswith(trimmed)
        assert output_name_length(full_name) <= DEFAULT_NAME_LIMIT
        assert len(full_name.encode("utf-8")) <= DEFAULT_NAME_LIMIT
        assert len(unicodedata.normalize("NFD", full_name).encode("utf-16-le")) // 2 <= (
            DEFAULT_NAME_LIMIT
        )


@settings(max_examples=50, derandomize=True, database=None, deadline=None)
@given(
    folder_len=st.integers(3, 250),
    name_len=st.integers(1, 80),
    limit=st.sampled_from((260, 512)),
)
def test_windows_path_fit_enforces_exact_destination_and_temp_budget(folder_len, name_len, limit):
    folder = "C:\\" + "a" * (folder_len - 3)
    path = f"{folder}\\{'b' * name_len}.png"
    effective_folder = folder.rstrip("\\")
    longest = max(len(path), len(effective_folder) + 1 + LONGEST_TEMPORARY_NAME)
    if longest + 1 > limit:
        with pytest.raises(ValueError, match="too long for Windows"):
            require_output_path_fits(path, "win32", limit)
    else:
        require_output_path_fits(path, "win32", limit)
    # Extended-length paths and POSIX platforms are never rejected by Win32 MAX_PATH.
    require_output_path_fits("\\\\?\\" + path, "win32", limit)
    require_output_path_fits(path, "linux", limit)


# ---------------------------------------------------------------------------
# T8: Frame count and interpolation timing properties
# ---------------------------------------------------------------------------


@settings(max_examples=80, derandomize=True, database=None, deadline=None)
@given(
    frame_a=st.integers(0, 50_000),
    delta=st.integers(0, 10_000),
    source_fps=st.floats(min_value=1.0, max_value=240.0, allow_nan=False, allow_infinity=False),
    target_name=st.sampled_from(("x2", "x4", "fps60", "fps120")),
    tb_den=st.sampled_from((24, 25, 30, 60, 1000, 24000, 30000, 60000, 90000)),
)
def test_frame_count_and_time_base_invariants(frame_a, delta, source_fps, target_name, tb_den):
    target = InterpolationTarget.parse(target_name)
    assert target is not None

    frame_b = frame_a + delta
    count_a = target.expected_frames(frame_a, source_fps)
    count_b = target.expected_frames(frame_b, source_fps)

    assert target.expected_frames(0, source_fps) == 0
    assert count_a >= frame_a
    assert count_b >= count_a  # monotone non-decreasing in frame count
    assert target.output_fps(source_fps) > 0

    if target.frame_rate is None:
        assert count_a == frame_a * target.multiplier
        assert target.applies_to(source_fps) is True
        assert target.output_fps(source_fps) == pytest.approx(source_fps * target.multiplier)
    else:
        assert target.output_fps(source_fps) == float(target.frame_rate)

    source_tb = Fraction(1, tb_den)
    out_tb = target.output_time_base(source_tb)
    assert out_tb > 0
    # Source step and target step are exact integer multiples of out_tb.
    assert (source_tb / out_tb).denominator == 1
    if target.frame_rate is not None:
        assert (Fraction(1, target.frame_rate) / out_tb).denominator == 1


# ---------------------------------------------------------------------------
# T8: JSONL protocol framing and malformed-input resilience properties
# ---------------------------------------------------------------------------


@settings(max_examples=60, derandomize=True, database=None, deadline=None)
@given(
    job_id=st.text(min_size=1, max_size=64),
    text=st.text(min_size=0, max_size=200),
    path=st.text(min_size=1, max_size=120),
    scale=st.sampled_from((1, 2, 4)),
    tile_size=st.integers(16, 1024),
    halo=st.integers(0, 128),
)
def test_protocol_messages_always_serialize_as_single_line_jsonl(
    job_id, text, path, scale, tile_size, halo
):
    messages = [
        HandshakeRequest(client_name=text or "LocalSR", client_version="0.8.0"),
        EngineInfo(
            protocol_version=1,
            minimum_protocol_version=1,
            engine_id="localsr.pytorch-spandrel",
            engine_version="0.8.0",
            features=["image", "video"],
            model_formats=[".safetensors"],
            video_engines=[],
        ),
        ProtocolError(code="bad_request", message=text),
        LogMessage(level="info", message=text),
        WarningMessage(message=text),
        JobFailed(job_id=job_id, error_message=text),
        JobCompleted(job_id=job_id, output_path=path, elapsed_seconds=1.25),
        JobRequest(
            job_id=job_id,
            image_path=path,
            model_path=path,
            output_path=path,
            output_format="png",
            device="cpu",
            tile_size=tile_size,
            halo=halo,
            precision="fp32",
            jpeg_quality=95,
            preserve_metadata=True,
            safe_memory=False,
            output_scale=scale,
        ),
    ]
    for msg in messages:
        encoded = msg.to_json()
        assert "\n" not in encoded
        assert "\r" not in encoded
        decoded = json.loads(encoded)
        assert isinstance(decoded, dict)
        assert isinstance(decoded["type"], str) and decoded["type"]
        assert isinstance(decoded["data"], dict)


@settings(max_examples=70, derandomize=True, database=None, deadline=None)
@given(
    raw_lines=st.lists(
        st.one_of(
            st.text(max_size=120),
            st.sampled_from(
                (
                    "",
                    "   ",
                    "{not json",
                    "[]",
                    "12345",
                    '"just a string"',
                    "null",
                    "{}",
                    '{"type": null, "data": null}',
                    '{"type": "region_request", "data": "not-a-dict"}',
                    '{"type": "region_request", "data": {"image_path": "", "slot": "a"}}',
                    '{"type": "probe_request", "data": {"media_path": ""}}',
                    '{"type": "unknown_future_msg", "data": {"x": 1}}',
                )
            ),
        ),
        min_size=1,
        max_size=6,
    )
)
def test_worker_jsonl_reader_survives_arbitrary_malformed_lines(raw_lines):
    emitted: list[str] = []

    def capture(msg):
        line = msg.to_json()
        assert "\n" not in line
        assert "\r" not in line
        parsed = json.loads(line)
        assert isinstance(parsed, dict) and isinstance(parsed.get("type"), str)
        emitted.append(line)

    with (
        patch.object(worker_server_mod, "cleanup_stale_work_files"),
        patch.object(worker_server_mod, "send_message", side_effect=capture),
    ):
        # Supply lines without embedded newlines to mimic line-by-line JSONL stdin framing.
        framed = [line.replace("\r", " ").replace("\n", " ") + "\n" for line in raw_lines]
        server = worker_server_mod.WorkerServer(requests=framed)
        server.reader_thread_func()

    # Reader always terminates cleanly and pushes shutdown_request on EOF.
    assert server.shutdown_event.is_set()
    queued = []
    while not server.message_queue.empty():
        queued.append(server.message_queue.get_nowait())
    assert any(item.get("type") == "shutdown_request" for item in queued)


@settings(max_examples=60, derandomize=True, database=None, deadline=None)
@given(
    candidate=st.one_of(
        st.none(),
        st.integers(),
        st.booleans(),
        st.lists(st.text(max_size=10), max_size=3),
        st.text(max_size=160),
    )
)
def test_request_validation_job_id_and_probe_never_raise_unexpected_errors(candidate):
    result = usable_job_id(candidate)
    if result is not None:
        assert isinstance(result, str)
        assert 1 <= len(result) <= 128

    if not isinstance(candidate, dict):
        with pytest.raises(InvalidRequest):
            validate_probe(candidate)  # type: ignore[arg-type]
