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
