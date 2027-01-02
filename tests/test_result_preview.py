import base64
import io
import json
import os
import queue
import sys
import threading

import numpy as np
import pytest
from PIL import Image

from localsr.protocol.messages import JobRequest, PreviewFailed, PreviewReady
from localsr.worker.result_preview import ResultPreviewService, render_result_preview


def test_preview_preserves_oriented_dimensions_with_bounded_pixels(tmp_path):
    image = Image.new("RGBA", (257, 129), (180, 40, 20, 100))
    exif = image.getexif()
    exif[274] = 6
    path = tmp_path / "oriented.png"
    image.save(path, exif=exif)
    result = render_result_preview({"image_path": str(path), "max_dimension": 96})
    assert isinstance(result, PreviewReady)
    assert (result.width, result.height) == (129, 257)
    with Image.open(io.BytesIO(base64.b64decode(result.jpeg_base64))) as preview:
        assert preview.size == (48, 96)
        # The alpha of 100 is kept, so the preview is a PNG.
        assert preview.mode == "RGBA"


def test_latest_selection_has_priority_over_bounded_automatic_previews(monkeypatch):
    import localsr.worker.result_preview as module

    entered, release = threading.Event(), threading.Event()
    emitted = queue.Queue()

    def render(data):
        if data["image_path"] == "busy":
            entered.set()
            assert release.wait(5)
        return data["image_path"]

    monkeypatch.setattr(module, "render_result_preview", render)
    service = ResultPreviewService(emitted.put)
    try:
        service.submit({"image_path": "busy"})
        assert entered.wait(5)
        service.submit({"image_path": "old selection", "comparison": True})
        service.submit({"image_path": "current selection", "comparison": True})
        for index in range(100):
            service.submit({"image_path": f"automatic {index}"})
        assert len(service.pending) == 2
        release.set()
        assert [emitted.get(timeout=5) for _ in range(3)] == [
            "busy",
            "current selection",
            "automatic 99",
        ]
    finally:
        release.set()
        service.close()
    assert not service.thread.is_alive()


def test_result_preview_and_cancellation_arrive_while_inference_is_blocked(tmp_path, monkeypatch):
    import localsr.worker.server as module

    requests, emitted = queue.Queue(), queue.Queue()
    entered, release = threading.Event(), threading.Event()

    def incoming():
        while (message := requests.get()) is not None:
            yield json.dumps(message) + "\n"

    monkeypatch.setattr(module.sys, "stdin", incoming())
    monkeypatch.setattr(module, "send_message", lambda msg: emitted.put(json.loads(msg.to_json())))
    server = module.WorkerServer()

    def blocked_job(*_):
        entered.set()
        assert release.wait(10)

    monkeypatch.setattr(server, "_run_job", blocked_job)
    worker = threading.Thread(target=server.run)
    path = tmp_path / "completed.png"
    Image.new("RGB", (200, 100), "red").save(path)
    worker.start()
    try:
        job = JobRequest(
            job_id="slow-model",
            image_path=str(path),
            model_path="model.pth",
            output_path=str(tmp_path / "out.png"),
            output_format="png",
            device="cpu",
            tile_size=64,
            halo=8,
            precision="fp32",
            jpeg_quality=90,
            preserve_metadata=True,
            safe_memory=True,
        )
        requests.put(json.loads(job.to_json()))
        assert entered.wait(5)
        requests.put(
            {
                "type": "preview_request",
                "data": {
                    "image_path": str(path),
                    "comparison": True,
                    "max_dimension": 96,
                },
            }
        )
        while (message := emitted.get(timeout=5))["type"] != "preview_ready":
            pass
        assert message["data"]["image_path"] == str(path)
        assert server.active_job_id == "slow-model"
        assert not release.is_set()
        requests.put({"type": "cancel_request", "data": {"job_id": "slow-model"}})
        assert server.cancel_event.wait(5)
    finally:
        release.set()
        requests.put({"type": "shutdown_request", "data": {}})
        requests.put(None)
        worker.join(timeout=5)
        server.result_previews.close()
    assert not worker.is_alive()


def test_preview_failure_keeps_the_original_path(tmp_path):
    result = render_result_preview({"image_path": str(tmp_path / "missing.png")})
    assert result.image_path.endswith("missing.png")
    assert result.error_message


