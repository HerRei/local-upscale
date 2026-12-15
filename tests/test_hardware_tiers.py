"""Tests for scripts/hardware_tiers.py: hardware-tier audit matrix and drift checks."""

from __future__ import annotations

import csv
import io
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS_DIR = ROOT / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from localsr.core.image_edit import edit_catalog, step_models  # noqa: E402
from localsr.core.model_catalog import (  # noqa: E402
    AUDIO_MODEL_CATALOG,
    INTERPOLATION_MODEL_CATALOG,
    MODEL_CATALOG,
    PHOTO_MODEL_CATALOG,
    VIDEO_MODEL_CATALOG,
)


def _import_audit():
    import hardware_tiers

    return hardware_tiers


def test_machine_profiles_cover_all_required_tiers() -> None:
    ht = _import_audit()
    profiles = ht.build_machine_profiles()

    cuda_vrams = {p.vram_gb for p in profiles if p.backend == "cuda" and not p.is_integrated}
    assert {2, 3, 4, 6, 8, 10, 11, 12, 16, 20, 22, 24}.issubset(cuda_vrams)

    cuda_rams_by_vram = {
        vram: {
            p.ram_gb
            for p in profiles
            if p.backend == "cuda" and not p.is_integrated and p.vram_gb == vram
        }
        for vram in (4, 8, 16)
    }
    for vram, rams in cuda_rams_by_vram.items():
        assert {8, 16, 32}.issubset(rams), f"CUDA {vram} GB missing RAM tiers: {rams}"

    rocm_vrams = {p.vram_gb for p in profiles if p.backend == "rocm" and not p.is_integrated}
    assert {2, 3, 4, 6, 8, 10, 11, 12, 16, 20, 22, 24}.issubset(rocm_vrams)

    mac_rams = {p.ram_gb for p in profiles if p.backend == "mps"}
    assert {8, 16, 18, 24, 32, 36, 48, 64}.issubset(mac_rams)

    cpu_rams = {p.ram_gb for p in profiles if p.backend == "cpu"}
    assert {8, 16, 32, 64}.issubset(cpu_rams)

    backends = {p.backend for p in profiles}
    assert {"cuda", "rocm", "mps", "directml", "xpu", "openvino", "npu", "cpu"}.issubset(backends)


def test_catalog_entries_cover_all_models() -> None:
    ht = _import_audit()
    entries = ht.all_catalog_entries()
    ids = {entry.model_id for entry in entries}

    expected = (
        {m.model_id for m in MODEL_CATALOG}
        | {m.model_id for m in PHOTO_MODEL_CATALOG}
        | {m.model_id for m in VIDEO_MODEL_CATALOG}
        | {m.model_id for m in INTERPOLATION_MODEL_CATALOG}
        | {m.model_id for m in AUDIO_MODEL_CATALOG}
        | {m["model_id"] for m in edit_catalog()}
        | {m["model_id"] for m in step_models("dereflect")}
    )
    assert expected == ids


