"""The Model library's example pictures stay in step with their manifest, sources and catalogs."""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "make_model_examples.py"
SPEC = importlib.util.spec_from_file_location("make_model_examples", SCRIPT)
assert SPEC and SPEC.loader
examples = importlib.util.module_from_spec(SPEC)
# Dataclasses look their module up while the class is made.
sys.modules[SPEC.name] = examples
SPEC.loader.exec_module(examples)


def test_the_check_of_the_shipped_examples_passes() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--check"],
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_the_third_party_notices_credit_every_example_source() -> None:
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for source in examples.load_sources().values():
        assert source["title"] in notices, source["id"]
        assert source["author"] in notices, source["id"]
        assert source["page"] in notices, source["id"]


def test_every_catalog_model_fits_a_recipe_with_a_known_source() -> None:
    recipes = examples.load_recipes()
    sources = examples.load_sources()
    for item in examples.list_catalog():
        recipe = examples.recipe_for(item, recipes)
        assert recipe is not None, item.model_id
        if recipe.get("status", examples.RUN) != examples.NO_PICTURE:
            assert recipe["source"] in sources, item.model_id
            assert recipe["kind"] in examples.KINDS, item.model_id


def test_sources_are_pinned_with_author_licence_and_digest() -> None:
    for source in examples.load_sources().values():
        assert source["page"].startswith("https://commons.wikimedia.org/wiki/File:"), source
        assert source["file"].startswith("https://upload.wikimedia.org/"), source
        assert len(source["sha256"]) == 64, source
        assert source["author"].strip() and source["licence"].strip(), source
        assert source["licence"] == "CC0-1.0" or source["licence"].startswith("Public domain")


@pytest.mark.parametrize(
    ("catalog", "fields", "recipe"),
    [
        # A photo upscaler or a fix model that lands later gets its kind's recipe.
        ("models", {"stage": "upscale", "content": ["photo"], "native_scale": 4}, "photo-upscale"),
        ("models", {"stage": "upscale", "content": ["film"], "native_scale": 4}, "film-upscale"),
        (
            "models",
            {"stage": "upscale", "content": ["old_video"], "native_scale": 4},
            "old-video-upscale",
        ),
        ("models", {"stage": "restore", "fixes": ["noise"], "native_scale": 1}, "noise"),
        # The step bundles of the editing catalog (WindowSeat), task add-ons, and the editing models.
        ("edit", {"kind": "step_model", "task": "dereflect", "family": "w"}, "reflections"),
        (
            "edit",
            {"kind": "task_addon", "task": "expand", "family": "flux2-klein-4b"},
            "edit-expand",
        ),
        ("edit", {"kind": "edit_model", "family": "qwen-image-edit-2511"}, "edit"),
        ("video_models", {"family": "new", "engine_kind": "new"}, "video-upscale"),
    ],
)
def test_a_model_that_lands_later_finds_its_recipe_by_its_kind(catalog, fields, recipe) -> None:
    listed = examples.Listed("later_model", catalog, "Later", fields, ())
    assert examples.recipe_for(listed, examples.load_recipes())["id"] == recipe


def test_a_kandinsky_model_is_matched_by_its_id_before_the_photo_upscalers() -> None:
    listed = examples.Listed(
        "kandinsky_imagesr_q8", "models", "K", {"stage": "upscale", "content": ["photo"]}, ()
    )
    recipe = examples.recipe_for(listed, examples.load_recipes())
    assert recipe["id"] == "kandinsky-imagesr"
    assert recipe["status"] == examples.HEAVY


