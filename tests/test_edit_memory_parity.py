"""The window and the host read the engine's edit and Reflections memory numbers.

The engine (``core/edit_memory.py``, ``core/dereflect.py``) is the one place that works them
out. They reach the window in ``edit_catalog.json`` (``peak_unified_bytes``,
``peak_unified_quick_bytes``, ``min_unified_memory_gb``), and what the host and the window
recompute from that is checked against ``tests/fixtures/edit_memory_cases.json``, which the
Rust tests (``desktop/src-tauri/src/editing.rs``) and the TypeScript tests
(``desktop/src/lib/editMemoryParity.test.ts``) read. After changing ``edit_memory`` or
``dereflect.UNIFIED_PEAKS`` run

    PYTHONPATH=src .venv/bin/python scripts/refresh_edit_catalog.py --memory
"""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path

import pytest

from localsr.core import dereflect, edit_memory, image_edit
from localsr.core.edit_memory import GIB, EditMemory, plan_edit, with_addon

ROOT = Path(__file__).resolve().parents[1]
COMMAND = "PYTHONPATH=src .venv/bin/python scripts/refresh_edit_catalog.py --memory"


def _refresh():
    spec = importlib.util.spec_from_file_location(
        "refresh_edit_catalog", ROOT / "scripts" / "refresh_edit_catalog.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


REFRESH = _refresh()
RAW = json.loads(REFRESH.CATALOG_PATH.read_text(encoding="utf-8"))


def test_the_catalog_carries_the_engines_memory_numbers():
    fresh = copy.deepcopy(RAW)
    REFRESH.apply_memory(fresh)
    assert fresh == RAW, f"the catalog's memory numbers are stale; run {COMMAND}"


def test_the_parity_cases_are_current():
    expected = REFRESH.fixture_text(REFRESH.memory_cases(RAW))
    assert REFRESH.FIXTURE_PATH.read_text(encoding="utf-8") == expected, (
        f"edit_memory_cases.json is stale; run {COMMAND}"
    )
    cases = json.loads(expected)
    assert cases["mac_tiers"] == list(edit_memory.MAC_TIERS)
    assert cases["gpu_tiers"] == list(edit_memory.GPU_TIERS)


def test_a_changed_measurement_reaches_the_catalog_and_the_cases(monkeypatch):
    """Changing UNIFIED_PEAKS makes the committed numbers stale, and the refresh fixes them."""
    monkeypatch.setitem(dereflect.UNIFIED_PEAKS, "windowseat_q2", int(6.0 * GIB))
    fresh = copy.deepcopy(RAW)
    REFRESH.apply_memory(fresh)
    q2 = next(entry for entry in fresh if entry["model_id"] == "windowseat_q2")
    assert q2["peak_unified_bytes"] == int(6.0 * GIB * dereflect.UNIFIED_MARGIN)
    assert fresh != RAW
    assert REFRESH.fixture_text(REFRESH.memory_cases(RAW)) != (
        REFRESH.FIXTURE_PATH.read_text(encoding="utf-8")
    )
    monkeypatch.setattr(dereflect, "UNIFIED_PEAKS", {})
    unmeasured = copy.deepcopy(RAW)
    REFRESH.apply_memory(unmeasured)
    for entry in unmeasured:
        if entry.get("kind") == "step_model":
            assert "min_unified_memory_gb" not in entry and "peak_unified_bytes" not in entry


def _models():
    addon = image_edit.speed_addon("qwen-image-edit-2511", "lightning")
    for model in image_edit.edit_catalog():
        yield model, addon if model["family"] == addon["family"] else None


@pytest.mark.parametrize("quick", [False, True])
def test_the_published_peak_is_what_admission_asks_for(quick):
    """On a Mac of the bundle's size the engine's plan requires exactly the published peak."""
    for model, addon in _models():
        if quick and not addon:
            assert "peak_unified_quick_bytes" not in model
            continue
        run = with_addon(model, addon) if quick else model
        key = "peak_unified_quick_bytes" if quick else "peak_unified_bytes"
        tier = model["min_unified_memory_gb"]
        idle = EditMemory(tier * GIB, int(tier * 0.70 * GIB), unified=True)
        assert plan_edit(run, idle).required_ram == model[key], model["model_id"]


def test_the_published_reflections_peak_is_what_admission_asks_for():
    for entry in RAW:
        if entry.get("kind") != "step_model" or "peak_unified_bytes" not in entry:
            continue
        tier = entry["min_unified_memory_gb"]
        idle = EditMemory(tier * GIB, int(tier * 0.70 * GIB), unified=True)
        plan = dereflect.plan_dereflect(entry, idle)
        assert plan.required_ram == entry["peak_unified_bytes"], entry["model_id"]


def test_the_examples_of_the_review():
    peaks = {e["model_id"]: e for e in RAW if "peak_unified_bytes" in e}
    assert peaks["qwen_edit_2511_q6_k"]["peak_unified_quick_bytes"] / GIB == pytest.approx(
        21.04, abs=0.01
    )
    assert peaks["qwen_edit_2511_q3_k_s"]["peak_unified_quick_bytes"] / GIB == pytest.approx(
        13.22, abs=0.01
    )
    assert peaks["windowseat_q2"]["peak_unified_bytes"] / GIB == pytest.approx(7.85, abs=0.01)