@pytest.mark.parametrize("extension", ["png", "jpg", "tiff", "webp"])
def test_large_export_previews_in_a_child_without_changing_input_limits(
    tmp_path, monkeypatch, extension
):
    path = tmp_path / f"finished.{extension}"
    Image.new("RGB", (320, 160), (180, 40, 20)).save(path)
    original = path.read_bytes()
    # Reproduce the same rejection as a 24 MP photo enlarged 4×, without a
    # several-hundred-megapixel allocation in the routine test suite.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10000)
    with pytest.raises(Image.DecompressionBombError):
        Image.open(path)
    result = render_result_preview({"image_path": str(path), "max_dimension": 96})
    assert isinstance(result, PreviewReady)
    assert (result.width, result.height) == (320, 160)
    assert Image.MAX_IMAGE_PIXELS == 10000
    with pytest.raises(Image.DecompressionBombError):
        Image.open(path)
    with Image.open(io.BytesIO(base64.b64decode(result.jpeg_base64))) as preview:
        assert preview.size == (96, 48)
    assert path.read_bytes() == original


def test_large_preview_decoder_failure_is_nonfatal(tmp_path, monkeypatch):
    import subprocess

    path = tmp_path / "finished.png"
    Image.new("RGB", (320, 160)).save(path)
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10000)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], 180)

    monkeypatch.setattr(subprocess, "run", timeout)
    result = render_result_preview({"image_path": str(path)})
    assert isinstance(result, PreviewFailed)
    assert result.image_path == str(path)
    assert Image.MAX_IMAGE_PIXELS == 10000


def test_revisiting_result_reuses_preview_until_file_changes(tmp_path, monkeypatch):
    import localsr.worker.result_preview as module

    path = tmp_path / "finished.png"
    Image.new("RGB", (320, 160), "red").save(path)
    emitted = queue.Queue()
    calls = []
    real_render = module.render_result_preview

    def render(data):
        calls.append(data)
        return real_render(data)

    monkeypatch.setattr(module, "render_result_preview", render)
    service = ResultPreviewService(emitted.put)
    request = {"image_path": str(path), "max_dimension": 96}
    try:
        service.submit(request)
        first = emitted.get(timeout=5)
        service.submit({**request, "comparison": True})
        assert emitted.get(timeout=5) == first
        assert len(calls) == 1
        Image.new("RGB", (320, 160), "blue").save(path)
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))
        service.submit(request)
        assert emitted.get(timeout=5).jpeg_base64 != first.jpeg_base64
        assert len(calls) == 2
    finally:
        service.close()


def test_pair_slots_coalesce_by_generation_without_displacing_either_side(monkeypatch):
    import localsr.worker.result_preview as module

    entered, release = threading.Event(), threading.Event()
    emitted = queue.Queue()

    def render(data):
        if data["image_path"] == "busy":
            entered.set()
            assert release.wait(5)
        return PreviewFailed(image_path=data["image_path"], error_message="missing")

    monkeypatch.setattr(module, "render_result_preview", render)
    service = ResultPreviewService(emitted.put)
    try:
        service.submit({"image_path": "busy"})
        assert entered.wait(5)
        for generation in range(1, 101):
            for slot in ("showing", "against"):
                service.submit(
                    {
                        "image_path": f"{slot}-{generation}",
                        "comparison": True,
                        "slot": slot,
                        "generation": generation,
                        "target_id": slot,
                    }
                )
        service.submit({"image_path": "automatic"})
        assert len(service.pending) == 3
        release.set()
        results = [emitted.get(timeout=5) for _ in range(4)]
        pair = {result.slot: result for result in results if result.slot}
        assert set(pair) == {"showing", "against"}
        for slot, result in pair.items():
            assert result.image_path == f"{slot}-100"
            assert result.generation == 100
            assert result.target_id == slot
    finally:
        release.set()
        service.close()


def test_two_cached_previews_echo_current_identity_and_decoded_dimensions(tmp_path, monkeypatch):
    import localsr.worker.result_preview as module

    emitted, calls = queue.Queue(), []
    real_render = module.render_result_preview

    def render(data):
        calls.append(data)
        return real_render(data)

    monkeypatch.setattr(module, "render_result_preview", render)
    service = ResultPreviewService(emitted.put)
    try:
        for generation in (1, 2):
            for index, slot in enumerate(("showing", "against")):
                path = tmp_path / f"{index}.png"
                if generation == 1:
                    Image.new("RGB", (320, 160), "red").save(path)
                service.submit(
                    {
                        "image_path": str(path),
                        "max_dimension": 96,
                        "comparison": True,
                        "slot": slot,
                        "generation": generation,
                        "target_id": f"job-{index}",
                    }
                )
                result = emitted.get(timeout=5)
                assert result.slot == slot
                assert result.generation == generation
                assert result.target_id == f"job-{index}"
                assert (result.preview_width, result.preview_height) == (96, 48)
        assert len(calls) == 2
        assert len(service.cache) <= 3
    finally:
        service.close()