def test_the_check_names_a_missing_file_a_stray_file_and_a_wrong_size(tmp_path: Path) -> None:
    folder = tmp_path / "examples"
    shutil.copytree(examples.EXAMPLES_DIR, folder)
    manifest = json.loads((folder / examples.MANIFEST_NAME).read_text(encoding="utf-8"))
    first = manifest[0]
    (folder / first["after"]).unlink()
    Image.new("RGB", (8, 8)).save(folder / "stray.webp", "WEBP")
    Image.new("RGB", (10, 10)).save(folder / manifest[1]["after"], "WEBP")
    problems = "\n".join(examples.check(folder))
    assert f"{first['after']} is missing" in problems
    assert "stray.webp is in the examples folder but in no example" in problems
    assert f"{manifest[1]['after']} is 10 x 10" in problems


def test_the_check_wants_provenance(tmp_path: Path) -> None:
    folder = tmp_path / "examples"
    shutil.copytree(examples.EXAMPLES_DIR, folder)
    manifest_path = folder / examples.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest[0]["source"]["author"] = ""
    manifest[0]["made"]["settings"] = ""
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    problems = "\n".join(examples.check(folder))
    assert "the source has no author" in problems
    assert "made.settings is empty" in problems


@pytest.mark.parametrize(
    ("mode", "options"),
    [("RGB", {"quality": 80}), ("RGBA", {"quality": 80}), ("RGB", {"lossless": True})],
)
def test_webp_size_reads_lossy_alpha_and_lossless_files(tmp_path, mode, options) -> None:
    path = tmp_path / "picture.webp"
    Image.new(mode, (321, 123)).save(path, "WEBP", **options)
    assert examples.webp_size(path.read_bytes()) == (321, 123)


def test_detail_box_keeps_the_detail_inside_the_picture() -> None:
    # A 4x upscaler shows 156 x 98 input pixels at 624 x 390; a focus at the edge is moved in.
    assert examples.detail_box((1000, 750), [0.5, 0.5], (624, 390), 4) == (422, 326, 156, 98)
    assert examples.detail_box((1000, 750), [1.0, 0.0], (624, 390), 4) == (844, 0, 156, 98)
    with pytest.raises(examples.ExampleError):
        examples.detail_box((100, 100), [0.5, 0.5], (624, 390), 1)


def _copy_with(tmp_path: Path, change) -> list[str]:
    """The check's problems for a copy of the shipped folder whose manifest ``change`` edits."""
    folder = tmp_path / "examples"
    shutil.copytree(examples.EXAMPLES_DIR, folder)
    manifest_path = folder / examples.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    change(manifest)
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return examples.check(folder)


def test_the_check_wants_notes_as_a_list_and_no_bracket_in_the_settings(tmp_path) -> None:
    def change(manifest):
        manifest[0]["made"]["settings"] += " (reduced by us)"
        del manifest[0]["made"]["notes"]

    problems = "\n".join(_copy_with(tmp_path, change))
    assert "made.settings holds a bracket" in problems
    assert "made.notes must be a list" in problems


def test_the_check_wants_the_prompt_of_an_edit_example(tmp_path) -> None:
    def change(manifest):
        edit = dict(manifest[0], id="flux2_klein_4b_q4_0", model_id="flux2_klein_4b_q4_0")
        edit["kind"] = "edit"
        edit["made"] = dict(edit["made"], prompt_title="Colour", base_model_id=edit["id"])
        manifest.append(edit)

    problems = "\n".join(_copy_with(tmp_path, change))
    assert "'flux2_klein_4b_q4_0': an edit example needs made.prompt" in problems
    assert "made.prompt_title" not in problems


def test_the_check_validates_variant_after_pictures_and_settings(tmp_path: Path) -> None:
    folder = tmp_path / "examples"
    shutil.copytree(examples.EXAMPLES_DIR, folder)
    manifest_path = folder / examples.MANIFEST_NAME
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    kandinsky = next(entry for entry in manifest if entry["id"] == "kandinsky_imagesr_2_q8")
    assert "kandinsky-imagesr-2-q8-faithful-after.webp" in examples.entry_names(kandinsky)
    assert "kandinsky-imagesr-2-q8-creative-after.webp" in examples.entry_names(kandinsky)

    (folder / "kandinsky-imagesr-2-q8-creative-after.webp").unlink()
    kandinsky["variants"][0]["settings"] += " (bad note)"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    problems = "\n".join(examples.check(folder))
    assert "kandinsky-imagesr-2-q8-creative-after.webp is missing" in problems
    assert "variant settings holds a bracket" in problems


