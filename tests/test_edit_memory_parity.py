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
_RAW_DOC = json.loads(REFRESH.CATALOG_PATH.read_text(encoding="utf-8"))
RAW = _RAW_DOC["models"] if isinstance(_RAW_DOC, dict) else _RAW_DOC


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
    """On a Mac of the bundle's size the engine's plan requires exactly the published peak
    (or the measured 8 GB tier need on an 8 GB Mac, and the published peak on 16 GB+)."""
    for model, addon in _models():
        if quick and not addon:
            assert "peak_unified_quick_bytes" not in model
            continue
        run = with_addon(model, addon) if quick else model
        key = "peak_unified_quick_bytes" if quick else "peak_unified_bytes"
        tier = model["min_unified_memory_gb"]
        idle = EditMemory(tier * GIB, int(tier * 0.70 * GIB), unified=True)
        if tier == 8 and model["model_id"] in edit_memory.MEASURED_UNIFIED_8GB_NEED:
            assert (
                plan_edit(run, idle).required_ram
                == (edit_memory.MEASURED_UNIFIED_8GB_NEED[model["model_id"]])
            ), model["model_id"]
            mac16 = EditMemory(16 * GIB, int(16 * 0.70 * GIB), unified=True)
            assert plan_edit(run, mac16).required_ram == model[key], model["model_id"]
        else:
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
    # Reflections on a Mac: the 4.0 GiB budget the tile runs with plus the 5 % margin, for both
    # sizes (a tile took the same time at budgets of 2.1 to 7.85 GiB on a 16 GB M1 Pro).
    for model_id in ("windowseat_q2", "windowseat_q3"):
        assert peaks[model_id]["peak_unified_bytes"] / GIB == pytest.approx(4.2, abs=0.01)
        assert peaks[model_id]["min_unified_memory_gb"] == 16


def test_the_host_cases_are_what_the_engine_admits_beside_a_dedicated_gpu():
    """A CPU-only bundle is admitted in system memory (`_plan_on_host`): it needs exactly the
    published peak plus the host's reserve, whatever the card, and the window's fit labels and
    "needs N GB" follow from those two numbers."""
    cases = json.loads(REFRESH.FIXTURE_PATH.read_text(encoding="utf-8"))
    # CPU-route bundles (FLUX.2 klein 4B on a computer no GPU of which can edit) are admitted
    # the same way once the edit is asked for the CPU.
    cpu_only = {
        m["model_id"]: edit_memory.on_device(m, "cpu")
        for m in RAW
        if m.get("cpu_only") or m.get("cpu_fallback")
    }
    assert (
        set(cases["host_needs_gb"])
        == set(cpu_only)
        == {
            "mage_flow_edit_turbo_q6_k",
            "flux2_klein_4b_q4_0",
            "flux2_klein_4b_q8_0",
        }
    )
    assert len(cases["host_fits"]) >= 6
    for entry in cases["host_fits"]:
        model = cpu_only[entry["model_id"]]
        total = entry["ram_gb"] * GIB
        # A tiny card and a huge one: the card plays no part.
        for card in (4 * GIB, 24 * GIB):
            idle = EditMemory(total, total, gpu_total=card, gpu_free=card)
            if entry["fit"] == "too_heavy":
                with pytest.raises(MemoryError):
                    plan_edit(model, idle)
            else:
                plan = plan_edit(model, idle)
                # A CPU-route bundle needs its own CPU plan, not its Mac peak.
                expected = (
                    edit_memory.cpu_route_memory(model, 512)
                    if edit_memory.on_cpu_route(model)
                    else model["peak_unified_bytes"]
                )
                assert plan.required_ram == expected
                assert plan.reserve_ram == edit_memory.reserve_for(total)
                assert (plan.text_encoder, plan.vae) == ("cpu", "cpu")
    for model_id, gb in cases["host_needs_gb"].items():
        model = cpu_only[model_id]

        def admitted(size: int, model=model) -> bool:
            total = size * GIB
            try:
                plan_edit(model, EditMemory(total, total, gpu_total=8 * GIB, gpu_free=8 * GIB))
            except MemoryError:
                return False
            return True

        assert admitted(gb) and not admitted(gb - 1), model_id


def test_streamed_diffusion_enables_offload_without_charging_mmap_weights_as_ram():
    from localsr.core.edit_memory import GIB, EditMemory, plan_edit, with_addon
    from localsr.core.image_edit import edit_catalog, speed_addon

    model = next(m for m in edit_catalog() if m["model_id"] == "qwen_edit_2511_q2_k")
    addon = speed_addon(model["family"], "lightning")
    planned = with_addon(model, addon)
    memory = EditMemory(
        total_ram=16 * GIB,
        available_ram=int(11.2 * GIB),
        gpu_total=8 * GIB,
        gpu_free=7 * GIB,
    )
    plan = plan_edit(planned, memory)
    assert plan.offload
    assert plan.required_ram < next(
        f["size_bytes"] for f in model["files"] if f["role"] == "diffusion"
    )