def test_a_newer_pair_drops_older_pending_sides_and_late_older_requests(monkeypatch):
    import localsr.worker.result_preview as module

    entered, release = threading.Event(), threading.Event()
    calls, emitted = [], queue.Queue()

    def render(data):
        calls.append(data["image_path"])
        if data["image_path"] == "busy":
            entered.set()
            assert release.wait(5)
        return PreviewFailed(image_path=data["image_path"], error_message="missing")

    monkeypatch.setattr(module, "render_result_preview", render)
    service = ResultPreviewService(emitted.put)
    pair = {"comparison": True, "target_id": "job"}
    try:
        service.submit({"image_path": "busy"})
        assert entered.wait(5)
        service.submit({**pair, "image_path": "old showing", "slot": "showing", "generation": 1})
        service.submit({**pair, "image_path": "old against", "slot": "against", "generation": 1})
        # Generation 2 needs only its showing side decoded.
        service.submit({**pair, "image_path": "new showing", "slot": "showing", "generation": 2})
        service.submit({**pair, "image_path": "late", "slot": "against", "generation": 1})
        assert set(service.pending) == {"showing"}
        release.set()
        emitted.get(timeout=5)
        answer = emitted.get(timeout=5)
        assert (answer.image_path, answer.slot, answer.generation) == ("new showing", "showing", 2)
        assert calls == ["busy", "new showing"]
    finally:
        release.set()
        service.close()


def test_a_legacy_selection_keeps_its_own_slot_and_answers_without_identity(monkeypatch):
    import localsr.worker.result_preview as module

    emitted = queue.Queue()
    monkeypatch.setattr(
        module,
        "render_result_preview",
        lambda data: PreviewFailed(image_path=data["image_path"], error_message="missing"),
    )
    service = ResultPreviewService(emitted.put)
    try:
        service.submit({"image_path": "chosen", "comparison": True})
        answer = emitted.get(timeout=5)
        assert (answer.slot, answer.generation, answer.target_id) == ("", 0, "")
    finally:
        service.close()


def test_large_result_child_and_its_timeout_answer_with_the_request_identity(tmp_path, monkeypatch):
    import subprocess

    path = tmp_path / "finished.png"
    Image.new("RGB", (320, 160), (180, 40, 20)).save(path)
    # Larger than the decoder's input limit, as a 4x export of a camera photo is.
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 10000)
    emitted = queue.Queue()
    service = ResultPreviewService(emitted.put)
    request = {
        "image_path": str(path),
        "max_dimension": 96,
        "comparison": True,
        "slot": "against",
        "generation": 7,
        "target_id": "job-large",
    }
    try:
        service.submit(request)
        ready = emitted.get(timeout=60)
        assert isinstance(ready, PreviewReady)
        assert (ready.slot, ready.generation, ready.target_id) == ("against", 7, "job-large")
        assert (ready.width, ready.height, ready.preview_width, ready.preview_height) == (
            320,
            160,
            96,
            48,
        )
        Image.new("RGB", (320, 160), "blue").save(path)
        stat = path.stat()
        os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000_000))

        def timeout(*args, **kwargs):
            raise subprocess.TimeoutExpired(args[0], 180)

        monkeypatch.setattr(subprocess, "run", timeout)
        service.submit({**request, "generation": 8, "slot": "showing"})
        failed = emitted.get(timeout=5)
        assert isinstance(failed, PreviewFailed)
        assert (failed.slot, failed.generation, failed.target_id) == ("showing", 8, "job-large")
    finally:
        service.close()


