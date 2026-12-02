"""The `text` step (Text): registry entry, validation and refusals, and the job.

A stand-in detector finds dark bars as lines of text. The main model is a stand-in upscaler that
repeats every pixel and takes one level off, so its work is told from the step's own, which
resamples the photo and keeps every level.
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from localsr.core import text_recovery
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.pipeline import resolve_image_pipeline
from localsr.core.steps import STEPS_BY_ID
from localsr.worker.server import WorkerServer
from tests.test_text_recovery import DarkIsText

WIDTH, HEIGHT = 160, 120
MAIN = "main.pth"


class _Writer:
    def __init__(self, array: np.ndarray) -> None:
        self.array = array
        self.shape = array.shape

    def get_array(self) -> np.ndarray:
        return self.array

    def cleanup(self) -> None:
        pass


class _MainModel:
    """The main model repeats each pixel and takes one level off. With a ``tint`` it also adds
    that much to each channel, as a model that colours a grey photo does."""

    def __init__(self, scale: int = 2, tint: tuple[int, int, int] | None = None) -> None:
        self.scale = scale
        self.tint = tint
        self.calls = 0

    def process_image(self, **kwargs):
        self.calls += 1
        pixels = kwargs["img_data"]["tensor"].clamp(0, 1).mul(255).round().byte().numpy()
        kwargs["progress_callback"](1, 1, kwargs["tile_size"])
        out = pixels.repeat(self.scale, axis=1).repeat(self.scale, axis=2)
        out = np.where(out > 0, out - 1, out)
        if self.tint is not None:
            out = np.clip(
                out.astype(np.int16) + np.array(self.tint, np.int16)[:, None, None], 0, 255
            )
        return _Writer(out.astype(np.uint8))

    def release_model(self, path=None) -> None:
        pass

    def release_models_except(self, keep) -> None:
        pass


class _Adapter:
    allow_unverified_checkpoints = False

    def __init__(self, scale: int = 2) -> None:
        self.scale = scale

    def inspect(self, path):
        return NormalizedModelInfo("Test", self.scale, 3, 3, True, False, 1, 1, path, [])

    def release(self) -> None:
        pass


@pytest.fixture(autouse=True)
def stand_in_detector(monkeypatch):
    """The detector's file and session: dark bars are text."""
    monkeypatch.setattr(text_recovery, "detector_file", lambda **_kw: Path("detector.onnx"))
    monkeypatch.setattr(text_recovery, "open_detector", lambda _path: DarkIsText())


def _photo() -> np.ndarray:
    """A mid-grey photo with one dark bar of text and one bright patch that is not text."""
    photo = np.full((HEIGHT, WIDTH, 3), 150, dtype=np.uint8)
    photo[20:40, 20:120] = 10
    photo[80:100, 30:70] = 240
    return photo


def _stage(**params) -> dict:
    return {"kind": "text", "step": "text", **({"params": params} if params else {})}


def _write(tmp_path: Path, name: str, array: np.ndarray) -> Path:
    path = tmp_path / name
    Image.fromarray(array).save(path)
    return path


def _run(
    tmp_path: Path,
    source: Path,
    stages: list[dict],
    *,
    scale: int = 2,
    before: list[dict] | None = None,
    name: str = "job",
    tint: tuple[int, int, int] | None = None,
    engines: list[_MainModel] | None = None,
    output_scale: int | None = None,
) -> tuple[Path, _MainModel]:
    main_stage = {"kind": "upscale", "model_id": "main", "model_path": MAIN, "role": "primary"}
    data = {
        "job_id": name,
        "image_path": str(source),
        "model_path": MAIN if scale > 1 else "",
        "output_path": str(tmp_path / f"{name}.png"),
        "scratch_directory": str(tmp_path / "scratch"),
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_scale": output_scale or scale,
        "preview_enabled": False,
        "stages": (before or []) + ([main_stage] if scale > 1 else []) + stages,
    }
    server = WorkerServer()
    server.model_adapter = _Adapter(scale)
    engine = _MainModel(scale, tint)
    if engines is not None:
        engines.append(engine)  # the caller still has it when the job raises
    server.engine = engine
    server._run_job(name, data)
    return Path(data["output_path"]), engine