def _entry(model_id: str, before: str, **made) -> dict:
    return {
        "id": model_id,
        "model_id": model_id,
        "before": before,
        "width": 624,
        "height": 390,
        "view": "whole",
        "made": made,
    }


def test_a_family_with_two_before_pictures_is_named_with_both() -> None:
    listed = [
        examples.Listed("small", "edit", "S", {"family": "f"}, ()),
        examples.Listed("large", "edit", "L", {"family": "f"}, ()),
        examples.Listed("alone", "edit", "A", {"family": "g"}, ()),
    ]
    shared = {"small": _entry("small", "edit-before.webp")}
    shared["large"] = _entry("large", "edit-before.webp")
    assert examples.family_problems(listed, shared) == []
    shared["large"] = _entry("large", "other-before.webp")
    problems = examples.family_problems(listed, shared)
    assert len(problems) == 1
    assert "small: edit-before.webp" in problems[0] and "large: other-before.webp" in problems[0]


def test_an_add_on_shows_the_before_picture_of_the_model_it_ran_with() -> None:
    entries = {
        "model": _entry("model", "edit-before.webp", base_model_id="model"),
        "addon": _entry("addon", "speed-before.webp", base_model_id="model"),
    }
    problems = examples.family_problems([], entries)
    assert problems == [
        "example 'addon' ran with model but shows another before picture "
        "(speed-before.webp, edit-before.webp)"
    ]


def test_every_workflow_card_names_an_example_in_the_manifest() -> None:
    workflows = json.loads(
        (ROOT / "desktop" / "src-tauri" / "resources" / "workflows.json").read_text("utf-8")
    )
    manifest = json.loads((examples.EXAMPLES_DIR / examples.MANIFEST_NAME).read_text("utf-8"))
    ids = {entry["id"] for entry in manifest}
    for workflow in workflows["workflows"]:
        assert workflow["example"] in ids, workflow["id"]


def test_a_detail_is_saved_at_88_and_a_whole_view_at_82(tmp_path, monkeypatch) -> None:
    saved: dict[str, tuple[int, bool]] = {}
    monkeypatch.setattr(examples, "EXAMPLES_DIR", tmp_path)
    monkeypatch.setattr(
        examples,
        "save_webp",
        lambda image, path, quality, lossless=False: saved.update({path.name: (quality, lossless)}),
    )
    monkeypatch.setattr(examples, "source_path", lambda source, cache: tmp_path / "source.png")
    monkeypatch.setattr(examples, "device_name", lambda device: "Test (cpu)")
    picture = examples.Picture(Image.new("RGB", (1000, 750)), notes=["reduced by us"])
    result = examples.Result(
        picture,
        Image.new("RGB", (1000, 750)),
        Image.new("RGB", (1000, 750)),
        1,
        (100, 100, 624, 390),
        (0, 0, 1000, 750),
        ["reduced by us"],
    )
    monkeypatch.setattr(examples, "run_picture", lambda run, source, folder, display: result)
    recipes = examples.load_recipes()
    recipe = next(recipe for recipe in recipes["recipes"] if recipe["id"] == "colour")
    catalog = {item.model_id: item for item in examples.list_catalog()}
    run = examples.Run(
        catalog["ddcolor_modelscope"], recipe, catalog, [tmp_path], tmp_path, "cpu", 60, ""
    )
    entry = examples.make_example(run, examples.load_sources(), tmp_path, recipes["output"])
    assert saved == {
        "colour-before.webp": (88, False),
        "ddcolor-modelscope-after.webp": (88, False),
        "colour-whole-before.webp": (82, False),
        "ddcolor-modelscope-whole-after.webp": (82, False),
    }
    assert entry["made"]["settings"] == "Same size · Colour · DDColor"
    assert entry["made"]["notes"] == ["reduced by us"]
    assert entry["id"] == entry["model_id"] == "ddcolor_modelscope"
    assert (entry["whole"]["width"], entry["whole"]["height"]) == (520, 390)


