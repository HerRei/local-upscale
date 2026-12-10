"""Target size: a photo's output asked for in pixels or as a print size, with its PPI in the file.

The resolution of a box is asserted against tests/fixtures/target-size-cases.json, which the
desktop host (Rust) and the window (TypeScript) assert too. The job tests run a real photo job
through ImageJobRunner with a model that enlarges by pixel repetition, so the sizes and what
the engine does (which scale it runs at, whether a model loads at all) are exact.
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import tifffile
import torch
from PIL import Image

from localsr.core.image_io import ImageManager, source_size
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.pipeline import resolve_image_pipeline
from localsr.core.target_size import (
    MAX_EDGE,
    TargetSize,
    TargetSizeError,
    check_ppi,
    plan_for,
)
from localsr.protocol.messages import JobCompleted, JobFailed
from localsr.worker.image_job import ImageJobRunner
from localsr.worker.request_validation import validate_image_job
from localsr.worker.server import _engine_features

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "target-size-cases.json").read_text(encoding="utf-8")
)["resolve"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_a_box_resolves_to_the_fixture_size(case):
    target = TargetSize.from_request(case["box"])
    if case.get("error"):
        with pytest.raises(TargetSizeError):
            plan_for(target, *case["source"])
        return
    plan = plan_for(target, *case["source"])
    assert [plan.width, plan.height] == case["size"]
    assert ("resample" if plan.resample_only else "model") == case["mode"]
    assert plan.model_scale == case["model_scale"]


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("3000", "must be an object"),
        ({}, "needs a width, a height or both"),
        ({"max_width": None, "max_height": None}, "needs a width, a height or both"),
        ({"max_width": 0}, "from 1 to 65535"),
        ({"max_width": -5}, "from 1 to 65535"),
        ({"max_height": MAX_EDGE + 1}, "from 1 to 65535"),
        ({"max_width": 3000.5}, "from 1 to 65535"),
        ({"max_width": True}, "from 1 to 65535"),
        ({"max_width": 3000, "match_orientation": "yes"}, "true or false"),
        ({"max_width": 3000, "ppi": 300}, "unknown field"),
    ],
)
def test_a_bad_target_is_refused(value, message):
    with pytest.raises(TargetSizeError, match=message):
        TargetSize.from_request(value)


@pytest.mark.parametrize("value", [0, -1, 2401, 300.5, True, "300"])
def test_a_bad_ppi_is_refused(value):
    with pytest.raises(TargetSizeError):
        check_ppi(value)


def test_a_ppi_in_range_passes_and_none_means_none():
    assert check_ppi(None) is None
    assert check_ppi(1) == 1
    assert check_ppi(300) == 300
    assert check_ppi(2400) == 2400


def test_the_engine_lists_the_feature_the_host_checks():
    assert "image_target_size" in _engine_features([])


def test_the_schema_knows_the_two_fields():
    validate_image_job(
        _job("/in/a.png", "/out/a.png", target_size={"max_width": 10}, output_ppi=300)
    )


def test_both_a_target_and_a_scale_are_refused_by_the_runner(tmp_path):
    source = _photo(tmp_path / "a.png", 20, 10)
    emitted = _run(tmp_path, source, "png", target_size={"max_width": 40}, output_scale=2)
    failed = [m for m in emitted if isinstance(m, JobFailed)]
    assert failed and "not both" in failed[0].error_message


def test_a_ppi_without_a_target_is_refused_by_the_runner(tmp_path):
    source = _photo(tmp_path / "a.png", 20, 10)
    emitted = _run(tmp_path, source, "png", output_scale=1, output_ppi=300)
    failed = [m for m in emitted if isinstance(m, JobFailed)]
    assert failed and "needs a target size" in failed[0].error_message


# --- the photo job -------------------------------------------------------------------------


class _Repeat(torch.nn.Module):
    """A model that enlarges by pixel repetition, so what the engine does after it shows."""

    def __init__(self, scale: int):
        super().__init__()
        self.scale = scale

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")


def _photo(path: Path, width: int, height: int, *, orientation: int | None = None) -> Path:
    rng = np.random.default_rng(7)
    array = rng.integers(0, 256, (height, width, 3), dtype=np.uint8)
    image = Image.fromarray(array)
    if orientation:
        exif = Image.Exif()
        exif[274] = orientation
        image.save(path, exif=exif)
    else:
        image.save(path)
    return path


def _job(image_path, output_path, **extra):
    data = {
        "job_id": "t",
        "image_path": str(image_path),
        "model_path": "model.pth",
        "output_path": str(output_path),
        "output_format": "png",
        "device": "cpu",
        "tile_size": 64,
        "halo": 8,
        "precision": "fp32",
        "jpeg_quality": 90,
        "preserve_metadata": False,
        "safe_memory": False,
        "preview_enabled": False,
    }
    data.update(extra)
    return data


def _run(tmp_path, source, fmt, *, native=4, loaded=None, name="out", **extra):
    info = NormalizedModelInfo("Repeat", native, 3, 3, True, False, 1, 1, "model.pth", [])

    def load(_path, _device, _precision):
        if loaded is not None:
            loaded.append(native)
        return _Repeat(native).eval(), info

    adapter = SimpleNamespace(
        inspect=lambda _path: info,
        load=load,
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
        allow_unverified_checkpoints=True,
        approved_checkpoint=None,
    )
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    emitted: list = []
    runner = ImageJobRunner(
        engine=InferenceEngine(adapter),
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _packet: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False
        ),
    )
    out = tmp_path / f"{name}.{fmt}"
    data = _job(
        source, out, scratch_directory=str(scratch), output_temporary_directory=str(scratch)
    )
    data["output_format"] = {"jpeg": "jpg", "tiff": "tif"}.get(fmt, fmt)
    data.update(extra)
    try:
        validate_image_job(data)
        runner.run("t", data)
    except Exception as error:  # noqa: BLE001
        emitted.append(JobFailed(job_id="t", error_message=str(error)))
    return emitted


def _output_size(tmp_path, fmt, name="out"):
    with Image.open(tmp_path / f"{name}.{fmt}") as image:
        return image.size


@pytest.mark.parametrize(
    ("native", "source", "box", "size", "ran"),
    [
        # Down from the model's own scale: x4 asked for 3x.
        (4, (30, 20), {"max_width": 90, "max_height": 90}, (90, 60), True),
        # Up past it: x2 asked for 3x, so the model's picture is enlarged by resampling.
        (2, (30, 20), {"max_width": 90, "max_height": 90}, (90, 60), True),
        # Not a multiple of the model's scale at all.
        (4, (30, 20), {"max_width": 77, "max_height": None}, (77, 51), True),
        # No larger than the photo: no model loads.
        (4, (30, 20), {"max_width": 25, "max_height": 25}, (25, 17), False),
        # Exactly the photo's size: nothing to do.
        (4, (30, 20), {"max_width": 30, "max_height": 30}, (30, 20), False),
        # A print box turns to the photo.
        (
            4,
            (30, 20),
            {"max_width": 40, "max_height": 90, "match_orientation": True},
            (60, 40),
            True,
        ),
    ],
)
def test_a_photo_job_ends_on_exactly_the_target_size(tmp_path, native, source, box, size, ran):
    path = _photo(tmp_path / "in.png", *source)
    loaded: list = []
    emitted = _run(tmp_path, path, "png", native=native, loaded=loaded, target_size=box)
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    assert _output_size(tmp_path, "png") == size
    assert bool(loaded) is ran


def test_a_portrait_photo_resolves_from_its_oriented_pixels(tmp_path):
    # Stored 30 x 20 and turned by its EXIF orientation: the photo is 20 x 30.
    path = _photo(tmp_path / "in.jpg", 30, 20, orientation=6)
    assert source_size(str(path)) == (20, 30)
    emitted = _run(tmp_path, path, "png", target_size={"max_width": 60, "max_height": 60})
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    assert _output_size(tmp_path, "png") == (40, 60)


def test_a_width_target_keeps_each_photos_aspect(tmp_path):
    for name, (w, h) in {"land": (30, 20), "port": (20, 30)}.items():
        path = _photo(tmp_path / f"{name}.png", w, h)
        _run(tmp_path, path, "png", name=f"made-{name}", target_size={"max_width": 60})
        assert _output_size(tmp_path, "png", f"made-{name}") == (60, round(60 * h / w))


def test_the_job_says_what_scale_it_used(tmp_path):
    path = _photo(tmp_path / "in.png", 30, 20)
    emitted = _run(tmp_path, path, "png", native=4, target_size={"max_width": 90})
    done = [m for m in emitted if isinstance(m, JobCompleted)][0]
    assert "x4" in done.notes.replace("\N{MULTIPLICATION SIGN}", "x")
    assert "90 \N{MULTIPLICATION SIGN} 60" in done.notes
    emitted = _run(tmp_path, path, "png", native=4, name="small", target_size={"max_width": 15})
    done = [m for m in emitted if isinstance(m, JobCompleted)][0]
    assert "no model ran" in done.notes


def test_a_target_larger_than_the_most_is_refused(tmp_path):
    path = _photo(tmp_path / "in.png", 10, 10)
    emitted = _run(tmp_path, path, "png", target_size={"max_width": 200})
    failed = [m for m in emitted if isinstance(m, JobFailed)]
    assert failed and "times" in failed[0].error_message


def test_a_target_downscale_keeps_alpha_and_size(tmp_path):
    path = tmp_path / "in.png"
    rgba = np.random.default_rng(3).integers(0, 256, (20, 30, 4), dtype=np.uint8)
    Image.fromarray(rgba, "RGBA").save(path)
    emitted = _run(tmp_path, path, "png", target_size={"max_width": 15})
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    with Image.open(tmp_path / "out.png") as out:
        assert out.size == (15, 10) and out.mode == "RGBA"


def test_resample_only_drops_a_model_that_has_a_mode_at_the_same_size():
    stages = [
        {
            "kind": "upscale",
            "role": "primary",
            "model_id": "kandinsky_imagesr_2_q8",
            "model_path": "k",
        }
    ]
    kept = resolve_image_pipeline(raw_stages=stages, model_path="k", output_scale=1)
    assert kept.primary is not None
    dropped = resolve_image_pipeline(
        raw_stages=stages, model_path="k", output_scale=1, resample_only=True
    )
    assert dropped.primary is None


# --- the pixel density in the file ---------------------------------------------------------


def _png_chunks(path: Path) -> dict[bytes, bytes]:
    data = path.read_bytes()
    pos, chunks = 8, {}
    while pos < len(data):
        length, tag = struct.unpack(">I4s", data[pos : pos + 8])
        chunks[tag] = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
    return chunks


@pytest.mark.parametrize("preserve", [True, False])
def test_jpeg_png_tiff_and_webp_carry_the_ppi(tmp_path, preserve):
    path = _photo(tmp_path / "in.png", 30, 20)
    for fmt in ("jpeg", "png", "tiff", "webp"):
        emitted = _run(
            tmp_path,
            path,
            fmt,
            native=2,
            preserve_metadata=preserve,
            target_size={"max_width": 60},
            output_ppi=300,
        )
        assert [m for m in emitted if isinstance(m, JobCompleted)], (fmt, emitted)
        with Image.open(tmp_path / f"out.{fmt}") as image:
            exif = image.getexif()
            assert exif[282] == 300 and exif[283] == 300 and exif[296] == 2, fmt
            if fmt in ("jpeg", "tiff"):
                assert tuple(round(v) for v in image.info["dpi"]) == (300, 300), fmt
            if fmt == "png":
                assert tuple(round(v) for v in image.info["dpi"]) == (300, 300)
        if fmt == "png":
            chunk = _png_chunks(tmp_path / "out.png")[b"pHYs"]
            per_metre = round(300 / 0.0254)
            assert struct.unpack(">IIB", chunk) == (per_metre, per_metre, 1)


def test_a_job_without_a_ppi_writes_none(tmp_path):
    path = _photo(tmp_path / "in.png", 30, 20)
    _run(tmp_path, path, "png", target_size={"max_width": 60})
    assert b"pHYs" not in _png_chunks(tmp_path / "out.png")
    _run(tmp_path, path, "jpeg", target_size={"max_width": 60})
    with Image.open(tmp_path / "out.jpeg") as image:
        assert 282 not in image.getexif()


@pytest.mark.parametrize("fmt", ["png", "tiff"])
def test_sixteen_bit_outputs_carry_the_ppi_and_the_exact_size(tmp_path, fmt):
    path = tmp_path / "in.png"
    wide = np.random.default_rng(5).integers(0, 65536, (20, 30, 3), dtype=np.uint16)
    Image.fromarray((wide >> 8).astype(np.uint8)).save(path)
    emitted = _run(
        tmp_path,
        path,
        fmt,
        native=2,
        output_bit_depth=16,
        target_size={"max_width": 50},
        output_ppi=240,
    )
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    out = tmp_path / f"out.{fmt}"
    if fmt == "png":
        chunk = _png_chunks(out)[b"pHYs"]
        per_metre = round(240 / 0.0254)
        assert struct.unpack(">IIB", chunk) == (per_metre, per_metre, 1)
        import cv2

        decoded = cv2.imread(str(out), cv2.IMREAD_UNCHANGED)
        assert decoded.dtype == np.uint16 and decoded.shape[:2] == (33, 50)
    else:
        with tifffile.TiffFile(out) as tiff:
            page = tiff.pages[0]
            assert page.asarray().dtype == np.uint16 and page.shape[:2] == (33, 50)
            x = page.tags["XResolution"].value
            assert x[0] / x[1] == 240
            assert page.tags["ResolutionUnit"].value == 2


def test_the_manager_saves_exact_pixels_without_a_job(tmp_path):
    manager = ImageManager()
    planes = np.random.default_rng(1).integers(0, 256, (3, 40, 60), dtype=np.uint8)
    manager.save_from_writer(
        writer_mmap=planes,
        destination_path=str(tmp_path / "m.png"),
        format="png",
        quality=90,
        preserve_metadata=False,
        icc_profile=None,
        safe_exif={},
        scale=4,
        output_scale=2,  # a target replaces it
        target_pixels=(37, 25),
    )
    with Image.open(tmp_path / "m.png") as image:
        assert image.size == (37, 25)


def test_the_host_never_needs_a_target_to_be_present():
    # The unchanged path: no field, no ppi, no new data.
    from localsr.worker.image_job import resolve_target

    data = {"image_path": "x", "output_scale": 2}
    assert resolve_target(data) is data


@pytest.mark.skipif(sys.platform != "darwin", reason="HEIC output needs macOS")
def test_heic_carries_the_ppi(tmp_path):
    path = _photo(tmp_path / "in.png", 30, 20)
    emitted = _run(tmp_path, path, "heic", native=2, target_size={"max_width": 60}, output_ppi=300)
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    report = subprocess.run(
        ["/usr/bin/sips", "-g", "dpiWidth", "-g", "pixelWidth", str(tmp_path / "out.heic")],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "pixelWidth: 60" in report and "dpiWidth: 300" in report


def test_a_resize_alone_needs_no_model_and_no_stage(tmp_path):
    # The host leaves the model out when every photo of the job is only resized.
    path = _photo(tmp_path / "in.png", 30, 20)
    loaded: list = []
    emitted = _run(
        tmp_path, path, "png", loaded=loaded, model_path="", target_size={"max_width": 15}
    )
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    assert _output_size(tmp_path, "png") == (15, 10)
    assert not loaded


def test_a_model_with_modes_of_its_own_is_asked_for_the_mode_a_target_needs():
    from localsr.worker.image_job import requested_scale, resolve_target

    # A job without a target is asked for its output scale, as before.
    assert requested_scale({"output_scale": 3}) == 3
    assert requested_scale({"output_scale": None}) is None
    base = {"image_path": "unused"}
    for box, source, mode in [
        ({"max_width": 1800}, (1000, 750), 2),
        ({"max_width": 3000}, (1000, 750), 4),
        ({"max_width": 6000}, (1000, 750), 4),
    ]:
        # source_size reads the file; the plan is the same call with the pixels given.
        plan = plan_for(TargetSize.from_request(box), *source)
        data = {
            **base,
            "output_scale": None,
            "target_pixels": [plan.width, plan.height],
            "target_model_scale": plan.model_scale,
        }
        assert requested_scale(data) == mode
    assert callable(resolve_target)


def test_resolve_target_reads_the_photo_and_settles_the_job(tmp_path):
    from localsr.worker.image_job import resolve_target

    path = _photo(tmp_path / "in.png", 30, 20)
    settled = resolve_target(
        {"image_path": str(path), "target_size": {"max_width": 90}, "output_ppi": 300}
    )
    assert settled["target_pixels"] == [90, 60]
    assert settled["target_factor"] == 3.0
    assert settled["target_model_scale"] == 4
    assert settled["output_scale"] is None and settled["resample_only"] is False
    shrunk = resolve_target({"image_path": str(path), "target_size": {"max_width": 15}})
    assert shrunk["target_pixels"] == [15, 10]
    assert shrunk["output_scale"] == 1 and shrunk["resample_only"] is True


def test_a_fix_runs_before_a_resize_that_runs_no_upscaler(tmp_path):
    path = _photo(tmp_path / "in.png", 30, 20)
    loaded: list = []
    fix = {
        "kind": "restore",
        "role": "fix",
        "fix": "noise",
        "model_id": "fix",
        "model_path": "fix.pth",
    }
    emitted = _run(
        tmp_path,
        path,
        "png",
        native=1,
        loaded=loaded,
        model_path="",
        stages=[fix],
        target_size={"max_width": 15},
    )
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    assert _output_size(tmp_path, "png") == (15, 10)
    assert loaded == [1], "the fix model loaded, no upscaler"


# --- the output format's own size limit ----------------------------------------------------


@pytest.mark.parametrize(
    ("fmt", "wide", "edge_limit", "message"),
    [("webp", 1100, 16_383, "WebP"), ("jpg", 4100, 65_500, "JPEG")],
)
def test_a_target_beyond_what_the_format_stores_is_refused_before_any_inference(
    tmp_path, fmt, wide, edge_limit, message
):
    # A photo this wide enlarged by 16 is a legal target for LocalSR (it is under 65535 px and
    # 16 times), but the format cannot store it: Pillow fails after the whole model run.
    path = _photo(tmp_path / "in.png", wide, 2)
    target = edge_limit + 10
    loaded: list = []
    emitted = _run(
        tmp_path, path, fmt, loaded=loaded, target_size={"max_width": target, "max_height": None}
    )
    failed = [m for m in emitted if isinstance(m, JobFailed)]
    assert failed, emitted
    assert message in failed[0].error_message and str(edge_limit) in failed[0].error_message
    assert not loaded, "no model may load for a size the format cannot hold"
    assert not (tmp_path / f"out.{fmt}").exists()


def test_the_same_size_is_fine_in_a_format_that_stores_it(tmp_path):
    from localsr.worker.image_job import resolve_target

    path = _photo(tmp_path / "in.png", 1100, 2)
    target = {"max_width": 16_393, "max_height": None}
    for fmt in ("png", "tif", "heic"):
        settled = resolve_target(
            {"image_path": str(path), "target_size": target, "output_format": fmt}
        )
        assert settled["target_pixels"][0] == 16_393
    # The limit itself is allowed.
    ok = resolve_target(
        {"image_path": str(path), "target_size": {"max_width": 16_383}, "output_format": "webp"}
    )
    assert ok["target_pixels"][0] == 16_383


def test_a_scale_beyond_what_the_format_stores_is_refused_before_inference(tmp_path):
    from localsr.core.disk_space import require_image_room

    data = {
        "output_format": "webp",
        "output_scale": 4,
        "output_path": str(tmp_path / "a.webp"),
        "scratch_directory": str(tmp_path),
    }
    require_image_room(data, 4000, 3000, 4)  # 16000 px wide: fits
    with pytest.raises(ValueError, match="WebP.*16383"):
        require_image_room(data, 4100, 3000, 4)  # 16400 px wide
    require_image_room({**data, "output_format": "png"}, 4100, 3000, 4)


# --- a photo too large to open ------------------------------------------------------------


def test_a_photo_past_the_decompression_limit_gets_the_friendly_sentence(tmp_path, monkeypatch):
    path = _photo(tmp_path / "in.png", 30, 20)  # 600 pixels
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)  # refused above 200
    with pytest.raises(ValueError, match="megapixels"):
        source_size(str(path))
    from localsr.worker.image_job import resolve_target

    with pytest.raises(ValueError, match="megapixels"):
        resolve_target({"image_path": str(path), "target_size": {"max_width": 60}})


def test_a_big_photo_inside_the_limit_opens_without_a_warning(tmp_path, monkeypatch):
    import warnings

    path = _photo(tmp_path / "in.png", 15, 10)  # 150 pixels: Pillow warns above 100
    monkeypatch.setattr(Image, "MAX_IMAGE_PIXELS", 100)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert source_size(str(path)) == (15, 10)


def test_a_raw_photos_size_comes_from_the_file_without_developing_it(tmp_path, monkeypatch):
    rawpy = pytest.importorskip("rawpy")
    from localsr.core import image_io

    path = tmp_path / "IMG_0001.CR3"
    path.write_bytes(b"x")
    sizes = SimpleNamespace(width=6000, height=4000, raw_width=6048, raw_height=4032, flip=6)

    class FakeRaw:
        def __init__(self):
            self.sizes = sizes

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def postprocess(self, **_):
            raise AssertionError("the photo was developed to read its size")

    monkeypatch.setattr(rawpy, "imread", lambda _path: FakeRaw())
    monkeypatch.setattr(
        image_io, "load_preview", lambda *_: (_ for _ in ()).throw(AssertionError("developed"))
    )
    assert source_size(str(path)) == (4000, 6000)  # turned to portrait
    sizes.flip = 0
    assert source_size(str(path)) == (6000, 4000)


# --- a target a little above the photo's size runs no model --------------------------------


def test_a_target_under_five_percent_above_the_photo_only_resamples(tmp_path):
    path = _photo(tmp_path / "in.png", 100, 75)
    loaded: list = []
    emitted = _run(tmp_path, path, "png", native=4, loaded=loaded, target_size={"max_width": 104})
    done = [m for m in emitted if isinstance(m, JobCompleted)]
    assert done, emitted
    assert _output_size(tmp_path, "png") == (104, 78)
    assert not loaded and "no model ran" in done[0].notes
    # Exactly 5 % more runs the model.
    loaded = []
    emitted = _run(
        tmp_path, path, "png", native=4, loaded=loaded, name="five", target_size={"max_width": 105}
    )
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    assert _output_size(tmp_path, "png", "five") == (105, 79)
    assert loaded == [4]


def test_a_fix_still_runs_before_a_small_enlargement_that_runs_no_upscaler(tmp_path):
    path = _photo(tmp_path / "in.png", 100, 75)
    loaded: list = []
    fix = {
        "kind": "restore",
        "role": "fix",
        "fix": "noise",
        "model_id": "fix",
        "model_path": "fix.pth",
    }
    emitted = _run(
        tmp_path,
        path,
        "png",
        native=1,
        loaded=loaded,
        model_path="",
        stages=[fix],
        target_size={"max_width": 104},
    )
    assert [m for m in emitted if isinstance(m, JobCompleted)], emitted
    assert _output_size(tmp_path, "png") == (104, 78)
    assert loaded == [1], "the fix model loaded, no upscaler"


# --- the 1 GP cap is a promise only where the save fits in memory ---------------------------

GIB = 1024**3


def test_the_save_memory_estimate_is_never_below_what_a_save_held():
    from localsr.core.disk_space import save_memory_bytes

    # Peak resident memory beyond the planes, measured saving 27 MP as 61 MP (and 61 MP as 61 MP).
    n, f = 27_000_000, 60_750_000
    measured = {
        ("png", 8, False): 498e6,
        ("webp", 8, False): 838e6,
        ("png", 8, True): 516e6,
        ("png", 16, False): 2_716e6,
        ("tif", 16, False): 2_266e6,
        ("png", 16, True): 3_134e6,
    }
    for (fmt, depth, alpha), held in measured.items():
        estimate = save_memory_bytes(n, f, fmt, alpha, depth)
        assert held <= estimate <= 1.3 * held, (fmt, depth, alpha, held, estimate)
    assert save_memory_bytes(f, f, "png", False, 8) >= 273e6
    assert save_memory_bytes(f, f, "png", False, 16) >= 868e6


def test_a_save_that_cannot_fit_the_computers_memory_is_refused_up_front():
    from localsr.core.disk_space import require_save_memory

    # A 1 GP picture (31623 px square) from a 192 MP model output: 8-bit fits 16 GB, not 8 GB.
    side = 31_623
    require_save_memory("png", 192_000_000, side, side, total_memory=16 * GIB)
    with pytest.raises(ValueError, match="needs about .* GB of memory.*8 GB"):
        require_save_memory("png", 192_000_000, side, side, total_memory=8 * GIB)
    # 16 bits is 5 times the memory: 1 GP does not fit 16 GB, and the sentence offers 8-bit.
    with pytest.raises(ValueError, match="16-bit PNG.*as 8-bit"):
        require_save_memory("png", 192_000_000, side, side, bit_depth=16, total_memory=16 * GIB)
    # A quarter of that fits.
    require_save_memory("png", 48_000_000, 15_811, 15_811, bit_depth=16, total_memory=16 * GIB)


def test_a_job_whose_save_cannot_fit_is_refused_before_its_model_runs(tmp_path, monkeypatch):
    import psutil

    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=2 * GIB))
    path = _photo(tmp_path / "in.png", 600, 450)
    loaded: list = []
    emitted = _run(
        tmp_path, path, "png", loaded=loaded, output_bit_depth=16, target_size={"max_width": 8000}
    )
    failed = [m for m in emitted if isinstance(m, JobFailed)]
    assert failed and "of memory" in failed[0].error_message, emitted
    assert not (tmp_path / "out.png").exists()


def test_postprocess_steps_run_at_final_output_size_for_target_size_and_output_scale(
    tmp_path, monkeypatch
):
    """Sharpen, dehalo and grain run after resizing to the final output size, whether
    enlarging/shrinking via target_size or downscaling a 4x model to output_scale=2."""
    from localsr.worker import image_job

    source = _photo(tmp_path / "sq.png", 64, 64)
    seen: list[tuple[str, tuple[int, int], float | None]] = []

    orig_sharpen = image_job.run_sharpening_step
    orig_grain = image_job.add_grain

    def record_sharpen(step_id, tensor, scale=1.0, **kw):
        seen.append((step_id, (int(tensor.shape[-1]), int(tensor.shape[-2])), float(scale)))
        return orig_sharpen(step_id, tensor, scale, **kw)

    def record_grain(tensor, **kw):
        seen.append(("grain", (int(tensor.shape[-1]), int(tensor.shape[-2])), None))
        return orig_grain(tensor, **kw)

    monkeypatch.setattr(image_job, "run_sharpening_step", record_sharpen)
    monkeypatch.setattr(image_job, "add_grain", record_grain)

    upscale = {
        "kind": "upscale",
        "role": "primary",
        "model_id": "repeat",
        "model_path": "model.pth",
    }
    sharpen = {"kind": "sharpen", "step": "sharpen", "params": {"strength": 0.5}}
    grain = {"kind": "grain", "step": "grain", "params": {"strength": 35, "seed": 7}}

    # 1. Target size enlargement (64x64 -> 80x80 via 4x model): postprocess runs at 80x80, scale 1.25.
    seen.clear()
    _run(
        tmp_path,
        source,
        "png",
        name="enlarge",
        target_size={"max_width": 80, "max_height": 80},
        stages=[upscale, sharpen, grain],
    )
    assert seen == [("sharpen", (80, 80), 1.25), ("grain", (80, 80), None)]

    # 2. Target size shrink (64x64 -> 32x32, resample_only): postprocess runs at 32x32, not 64x64.
    seen.clear()
    _run(
        tmp_path,
        source,
        "png",
        name="shrink",
        target_size={"max_width": 32, "max_height": 32},
        stages=[upscale, sharpen, grain],
    )
    assert seen == [("sharpen", (32, 32), 0.5), ("grain", (32, 32), None)]

    # 3. output_scale=2 on a 4x model: grain alone runs at 2x (128x128), identical to sharpen+grain.
    seen.clear()
    _run(tmp_path, source, "png", name="grain_only", output_scale=2, stages=[upscale, grain])
    assert seen == [("grain", (128, 128), None)]

    seen.clear()
    sharpen_zero = {"kind": "sharpen", "step": "sharpen", "params": {"strength": 0.0}}
    _run(
        tmp_path,
        source,
        "png",
        name="grain_and_zero_sharpen",
        output_scale=2,
        stages=[upscale, sharpen_zero, grain],
    )
    assert seen == [("grain", (128, 128), None)]
    assert (tmp_path / "grain_only.png").read_bytes() == (
        tmp_path / "grain_and_zero_sharpen.png"
    ).read_bytes()