def _read(path: Path) -> np.ndarray:
    with Image.open(path) as image:
        return np.asarray(image.convert("RGB")).astype(np.int16)


def test_text_is_a_photo_step_after_the_main_model_that_edits_its_mask() -> None:
    from localsr.core.steps import PHASES

    step = STEPS_BY_ID["text"]
    assert step.media == ("image",) and step.in_image_pipeline and not step.is_fix_stage
    assert not step.needs_model and step.model_task is None
    assert step.supports_mask and step.mask_edits_detection and not step.requires_mask
    assert step.required_feature == "image_text" and not step.dev_only
    assert PHASES.index(step.phase) > PHASES.index("face")
    assert {param.name for param in step.parameters} == {
        "text_strength",
        "text_sensitivity",
        "text_grow",
    }


def test_the_feature_is_listed_with_onnx_runtime_and_left_out_without_it(monkeypatch) -> None:
    from localsr.core import repair
    from localsr.worker.server import _engine_features

    assert "image_text" in _engine_features([])
    monkeypatch.setattr(repair, "has_onnxruntime", lambda: False)
    assert "image_text" not in _engine_features([])


def test_the_stage_is_parsed_after_the_main_model() -> None:
    pipeline = resolve_image_pipeline(
        raw_stages=[
            {"kind": "upscale", "model_id": "main", "model_path": MAIN, "role": "primary"},
            _stage(text_strength=0.5),
        ],
        model_path=MAIN,
        output_scale=2,
    )
    assert [stage.step_id for stage in pipeline.postprocess_stages] == ["text"]
    assert pipeline.postprocess_stages[0].params == {"text_strength": 0.5}


def test_a_bad_value_or_an_unknown_parameter_is_refused() -> None:
    main = {"kind": "upscale", "model_id": "main", "model_path": MAIN, "role": "primary"}
    for params in ({"text_strength": 1.5}, {"text_grow": -1}, {"text_sensitivity": "high"}):
        with pytest.raises(ValueError):
            resolve_image_pipeline(
                raw_stages=[main, _stage(**params)], model_path=MAIN, output_scale=2
            )
    with pytest.raises(ValueError, match="Unknown parameter"):
        resolve_image_pipeline(
            raw_stages=[main, _stage(strength=1.0)], model_path=MAIN, output_scale=2
        )


def test_a_video_job_refuses_text() -> None:
    with pytest.raises(ValueError, match="does not run on video"):
        resolve_image_pipeline(raw_stages=[_stage()], model_path="", output_scale=1, media="video")


def test_the_text_is_remade_from_the_photo_and_the_rest_is_the_main_models(tmp_path) -> None:
    photo = _photo()
    output, engine = _run(tmp_path, _write(tmp_path, "in.png", photo), [_stage()])
    out = _read(output)
    assert out.shape == (HEIGHT * 2, WIDTH * 2, 3)
    # The bright patch is not text: the main model's work, one level down.
    assert np.all(out[170:190, 70:130] == 239)
    # The text bar, deep inside the mask: the photo's own level, 10 and not 9.
    assert np.all(out[50:70, 60:220] == 10)
    # Far from the text, the main model's work again.
    assert np.all(out[200:240, 200:300] == 149)
    assert engine.calls == 1  # the step runs no model


def test_the_strength_blends_toward_the_main_models_result(tmp_path) -> None:
    source = _write(tmp_path, "in.png", _photo())
    for strength, expected in ((0.0, 9), (0.5, 9.5), (1.0, 10)):
        output, _ = _run(tmp_path, source, [_stage(text_strength=strength)], name=f"s{strength}")
        core = _read(output)[50:70, 60:220]
        assert core.min() >= int(np.floor(expected)) and core.max() <= int(np.ceil(expected))


