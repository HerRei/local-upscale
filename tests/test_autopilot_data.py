"""Suggestions' planner table (docs/design/autopilot.md, 6.3, 6.4 and 11), held to the catalog and
the presets it was made for, and kept out of a release until the search has measured it."""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from localsr.core.model_catalog import CATALOG_BY_ID, MODEL_CATALOG, PENDING_DIAGNOSIS_MODEL

ROOT = Path(__file__).resolve().parents[1]
TABLE = ROOT / "desktop" / "src-tauri" / "resources" / "autopilot.json"
SPEC = importlib.util.spec_from_file_location(
    "export_autopilot", ROOT / "scripts" / "export_autopilot.py"
)
assert SPEC and SPEC.loader
export = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = export
SPEC.loader.exec_module(export)


def committed() -> dict:
    return json.loads(TABLE.read_text(encoding="utf-8"))


def test_the_committed_table_fits_the_catalog_and_the_presets():
    assert export.table_problems(committed()) == []


def test_an_unmeasured_table_is_the_pilot_export_exactly():
    table = committed()
    if table["measured"] is True:
        pytest.skip("the committed table is measured")
    assert TABLE.read_text(encoding="utf-8") == export.render(
        export.build_table(export.pilot_search())
    )
    assert table["source"].startswith("pilot prior, not measured")


def test_the_menu_is_the_first_releases():
    table = committed()
    # JPEG at Light, Medium and Full; each preset-eligible noise model at the same three.
    menu = {(plan["fix"], plan["model_id"], plan["strength"]) for plan in table["plans"]}
    noise_models = {"denoise_realplksr_1x", "nafnet_sidd_width64", "scunet_color_real_psnr"}
    assert menu == {("jpeg", "fbcnn_color", s) for s in (0.4, 0.7, 1.0)} | {
        ("noise", model, s) for model in noise_models for s in (0.4, 0.7, 1.0)
    }
    assert table["sizes"] == [1, 2, 4]
    assert {cell["size"] for cell in table["cells"]} <= {1, 2, 4}
    assert {cell["quality"] for cell in table["cells"]} == {"quick", "best"}
    assert all(cell["count"] >= table["min_count"] == 30 for cell in table["cells"])
    assert table["content"] == "photo"


def test_each_plan_costs_its_models_relative_time():
    for plan in committed()["plans"]:
        model = CATALOG_BY_ID[plan["model_id"]]
        assert plan["cost"] == model.relative_time > 0, plan["id"]
        assert plan["sha256"] == model.sha256


def test_the_baselines_are_the_presets_photo_upscalers():
    table = committed()
    found = {(entry["quality"], entry["size"]): entry["model_id"] for entry in table["baselines"]}
    quick = export.baseline(MODEL_CATALOG, "quick", 4).model_id
    best = export.baseline(MODEL_CATALOG, "best", 4).model_id
    assert found == {
        ("quick", 1): "",
        ("quick", 2): quick,
        ("quick", 4): quick,
        ("best", 1): "",
        ("best", 2): best,
        ("best", 4): best,
    }


def test_a_new_preset_eligible_fix_model_must_be_on_the_menu_or_left_out_with_a_reason():
    newcomer = replace(
        CATALOG_BY_ID["nafnet_sidd_width64"], model_id="noise_newcomer", sha256="b" * 64
    )
    problems = export.table_problems(committed(), MODEL_CATALOG + (newcomer,))
    assert problems == ["noise_newcomer (noise) is neither on the menu nor left out"]
    table = committed()
    table["left_out"].append({"model_id": "noise_newcomer", "reason": "not searched yet"})
    assert export.table_problems(table, MODEL_CATALOG + (newcomer,)) == []


def test_a_changed_model_file_or_preset_makes_the_table_stale():
    changed = replace(CATALOG_BY_ID["fbcnn_color"], sha256="c" * 64)
    catalog = tuple(changed if m.model_id == "fbcnn_color" else m for m in MODEL_CATALOG)
    problems = export.table_problems(committed(), catalog)
    assert any(problem.startswith("jpeg/fbcnn_color/") for problem in problems)
    slower = replace(CATALOG_BY_ID["localsr_quick_x4_v1"], speed_tier=1)
    catalog = tuple(slower if m.model_id == slower.model_id else m for m in MODEL_CATALOG)
    assert any("quick preset at 4x" in p for p in export.table_problems(committed(), catalog))