def test_audit_drives_real_admission_and_surfaces_known_friction() -> None:
    ht = _import_audit()
    profiles = ht.build_machine_profiles()
    rows = ht.run_audit(profiles)
    by_key = {(r.machine_id, r.model_id): r for r in rows}

    # 1. Kandinsky ImageSR Q8 on 4 GB CUDA + 16 GB RAM: offered and admitted with streaming plan.
    k_4g = by_key[("cuda-4g-ram16g", "kandinsky_imagesr_2_q8")]
    assert k_4g.offered is True
    assert k_4g.admitted is True
    assert "stream" in k_4g.admitted_plan

    # On 3 GB CUDA + 16 GB RAM: UI blocks (min_vram_gb=4) even though lowmem ladder admits savers.
    k_3g = by_key[("cuda-3g-ram16g", "kandinsky_imagesr_2_q8")]
    assert k_3g.offered is False
    assert k_3g.admitted is True
    assert "vae:128" in k_3g.admitted_plan

    # 2. VOSR 2.0 on 4 GB CUDA + 8 GB RAM: offered by UI, refused by real vosr_sr.choose_plan().
    v_4g_8r = by_key[("cuda-4g-ram8g", "vosr_2")]
    assert v_4g_8r.offered is True
    assert v_4g_8r.admitted is False
    assert "8 GB" in v_4g_8r.refusal_text

    # On 4 GB CUDA + 16 GB RAM: admitted with CPU offload.
    v_4g_16r = by_key[("cuda-4g-ram16g", "vosr_2")]
    assert v_4g_16r.offered is True
    assert v_4g_16r.admitted is True
    assert "CPU offload" in v_4g_16r.admitted_plan

    # 3. Kandinsky VSR 2.0 on 6 GB CUDA: refused by plans.choose_plan() and blocked by UI.
    #    On 8 GB CUDA (7.2 GiB free): UI still blocks (min_vram_gb=16) even though staged-small (7.19 GiB) fits.
    kvsr_6g = by_key[("cuda-6g-ram16g", "kandinsky_vsr_2_q8")]
    assert kvsr_6g.offered is False
    assert kvsr_6g.admitted is False
    assert "Kandinsky VSR 2.0 needs" in kvsr_6g.refusal_text

    kvsr_8g = by_key[("cuda-8g-ram16g", "kandinsky_vsr_2_q8")]
    assert kvsr_8g.offered is False
    assert kvsr_8g.admitted is True
    assert "staged-small" in kvsr_8g.admitted_plan

    # 4. SeedVR2 3B Q4 on 2 GB CUDA and CPU-only 8 GB RAM: UI offers it without VRAM/RAM gate.
    sv_2g = by_key[("cuda-2g-ram16g", "seedvr2_3b_q4")]
    assert sv_2g.offered is True
    sv_cpu = by_key[("cpu-ram8g", "seedvr2_3b_q4")]
    assert sv_cpu.offered is True

    # 5. Edit model Qwen 2511 Q2_K on 8 GB CUDA + 16 GB RAM: recommended by UI, admitted by plan_edit.
    qwen_8g = by_key[("cuda-8g-ram16g", "qwen_edit_2511_q2_k")]
    assert qwen_8g.recommended is True
    assert qwen_8g.admitted is True

    # 6. CPU-only edit model Mage-Flow on CPU-only 16 GB RAM: blocked by editing device check.
    mage_cpu = by_key[("cpu-ram16g", "mage_flow_edit_turbo_q6_k")]
    assert mage_cpu.offered is False
    assert mage_cpu.admitted is False
    assert "CUDA/ROCm" in mage_cpu.refusal_text

    # 7. WindowSeat Q2 on 16 GB Mac: admitted by dereflect.plan_dereflect.
    ws_mac16 = by_key[("mps-16g", "windowseat_q2")]
    assert ws_mac16.offered is True
    assert ws_mac16.admitted is True

    # 8. Audio models run on CPU everywhere.
    df3_cpu8 = by_key[("cpu-ram8g", "deepfilternet3")]
    assert df3_cpu8.offered is True
    assert df3_cpu8.admitted is True


def test_drift_checks_flag_stale_text_and_mismatches() -> None:
    ht = _import_audit()
    profiles = ht.build_machine_profiles()
    rows = ht.run_audit(profiles)
    findings = ht.collect_findings(rows)
    kinds = {f.kind for f in findings}

    assert "offered_but_refused" in kinds
    assert "hidden_but_admitted" in kinds
    assert "stale_requirement_text" in kinds
    assert "measured_peak_mismatch" in kinds

    stale = [f for f in findings if f.kind == "stale_requirement_text"]
    assert any("ModelSizes.svelte" in f.location and "10 GB" in f.detail for f in stale)


def test_cli_formats_csv_json_and_markdown() -> None:
    ht = _import_audit()
    profiles = [
        p
        for p in ht.build_machine_profiles()
        if p.machine_id in ("cuda-4g-ram16g", "mps-16g", "cpu-ram8g")
    ]
    rows = ht.run_audit(profiles)

    csv_text = ht.format_csv(rows)
    parsed = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(parsed) == len(rows)
    assert {
        "machine_id",
        "model_id",
        "offered",
        "recommended",
        "fit_label",
        "admitted",
        "admitted_plan",
        "refusal_text",
        "estimated_time_s",
    }.issubset(parsed[0].keys())

    json_payload = json.loads(ht.format_json(rows, ht.collect_findings(rows)))
    assert len(json_payload["rows"]) == len(rows)
    assert isinstance(json_payload["findings"], list)

    md_text = ht.format_markdown(rows, ht.collect_findings(rows))
    assert "# Hardware Tiers Audit Matrix" in md_text
    assert "cuda-4g-ram16g" in md_text