def test_nothing_changes_outside_the_mask_and_its_edge_is_soft(tmp_path) -> None:
    source = _write(tmp_path, "in.png", _photo())
    with_text, _ = _run(tmp_path, source, [_stage()], name="with")
    without, _ = _run(tmp_path, source, [], name="without")
    a, b = _read(with_text), _read(without)
    differs = np.any(a != b, axis=2)
    assert differs.any()
    rows, _cols = np.nonzero(differs)
    # The text bar is photo rows 20-40; its mask reaches about 40 px (the grown box and the
    # feather), so nothing below photo row 84 (the bright patch, which is not text) or far right.
    assert rows.max() <= 2 * 82
    assert np.array_equal(a[2 * 84 :], b[2 * 84 :])
    assert np.array_equal(a[:, 2 * 150 :], b[:, 2 * 150 :])
    # The edge is soft: the result lies between the main model's and the photo's own.
    edge = a[rows.min() : rows.min() + 4, 2 * 70]
    assert np.all(np.abs(edge - b[rows.min() : rows.min() + 4, 2 * 70]) <= 1)


def test_a_job_without_a_main_model_has_nothing_to_protect_and_changes_nothing(tmp_path) -> None:
    photo = _photo()
    output, _ = _run(tmp_path, _write(tmp_path, "in.png", photo), [_stage()], scale=1)
    assert np.array_equal(_read(output), photo.astype(np.int16))


def test_a_photo_without_text_is_left_alone(tmp_path) -> None:
    blank = np.full((HEIGHT, WIDTH, 3), 200, dtype=np.uint8)
    output, _ = _run(tmp_path, _write(tmp_path, "in.png", blank), [_stage()])
    assert np.all(_read(output) == 199)


def test_the_edit_mask_adds_text_and_takes_it_out(tmp_path) -> None:
    source = _write(tmp_path, "in.png", _photo())
    edit = np.full((HEIGHT, WIDTH), 128, dtype=np.uint8)
    edit[0:60, :] = 0  # the bar is not text for this photo
    edit[78:102, 28:72] = 255  # and the bright patch is
    stage = {**_stage(), "mask_path": str(_write(tmp_path, "edit.png", edit))}
    out = _read(_run(tmp_path, source, [stage])[0])
    assert np.all(out[50:70, 60:220] == 9)  # the bar stayed the main model's
    assert np.all(out[170:190, 70:130] == 240)  # the patch was remade


def test_the_mask_follows_the_photo_through_an_exif_turn(tmp_path) -> None:
    photo = _photo()
    # The file stores the photo turned a quarter; EXIF orientation 6 turns it back on loading.
    exif = Image.Exif()
    exif[274] = 6
    path = tmp_path / "turned.jpg"
    Image.fromarray(np.rot90(photo, k=1)).save(path, quality=100, subsampling=0, exif=exif)
    out = _read(_run(tmp_path, path, [_stage()], name="turned")[0])
    assert out.shape == (HEIGHT * 2, WIDTH * 2, 3)
    # JPEG blurs the bar a little; its middle is still the photo's own, the patch the main model's.
    assert out[60, 140].max() <= 14
    assert out[180, 100].min() >= 225


def test_a_detector_that_cannot_be_had_ends_the_job_before_the_main_model_runs(
    monkeypatch, tmp_path
) -> None:
    def unavailable(**_kw):
        raise text_recovery.TextDetectionUnavailable("The text detector could not be installed.")

    monkeypatch.setattr(text_recovery, "detector_file", unavailable)
    engines: list[_MainModel] = []
    with pytest.raises(Exception, match="could not be installed"):
        _run(tmp_path, _write(tmp_path, "in.png", _photo()), [_stage()], engines=engines)
    assert engines and engines[0].calls == 0  # no minutes of upscaling thrown away


