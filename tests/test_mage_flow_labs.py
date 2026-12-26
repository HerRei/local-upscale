"""Mage-Flow-Edit-Turbo is a Labs edit model (owner's decision, 24 Dec 2026).

Microsoft calls it research-only, LocalSR runs it without Microsoft's content screen, and it
was the automatic editor on every PC without a dedicated GPU. It now sits in Labs like
Kandinsky 5.0 I2I Lite: listed, chosen only on purpose, never the default, with a short
disclosure and the MIT attribution in the Model Library.
"""

from __future__ import annotations

import json
from pathlib import Path

from localsr.core import image_edit
from localsr.core.edit_memory import GIB, EditMemory

ROOT = Path(__file__).resolve().parents[1]
MAGE = "mage_flow_edit_turbo_q6_k"
CATALOGS = (
    ROOT / "src/localsr/core/edit_catalog.json",
    ROOT / "desktop/src-tauri/resources/edit-catalog.json",
)
# Microsoft's README, line 163 (https://github.com/microsoft/Mage/blob/main/README.md).
RESEARCH_ONLY = (
    "released for research purposes only and are not intended for product or service deployment"
)


def _mage(path: Path) -> dict:
    raw = json.loads(path.read_text(encoding="utf-8"))
    models = raw["models"] if isinstance(raw, dict) else raw
    return next(model for model in models if model["model_id"] == MAGE)


def test_both_catalogs_list_mage_in_labs_with_mit_attribution() -> None:
    for path in CATALOGS:
        mage = _mage(path)
        assert mage["support_tier"] == "labs", path
        assert mage["license_name"] == "MIT", path
        assert mage["attribution_required"] is True, path
        assert mage["commercial_use_allowed"] is False, path
        assert mage["terms_acceptance_required"] is False, path


def test_the_generator_writes_the_same_labs_entry() -> None:
    source = (ROOT / "scripts/refresh_edit_catalog.py").read_text(encoding="utf-8")
    after = source.split('"model_id": "mage_flow_edit_turbo_q6_k"', 1)[1]
    entry = after.split("models.append", 1)[0]
    assert '"support_tier": "labs"' in entry
    assert '"attribution_required": True' in entry
    assert '"commercial_use_allowed": False' in entry
    # The description is the catalog's, split over source lines.
    description = _mage(CATALOGS[0])["description"]
    joined = "".join(part for part in entry.split('"')[1::2])
    assert description.replace(" ", "") in joined.replace(" ", "")


def test_description_discloses_the_three_facts() -> None:
    for path in CATALOGS:
        text = _mage(path)["description"]
        assert f"“{RESEARCH_ONLY}”" in text, path
        assert "without Microsoft’s own content filter" in text, path
        assert "not endorsed by Microsoft" in text, path


def test_the_engine_never_picks_mage_by_itself_on_a_pc_without_a_gpu() -> None:
    memory = EditMemory(16 * GIB, int(11.2 * GIB))
    candidates = [{"model_id": m["model_id"]} for m in image_edit.edit_catalog()]
    for device in ("cpu", "dml:0", "xpu:0", "openvino:0"):
        results = image_edit.preview_edits(device, candidates, sampler=lambda _: memory)
        mage = next(row for row in results if row["model_id"] == MAGE)
        # It still runs when chosen ...
        assert mage["plan"] is not None, device
        # ... but is not automatic; FLUX.2 klein 4B Q4_0 takes the CPU route instead (lane 494).
        assert mage["automatic"] is False, device
        automatic_ids = [row["model_id"] for row in results if row["automatic"] and row["plan"]]
        assert automatic_ids == ["flux2_klein_4b_q4_0"], device

    # Beside a 2 GB GPU, klein does not take the CPU route and nothing is admitted on its own.
    small_gpu = EditMemory(16 * GIB, int(11.2 * GIB), gpu_total=2 * GIB, gpu_free=int(1.5 * GIB))
    gpu_results = image_edit.preview_edits("cuda:0", candidates, sampler=lambda _: small_gpu)
    mage_gpu = next(row for row in gpu_results if row["model_id"] == MAGE)
    assert mage_gpu["plan"] is not None
    assert mage_gpu["automatic"] is False
    assert not [row for row in gpu_results if row["automatic"] and row["plan"]]


def test_model_licenses_doc_marks_mage_labs_with_the_disclosure() -> None:
    doc = (ROOT / "docs/model-licenses.md").read_text(encoding="utf-8")
    entry = doc.split("- **Mage-Flow-Edit-Turbo**", 1)[1].split("\n- **", 1)[0]
    flat = " ".join(entry.split())
    assert "(`mage_flow_edit_turbo_q6_k`, Labs)" in flat
    assert RESEARCH_ONLY in flat
    assert "content filter" in flat
    assert "not endorsed by Microsoft" in flat
    assert "never auto-selects" in flat
    assert "Attribution is required" in flat
