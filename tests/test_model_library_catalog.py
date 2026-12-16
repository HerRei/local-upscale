"""Model-library metadata: catalog fields, rights policy, and the desktop export."""

from __future__ import annotations

import importlib.util
from dataclasses import replace
from pathlib import Path

from localsr.core.model_catalog import CATALOG_BY_ID, MODEL_CATALOG, CatalogModel, ModelPurpose
from localsr.core.presets import PresetMode, rank_models_for_preset, select_model_for_preset

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "export_desktop_catalog", ROOT / "scripts" / "export_desktop_catalog.py"
)
assert SPEC and SPEC.loader
exporter = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(exporter)


def test_every_catalog_model_has_a_role_and_a_stage() -> None:
    for model in MODEL_CATALOG:
        assert model.role, model.model_id
        if ModelPurpose.BACKGROUND in model.purposes:
            assert model.stage_kind == "background" and not model.fixes
            continue
        if ModelPurpose.INPAINT in model.purposes:
            assert model.stage_kind == "inpaint" and not model.fixes
            continue
        if ModelPurpose.LOWLIGHT in model.purposes:
            assert model.stage_kind == "lowlight" and not model.fixes and not model.content
            continue
        if ModelPurpose.FACE_RECOVERY in model.purposes:
            assert model.stage_kind == "face_recovery" and not model.fixes and not model.content
            continue
        if ModelPurpose.DIAGNOSIS in model.purposes:
            assert model.stage_kind == "diagnosis" and not model.fixes and not model.content
            continue
        if ModelPurpose.RAWDENOISE in model.purposes:
            assert model.stage_kind == "rawdenoise" and not model.fixes and not model.content
            continue
        assert model.stage_kind in {"upscale", "deblock", "restore"}, model.model_id
        if model.native_scale > 1:
            assert model.stage_kind == "upscale"
        else:
            assert model.stage_kind in {"deblock", "restore"}
            assert model.fixes, f"{model.model_id} must serve at least one Fix chip"


def test_fix_chips_map_to_the_expected_checkpoints() -> None:
    assert CATALOG_BY_ID.get("fbcnn_color").fixes == ("jpeg",)
    assert CATALOG_BY_ID.get("nafnet_gopro_deblur").fixes == ("blur",)
    assert CATALOG_BY_ID.get("denoise_realplksr_1x").fixes == ("noise",)
    assert CATALOG_BY_ID.get("nafnet_sidd_width64").fixes == ("noise",)
    assert CATALOG_BY_ID.get("ddcolor_modelscope").fixes == ("colour",)
    assert CATALOG_BY_ID.get("span_photo_x4").fixes == ()


def test_rights_status_is_separate_from_support_tier() -> None:
    manifest = exporter.build_manifest()
    by_id = {entry["model_id"]: entry for entry in manifest["models"]}
    assert manifest["schema_version"] == 4

    # The Best preset's model is supported; Labs is validation only, separate from rights.
    best = by_id["realplksr_nomoswebphoto_x4"]
    assert best["support_tier"] == "supported"
    assert best["rights_status"] == "attribution"
    assert best["automated_download_allowed"] is True

    # No checkpoint with unresolved rights ships in the catalog.
    assert all(entry["rights_status"] != "unresolved" for entry in manifest["models"])
    assert "hat_l_x4_face" not in by_id and "hat_s_x4_face" not in by_id

    # Low light is a Labs step; its model's rights are verified (MIT) and it downloads itself.
    lowlight = by_id["cidnet_lowlight"]
    assert lowlight["support_tier"] == "labs" and lowlight["rights_status"] == "verified"
    assert lowlight["automated_download_allowed"] is True and lowlight["preset_eligible"] is False
    assert lowlight["purposes"] == ["lowlight"] and lowlight["stage"] == "lowlight"

    # RAW denoise is a Labs step too; its models are MIT and verified, and never a preset pick.
    for model_id in (
        "rawdenoise_treenet",
        "rawdenoise_treenet_xtrans",
    ):
        rawdenoise = by_id[model_id]
        assert rawdenoise["support_tier"] == "labs" and rawdenoise["rights_status"] == "verified"
        assert rawdenoise["preset_eligible"] is False and rawdenoise["stage"] == "rawdenoise"
        assert rawdenoise["purposes"] == ["rawdenoise"]

    for entry in manifest["models"]:
        assert entry["display_name"] and " — " not in entry["display_name"]
        assert "4x" not in entry["display_name"]
        assert entry["role"]
        assert entry["availability"] in {"available", "coming_soon"}
        assert entry["stage"] in {
            "upscale",
            "deblock",
            "restore",
            "rawdenoise",
            "background",
            "inpaint",
            "lowlight",
            "face_recovery",
            "diagnosis",
            "text",
            "astro",
            "raw",
        }
        assert set(entry["fixes"]) <= {"noise", "jpeg", "blur", "colour"}
        assert set(entry["content"]) <= {
            "photo",
            "illustration",
            "film",
            "old_video",
            "face",
            "scans",
            "astro",
            "raw",
        }
        assert entry["rights_status"] in {"verified", "attribution", "unresolved", "non_commercial"}
    for entry in manifest["step_downloads"]:
        assert entry["stage"] != "face_restore", entry["model_id"]