def test_a_detector_that_cannot_be_opened_ends_the_job_before_the_main_model_runs(
    monkeypatch, tmp_path
) -> None:
    def broken(_path):
        raise RuntimeError("onnxruntime could not load the model")

    monkeypatch.setattr(text_recovery, "open_detector", broken)
    engines: list[_MainModel] = []
    with pytest.raises(Exception, match="could not load the model"):
        _run(tmp_path, _write(tmp_path, "in.png", _photo()), [_stage()], engines=engines)
    assert engines and engines[0].calls == 0


def test_a_cancel_while_the_text_is_found_ends_the_job_quietly(monkeypatch, tmp_path) -> None:
    def cancelled(**_kw):
        raise InterruptedError("Model download cancelled.")

    monkeypatch.setattr(text_recovery, "detector_file", cancelled)
    engines: list[_MainModel] = []
    output = tmp_path / "job.png"
    _run(tmp_path, _write(tmp_path, "in.png", _photo()), [_stage()], engines=engines)
    assert not output.exists() and engines[0].calls == 0


def test_a_job_that_has_no_use_for_the_detector_does_not_fetch_it(monkeypatch, tmp_path) -> None:
    def forbidden(**_kw):
        raise AssertionError("the detector was asked for")

    monkeypatch.setattr(text_recovery, "detector_file", forbidden)
    source = _write(tmp_path, "in.png", _photo())
    _run(tmp_path, source, [_stage()], scale=1, name="same-size")  # no main model
    _run(tmp_path, source, [_stage(text_strength=0)], name="strength-0")  # nothing to mix
    _run(tmp_path, source, [], name="no-text-step")


def test_the_mask_is_found_before_the_main_model_runs(monkeypatch, tmp_path) -> None:
    order: list[str] = []
    real_open = text_recovery.open_detector

    def opening(path):
        order.append("detector")
        return real_open(path)

    monkeypatch.setattr(text_recovery, "open_detector", opening)
    engines: list[_MainModel] = []
    real = _MainModel.process_image

    def running(self, **kwargs):
        order.append("main model")
        return real(self, **kwargs)

    monkeypatch.setattr(_MainModel, "process_image", running)
    _run(tmp_path, _write(tmp_path, "in.png", _photo()), [_stage()], engines=engines)
    assert order == ["detector", "main model"]


def test_a_window_worked_on_in_bands_gives_the_picture_of_one_pass(monkeypatch, tmp_path) -> None:
    rng = np.random.default_rng(5)
    photo = np.full((HEIGHT, WIDTH, 3), 150, dtype=np.uint8)
    photo[20:100, 20:140] = rng.integers(0, 40, (80, 120, 3), dtype=np.uint8)  # one big window
    source = _write(tmp_path, "in.png", photo)
    whole = _read(_run(tmp_path, source, [_stage()], name="whole")[0])
    monkeypatch.setattr(text_recovery, "BAND_OUTPUT_PIXELS", 3000)  # bands of 16 source rows
    banded = _read(_run(tmp_path, source, [_stage()], name="banded")[0])
    assert np.abs(whole - banded).max() <= 1
    assert (whole != banded).mean() < 0.001
    assert whole[40:200, 40:280].std() > 5  # the window did have texture to disagree about


