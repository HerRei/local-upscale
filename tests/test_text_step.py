"""The `text` step (Text): registry entry, validation and refusals, and the job.

A stand-in detector finds dark bars as lines of text. The main model is a stand-in upscaler that
repeats every pixel and takes one level off, so its work is told from the step's own, which
resamples the photo and keeps every level.
"""

from __future__ import annotations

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
    """The main model repeats each pixel and takes one level off."""

    def __init__(self, scale: int = 2) -> None:
        self.scale = scale
        self.calls = 0

    def process_image(self, **kwargs):
        self.calls += 1
        pixels = kwargs["img_data"]["tensor"].clamp(0, 1).mul(255).round().byte().numpy()
        kwargs["progress_callback"](1, 1, kwargs["tile_size"])
        out = pixels.repeat(self.scale, axis=1).repeat(self.scale, axis=2)
        return _Writer(np.where(out > 0, out - 1, out).astype(np.uint8))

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
        "output_scale": scale,
        "preview_enabled": False,
        "stages": (before or []) + ([main_stage] if scale > 1 else []) + stages,
    }
    server = WorkerServer()
    server.model_adapter = _Adapter(scale)
    engine = _MainModel(scale)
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


def test_a_detector_that_cannot_be_had_ends_the_job_with_the_reason(monkeypatch, tmp_path) -> None:
    def unavailable(**_kw):
        raise text_recovery.TextDetectionUnavailable("The text detector could not be installed.")

    monkeypatch.setattr(text_recovery, "detector_file", unavailable)
    with pytest.raises(Exception, match="could not be installed"):
        _run(tmp_path, _write(tmp_path, "in.png", _photo()), [_stage()])


def test_the_text_is_remade_from_the_photo_as_the_steps_before_it_left_it(tmp_path) -> None:
    photo = _photo()
    photo[28:31, 60:63] = 255  # a speck on the text bar
    mask = np.zeros((HEIGHT, WIDTH), np.uint8)
    mask[26:33, 58:65] = 255
    repair = {"kind": "repair", "step": "repair", "mask_path": str(_write(tmp_path, "m.png", mask))}
    out = _read(_run(tmp_path, _write(tmp_path, "in.png", photo), [_stage()], before=[repair])[0])
    # The speck was filled before the step ran, so the remade text has none.
    assert out[2 * 26 : 2 * 33, 2 * 58 : 2 * 65].max() <= 12
