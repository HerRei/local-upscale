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
    assert any(p.backend == "rocm" and p.is_integrated for p in profiles)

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


def test_audit_drives_real_admission_and_rejects_undersized_machines() -> None:
    ht = _import_audit()
    rows = ht.run_audit()
    by_key = {(r.machine_id, r.model_id): r for r in rows}

    # Published floor, live memory and the actual low-memory plans must agree.
    k_4g = by_key[("cuda-4g-ram16g", "kandinsky_imagesr_2_q8")]
    assert k_4g.offered and k_4g.admitted
    assert "stream" in k_4g.admitted_plan
    k_3g = by_key[("cuda-3g-ram16g", "kandinsky_imagesr_2_q8")]
    assert not k_3g.offered and not k_3g.admitted

    v_4g_8r = by_key[("cuda-4g-ram8g", "vosr_2")]
    assert not v_4g_8r.offered and not v_4g_8r.admitted
    assert "8.00 GiB" in v_4g_8r.refusal_text
    v_4g_16r = by_key[("cuda-4g-ram16g", "vosr_2")]
    assert v_4g_16r.offered and v_4g_16r.admitted
    assert "streamed plan" in v_4g_16r.admitted_plan

    # KVSR is admitted at 8 GB on CUDA (measured on T4 in lane 131), while unmeasured
    # ROCm stays at 16 GB.
    row = by_key[("cuda-6g-ram16g", "kandinsky_vsr_2_q8")]
    assert not row.offered and not row.admitted
    kvsr = by_key[("cuda-8g-ram16g", "kandinsky_vsr_2_q8")]
    assert kvsr.offered and kvsr.admitted
    for rocm_small in ("rocm-8g-ram16g", "rocm-12g-ram16g"):
        rocm_kvsr = by_key[(rocm_small, "kandinsky_vsr_2_q8")]
        assert not rocm_kvsr.offered and not rocm_kvsr.admitted
    rocm_kvsr_16 = by_key[("rocm-16g-ram16g", "kandinsky_vsr_2_q8")]
    assert rocm_kvsr_16.offered and rocm_kvsr_16.admitted

    for machine in ("cuda-2g-ram16g", "cpu-ram8g", "cuda-8g-ram8g", "mps-8g"):
        row = by_key[(machine, "seedvr2_3b_q4")]
        assert not row.offered and not row.admitted and not row.recommended
    assert not by_key[("mps-32g", "seedvr2_3b_fp8")].offered

    qwen_8g = by_key[("cuda-8g-ram16g", "qwen_edit_2511_q2_k")]
    assert qwen_8g.offered and qwen_8g.admitted
    assert "offload=True" in qwen_8g.admitted_plan

    for machine in (
        "cpu-ram16g",
        "directml-4g-ram16g",
        "xpu-8g-ram16g",
        "openvino-8g-ram16g",
        "npu-ram16g",
    ):
        # No GPU here can edit: FLUX.2 klein 4B Q4_0 runs on the CPU and is the pick (lane 494);
        # Mage-Flow is still offered but no longer recommended.
        klein = by_key[(machine, "flux2_klein_4b_q4_0")]
        assert klein.offered and klein.admitted and klein.recommended, machine
        assert klein.admitted_plan.startswith("512px te=cpu vae=cpu")
        mage = by_key[(machine, "mage_flow_edit_turbo_q6_k")]
        # Labs since 24 Dec 2026: runs when chosen, never the default edit model.
        assert mage.offered and mage.admitted and not mage.recommended, machine
    # An 8 GB PC is still refused, with the model named.
    klein_8g = by_key[("cpu-ram8g", "flux2_klein_4b_q4_0")]
    assert not klein_8g.offered and not klein_8g.admitted and not klein_8g.recommended
    assert "FLUX.2 klein 4B needs about 9.0 GB of free RAM" in klein_8g.refusal_text

    jpeg = by_key[("cuda-2g-ram16g", "fbcnn_color")]
    assert jpeg.offered and jpeg.admitted and jpeg.recommended
    faces = by_key[("cuda-2g-ram16g", "localsr_faces_x1")]
    assert faces.offered and faces.admitted
    lowlight = by_key[("cpu-ram8g", "cidnet_lowlight")]
    assert lowlight.offered and lowlight.admitted

    ws_mac16 = by_key[("mps-16g", "windowseat_q2")]
    assert ws_mac16.offered and ws_mac16.admitted
    df3_cpu8 = by_key[("cpu-ram8g", "deepfilternet3")]
    assert df3_cpu8.offered and df3_cpu8.admitted