def test_the_text_of_a_photo_the_model_coloured_keeps_its_colour(monkeypatch, tmp_path) -> None:
    from localsr.worker import image_job

    # The main model counts as one that colours (Colour as the main step), so the saved picture
    # is not turned back to grey because the photo was.
    monkeypatch.setattr(image_job, "_PRIMARY_GRAYSCALE_CLEARING_STEPS", frozenset({"upscale"}))
    photo = np.full((HEIGHT, WIDTH, 3), 150, dtype=np.uint8)
    photo[20:40, 20:120] = 40  # a grey photo with a dark bar of text
    source = _write(tmp_path, "in.png", photo)
    tint = (20, 0, -10)  # the main model gives the picture a colour cast
    with_text = _read(_run(tmp_path, source, [_stage()], tint=tint, name="with")[0])
    without = _read(_run(tmp_path, source, [], tint=tint, name="without")[0])
    core = (slice(50, 70), slice(60, 220))
    # The bar's brightness is the photo's own (39 + the model's cast, 40 without it) ...
    luma = (
        0.299 * with_text[core][..., 0]
        + 0.587 * with_text[core][..., 1]
        + 0.114 * with_text[core][..., 2]
    )
    assert np.all(np.abs(luma - 40) <= 2)
    # ... and the colour is still the model's: red above blue by the cast, not grey.
    assert np.all(with_text[core][..., 0] - with_text[core][..., 2] >= 25)
    assert np.all(without[core][..., 0] - without[core][..., 2] >= 25)
    # Outside the text nothing changed.
    assert np.array_equal(with_text[200:], without[200:])


def test_text_alone_after_the_main_model_is_mixed_into_the_output_in_place(
    monkeypatch, tmp_path
) -> None:
    """No second output file and no float copy of the whole picture is made for it."""
    from localsr.worker import image_job

    made: list[int] = []
    real = image_job.OutputWriter

    class Counting(real):
        def __init__(self, *args, **kwargs):
            made.append(1)
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(image_job, "OutputWriter", Counting)
    source = _write(tmp_path, "in.png", _photo())
    in_place, _ = _run(tmp_path, source, [_stage()], name="in-place")
    assert made == []
    out = _read(in_place)
    assert np.all(out[50:70, 60:220] == 10) and np.all(out[170:190, 70:130] == 239)


def test_text_keeps_its_in_place_route_when_faces_is_ticked_too(monkeypatch, tmp_path) -> None:
    """Text (order 1) stays the first step after the main model, Faces (order 2) follows it:
    the lettering is mixed into the output in place, with no float copy of the picture, and Faces
    then works on that output."""
    from localsr.core.steps import STEPS_BY_ID as steps
    from localsr.worker import image_job

    assert steps["text"].order < steps["faces"].order < steps["dehalo"].order
    order: list[str] = []
    real_in_place = image_job.ImageJobRunner._run_text_in_place
    real_stage = image_job.ImageJobRunner._run_stage

    def in_place(self, pixels, stage, *args, **kwargs):
        order.append("text in place")
        return real_in_place(self, pixels, stage, *args, **kwargs)

    def stage_run(self, image, stage, *args, **kwargs):
        order.append(f"tensor {stage.step_id}")
        return real_stage(self, image, stage, *args, **kwargs)

    def faces(self, image, stage, *args, **kwargs):
        order.append("faces model step")
        return image

    monkeypatch.setattr(image_job.ImageJobRunner, "_run_text_in_place", in_place)
    monkeypatch.setattr(image_job.ImageJobRunner, "_run_stage", stage_run)
    monkeypatch.setattr(image_job.ImageJobRunner, "_run_model_step", faces)
    source = _write(tmp_path, "in.png", _photo())
    faces_stage = {
        "kind": "faces",
        "step": "faces",
        "model_id": "faces",
        "model_path": "faces.safetensors",
        "params": {"strength": 0.7},
    }
    # The host sends the stages in registry order (phase, then order): Text, then Faces.
    done, _ = _run(tmp_path, source, [_stage(), faces_stage], name="both")
    assert order[0] == "text in place" and "tensor text" not in order
    assert order.index("faces model step") > order.index("text in place")
    out = _read(done)
    assert np.all(out[50:70, 60:220] == 10) and np.all(out[170:190, 70:130] == 239)