def test_four_compare_slots_coalesce_and_keep_request_identity(monkeypatch):
    import localsr.worker.result_preview as module

    entered, release = threading.Event(), threading.Event()
    emitted = queue.Queue()

    def render(data):
        if data["image_path"] == "busy":
            entered.set()
            assert release.wait(5)
        return PreviewFailed(image_path=data["image_path"], error_message="missing")

    monkeypatch.setattr(module, "render_result_preview", render)
    service = ResultPreviewService(emitted.put)
    try:
        service.submit({"image_path": "busy"})
        assert entered.wait(5)
        for slot in ("slot1", "slot2", "slot3", "slot4"):
            service.submit(
                {
                    "image_path": slot,
                    "comparison": True,
                    "slot": slot,
                    "generation": 3,
                    "target_id": slot,
                }
            )
        assert len(service.pending) == 4
        release.set()
        emitted.get(timeout=5)
        answers = [emitted.get(timeout=5) for _ in range(4)]
        assert {answer.slot for answer in answers} == {"slot1", "slot2", "slot3", "slot4"}
        assert all(answer.generation == 3 and answer.target_id == answer.slot for answer in answers)
    finally:
        release.set()
        service.close()


def test_preview_cache_is_bounded_by_bytes(tmp_path, monkeypatch):
    import localsr.worker.result_preview as module

    monkeypatch.setattr(module, "_CACHE_BYTES", 100)
    emitted = queue.Queue()
    service = ResultPreviewService(emitted.put)
    try:
        path = tmp_path / "image.png"
        Image.new("RGB", (200, 100), "red").save(path)
        service.submit({"image_path": str(path), "max_dimension": 96})
        assert isinstance(emitted.get(timeout=5), PreviewReady)
        assert sum(len(item.jpeg_base64) for item in service.cache.values()) <= 100
    finally:
        service.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="HEIC is decoded by macOS")
def test_a_heic_export_previews(tmp_path):
    from localsr.core.image_io import ImageManager

    path = tmp_path / "finished.heic"
    ImageManager().save_from_writer(
        np.full((3, 80, 120), 128, dtype=np.uint8), str(path), "heic", 90, True, None, {}, 1
    )
    result = render_result_preview({"image_path": str(path), "max_dimension": 64})
    assert isinstance(result, PreviewReady)
    assert (result.width, result.height) == (120, 80)


def _decoded(encoded):
    data = base64.b64decode(encoded)
    return data, Image.open(io.BytesIO(data))


def test_result_preview_with_transparency_is_a_png_that_keeps_the_alpha(tmp_path):
    pixels = np.zeros((40, 60, 4), dtype=np.uint8)
    pixels[..., :3] = (200, 30, 30)
    pixels[:, 30:, 3] = 255
    path = tmp_path / "cutout.png"
    Image.fromarray(pixels, "RGBA").save(path)
    result = render_result_preview({"image_path": str(path), "max_dimension": 60})
    data, preview = _decoded(result.jpeg_base64)
    assert data.startswith(b"\x89PNG")
    assert preview.mode == "RGBA"
    alpha = np.asarray(preview)[..., 3]
    assert alpha[:, :20].max() == 0
    assert alpha[:, 40:].min() == 255


def test_result_preview_of_a_palette_png_with_transparency_keeps_it(tmp_path):
    index = np.zeros((32, 32), dtype=np.uint8)
    index[:, 16:] = 1
    for name, save_kwargs, rawmode, palette in (
        ("palette_idx.png", {"transparency": 0}, "RGB", [0, 0, 0, 255, 0, 0] + [0] * 756),
        ("palette_rgba.png", {}, "RGBA", [0, 0, 0, 0, 255, 0, 0, 255, 0, 255, 0, 128]),
    ):
        image = Image.fromarray(index, "P")
        image.putpalette(palette, rawmode=rawmode)
        path = tmp_path / name
        image.save(path, **save_kwargs)
        result = render_result_preview({"image_path": str(path), "max_dimension": 64})
        data, preview = _decoded(result.jpeg_base64)
        assert data.startswith(b"\x89PNG"), name
        alpha = np.asarray(preview.convert("RGBA"))[..., 3]
        assert alpha[:, :8].max() == 0 and alpha[:, 24:].min() == 255, name


def test_result_preview_without_transparency_stays_a_small_jpeg(tmp_path):
    for mode, name in (("RGB", "plain.png"), ("RGBA", "opaque.png")):
        path = tmp_path / name
        Image.new(mode, (50, 30), (10, 120, 200, 255)[: len(mode)]).save(path)
        result = render_result_preview({"image_path": str(path), "max_dimension": 64})
        data, preview = _decoded(result.jpeg_base64)
        assert data.startswith(b"\xff\xd8"), name
        assert preview.mode == "RGB"


