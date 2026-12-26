"""Large PNG results written from their planes in strips, on several cores."""

import ctypes
import io
import os
import shutil
import sys
import threading
import tracemalloc
import zlib
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, ImageCms

from localsr.core import png_writer
from localsr.core.image_io import ImageManager
from localsr.worker.result_preview import picture_preview, render_result_preview, thumbnail_size


def _photo_like(width, height, seed=0):
    """Smooth gradients with noise, so Paeth and deflate have work as on a photo."""
    rng = np.random.default_rng(seed)
    x = (np.arange(width, dtype=np.int32) * 255 // max(1, width - 1)).astype(np.int16)
    y = (np.arange(height, dtype=np.int32) * 255 // max(1, height - 1)).astype(np.int16)
    diag = (
        np.arange(height, dtype=np.int16)[:, None] + np.arange(width, dtype=np.int16)[None, :]
    ) & 255
    planes = np.empty((3, height, width), dtype=np.uint8)
    for channel, base in enumerate(
        (np.broadcast_to(x, (height, width)), np.broadcast_to(y[:, None], (height, width)), diag)
    ):
        noise = rng.integers(-6, 7, size=(height, width), dtype=np.int16)
        np.add(base, noise, out=noise)
        np.clip(noise, 0, 255, out=noise)
        planes[channel] = noise
    return planes


@pytest.fixture(params=["native", "zlib-ng", "python"])
def backend(request, monkeypatch):
    if request.param == "native":
        if png_writer._native() is None:
            pytest.skip("no zlib library beside Pillow on this platform")
        return request.param
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    if request.param == "python":
        monkeypatch.setattr(png_writer, "_ZLIB_NG", None)
    elif png_writer._zlib_ng() is None:
        pytest.skip("the zlib-ng binding is not installed")
    return request.param


def test_adler32_of_parts_is_the_whole_ones():
    rng = np.random.default_rng(1)
    for first, second in [(0, 5), (1, 0), (65520, 65522), (100_003, 7_777)]:
        a, b = rng.bytes(first), rng.bytes(second)
        assert png_writer.adler32_combine(zlib.adler32(a), zlib.adler32(b), len(b)) == (
            zlib.adler32(a + b)
        )


@pytest.mark.parametrize(
    ("width", "height", "strip_rows"),
    [(1, 1, 64), (1, 300, 7), (513, 1, 64), (701, 389, 64), (1203, 517, 5), (40, 2000, 1)],
)
def test_the_pixels_and_metadata_are_pillows(backend, width, height, strip_rows, monkeypatch):
    # Rows are filtered a few at a time, so the parts meet inside the strips too.
    monkeypatch.setattr(png_writer, "FILTER_BYTES", 3 * width * 3)
    planes = _photo_like(width, height)
    picture = Image.fromarray(np.ascontiguousarray(planes.transpose(1, 2, 0)))
    exif = Image.Exif()
    exif[274], exif[40962], exif[40963] = 1, width, height
    options = {
        "icc_profile": ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes(),
        "exif": exif,
        "dpi": (300, 300),
    }
    expected = io.BytesIO()
    picture.save(expected, format="PNG", **options)
    written = io.BytesIO()
    png_writer.write_png(
        written,
        (width, height),
        lambda top, bottom: planes[:, top:bottom, :].transpose(1, 2, 0),
        options=options,
        strip_rows=strip_rows,
        threads=3,
    )
    with Image.open(io.BytesIO(written.getvalue())) as ours, Image.open(expected) as pillows:
        ours.load()
        pillows.load()
        assert np.array_equal(np.asarray(ours), np.asarray(pillows))
        assert ours.info == pillows.info
    kinds = [kind for kind, _ in png_writer._chunks(written.getvalue())]
    assert [k for k in kinds if k != b"IDAT"] == [
        k for k, _ in png_writer._chunks(expected.getvalue()) if k != b"IDAT"
    ]
    # Each row is filtered as Pillow filters it, so deflate sees the same bytes.
    lines = zlib.decompress(
        b"".join(d for k, d in png_writer._chunks(written.getvalue()) if k == b"IDAT")
    )
    expected_lines = zlib.decompress(
        b"".join(d for k, d in png_writer._chunks(expected.getvalue()) if k == b"IDAT")
    )
    assert lines == expected_lines


def test_filtering_a_strip_needs_little_more_than_the_strip():
    # Several strips are filtered at once; each must not hold many times its own size.
    rows = np.random.default_rng(2).integers(0, 256, (64, 48_000), dtype=np.uint8)
    tracemalloc.start()
    try:
        png_writer.filter_rows(rows, None, 3)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 4 * rows.nbytes


def test_the_file_is_about_as_small_as_pillows(backend):
    planes = _photo_like(1500, 1100, seed=4)
    picture = Image.fromarray(np.ascontiguousarray(planes.transpose(1, 2, 0)))
    expected = io.BytesIO()
    picture.save(expected, format="PNG")
    written = io.BytesIO()
    png_writer.write_png(
        written, picture.size, lambda top, bottom: planes[:, top:bottom, :].transpose(1, 2, 0)
    )
    # Python's zlib (1.2) packs a little worse than the zlib-ng Pillow writes with.
    assert len(written.getvalue()) <= len(expected.getvalue()) * 1.12


SRGB = ImageCms.ImageCmsProfile(ImageCms.createProfile("sRGB")).tobytes()


def _save(manager, planes, destination, **extra):
    seen = []
    manager.save_from_writer(
        writer_mmap=planes,
        destination_path=str(destination),
        format="png",
        quality=98,
        preserve_metadata=True,
        icc_profile=SRGB,
        safe_exif={},
        scale=4,
        on_picture=lambda picture, icc: seen.append((picture, icc)),
        **extra,
    )
    return seen


def _dir_identity(path: Path) -> dict[str, int]:
    """The folder's identity as the platform's publisher checks it (Windows: volume and index)."""
    if os.name == "posix":
        stat = os.stat(path)
        return {"dev": int(stat.st_dev), "ino": int(stat.st_ino)}
    from localsr.core.output_publish import _open_verified_windows_dir, _win_nt_helpers

    _, kernel32, *_ = _win_nt_helpers()
    handle, identity = _open_verified_windows_dir(path)
    kernel32.CloseHandle(handle)
    return identity


@pytest.mark.parametrize("grayscale", [False, True])
@pytest.mark.parametrize("identities", [False, True])
def test_a_large_png_result_is_the_file_pillow_writes(tmp_path, monkeypatch, grayscale, identities):
    planes = _photo_like(1601, 1203, seed=2)
    extra = {}
    if identities:
        extra["expected_dir_identity"] = _dir_identity(tmp_path)
    manager = ImageManager()
    manager.grayscale = grayscale
    _save(manager, planes, tmp_path / "pillow.png", **dict(extra))
    monkeypatch.setattr(png_writer, "MIN_PIXELS", 0)
    manager = ImageManager()
    manager.grayscale = grayscale
    ((picture, icc),) = _save(manager, planes, tmp_path / "strips.png", **dict(extra))
    assert isinstance(picture, png_writer.PlanesPicture)
    with (
        Image.open(tmp_path / "pillow.png") as pillows,
        Image.open(tmp_path / "strips.png") as ours,
    ):
        assert np.array_equal(np.asarray(ours), np.asarray(pillows))
        assert ours.info == pillows.info
    # The preview made from the planes is the saved file's.
    for maximum in (64, 300, 2048):
        assert picture_preview(picture, tmp_path / "strips.png", maximum, icc) == (
            render_result_preview(
                {"image_path": str(tmp_path / "strips.png"), "max_dimension": maximum}
            )
        )
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pillow.png", "strips.png"]


@pytest.mark.parametrize(
    ("size", "maximum"),
    [
        ((1125, 625), 256),
        ((625, 1125), 256),
        ((520, 520), 256),
        ((320, 30), 256),
    ],
)
def test_the_planes_are_reduced_as_pillow_resizes(size, maximum):
    width, height = size
    planes = _photo_like(width, height, seed=6)
    whole = Image.fromarray(np.ascontiguousarray(planes.transpose(1, 2, 0)))
    target = thumbnail_size(width, height, maximum)
    expected = whole.resize(target, Image.Resampling.LANCZOS, reducing_gap=2.0)
    ours = png_writer.PlanesPicture(planes).reduced(target)
    assert np.array_equal(np.asarray(ours), np.asarray(expected))


def test_only_large_8bit_rgb_pngs_at_full_scale_take_the_strips(tmp_path, monkeypatch):
    monkeypatch.setattr(png_writer, "MIN_PIXELS", 0)
    planes = _photo_like(300, 200)
    alpha = Image.new("L", (75, 50), 128)
    manager = ImageManager()
    manager.alpha_channel = alpha
    ((picture, _),) = _save(manager, planes, tmp_path / "alpha.png")
    assert isinstance(picture, Image.Image)
    ((picture, _),) = _save(ImageManager(), planes, tmp_path / "half.png", output_scale=2)
    assert isinstance(picture, Image.Image)
    ((picture, _),) = _save(ImageManager(), planes, tmp_path / "sized.png", target_pixels=(100, 70))
    assert isinstance(picture, Image.Image)
    ((picture, _),) = _save(ImageManager(), planes, tmp_path / "full.png")
    assert isinstance(picture, png_writer.PlanesPicture)
    monkeypatch.setattr(png_writer, "MIN_PIXELS", 300 * 200 + 1)
    ((picture, _),) = _save(ImageManager(), planes, tmp_path / "small.png")
    assert isinstance(picture, Image.Image)


def test_a_stop_or_a_failure_mid_write_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setattr(png_writer, "MIN_PIXELS", 0)
    planes = _photo_like(400, 1000)
    cancel = threading.Event()
    calls = []

    class Stopping(png_writer.PlanesPicture):
        def rows(self, top, bottom):
            calls.append(top)
            if len(calls) == 3:
                cancel.set()
            return super().rows(top, bottom)

    monkeypatch.setattr(png_writer, "PlanesPicture", Stopping)
    with pytest.raises(InterruptedError):
        _save(ImageManager(), planes, tmp_path / "stopped.png", cancel_event=cancel)
    assert list(tmp_path.iterdir()) == []

    class Failing(png_writer.PlanesPicture):
        def rows(self, top, bottom):
            if top >= 512:
                raise OSError("the drive went away")
            return super().rows(top, bottom)

    monkeypatch.setattr(png_writer, "PlanesPicture", Failing)
    with pytest.raises(OSError, match="went away"):
        _save(ImageManager(), planes, tmp_path / "failed.png")
    assert list(tmp_path.iterdir()) == []


def test_the_packaged_engine_deflates_with_pillows_zlib_ng(tmp_path, monkeypatch):
    """PyInstaller moves Pillow's libraries out of PIL/.dylibs into the engine's own folder
    (_internal/libz.1.3.1.zlib-ng.dylib), beside a plain zlib (libz.1.3.2.dylib)."""
    found = png_writer._pillow_zlib()
    if found is None:
        pytest.skip("no zlib-ng library beside Pillow on this platform")
    library = found._name
    internal = tmp_path / "_internal"
    (internal / "PIL").mkdir(parents=True)
    shutil.copy(library, internal / os.path.basename(library))
    import PIL

    monkeypatch.setattr(PIL, "__file__", str(internal / "PIL" / "__init__.pyc"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(internal), raising=False)
    packaged = png_writer._pillow_zlib()
    assert packaged is not None, "the packaged engine deflates in Python's zlib"
    assert os.path.dirname(packaged._name) == str(internal)
    assert b"zlib-ng" in packaged.zlibVersion()


class _Library:
    """A zlib library with some of its functions replaced."""

    def __init__(self, real, **replaced):
        self._real = real
        self.__dict__.update(replaced)

    def __getattr__(self, name):
        return getattr(self._real, name)


def _strip_bytes(size=20_000):
    return np.random.default_rng(5).integers(0, 256, size, dtype=np.uint8).tobytes()


@pytest.mark.parametrize("failing", ["deflateInit2_", "deflateSetDictionary"])
def test_a_zlib_library_that_will_not_start_leaves_the_save_to_pythons_zlib(monkeypatch, failing):
    real = png_writer._native()
    if real is None:
        pytest.skip("no zlib library beside Pillow on this platform")
    monkeypatch.setattr(png_writer, "_NATIVE", _Library(real, **{failing: lambda *_a: -2}))
    lines, prime = _strip_bytes(), _strip_bytes(png_writer.WINDOW)
    deflated = png_writer._raw_deflate(lines, prime, True, 6)
    assert zlib.decompressobj(-15, zdict=prime).decompress(deflated) == lines
    assert png_writer._NATIVE is None, "later strips use Python's zlib at once"


def test_a_strip_that_does_not_fit_its_buffer_fails_the_save(monkeypatch):
    real = png_writer._native()
    if real is None:
        pytest.skip("no zlib library beside Pillow on this platform")
    # A buffer far below what the strip needs: deflate takes all the input into its window
    # and leaves the rest of its output pending, which a sync flush does not report.
    monkeypatch.setattr(
        png_writer, "_NATIVE", _Library(real, deflateBound=lambda *_a: ctypes.c_ulong(0).value)
    )
    with pytest.raises(OSError, match="PNG encoder"):
        png_writer._raw_deflate(_strip_bytes(1_000), b"", False, 6)


def _deflate_levels(monkeypatch):
    """The levels Python's zlib is asked for while a PNG is written."""
    levels = []
    real = zlib.compressobj

    def spy(level=-1, *args, **kwargs):
        levels.append(level)
        return real(level, *args, **kwargs)

    monkeypatch.setattr(png_writer.zlib, "compressobj", spy)
    return levels


def _decoded(data):
    with Image.open(io.BytesIO(data)) as decoded:
        return np.asarray(decoded.convert("RGB")).transpose(2, 0, 1)


def test_pythons_zlib_writes_the_strips_at_level_4_and_the_pixels_stay(monkeypatch):
    # Linux and Windows without the zlib-ng binding: Pillow links its zlib-ng into its own
    # module, so the strips go to Python's zlib, whose level 6 took 4-5x the time of level 4.
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", None)
    monkeypatch.delenv("LOCALSR_PNG_FAST", raising=False)
    monkeypatch.delenv("LOCALSR_FAST_EXPORT", raising=False)
    levels = _deflate_levels(monkeypatch)
    planes = _photo_like(301, 257)
    picture = png_writer.PlanesPicture(planes)
    written = io.BytesIO()
    png_writer.write_png(written, picture.size, picture.rows, level=6, strip_rows=32, threads=2)
    assert levels and set(levels) == {4}
    assert np.array_equal(_decoded(written.getvalue()), planes)


def test_with_fast_png_off_pythons_zlib_keeps_the_level_it_is_given(monkeypatch):
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", None)
    monkeypatch.setenv("LOCALSR_PNG_FAST", "0")
    levels = _deflate_levels(monkeypatch)
    planes = _photo_like(301, 257)
    picture = png_writer.PlanesPicture(planes)
    written = io.BytesIO()
    png_writer.write_png(written, picture.size, picture.rows, level=6, strip_rows=32, threads=2)
    assert levels and set(levels) == {6}
    assert np.array_equal(_decoded(written.getvalue()), planes)


def test_levels_below_4_reach_pythons_zlib_unchanged(monkeypatch):
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", None)
    monkeypatch.delenv("LOCALSR_PNG_FAST", raising=False)
    levels = _deflate_levels(monkeypatch)
    lines, prime = _strip_bytes(), _strip_bytes(png_writer.WINDOW)
    deflated = png_writer._raw_deflate(lines, prime, True, 2)
    assert levels == [2]
    assert zlib.decompressobj(-15, zdict=prime).decompress(deflated) == lines


def test_zlib_ng_keeps_level_6(monkeypatch):
    real = png_writer._native()
    if real is None:
        pytest.skip("no zlib library beside Pillow on this platform")
    asked = []
    monkeypatch.setattr(
        png_writer,
        "_NATIVE",
        _Library(real, deflateInit2_=lambda *a: asked.append(a[1]) or real.deflateInit2_(*a)),
    )
    lines, prime = _strip_bytes(), _strip_bytes(png_writer.WINDOW)
    deflated = png_writer._raw_deflate(lines, prime, True, 6)
    assert asked == [6]
    assert zlib.decompressobj(-15, zdict=prime).decompress(deflated) == lines


class _RecordingZlib:
    """A zlib module (the binding's API) that records how each strip is deflated."""

    def __init__(self, real):
        self._real = real
        # Taken now, so a spy later put on Python's zlib does not see these strips.
        self._compressobj = real.compressobj
        self.calls = []
        self.flushes = []

    def __getattr__(self, name):
        return getattr(self._real, name)

    def compressobj(self, level=-1, method=8, wbits=15, *args, zdict=None, **kwargs):
        self.calls.append((level, wbits, zdict))
        compressor = (
            self._compressobj(level, method, wbits, *args, zdict=zdict, **kwargs)
            if zdict
            else self._compressobj(level, method, wbits, *args, **kwargs)
        )
        flushes = self.flushes

        class _Compressor:
            def compress(self, data):
                return compressor.compress(data)

            def flush(self, mode):
                flushes.append(mode)
                return compressor.flush(mode)

        return _Compressor()


def _fast_png_defaults(monkeypatch):
    for name in ("LOCALSR_PNG_FAST", "LOCALSR_FAST_EXPORT", "LOCALSR_ZLIB_NG"):
        monkeypatch.delenv(name, raising=False)


def test_the_zlib_ng_binding_deflates_the_strips_at_level_5(monkeypatch):
    # Linux and Windows: no zlib-ng library beside Pillow, so the zlib-ng binding writes the
    # strips at level 5 (lane 453: faster than classic level 4 and 3.5-4.6 % smaller).
    _fast_png_defaults(monkeypatch)
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    recording = _RecordingZlib(zlib)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", recording)
    classic = _deflate_levels(monkeypatch)
    planes = _photo_like(301, 257)
    picture = png_writer.PlanesPicture(planes)
    written = io.BytesIO()
    png_writer.write_png(written, picture.size, picture.rows, level=6, strip_rows=32, threads=2)
    assert classic == [], "Python's zlib deflated a strip"
    strips = -(-257 // 32)
    assert [level for level, _, _ in recording.calls] == [5] * strips
    assert {wbits for _, wbits, _ in recording.calls} == {-15}
    # Every strip after the first is primed with up to 32 KB of the filtered rows before it,
    # and every strip but the last ends on a sync flush so the strips join into one stream.
    primes = sorted(len(zdict or b"") for _, _, zdict in recording.calls)
    assert primes[0] == 0 and 0 < primes[1] and primes[-1] == png_writer.WINDOW
    assert sorted(recording.flushes) == sorted([zlib.Z_SYNC_FLUSH] * (strips - 1) + [zlib.Z_FINISH])
    assert np.array_equal(_decoded(written.getvalue()), planes)


@pytest.mark.parametrize(("png_fast", "asked", "used"), [(None, 2, 2), ("0", 6, 6)])
def test_the_zlib_ng_binding_keeps_levels_below_its_cap_and_with_fast_png_off(
    monkeypatch, png_fast, asked, used
):
    _fast_png_defaults(monkeypatch)
    if png_fast is not None:
        monkeypatch.setenv("LOCALSR_PNG_FAST", png_fast)
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    recording = _RecordingZlib(zlib)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", recording)
    lines, prime = _strip_bytes(), _strip_bytes(png_writer.WINDOW)
    deflated = png_writer._raw_deflate(lines, prime, True, asked)
    assert [level for level, _, _ in recording.calls] == [used]
    assert zlib.decompressobj(-15, zdict=prime).decompress(deflated) == lines


def test_without_the_zlib_ng_binding_the_strips_go_to_pythons_zlib_at_level_4(monkeypatch):
    _fast_png_defaults(monkeypatch)
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", False)
    # An engine without the wheel: the import fails.
    monkeypatch.setitem(sys.modules, "zlib_ng", None)
    assert png_writer._zlib_ng() is None
    levels = _deflate_levels(monkeypatch)
    planes = _photo_like(301, 257)
    picture = png_writer.PlanesPicture(planes)
    written = io.BytesIO()
    png_writer.write_png(written, picture.size, picture.rows, level=6, strip_rows=32, threads=2)
    assert levels and set(levels) == {4}
    assert np.array_equal(_decoded(written.getvalue()), planes)


@pytest.mark.parametrize("switch", ["LOCALSR_ZLIB_NG", "LOCALSR_FAST_EXPORT"])
def test_switching_zlib_ng_off_leaves_the_strips_to_pythons_zlib(monkeypatch, switch):
    _fast_png_defaults(monkeypatch)
    monkeypatch.setenv(switch, "0")
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    recording = _RecordingZlib(zlib)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", recording)
    levels = _deflate_levels(monkeypatch)
    lines, prime = _strip_bytes(), _strip_bytes(png_writer.WINDOW)
    deflated = png_writer._raw_deflate(lines, prime, True, 6)
    assert recording.calls == []
    # LOCALSR_ZLIB_NG=0 alone keeps the fast level cap; LOCALSR_FAST_EXPORT=0 keeps level 6.
    assert levels == [4 if switch == "LOCALSR_ZLIB_NG" else 6]
    assert zlib.decompressobj(-15, zdict=prime).decompress(deflated) == lines


def test_pillows_zlib_ng_library_still_comes_before_the_binding(monkeypatch):
    # macOS: Pillow's own zlib-ng library writes the strips, byte for byte as before.
    real = png_writer._native()
    if real is None:
        pytest.skip("no zlib library beside Pillow on this platform")
    recording = _RecordingZlib(zlib)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", recording)
    lines, prime = _strip_bytes(), _strip_bytes(png_writer.WINDOW)
    deflated = png_writer._raw_deflate(lines, prime, False, 6)
    assert recording.calls == []
    assert zlib.decompressobj(-15, zdict=prime).decompress(deflated) == lines


def test_the_zlib_ng_binding_joins_primed_sync_flushed_strips_into_one_stream(monkeypatch):
    binding = pytest.importorskip("zlib_ng.zlib_ng")
    _fast_png_defaults(monkeypatch)
    monkeypatch.setattr(png_writer, "_NATIVE", None)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", False)
    assert png_writer._zlib_ng() is binding
    data = (_photo_like(700, 300).tobytes() + _strip_bytes(90_000)) * 2
    parts = [data[i : i + 70_000] for i in range(0, len(data), 70_000)]
    joined = b""
    for index, part in enumerate(parts):
        start = index * 70_000
        prime = data[max(0, start - png_writer.WINDOW) : start]
        joined += png_writer._raw_deflate(part, prime, index == len(parts) - 1, 6)
    # Python's own zlib reads the joined stream back, as every PNG decoder must.
    inflater = zlib.decompressobj(-15)
    assert inflater.decompress(joined) == data
    assert inflater.eof
    # And the whole PNG: the pixels are the planes, in a file smaller than the classic level-4
    # fallback writes.
    planes = _photo_like(1500, 1100, seed=4)
    picture = png_writer.PlanesPicture(planes)
    ours = io.BytesIO()
    png_writer.write_png(ours, picture.size, picture.rows, level=6, threads=3)
    assert np.array_equal(_decoded(ours.getvalue()), planes)
    monkeypatch.setattr(png_writer, "_ZLIB_NG", None)
    classic = io.BytesIO()
    png_writer.write_png(classic, picture.size, picture.rows, level=6, threads=3)
    assert len(ours.getvalue()) < len(classic.getvalue())


def test_raw_deflate_and_zlib_compress_delegate_when_input_or_bound_exceeds_uint32(monkeypatch):
    class _OversizedBytes(bytes):
        def __new__(cls, payload: bytes, fake_len: int):
            obj = super().__new__(cls, payload)
            obj._fake_len = fake_len
            return obj

        def __len__(self) -> int:
            return self._fake_len

    class _FakeNativeOverflowBound:
        def zlibVersion(self):
            return b"1.3.1"

        def deflateInit2_(self, *_args):
            return 0

        def deflateSetDictionary(self, *_args):
            return 0

        def deflateBound(self, _stream, _source_len):
            return 0xFFFF_FFDF  # + 64 -> 0x1_0000_001F > 0xFFFF_FFFF

        def deflate(self, *_args):
            raise AssertionError("native deflate must not run with overflowed uint32 avail_out")

        def deflateEnd(self, *_args):
            return 0

    payload = b"LocalSR large strip " * 256
    monkeypatch.setattr(png_writer, "_NATIVE", _FakeNativeOverflowBound())
    monkeypatch.setattr(png_writer, "_DEFLATE_MODULE", None)
    monkeypatch.setattr(png_writer, "_LIBDEFLATE", None)

    raw_out = png_writer._raw_deflate(payload, b"", True, 6)
    assert zlib.decompressobj(-15).decompress(raw_out) == payload

    zlib_out = png_writer.zlib_compress(payload, level=6)
    assert zlib.decompress(zlib_out) == payload

    py_calls: list[str] = []
    monkeypatch.setattr(
        png_writer,
        "_python_deflate",
        lambda _lines, _prime, _last, _level: py_calls.append("raw") or b"delegated-raw",
    )
    monkeypatch.setattr(
        png_writer,
        "_zlib_ng_or_zlib",
        lambda _data, _level: py_calls.append("zlib") or b"delegated-zlib",
    )
    huge = _OversizedBytes(b"x", 0x1_0000_0000)
    assert png_writer._raw_deflate(huge, b"", True, 6) == b"delegated-raw"
    assert png_writer.zlib_compress(huge, level=6) == b"delegated-zlib"
    assert py_calls == ["raw", "zlib"]


def test_zlib_compress_memory_error_does_not_permanently_disable_deflate_module(monkeypatch):
    calls = 0

    class _TransientOomDeflate:
        @staticmethod
        def zlib_compress(data: bytes, level: int) -> bytes:
            nonlocal calls
            calls += 1
            if calls == 1:
                raise MemoryError("transient strip allocation spike")
            return zlib.compress(data, level)

    fake_mod = _TransientOomDeflate()
    monkeypatch.delenv("LOCALSR_LIBDEFLATE", raising=False)
    monkeypatch.delenv("LOCALSR_FAST_EXPORT", raising=False)
    monkeypatch.setattr(png_writer, "_DEFLATE_MODULE", fake_mod)
    monkeypatch.setattr(png_writer, "_LIBDEFLATE", None)

    payload = b"LocalSR strip " * 512
    with pytest.raises(MemoryError):
        png_writer.zlib_compress(payload, level=3)
    assert png_writer._DEFLATE_MODULE is fake_mod

    recovered = png_writer.zlib_compress(payload, level=3)
    assert zlib.decompress(recovered) == payload
    assert calls == 2