def test_every_desktop_catalog_entry_has_a_source_and_license_name() -> None:
    manifest = exporter.build_manifest()
    entries = [
        *manifest["models"],
        *manifest["video_models"],
        *manifest["interpolation_models"],
    ]
    for entry in entries:
        assert entry["source_url"].startswith("https://"), entry["model_id"]
        assert entry["author"].strip(), entry["model_id"]
        assert entry["license_name"].strip(), entry["model_id"]


def test_display_names_read_like_the_library_rows() -> None:
    assert CATALOG_BY_ID.get("realplksr_nomoswebphoto_x4").display_name == (
        "RealPLKSR ×4 NomosWebPhoto"
    )
    assert CATALOG_BY_ID.get("span_photo_x4").display_name == "SPAN ×4 NomosUni"
    assert CATALOG_BY_ID.get("hat_l_x4_imagenet").display_name == "HAT-L ×4 ImageNet"
    assert CATALOG_BY_ID.get("fbcnn_color").display_name == "FBCNN Color"


def test_presets_skip_checkpoints_with_unresolved_rights() -> None:
    base = CATALOG_BY_ID.get("realplksr_nomoswebphoto_x4")
    assert base is not None
    tempting = replace(
        base,
        model_id="tempting_unverified_x4",
        quality_tier=base.quality_tier,
        speed_tier=base.speed_tier,
        size_bytes=base.size_bytes + 1,
        license_name="Checkpoint rights unverified",
        commercial_use_status="unclear",
    )
    catalog: tuple[CatalogModel, ...] = (*MODEL_CATALOG, tempting)
    ranked = rank_models_for_preset(catalog, PresetMode.BEST_UPSCALE, purpose=ModelPurpose.PHOTO)
    assert all(model.model_id != "tempting_unverified_x4" for model in ranked)
    assert select_model_for_preset(catalog, PresetMode.BEST_UPSCALE).model_id == base.model_id


def test_face_purpose_never_selects_an_unclear_rights_checkpoint() -> None:
    selected = select_model_for_preset(MODEL_CATALOG, PresetMode.QUICK_UPSCALE, purpose="face")
    assert selected.commercial_use_status == "allowed"
    assert ModelPurpose.FACE not in selected.purposes


def test_models_that_are_sizes_of_one_design_share_a_family_and_name_their_size() -> None:
    from localsr.core.model_catalog import MODEL_CATALOG, VIDEO_MODEL_CATALOG

    for catalog in (MODEL_CATALOG, VIDEO_MODEL_CATALOG):
        families: dict[str, list[str]] = {}
        for model in catalog:
            if model.family:
                families.setdefault(model.family, []).append(model.model_id)
        for family, members in families.items():
            sized = [m for m in catalog if m.family == family]
            if len(members) >= 2:
                assert all(m.variant for m in sized), family
                assert len({m.variant for m in sized}) == len(sized), family
            else:
                # A family of one has no sizes to name.
                assert not any(m.variant for m in sized if m.model_id == members[0]), family
    by_id = {m.model_id: m for m in MODEL_CATALOG}
    assert (by_id["hat_s_x4"].family, by_id["hat_s_x4"].variant) == ("hat", "Small")
    assert (by_id["hat_l_x4_imagenet"].family, by_id["hat_l_x4_imagenet"].variant) == (
        "hat",
        "Large",
    )


def test_relative_time_is_a_measured_weight_that_defaults_to_not_measured() -> None:
    from scripts.export_desktop_catalog import build_manifest

    # Until a model has been measured against Real-ESRGAN x4 it carries 0: no estimate.
    assert all(model.relative_time >= 0 for model in MODEL_CATALOG)
    exported = {entry["model_id"]: entry for entry in build_manifest()["models"]}
    assert exported["hat_s_x4"]["relative_time"] == CATALOG_BY_ID["hat_s_x4"].relative_time
    assert all("relative_time" in entry for entry in exported.values())


def test_export_desktop_catalog_check_catches_stale_en_locale_model_copy(tmp_path: Path) -> None:
    import json
    import subprocess
    import sys

    en_source = ROOT / "desktop" / "src" / "locales" / "en.json"
    en_data = json.loads(en_source.read_text(encoding="utf-8"))
    en_data["modelCatalog.span_photo_x4.description"] = "Stale English description."
    stale_en = tmp_path / "en.json"
    stale_en.write_text(json.dumps(en_data, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "export_desktop_catalog.py"),
            "--check",
            "--en-locale",
            str(stale_en),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 1
    assert "modelCatalog.span_photo_x4.description" in result.stderr

    ok = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "export_desktop_catalog.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