def test_result_preview_of_rotated_tiff_reports_oriented_dimensions(tmp_path):
    import tifffile

    raw = np.full((60, 40, 3), (200, 40, 40), dtype=np.uint8)
    path = tmp_path / "rotated.tif"
    tifffile.imwrite(path, raw, photometric="rgb", extratags=[(274, "H", 1, 6, False)])
    result = render_result_preview({"image_path": str(path), "max_dimension": 256})
    assert isinstance(result, PreviewReady)
    assert (result.width, result.height) == (60, 40)
    assert (result.preview_width, result.preview_height) == (60, 40)


@pytest.mark.parametrize("extension", ["png", "tiff"])
def test_wide_greyscale_preview_and_compare_match_the_source_levels(tmp_path, extension):
    from localsr.worker.compare_regions import RegionCache

    path = tmp_path / f"wide-grey.{extension}"
    source = np.full((16, 32), 48000, dtype=np.uint16)
    Image.fromarray(source).save(path)
    result = render_result_preview({"image_path": str(path), "max_dimension": 64})
    assert isinstance(result, PreviewReady)
    _, preview = _decoded(result.jpeg_base64)
    region = RegionCache().render(
        {
            "image_path": str(path),
            "x": 0,
            "y": 0,
            "width": 32,
            "height": 16,
            "target_width": 32,
            "target_height": 16,
        }
    )
    with Image.open(io.BytesIO(base64.b64decode(region.png_base64))) as crop:
        for image in (preview, crop):
            assert abs(float(np.asarray(image.convert("RGB")).mean()) - 187) < 3


@pytest.mark.parametrize("extension", ["png", "tiff"])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_wide_greyscale_orientation_agrees_in_preview_and_crop(tmp_path, extension, orientation):
    import tifffile

    from localsr.core.image_io import ImageManager, load_preview
    from localsr.core.image_io_16bit import apply_exif_orientation
    from localsr.worker.compare_regions import RegionCache

    pixels = np.empty((24, 40), dtype=np.uint16)
    pixels[:12, :20], pixels[:12, 20:] = 8000, 20000
    pixels[12:, :20], pixels[12:, 20:] = 40000, 60000
    expected = np.rint(apply_exif_orientation(pixels, orientation).astype(float) / 257)
    path = tmp_path / f"wide.{extension}"
    if extension == "tiff":
        tifffile.imwrite(path, pixels, extratags=[(274, "H", 1, orientation, False)])
    else:
        image = Image.fromarray(pixels)
        exif = image.getexif()
        exif[274] = orientation
        image.save(path, exif=exif)
    result = render_result_preview({"image_path": str(path), "max_dimension": 64})
    assert isinstance(result, PreviewReady)
    _, preview = _decoded(result.jpeg_base64)
    loaded = ImageManager().load(str(path))["tensor"].permute(1, 2, 0).numpy() * 255
    original_preview, _, _ = load_preview(str(path), 64)
    for actual in (loaded, original_preview):
        assert actual.shape[:2] == expected.shape
        assert np.abs(actual[..., 0].astype(float) - expected).mean() < 3
    crop = RegionCache().render(
        {
            "image_path": str(path),
            "x": 0,
            "y": 0,
            "width": expected.shape[1],
            "height": expected.shape[0],
            "target_width": expected.shape[1],
            "target_height": expected.shape[0],
        }
    )
    with Image.open(io.BytesIO(base64.b64decode(crop.png_base64))) as region:
        for actual in (preview, region):
            values = np.asarray(actual.convert("L"))
            assert values.shape == expected.shape
            assert np.abs(values.astype(float) - expected).mean() < 3


@pytest.mark.parametrize("orientation", range(1, 9))
def test_float_greyscale_tiff_orientation_and_levels(tmp_path, orientation):
    import tifffile

    from localsr.core.image_io import ImageManager, load_preview
    from localsr.core.image_io_16bit import apply_exif_orientation
    from localsr.worker.compare_regions import RegionCache

    pixels = np.empty((24, 40), dtype=np.float32)
    pixels[:12, :20], pixels[:12, 20:] = 0.1, 0.3
    pixels[12:, :20], pixels[12:, 20:] = 0.6, 0.9
    expected = apply_exif_orientation(pixels, orientation) * 255
    path = tmp_path / "float.tiff"
    tifffile.imwrite(path, pixels, extratags=[(274, "H", 1, orientation, False)])
    loaded = ImageManager().load(str(path))["tensor"].permute(1, 2, 0).numpy() * 255
    preview, _, _ = load_preview(str(path), 64)
    result = render_result_preview({"image_path": str(path), "max_dimension": 64})
    assert isinstance(result, PreviewReady)
    _, result_image = _decoded(result.jpeg_base64)
    crop = RegionCache().render(
        {
            "image_path": str(path),
            "x": 0,
            "y": 0,
            "width": expected.shape[1],
            "height": expected.shape[0],
            "target_width": expected.shape[1],
            "target_height": expected.shape[0],
        }
    )
    with Image.open(io.BytesIO(base64.b64decode(crop.png_base64))) as region:
        for actual in (
            loaded[..., 0],
            preview[..., 0],
            np.asarray(result_image.convert("L")),
            np.asarray(region.convert("L")),
        ):
            assert actual.shape == expected.shape
            assert np.abs(actual.astype(float) - expected).mean() < 3


