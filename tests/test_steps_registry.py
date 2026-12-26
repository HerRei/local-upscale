"""Step registry contract and desktop export synchronization."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_step_registry_matches_current_pipeline_and_catalog() -> None:
    from localsr.core.model_catalog import MODEL_CATALOG
    from localsr.core.pipeline import FIX_KINDS, MAX_FIX_STAGES
    from localsr.core.steps import (
        ALL_FIX_CHIPS,
        DEFAULT_FIX_ORDER,
        FIX_STAGE_KINDS,
        IMAGE_PIPELINE_STAGE_KINDS,
        LIMITS,
        PHASES,
        REQUIRED_STEP_FEATURES,
        STEPS,
        STEPS_BY_ID,
        parameter_for,
    )
    from localsr.worker.server import _engine_features

    assert len(STEPS_BY_ID) == len(STEPS)
    for step in STEPS:
        assert step.phase in PHASES, step.id
        assert set(step.media) <= {"image", "video"}, step.id
        assert step.media, step.id

    fix_chip_order = tuple(
        step.fix_kind
        for step in sorted(
            (s for s in STEPS if s.is_fix_stage),
            key=lambda s: s.fix_chip_order if s.fix_chip_order is not None else s.order,
        )
        if step.fix_kind is not None
    )
    recipe_stage_kinds = frozenset(
        step.stage_kind for step in STEPS if step.in_recipe_stages and step.stage_kind is not None
    )

    assert FIX_KINDS == frozenset({"blur", "jpeg", "noise", "colour"})
    assert DEFAULT_FIX_ORDER == ("jpeg", "noise", "blur", "colour")
    assert fix_chip_order == ("noise", "blur", "jpeg", "colour")
    assert set(ALL_FIX_CHIPS) == {"blur", "jpeg", "noise", "colour"}
    assert MAX_FIX_STAGES == 4
    assert LIMITS.max_fix_stages == 4
    assert LIMITS.max_fix_chips == 4
    assert LIMITS.max_face_stages == 0
    assert "face_restore" not in STEPS_BY_ID
    assert LIMITS.max_recipe_stages == 5
    assert LIMITS.max_image_pipeline_stages == 5
    assert LIMITS.max_upscale_prefix_stages == 4
    assert LIMITS.max_denoise_prefix_stages == 3
    assert LIMITS.max_video_upscale_prefix_stages == 3
    assert LIMITS.multi_fix_feature == "image_multi_fix"

    assert FIX_STAGE_KINDS == frozenset({"deblock", "restore"})
    assert IMAGE_PIPELINE_STAGE_KINDS == frozenset({"deblock", "restore", "upscale"})
    assert recipe_stage_kinds == frozenset({"deblock", "restore", "upscale", "video"})

    assert STEPS_BY_ID["jpeg"].stage_kind == "deblock"
    for fix in ("blur", "noise", "colour"):
        assert STEPS_BY_ID[fix].stage_kind == "restore"

    for model in MODEL_CATALOG:
        if model.stage_kind == "background":
            assert any(step.model_task in model.purposes for step in STEPS if step.model_task)
        elif model.stage_kind == "inpaint":
            # Dust & scratches runs it when the host names it on the repair stage.
            assert model.model_id == "migan" and STEPS_BY_ID["repair"].requires_mask
        elif model.stage_kind == "lowlight":
            # Low light's own model, named by the step stage.
            assert model.model_id == "cidnet_lowlight" and STEPS_BY_ID["lowlight"].needs_model
        elif model.stage_kind == "face_recovery":
            # Faces' own model, named by the step stage.
            assert model.model_id == "localsr_faces_x1" and STEPS_BY_ID["faces"].needs_model
        elif model.stage_kind == "diagnosis":
            # Suggestions' own photo-check model, never an image-pipeline stage.
            assert model.model_id == "localsr_diagnosis_v2" and not model.preset_eligible
        elif model.stage_kind == "rawdenoise":
            # RAW denoise's TreeNet models, named by the step stage and run on ONNX Runtime.
            assert model.model_id.startswith("rawdenoise_treenet")
            assert STEPS_BY_ID["raw_denoise"].model_task == "rawdenoise"
        else:
            assert model.stage_kind in IMAGE_PIPELINE_STAGE_KINDS, model.model_id
        assert set(model.fixes) <= FIX_KINDS, model.model_id

    features = set(_engine_features())
    assert LIMITS.multi_fix_feature in features
    from localsr.core.edition import INTEL_MAC_MISSING_FEATURES, is_intel_mac_edition

    absent = set(INTEL_MAC_MISSING_FEATURES) if is_intel_mac_edition() else set()
    for feature in REQUIRED_STEP_FEATURES:
        assert (feature in features) is (feature not in absent), feature

    assert parameter_for("deflicker", "deflicker_window").minimum == 1
    assert parameter_for("deflicker", "deflicker_window").maximum == 9
    assert parameter_for("interpolate", "interpolation").choices == (
        "off",
        "x2",
        "x4",
        "fps60",
        "fps120",
    )
    assert parameter_for("interpolate", "interpolation_order").choices == (
        "after_upscale",
        "before_upscale",
    )
    assert parameter_for("edit", "max_dimension").int_choices == (512, 768, 1024)
    assert parameter_for("edit", "steps").minimum == 1
    assert parameter_for("edit", "steps").maximum == 60
    assert parameter_for("edit", "steps").ui_minimum == 0


def test_exported_desktop_steps_json_is_in_sync() -> None:
    spec = importlib.util.spec_from_file_location(
        "export_desktop_steps", ROOT / "scripts" / "export_desktop_steps.py"
    )
    assert spec and spec.loader
    exporter = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = exporter
    spec.loader.exec_module(exporter)

    manifest = exporter.build_manifest()
    shipped_path = ROOT / "desktop" / "src-tauri" / "resources" / "steps.json"
    assert shipped_path.is_file(), "missing desktop/src-tauri/resources/steps.json"
    assert shipped_path.read_text(encoding="utf-8") == exporter.encoded_manifest()
    assert json.loads(shipped_path.read_text(encoding="utf-8")) == manifest


def test_generic_step_params_validator_with_test_only_modelless_step() -> None:
    from localsr.core.steps import StepDefinition, StepParameter, validate_step_params

    test_step = StepDefinition(
        id="test_tint",
        media=("image",),
        phase="grade",
        order=10,
        needs_model=False,
        supports_mask=True,
        in_image_pipeline=True,
        stage_kind="test_tint",
        parameters=(
            StepParameter(name="amount", kind="number", minimum=0.0, maximum=1.0, required=True),
            StepParameter(name="passes", kind="int", minimum=1, maximum=4, default=1),
            StepParameter(name="mode", kind="choice", choices=("add", "multiply"), default="add"),
            StepParameter(name="bucket", kind="int_choice", int_choices=(8, 16, 32), default=16),
            StepParameter(name="clamp", kind="bool", default=True),
            StepParameter(name="label", kind="str", nullable=True, default=None),
        ),
    )

    validated = validate_step_params(
        test_step,
        {
            "amount": 0.5,
            "passes": 2,
            "mode": "multiply",
            "bucket": 32,
            "clamp": False,
            "label": None,
        },
    )
    assert validated["amount"] == 0.5

    # Missing required parameter or None when not nullable must fail.
    for bad in (
        None,
        {},
        {"amount": None},
        {"amount": -0.1},
        {"amount": 1.1},
        {"amount": float("nan")},
        {"amount": True},
        {"amount": "0.5"},
        {"amount": 0.5, "passes": 0},
        {"amount": 0.5, "passes": 5},
        {"amount": 0.5, "passes": 1.5},
        {"amount": 0.5, "passes": True},
        {"amount": 0.5, "mode": "screen"},
        {"amount": 0.5, "bucket": 12},
        {"amount": 0.5, "bucket": True},
        {"amount": 0.5, "clamp": "yes"},
        {"amount": 0.5, "label": 42},
        {"amount": 0.5, "unknown": 1},
    ):
        try:
            validate_step_params(test_step, bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad!r}")


def test_deinterlace_is_a_video_geometry_step() -> None:
    from localsr.core.steps import STEPS_BY_ID, parameter_for

    step = STEPS_BY_ID["deinterlace"]
    assert step.media == ("video",)
    assert step.phase == "geometry" and step.in_image_pipeline
    assert not step.dev_only and not step.needs_model
    assert step.required_feature == "video_deinterlace"
    assert (
        parameter_for("deinterlace", "mode").default,
        parameter_for("deinterlace", "mode").choices,
    ) == ("frame", ("frame", "field", "film", "detect"))
    assert (
        parameter_for("deinterlace", "parity").default,
        parameter_for("deinterlace", "parity").choices,
    ) == ("auto", ("auto", "tff", "bff"))


def test_stabilise_is_a_shipped_video_geometry_step() -> None:
    from localsr.core.steps import REQUIRED_STEP_FEATURES, STEPS_BY_ID

    step = STEPS_BY_ID["stabilise"]
    assert step.media == ("video",)
    assert step.phase == "geometry" and step.in_image_pipeline
    assert step.order > STEPS_BY_ID["deinterlace"].order
    assert not step.dev_only and not step.needs_model
    assert step.required_feature == "video_stabilise"
    assert "video_stabilise" in REQUIRED_STEP_FEATURES


def test_repair_is_a_shipped_photo_cleanup_step() -> None:
    from localsr.core.model_catalog import MODEL_CATALOG
    from localsr.core.steps import REQUIRED_STEP_FEATURES, STEPS_BY_ID

    step = STEPS_BY_ID["repair"]
    assert step.media == ("image",)
    assert step.phase == "cleanup" and step.in_image_pipeline
    assert step.requires_mask and step.supports_mask
    assert not step.dev_only and not step.needs_model
    assert step.required_feature == "image_repair"
    assert "image_repair" in REQUIRED_STEP_FEATURES
    # Without a model it runs as before; with the catalog's inpainting model on the stage it
    # fills the wide marks with it. The desktop derives the engine feature from the step.
    assert step.model_task == "inpaint"
    assert [m.model_id for m in MODEL_CATALOG if step.model_task in m.purposes] == ["migan"]


def test_lowlight_is_a_photo_cleanup_step() -> None:
    from localsr.core.model_catalog import MODEL_CATALOG
    from localsr.core.steps import (
        LIMITS,
        REQUIRED_STEP_FEATURES,
        STEP_STAGE_IDS,
        STEPS_BY_ID,
        is_model_step_stage,
        parameter_for,
    )

    step = STEPS_BY_ID["lowlight"]
    assert step.media == ("image",) and step.label == "Low light"
    assert step.phase == "cleanup" and step.in_image_pipeline and not step.in_recipe_stages
    # After Dust & scratches (the marks are painted on the picture as it is), before the
    # background is found and before the fixes, which run in the next phase.
    assert STEPS_BY_ID["repair"].order < step.order < STEPS_BY_ID["remove_background"].order
    assert step.needs_model and step.model_task == "lowlight" and is_model_step_stage(step)
    assert not step.dev_only and step.supports_mask and not step.requires_mask
    assert not step.output_alpha
    assert step.required_feature == "image_lowlight" and "image_lowlight" in REQUIRED_STEP_FEATURES
    strength = parameter_for("lowlight", "lowlight_strength")
    assert (strength.kind, strength.default, strength.minimum, strength.maximum) == (
        "number",
        0.5,
        0.0,
        1.0,
    )
    assert [m.model_id for m in MODEL_CATALOG if step.model_task in m.purposes] == [
        "cidnet_lowlight"
    ]
    # Each added step runs at most once, so the bound grows with the step.
    assert "lowlight" in STEP_STAGE_IDS and LIMITS.max_step_stages == len(STEP_STAGE_IDS)


def test_default_fix_order_runs_jpeg_noise_blur_and_matches_desktop_export() -> None:
    from localsr.core.pipeline import _FIX_LIST_TEXT
    from localsr.core.steps import DEFAULT_FIX_ORDER

    assert DEFAULT_FIX_ORDER == ("jpeg", "noise", "blur", "colour")
    assert _FIX_LIST_TEXT == "jpeg, noise, blur or colour"

    shipped = json.loads(
        (ROOT / "desktop" / "src-tauri" / "resources" / "steps.json").read_text(encoding="utf-8")
    )
    desktop_fix_order = tuple(
        step["fix_kind"]
        for step in sorted(
            (s for s in shipped["steps"] if s["is_fix_stage"] and s["fix_kind"] is not None),
            key=lambda s: s["order"],
        )
    )
    assert desktop_fix_order == DEFAULT_FIX_ORDER