def test_drift_checks_flag_stale_text_and_mismatches(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    ht = _import_audit()
    rows = ht.run_audit(
        [p for p in ht.build_machine_profiles() if p.machine_id == "cuda-4g-ram16g"]
    )
    # Deliberately introduce a UI/worker disagreement and stale copy so the
    # detector remains exercised after the original regressions are fixed.
    row = next(r for r in rows if r.model_id == "kandinsky_imagesr_2_q8")
    model_sizes = tmp_path / "desktop" / "src" / "ModelSizes.svelte"
    model_sizes.parent.mkdir(parents=True)
    model_sizes.write_text("fits 16 GB Macs and 10 GB GPUs")
    monkeypatch.setattr(ht, "ROOT", tmp_path)
    monkeypatch.setattr(ht, "MODEL_CATALOG", (replace(MODEL_CATALOG[0], vram_estimate_mb=0),))
    findings = ht.collect_findings(
        [
            replace(row, offered=True, admitted=False),
            replace(row, offered=False, admitted=True),
        ]
    )
    kinds = {f.kind for f in findings}
    assert {
        "offered_but_refused",
        "hidden_but_admitted",
        "stale_requirement_text",
        "missing_memory_estimate",
    } <= kinds
    assert any("ModelSizes.svelte" in f.location and "10 GB" in f.detail for f in findings)


def test_hardware_tier_check_is_clean(tmp_path) -> None:
    ht = _import_audit()
    output = tmp_path / "matrix.json"
    assert ht.main(["--check", "--format", "json", "--output", str(output)]) == 0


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


def test_m5_uses_m4_duration_multiplier_standin() -> None:
    ht = _import_audit()
    from dataclasses import replace

    m4_pro = next(p for p in ht.build_machine_profiles() if p.machine_id == "mps-16g")
    m4 = replace(m4_pro, device_name="Apple M4 Pro")
    m5 = replace(m4_pro, device_name="Apple M5 Pro")
    assert ht.hardware_duration_multiplier(m5) == ht.hardware_duration_multiplier(m4)
    assert ht.hardware_duration_multiplier(m5) == 0.72


def _rows_by_key(rows):
    return {(r.machine_id, r.model_id): r for r in rows}


def test_rocm_profiles_run_the_rocm_runtime() -> None:
    """ROCm profiles must see a ROCm PyTorch, or AMD-only models are never simulated."""
    ht = _import_audit()
    profiles = [
        p
        for p in ht.build_machine_profiles()
        if p.machine_id in ("rocm-16g-ram16g", "cuda-16g-ram16g", "rocm-8g-ram16g")
    ]
    by_key = _rows_by_key(ht.run_audit(profiles))
    int8_rocm = by_key[("rocm-16g-ram16g", "kandinsky_imagesr_2_int8")]
    assert int8_rocm.offered and int8_rocm.admitted, int8_rocm.refusal_text
    assert not by_key[("cuda-16g-ram16g", "kandinsky_imagesr_2_int8")].offered
    assert not by_key[("rocm-8g-ram16g", "kandinsky_imagesr_2_int8")].offered


def test_rocm_profiles_ignore_host_miopen_gemm_env(monkeypatch) -> None:
    """Simulated ROCm profiles must not inherit a host/worker MIOPEN_DEBUG_CONV_GEMM=0."""
    ht = _import_audit()
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    profiles = [p for p in ht.build_machine_profiles() if p.machine_id == "rocm-16g-ram8g"]
    by_key = _rows_by_key(ht.run_audit(profiles))
    bf16 = by_key[("rocm-16g-ram8g", "kandinsky_imagesr_2_bf16")]
    assert not bf16.offered and not bf16.admitted


def test_default_refused_at_start_is_its_own_critical_finding() -> None:
    from dataclasses import replace

    ht = _import_audit()
    rows = ht.run_audit(
        [p for p in ht.build_machine_profiles() if p.machine_id == "cuda-8g-ram16g"]
    )
    row = next(r for r in rows if r.model_id == "seedvr2_3b_q4")
    findings = ht.collect_findings(
        [replace(row, offered=True, recommended=True, default_role="best_video_ai", admitted=False)]
    )
    hits = [f for f in findings if f.kind == "default_refused_at_start"]
    assert hits and hits[0].severity == "critical"


def test_missing_gate_flags_admission_below_the_published_floor() -> None:
    from dataclasses import replace

    ht = _import_audit()
    wanted = ("cuda-4g-ram16g", "mps-8g", "cpu-ram16g", "rocm-12g-ram16g")
    by_key = _rows_by_key(
        ht.run_audit([p for p in ht.build_machine_profiles() if p.machine_id in wanted])
    )
    # Each of these is refused today; pretend the gate disappeared.
    forged = [
        replace(by_key[("cuda-4g-ram16g", "seedvr2_3b_q4")], offered=True, admitted=True),
        replace(by_key[("mps-8g", "kandinsky_imagesr_2_q8")], offered=True, admitted=True),
        replace(by_key[("cpu-ram16g", "flashvsr_v11")], offered=True, admitted=True),
        # min_rocm_vram_gb (16) is the floor on AMD, not min_vram_gb (8).
        replace(by_key[("rocm-12g-ram16g", "kandinsky_vsr_2_q8")], offered=True, admitted=True),
        replace(by_key[("cpu-ram16g", "qwen_edit_2511_q4_k_m")], offered=True, admitted=True),
    ]
    flagged = {
        (f.machine_id, f.model_id)
        for f in ht.collect_findings(forged)
        if f.kind == "missing_admission_gate"
    }
    assert flagged == {(r.machine_id, r.model_id) for r in forged}


def test_measured_table_entries_name_real_profiles_models_and_sources() -> None:
    ht = _import_audit()
    table = ht.load_measurements()
    profiles = {p.machine_id for p in ht.build_machine_profiles()}
    models = {e.model_id for e in ht.all_catalog_entries()}
    assert table["memory"] and table["time"]
    for entry in table["memory"] + table["time"]:
        assert entry["machine_id"] in profiles, entry
        assert entry["model_id"] in models, entry
        path, _, line = entry["source"].rpartition(":")
        assert (ROOT / path).is_file() and int(line) > 0, entry


def test_gate_below_a_measured_peak_is_flagged(monkeypatch) -> None:
    ht = _import_audit()
    table = ht.load_measurements()
    entry = next(e for e in table["memory"] if e["model_id"] == "seedvr2_3b_q4")
    rows = ht.run_audit(
        [p for p in ht.build_machine_profiles() if p.machine_id == entry["machine_id"]]
    )
    assert not [f for f in ht.collect_findings(rows) if f.kind == "gate_below_measured_peak"]
    raised = dict(entry, gpu_gib=entry["gpu_gib"] + 4.0)
    monkeypatch.setattr(
        ht, "load_measurements", lambda: {"memory": [raised], "time": table["time"]}
    )
    hits = [f for f in ht.collect_findings(rows) if f.kind == "gate_below_measured_peak"]
    assert [(f.machine_id, f.model_id) for f in hits] == [(entry["machine_id"], "seedvr2_3b_q4")]


def test_desktop_drift_fixture_is_current() -> None:
    """desktop/src/lib/hardwareTiers.fixture.json feeds the TypeScript drift test; regenerate
    with `PYTHONPATH=src python scripts/hardware_tiers.py --write-fixture`."""
    ht = _import_audit()
    on_disk = json.loads(ht.FIXTURE_PATH.read_text(encoding="utf-8"))
    assert on_disk == ht.build_fixture(), (
        "hardware tier fixture is stale: run "
        "`PYTHONPATH=src python scripts/hardware_tiers.py --write-fixture`"
    )


def test_recover_mac_estimate_uses_the_measured_m1_pro_rate() -> None:
    """Recover on an M1 Pro: 25 s load + 16 MP at 50 s per MP (lane 441: 12 MP in 601 s, 1 MP
    in ~64 s), the same as modelTime.ts and estimate.rs."""
    ht = _import_audit()
    from dataclasses import replace

    from localsr.core import seedvr2_photo

    mac = next(p for p in ht.build_machine_profiles() if p.machine_id == "mps-16g")
    m1_pro = replace(mac, device_name="Apple M1 Pro")
    assert ht.hardware_duration_multiplier(m1_pro) == 1.0
    secs, label = ht.estimate_bundle_time("photo_bundle", seedvr2_photo.PHOTO_MODEL_ID, m1_pro)
    assert secs == 25.0 + 16 * 50.0
    assert label == "~825 s (1 MP->16 MP)"


def test_live_video_estimate_mirrors_the_app_rate_without_the_gpu_floor() -> None:
    ht = _import_audit()
    profile = next(p for p in ht.build_machine_profiles() if p.machine_id == "mps-16g")
    secs, label = ht.estimate_bundle_time("video", "localsr_live_x2_v1", profile)
    assert secs == ht.LIVE_SECONDS_PER_FRAME < 0.2
    assert label.endswith("s/frame (720p)")
    app = (ht.ROOT / "desktop/src/lib/modelTime.ts").read_text(encoding="utf-8")
    assert f"LIVE_SECONDS_PER_FRAME = {ht.LIVE_SECONDS_PER_FRAME:g};" in app


def test_intel_mac_profiles_never_get_an_apple_silicon_editing_or_new_torch_path() -> None:
    """The Intel Mac edition: CPU only, PyTorch 2.2.2, no Neural Engine, MLX or editing
    runtime (docs/intel-mac.md). The audit must model it and offer none of those paths."""
    ht = _import_audit()
    intel = [p for p in ht.build_machine_profiles() if p.machine_id.startswith("intel-mac-")]
    assert {p.ram_gb for p in intel} == {8, 16, 32}
    for profile in intel:
        assert (profile.backend, profile.device_id) == ("cpu", "cpu")
        assert not profile.neural_engine and not profile.has_mlx
        assert not profile.has_torch_25 and not profile.has_diffusers_42
        assert not profile.edit_runtime

    rows = ht.run_audit(intel)
    assert {row.machine_id for row in rows} == {p.machine_id for p in intel}
    for row in rows:
        if row.category in ("edit", "reflection"):
            assert not row.offered and not row.admitted and not row.recommended, row
    edit_rows = [row for row in rows if row.category == "edit"]
    assert edit_rows and all(row.fit_label == "Not in the Intel Mac edition" for row in edit_rows)

    # Engines that need PyTorch 2.5+, MLX or the Neural Engine are never admitted.
    from localsr.core.model_catalog import PHOTO_MODEL_CATALOG, VIDEO_MODEL_CATALOG

    newer_torch = {
        m.model_id
        for m in (*PHOTO_MODEL_CATALOG, *VIDEO_MODEL_CATALOG)
        if getattr(m, "engine_kind", "") != "spandrel_image"
    }
    assert newer_torch
    for row in rows:
        if row.model_id in newer_torch:
            assert not row.admitted, row
    assert not any("Neural Engine" in row.estimated_time_label for row in rows)


def test_integrated_rocm_apu_does_not_get_discrete_kandinsky_discount() -> None:
    """Integrated AMD Radeon APUs report device_id 'cuda:0' with is_integrated=True; they
    keep the 2.2x integrated multiplier without the discrete-card 0.5x Kandinsky discount."""
    from dataclasses import replace

    ht = _import_audit()
    by_id = {p.machine_id: p for p in ht.build_machine_profiles()}
    apu = by_id["rocm-igpu-ram64g"]
    assert (apu.backend, apu.device_id, apu.is_integrated) == ("rocm", "cuda:0", True)
    assert ht.hardware_duration_multiplier(apu) == 2.2

    assert ht.estimate_bundle_time("photo_bundle", "kandinsky_imagesr_2_q8", apu) == (
        1430.0,
        "~1430 s (1 MP->16 MP)",
    )
    assert ht.estimate_bundle_time("photo_bundle", "kandinsky_imagesr_2_bf16", apu) == (
        1980.0,
        "~1980 s (1 MP->16 MP)",
    )
    apu_small = replace(
        apu, machine_id="rocm-igpu-ram16g", vram_gb=6.0, free_vram_gb=5.6, ram_gb=16
    )
    assert ht.estimate_bundle_time("photo_bundle", "kandinsky_imagesr_2_q8", apu_small) == (
        1430.0,
        "~1430 s (1 MP->16 MP)",
    )

    # Discrete ROCm and CUDA cards still receive the 0.5x discount (and <8 GB streaming factor).
    assert ht.estimate_bundle_time(
        "photo_bundle", "kandinsky_imagesr_2_q8", by_id["rocm-16g-ram16g"]
    ) == (123.5, "~123.5 s (1 MP->16 MP)")
    assert ht.estimate_bundle_time(
        "photo_bundle", "kandinsky_imagesr_2_q8", by_id["cuda-12g-ram16g"]
    ) == (169.0, "~169 s (1 MP->16 MP)")
    assert ht.estimate_bundle_time(
        "photo_bundle", "kandinsky_imagesr_2_q8", by_id["cuda-6g-ram16g"]
    ) == (598.0, "~598 s (1 MP->16 MP)")

    by_key = _rows_by_key(ht.run_audit([apu]))
    assert by_key[("rocm-igpu-ram64g", "kandinsky_imagesr_2_q8")].estimated_time_s == 1430.0
    assert by_key[("rocm-igpu-ram64g", "kandinsky_imagesr_2_bf16")].estimated_time_s == 1980.0