def _search() -> dict:
    return export.pilot_search()


def test_the_export_refuses_cells_that_do_not_fit_the_catalog():
    for change, message in (
        ({"sha256": "d" * 64}, "is not the catalog's file"),
        ({"size": 3}, "outside the first release"),
        ({"strength": 0.5}, "strength off the menu"),
        ({"fix": "blur"}, "outside the first release"),
        ({"noise": "heavy"}, "unknown level"),
        ({"chance_helps": 1.5}, "impossible values"),
        ({"model_id": "hat_s_x4", "sha256": CATALOG_BY_ID["hat_s_x4"].sha256}, "not a preset's"),
    ):
        search = _search()
        search["cells"][0].update(change)
        with pytest.raises(export.TableError, match=re.escape(message)):
            export.build_table(search)


def test_a_cell_of_fewer_than_thirty_pictures_is_left_empty():
    search = _search()
    search["cells"][0]["count"] = 29
    table = export.build_table(search)
    assert len(table["cells"]) == len(search["cells"]) - 1


def test_a_model_without_a_relative_time_cannot_be_on_a_menu():
    unmeasured = replace(CATALOG_BY_ID["fbcnn_color"], relative_time=0.0)
    catalog = tuple(unmeasured if m.model_id == "fbcnn_color" else m for m in MODEL_CATALOG)
    with pytest.raises(export.TableError, match="no relative_time"):
        export.build_table(_search(), catalog)
    assert {"model_id": "fbcnn_color", "reason": "no relative_time yet"} in export.pilot_search(
        catalog
    )["left_out"]


def test_every_model_the_table_names_has_a_complete_rights_row():
    desktop = {
        model["model_id"]: model
        for model in json.loads(
            (ROOT / "desktop/src-tauri/resources/model-catalog.json").read_text(encoding="utf-8")
        )["models"]
    }
    headings = [
        line
        for line in (ROOT / "docs" / "model-licenses.md").read_text(encoding="utf-8").splitlines()
        if line.startswith("### ")
    ]
    table = committed()
    named = {plan["model_id"] for plan in table["plans"]} | {
        entry["model_id"] for entry in table["baselines"] if entry["model_id"]
    }
    for model_id in named:
        row = desktop[model_id]
        assert re.fullmatch(r"[0-9a-f]{64}", row["sha256"]), model_id
        assert row["commercial_use_allowed"] is True, model_id
        assert isinstance(row["redistribution_allowed"], bool), model_id
        assert row["source_url"].startswith("https://") and row["license_url"], model_id
        assert any(f"`{model_id}`" in heading for heading in headings), model_id
    # The check model's own row, before its file exists.
    assert PENDING_DIAGNOSIS_MODEL.license_url and PENDING_DIAGNOSIS_MODEL.source_url
    assert PENDING_DIAGNOSIS_MODEL.commercial_use_status == "allowed"


def test_a_release_refuses_an_unmeasured_table(tmp_path, capsys):
    pilot = export.build_table(export.pilot_search())
    path = tmp_path / "autopilot.json"
    path.write_text(export.render(pilot), encoding="utf-8")
    assert export.release_problems(path)
    assert export.main(["--release-check", "--output", str(path)]) == 1
    assert "not measured yet" in capsys.readouterr().err
    measured = copy.deepcopy(pilot)
    measured["measured"] = True
    path.write_text(export.render(measured), encoding="utf-8")
    assert export.release_problems(path) == []
    assert export.main(["--release-check", "--output", str(path)]) == 0


def test_the_release_version_check_carries_the_refusal(tmp_path, monkeypatch):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        spec = importlib.util.spec_from_file_location(
            "check_release_version_for_autopilot", ROOT / "scripts" / "check_release_version.py"
        )
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    asked: list[Path] = []

    def refuse(path):
        asked.append(path)
        return ["autopilot.json is not measured yet"]

    monkeypatch.setattr(module, "autopilot_release_problems", refuse)
    with pytest.raises(ValueError, match="not measured yet"):
        module.check(None, ROOT)
    assert asked == [ROOT / "desktop/src-tauri/resources/autopilot.json"]