def test_the_in_place_and_the_tensor_route_give_the_same_picture(monkeypatch, tmp_path) -> None:
    from localsr.worker import image_job

    source = _write(tmp_path, "in.png", _photo())
    in_place, _ = _run(tmp_path, source, [_stage()], name="in-place")
    # A writer whose array cannot be written to makes the step take the tensor route.
    real_writer = _Writer

    class Frozen(real_writer):
        def __init__(self, array):
            array.flags.writeable = False
            super().__init__(array)

    monkeypatch.setattr(sys.modules[__name__], "_Writer", Frozen)
    seen: list[str] = []
    real_stage = image_job.ImageJobRunner._run_stage

    def watching(self, image, stage, *args, **kwargs):
        seen.append(stage.step_id)
        return real_stage(self, image, stage, *args, **kwargs)

    monkeypatch.setattr(image_job.ImageJobRunner, "_run_stage", watching)
    by_tensor, _ = _run(tmp_path, source, [_stage()], name="tensor")
    assert "text" in seen
    assert np.array_equal(_read(in_place), _read(by_tensor))


def test_the_text_is_remade_from_the_photo_as_the_steps_before_it_left_it(tmp_path) -> None:
    photo = _photo()
    photo[28:31, 60:63] = 255  # a speck on the text bar
    mask = np.zeros((HEIGHT, WIDTH), np.uint8)
    mask[26:33, 58:65] = 255
    repair = {"kind": "repair", "step": "repair", "mask_path": str(_write(tmp_path, "m.png", mask))}
    out = _read(_run(tmp_path, _write(tmp_path, "in.png", photo), [_stage()], before=[repair])[0])
    # The speck was filled before the step ran, so the remade text has none.
    assert out[2 * 26 : 2 * 33, 2 * 58 : 2 * 65].max() <= 12


def test_text_runs_before_dehalo_and_natural_sharpen_which_then_finish_it_too(tmp_path) -> None:
    from localsr.core.steps import PHASES

    order = {step_id: STEPS_BY_ID[step_id].order for step_id in ("text", "dehalo", "sharpen")}
    assert len({STEPS_BY_ID[step_id].phase for step_id in order}) == 1
    assert PHASES.index(STEPS_BY_ID["text"].phase) > PHASES.index("face")
    assert order["text"] < order["dehalo"] < order["sharpen"]

    sharpen = {"kind": "sharpen", "step": "sharpen", "params": {"strength": 1.0}}
    source = _write(tmp_path, "in.png", _photo())
    text_only = _read(_run(tmp_path, source, [_stage()], name="text-only")[0])
    both = _read(_run(tmp_path, source, [_stage(), sharpen], name="both")[0])
    # Text came first (its bar is the photo's own 10) and the finish step then worked on the
    # whole picture, edges included: flat places keep their level, edges differ.
    assert np.all(both[50:70, 60:220] == 10)
    assert not np.array_equal(both, text_only)


def test_text_then_a_finish_step_at_a_smaller_output_scale(tmp_path) -> None:
    """The main model works at 2x, the job asks for 1x: Text is mixed into the model's own
    output, the finish step runs after the final resize."""
    sharpen = {"kind": "sharpen", "step": "sharpen", "params": {"strength": 1.0}}
    source = _write(tmp_path, "in.png", _photo())
    out = _read(_run(tmp_path, source, [_stage(), sharpen], output_scale=1, name="small")[0])
    assert out.shape[:2] == (HEIGHT, WIDTH)
    assert np.all(out[25:35, 30:110] == 10)  # inside the bar: the photo's own level
    assert abs(float(out[105:, 80:].mean()) - 149) <= 1  # flat grey, within one level of the model


<<<<<<< HEAD
def _haloed_text_photo() -> np.ndarray:
    """A photo with halos inside a text bar, on a bright non-text patch, and along an edge
    crossing the text mask's soft feather."""
    photo = np.full((140, 180, 3), 150, dtype=np.uint8)
    # Dark bar (detected as text) with a thin lighter stroke inside that Dehalo would pull down.
    photo[20:40, 20:110] = 10
    photo[29:31, 30:100] = 62
    # Bright patch (not text) with overshoot rims around it.
    photo[95:115, 30:110] = 200
    photo[93:95, 28:112] = 255
    photo[115:117, 28:112] = 255
    photo[93:117, 28:30] = 255
    photo[93:117, 110:112] = 255
    # Vertical step with an overshoot rim crossing the text mask's feather on the right.
    photo[10:125, 130:155] = 210
    photo[10:125, 128:130] = 255
    return photo