def test_measure_reads_the_newest_speed_of_the_model_from_the_speed_table(tmp_path) -> None:
    table = tmp_path / "speeds.json"
    entry = {"backend": "mps", "precision": "fp16", "request": "mps|auto|ane"}
    table.write_text(
        json.dumps(
            {
                "version": 1,
                "entries": {
                    "a": {**entry, "subject": "span_photo_x4", "seconds": 0.5, "updated": 1},
                    "b": {**entry, "subject": "span_photo_x4", "seconds": 0.25, "updated": 2},
                    "c": {
                        **entry,
                        "subject": "span_photo_x4+hat_s_x4_face",
                        "seconds": 9.0,
                        "updated": 3,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    newest = examples.measured_entry(table, "span_photo_x4")
    assert newest is not None
    assert (newest["seconds"], newest["backend"]) == (0.25, "mps")
    assert examples.measured_entry(table, "hat_s_x4") is None
    assert examples.measured_entry(tmp_path / "missing.json", "span_photo_x4") is None


# --- --measure --------------------------------------------------------------------------------


def _measure_without_running(monkeypatch, tmp_path, *extra: str) -> list[str]:
    """`--measure --only span_photo_x4` over an empty models folder, with the worker, the
    picture and the run stubbed out (the run fails at once). Returns the models downloaded."""
    fetched: list[str] = []
    # Windows has no load average; the measurement reads it around each run.
    monkeypatch.setattr(examples.os, "getloadavg", lambda: (0.5, 0.5, 0.5), raising=False)
    monkeypatch.setattr(
        examples, "download", lambda listed, model_dirs: fetched.append(listed.model_id)
    )

    class Idle:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def close(self) -> None:
            pass

    def fail(*args, **kwargs):
        raise examples.ExampleError("stub")

    monkeypatch.setattr(examples, "Worker", Idle)
    monkeypatch.setattr(examples, "source_path", lambda source, cache: tmp_path / "source.png")
    monkeypatch.setattr(
        examples,
        "make_input",
        lambda recipe, source_file: type("Picture", (), {"image": Image.new("RGB", (8, 8))})(),
    )
    monkeypatch.setattr(examples, "run_image", fail)
    models = tmp_path / "models"
    models.mkdir()
    examples.main(
        [
            "--measure",
            "--only",
            "span_photo_x4",
            "--models-dir",
            str(models),
            "--work-dir",
            str(tmp_path / "work"),
            "--device",
            "cpu",
            *extra,
        ]
    )
    return fetched


def test_measure_with_download_fetches_the_missing_models_before_measuring(
    monkeypatch, tmp_path
) -> None:
    fetched = _measure_without_running(monkeypatch, tmp_path, "--download")
    # The reference is measured with every model, so it is fetched too.
    assert fetched == ["realesrgan_x4plus", "span_photo_x4"]


def test_measure_without_download_fetches_nothing(monkeypatch, tmp_path) -> None:
    assert _measure_without_running(monkeypatch, tmp_path) == []


MEASURE_PS = [
    "  101 /bin/zsh -l",
    "  202 bash -c nice -n 10 .venv/bin/python scripts/make_model_examples.py --measure --repeat 3",
    "  203 /usr/bin/ssh host python scripts/make_model_examples.py --measure",
    "  204 tail -f logs/make_model_examples.py --measure.log",
    "  205 uv run python scripts/make_model_examples.py --measure",
    "  206 /usr/bin/python3 scripts/make_model_examples.py --check",
    "  207 python -c print('scripts/make_model_examples.py --measure')",
]


def test_a_wrapping_shell_or_other_command_is_not_another_measuring_process() -> None:
    assert examples.other_measuring_process(MEASURE_PS, own_pid=999) is False


@pytest.mark.parametrize(
    "command",
    [
        ".venv/bin/python scripts/make_model_examples.py --measure --wait-quiet",
        "/opt/homebrew/bin/python3.14 -u /x/scripts/make_model_examples.py --repeat 3 --measure",
        "/Library/Frameworks/Python.framework/Versions/3.14/Resources/Python.app/Contents/"
        "MacOS/Python scripts/make_model_examples.py --measure",
    ],
)
def test_a_python_process_running_the_script_with_measure_is_one(command: str) -> None:
    assert examples.other_measuring_process([*MEASURE_PS, f"  300 {command}"], own_pid=999)
    # This process itself is never counted.
    assert examples.other_measuring_process([*MEASURE_PS, f"  300 {command}"], own_pid=300) is False


def test_quiet_load_is_not_held_up_by_the_shell_that_wraps_the_measurement(monkeypatch) -> None:
    """The wrapping `bash -c "... make_model_examples.py --measure ..."` of this very run shows
    the script and --measure in its command line; only a second python process is "busy"."""
    ps = "\n".join(
        ["  PID COMMAND", *MEASURE_PS, "  4242 python scripts/make_model_examples.py --measure"]
    )
    own = subprocess.CompletedProcess([], 0, stdout=ps, stderr="")
    monkeypatch.setattr(examples.subprocess, "run", lambda *args, **kwargs: own)
    monkeypatch.setattr(examples.os, "getloadavg", lambda: (0.5, 0.5, 0.5), raising=False)
    monkeypatch.setattr(examples.os, "getpid", lambda: 4242)

    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        assert len(waits) < 3, "still waiting for a process that is not another measurement"

    monkeypatch.setattr(examples.time, "sleep", sleep)
    assert examples.quiet_load() == 0.5
    # Two quiet checks in a row, 30 s apart: one wait, not the endless wait of a busy machine.
    assert waits == [30]


def test_edit_job_forwards_accept_terms_only_when_requested(tmp_path) -> None:
    listed = {item.model_id: item for item in examples.list_catalog()}
    flux3 = listed["flux3_image_klein_q4_k_m"]
    bundle = tmp_path / flux3.fields["family"]
    bundle.mkdir(parents=True)
    for entry in flux3.files:
        file_path = bundle / entry["filename"]
        file_path.write_bytes(b"")
        examples.os.truncate(file_path, entry["size_bytes"])
    recipe = examples.recipe_for(flux3, examples.load_recipes())
    assert recipe is not None

    default_run = examples.Run(flux3, recipe, listed, [tmp_path], tmp_path, "mps", 60.0, "/bin/sd")
    assert (
        examples.edit_job(default_run, tmp_path / "in.png", tmp_path / "out.png")["accepted_terms"]
        is False
    )

    accepted_run = examples.Run(
        flux3, recipe, listed, [tmp_path], tmp_path, "mps", 60.0, "/bin/sd", accept_terms=True
    )
    assert (
        examples.edit_job(accepted_run, tmp_path / "in.png", tmp_path / "out.png")["accepted_terms"]
        is True
    )


def test_every_flux3_image_klein_example_carries_the_ai_edited_label() -> None:
    manifest = examples.load_json(examples.EXAMPLES_DIR / examples.MANIFEST_NAME)
    flux3 = [entry for entry in manifest if entry["model_id"].startswith("flux3_image_klein_")]
    assert flux3, "expected at least one FLUX.3 Image Klein example in examples.json"
    for entry in flux3:
        assert entry["alt"].startswith("AI-edited example:")
        assert entry["made"]["settings"].endswith(" · AI-edited")