@pytest.mark.parametrize("extension", ["png", "jpg", "webp", "tiff"])
@pytest.mark.parametrize("orientation", range(1, 9))
def test_all_orientations_match_loader_preview_and_compare_pixels(tmp_path, extension, orientation):
    import tifffile

    from localsr.core.image_io import ImageManager, load_preview
    from localsr.core.image_io_16bit import apply_exif_orientation
    from localsr.worker.compare_regions import RegionCache

    raw = np.empty((48, 80, 3), dtype=np.uint8)
    raw[:24, :40] = (230, 20, 20)
    raw[:24, 40:] = (20, 220, 30)
    raw[24:, :40] = (30, 40, 220)
    raw[24:, 40:] = (230, 210, 20)
    expected = apply_exif_orientation(raw, orientation)
    path = tmp_path / f"orientation-{orientation}.{extension}"
    if extension == "tiff":
        tifffile.imwrite(
            path, raw, photometric="rgb", extratags=[(274, "H", 1, orientation, False)]
        )
    else:
        image = Image.fromarray(raw)
        exif = image.getexif()
        exif[274] = orientation
        options = {"exif": exif}
        if extension == "webp":
            options["lossless"] = True
        if extension == "jpg":
            options.update(quality=100, subsampling=0)
        image.save(path, **options)

    pixels = ImageManager().load(str(path))["tensor"].permute(1, 2, 0).numpy() * 255
    preview_pixels, width, height = load_preview(str(path), 256)
    result = render_result_preview({"image_path": str(path), "max_dimension": 256})
    assert isinstance(result, PreviewReady)
    _, preview = _decoded(result.jpeg_base64)
    assert (width, height) == (result.width, result.height) == expected.shape[1::-1]
    for actual in (pixels, preview_pixels, np.asarray(preview)):
        assert actual.shape == expected.shape
        assert np.abs(actual.astype(float) - expected).mean() < 4

    crop = RegionCache().render(
        {
            "image_path": str(path),
            "x": 0,
            "y": 0,
            "width": 8,
            "height": 8,
            "target_width": 8,
            "target_height": 8,
        }
    )
    with Image.open(io.BytesIO(base64.b64decode(crop.png_base64))) as image:
        assert np.abs(np.asarray(image).astype(float) - expected[:8, :8]).mean() < 4


def test_result_preview_converts_cmyk_with_icc_profile(tmp_path):
    from pathlib import Path

    from PIL import ImageCms

    cmyk_icc_path = Path("/System/Library/ColorSync/Profiles/Generic CMYK Profile.icc")
    if not cmyk_icc_path.is_file():
        pytest.skip("Generic CMYK Profile.icc not available")
    cmyk_bytes = cmyk_icc_path.read_bytes()
    srgb_prof = ImageCms.createProfile("sRGB")
    cmyk_prof = ImageCms.ImageCmsProfile(io.BytesIO(cmyk_bytes))
    # Build a rich CMYK colour whose ICC conversion differs strongly from naive Pillow RGB conversion.
    cmyk_arr = np.full((32, 32, 4), (200, 180, 20, 40), dtype=np.uint8)
    cmyk_img = Image.fromarray(cmyk_arr, "CMYK")
    expected = np.asarray(
        ImageCms.profileToProfile(cmyk_img, cmyk_prof, srgb_prof, outputMode="RGB"),
        dtype=np.float32,
    )
    path = tmp_path / "cmyk_icc.jpg"
    cmyk_img.save(path, format="JPEG", quality=98, icc_profile=cmyk_bytes)

    result = render_result_preview({"image_path": str(path), "max_dimension": 64})
    assert isinstance(result, PreviewReady)
    _, preview = _decoded(result.jpeg_base64)
    got = np.asarray(preview.convert("RGB"), dtype=np.float32)
    assert np.abs(got - expected).mean() < 6.0