def test_dehalo_leaves_text_windows_untouched_and_dehaloes_the_rest(tmp_path) -> None:
    dehalo = {"kind": "dehalo", "step": "dehalo", "params": {"strength": 1.0}}
    source = _write(tmp_path, "in.png", _haloed_text_photo())
    text_only = _read(_run(tmp_path, source, [_stage()], name="text-only")[0])
    dehalo_only = _read(_run(tmp_path, source, [dehalo], name="dehalo-only")[0])
    both = _read(_run(tmp_path, source, [_stage(), dehalo], name="both")[0])

    # Inside the protected text window, Dehalo left the Text result untouched.
    text_box = (slice(40, 80), slice(40, 220))
    assert not np.array_equal(dehalo_only[text_box], text_only[text_box])
    assert np.array_equal(both[text_box], text_only[text_box])

    # Outside the text mask, the rest is dehaloed identically to Dehalo alone.
    non_text = (slice(186, 234), slice(56, 224))
    assert not np.array_equal(dehalo_only[non_text], text_only[non_text])
    assert np.array_equal(both[non_text], dehalo_only[non_text])

    # Along the rim crossing the mask's feather (x=256..260 at 2x), the transition is smooth:
    # intermediate between Text-only and Dehalo-only, with no sudden jump between adjacent rows.
    rim_col = both[60:230, 257, 0]
    assert rim_col[0] > rim_col[len(rim_col) // 2] > rim_col[-1]
    assert rim_col[-1] == dehalo_only[229, 257, 0]
    assert abs(int(rim_col[0]) - int(text_only[60, 257, 0])) <= 2
    assert np.all(rim_col >= dehalo_only[60:230, 257, 0])
    assert np.all(rim_col <= text_only[60:230, 257, 0])
    assert int(np.abs(np.diff(rim_col)).max()) <= 3


def test_dehalo_follows_the_text_edit_mask_and_ignores_strength_zero_text(tmp_path) -> None:
    photo = _haloed_text_photo()
    source = _write(tmp_path, "in.png", photo)
    dehalo = {"kind": "dehalo", "step": "dehalo", "params": {"strength": 1.0}}

    # Text strength 0 does not run Text, so Dehalo works on the whole picture.
    dehalo_only = _read(_run(tmp_path, source, [dehalo], name="dehalo-only")[0])
    zero_text = _read(_run(tmp_path, source, [_stage(text_strength=0.0), dehalo], name="zero")[0])
    assert np.array_equal(zero_text, dehalo_only)

    # An edit mask taking out the dark bar and adding the bright patch reverses which one Dehalo skips.
    edit = np.full(photo.shape[:2], 128, dtype=np.uint8)
    edit[0:60, :] = 0
    edit[88:124, 22:120] = 255
    text_edited = {**_stage(), "mask_path": str(_write(tmp_path, "edit.png", edit))}
    text_only = _read(_run(tmp_path, source, [text_edited], name="text-edited")[0])
    both = _read(_run(tmp_path, source, [text_edited, dehalo], name="both-edited")[0])
    text_box = (slice(40, 80), slice(40, 220))
    non_text = (slice(186, 234), slice(56, 224))
    assert np.array_equal(both[text_box], dehalo_only[text_box])
    assert np.array_equal(both[non_text], text_only[non_text])


def test_dehalo_skips_text_when_text_takes_the_tensor_route(monkeypatch, tmp_path) -> None:
    real_writer = _Writer

    class Frozen(real_writer):
        def __init__(self, array):
            array.flags.writeable = False
            super().__init__(array)

    monkeypatch.setattr(sys.modules[__name__], "_Writer", Frozen)
    dehalo = {"kind": "dehalo", "step": "dehalo", "params": {"strength": 1.0}}
    source = _write(tmp_path, "in.png", _haloed_text_photo())
    text_only = _read(_run(tmp_path, source, [_stage()], name="text-only")[0])
    dehalo_only = _read(_run(tmp_path, source, [dehalo], name="dehalo-only")[0])
    both = _read(_run(tmp_path, source, [_stage(), dehalo], name="both")[0])
    assert np.array_equal(both[40:80, 40:220], text_only[40:80, 40:220])
    assert np.array_equal(both[186:234, 56:224], dehalo_only[186:234, 56:224])


def test_text_then_dehalo_then_sharpen_skips_text_only_in_dehalo(tmp_path) -> None:
    dehalo = {"kind": "dehalo", "step": "dehalo", "params": {"strength": 1.0}}
    dehalo_half = {"kind": "dehalo", "step": "dehalo", "params": {"strength": 0.5}}
    sharpen = {"kind": "sharpen", "step": "sharpen", "params": {"strength": 0.5}}
    source = _write(tmp_path, "in.png", _haloed_text_photo())

    text_only = _read(_run(tmp_path, source, [_stage()], name="text")[0])
    text_sharpen = _read(_run(tmp_path, source, [_stage(), sharpen], name="text-sharpen")[0])
    dehalo_sharpen = _read(_run(tmp_path, source, [dehalo, sharpen], name="dehalo-sharpen")[0])
    all_three = _read(_run(tmp_path, source, [_stage(), dehalo, sharpen], name="all-three")[0])
    half_dehalo = _read(_run(tmp_path, source, [_stage(), dehalo_half], name="half-dehalo")[0])

    # Half-strength Dehalo still leaves the protected text window untouched.
    assert np.array_equal(half_dehalo[40:80, 40:220], text_only[40:80, 40:220])
    # With Text + Dehalo + Natural sharpen, Dehalo skipped the text window while Natural sharpen
    # still ran on the whole picture (its global noise figure moves by at most 1 level).
    text_box = (slice(40, 80), slice(40, 220))
    assert not np.array_equal(dehalo_sharpen[text_box], text_sharpen[text_box])
    assert int(np.abs(all_three[text_box] - text_sharpen[text_box]).max()) <= 1
    assert np.array_equal(all_three[186:234, 56:224], dehalo_sharpen[186:234, 56:224])


def test_an_edit_mask_of_all_128_leaves_the_jobs_detection_alone(tmp_path) -> None:
    """The host draws unpainted pixels as 128 in an 8-bit grey PNG; that must read as leave
    alone (windows and job output match running without an edit mask)."""
    source = _write(tmp_path, "in.png", _photo())
    neutral = np.full((HEIGHT, WIDTH), 128, dtype=np.uint8)
    mask_path = _write(tmp_path, "neutral.png", neutral)
    auto_only, _ = _run(tmp_path, source, [_stage()], name="auto")
    with_128, _ = _run(tmp_path, source, [{**_stage(), "mask_path": str(mask_path)}], name="m128")
    assert np.array_equal(_read(with_128), _read(auto_only))

    # On a photo with no detected text, all 128 does not create any window (below MASK_FLOOR).
    blank = _write(tmp_path, "blank.png", np.full((HEIGHT, WIDTH, 3), 200, dtype=np.uint8))
    blank_128, _ = _run(
        tmp_path, blank, [{**_stage(), "mask_path": str(mask_path)}], name="blank128"
    )
    assert np.all(_read(blank_128) == 199)
    # Also confirm merge_edit + plan_windows directly for 128/255.
    edit = np.full((HEIGHT, WIDTH), 128.0 / 255.0, dtype=np.float32)
    auto = text_recovery.boxes_mask(
        text_recovery.detect_text(DarkIsText(), _photo()), HEIGHT, WIDTH, grow=2
    )
    assert text_recovery.plan_windows(text_recovery.merge_edit(auto, edit)) == (
        text_recovery.plan_windows(auto)
    )
