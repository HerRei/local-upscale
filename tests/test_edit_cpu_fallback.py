"""FLUX.2 klein 4B on a PC with no GPU that can edit: the CPU route (lane 494).

The catalog marks the two klein 4B bundles ``cpu_fallback``. When the window asks for an edit on
the CPU (it does so only where no Apple, NVIDIA or AMD GPU can edit), the engine runs the whole
bundle on the stable-diffusion.cpp CPU backend, as it runs a ``cpu_only`` bundle (Mage-Flow), and
admits it on system memory. On a GPU nothing changes.
"""

from __future__ import annotations

import io
import json
import threading
from pathlib import Path

import pytest

from localsr.core import image_edit
from localsr.core.edit_memory import (
    GIB,
    EditMemory,
    edit_ceiling,
    on_device,
    plan_edit,
    reserve_for,
    runs_on_cpu,
)


def klein(quant: str) -> dict:
    return next(
        m
        for m in image_edit.edit_catalog()
        if m["family"] == "flux2-klein-4b" and m["quantization"] == quant
    )


def test_only_the_klein_4b_bundles_have_a_cpu_route():
    fallback = [m["model_id"] for m in image_edit.edit_catalog() if m.get("cpu_fallback")]
    assert fallback == ["flux2_klein_4b_q4_0", "flux2_klein_4b_q8_0"]
    # They stay GPU bundles: only an edit asked for the CPU runs on it.
    assert not any(runs_on_cpu(m) for m in map(klein, ("Q4_0", "Q8_0")))
    assert runs_on_cpu(on_device(klein("Q4_0"), "cpu"))
    for device in ("mps", "cuda", "cuda:1"):
        assert on_device(klein("Q4_0"), device) == klein("Q4_0")
    # A device editing cannot use (DirectML, XPU) leaves it the CPU too.
    for device in ("dml:0", "xpu:0", "openvino:0"):
        assert runs_on_cpu(on_device(klein("Q4_0"), device))
    # A bundle without the route is never moved.
    qwen = next(m for m in image_edit.edit_catalog() if m["model_id"] == "qwen_edit_2511_q2_k")
    assert on_device(qwen, "cpu") is qwen


# The whole bundle (Q4_0 5,293,871,164 B, Q8_0 8,917,246,524 B) and a quarter GiB for every
# 512 x 512 px area beyond the first (edit_memory.cpu_route_memory).
@pytest.mark.parametrize(
    ("quant", "edge", "required"),
    [
        ("Q4_0", 512, 5_293_871_164),
        ("Q4_0", 768, 5_629_415_484),
        ("Q4_0", 1024, 6_099_177_532),
        ("Q8_0", 512, 8_917_246_524),
        ("Q8_0", 1024, 9_722_552_892),
    ],
)
def test_the_cpu_plan_counts_every_part_in_system_memory(quant, edge, required):
    memory = EditMemory(64 * GIB, 60 * GIB)
    plan = plan_edit(on_device(klein(quant), "cpu"), memory, edge, exact_size=True)
    assert plan.required_ram == required
    assert plan.reserve_ram == reserve_for(64 * GIB)
    assert (plan.text_encoder, plan.vae, plan.offload) == ("cpu", "cpu", True)
    assert plan.max_dimension == edge
    assert plan.process_limit >= plan.required_ram


# Peak RSS of sd-cli with real weights on ddp (Core Ultra 7 270K Plus, Linux, 24 Dec 2026).
MEASURED_CPU_PEAKS = [
    ("flux2_klein_4b_q4_0", 512, 4_081_807_360),
    ("flux2_klein_4b_q8_0", 512, 6_808_092_672),
    ("flux2_klein_4b_q8_0", 1024, 6_272_229_376),
]


@pytest.mark.parametrize(("model_id", "edge", "peak"), MEASURED_CPU_PEAKS)
def test_the_cpu_plan_is_well_above_every_measured_peak(model_id, edge, peak):
    # Real weights on ddp (Core Ultra 7 270K Plus, 24 Dec 2026): the plan keeps at least a
    # quarter over the peak RSS sd-cli reached, and no more than twice it.
    model = next(m for m in image_edit.edit_catalog() if m["model_id"] == model_id)
    required = plan_edit(
        on_device(model, "cpu"), EditMemory(64 * GIB, 60 * GIB), edge, exact_size=True
    ).required_ram
    assert 1.25 * peak <= required <= 2 * peak


def test_a_16_gb_pc_needs_about_9_gb_free_for_q4_and_12_4_for_q8():
    def need(quant, free):
        memory = EditMemory(16 * GIB, int(free * GIB))
        return plan_edit(on_device(klein(quant), "cpu"), memory)

    # 8.93 GiB and 12.31 GiB with the 4 GiB reserve, rounded up to the next tenth.
    assert need("Q4_0", 8.95).required_ram + 4 * GIB <= 8.95 * GIB
    with pytest.raises(MemoryError, match=r"FLUX\.2 klein 4B needs about 9\.0 GB of free RAM"):
        need("Q4_0", 8.9)
    assert need("Q8_0", 12.35).max_dimension == 512
    with pytest.raises(MemoryError, match=r"FLUX\.2 klein 4B needs about 12\.4 GB"):
        need("Q8_0", 12.25)


def test_the_automatic_cpu_size_stays_at_512_px_where_an_edit_takes_minutes():
    roomy = EditMemory(64 * GIB, 60 * GIB)
    flux = on_device(klein("Q4_0"), "cpu")
    assert edit_ceiling(flux, roomy) == 512
    assert plan_edit(flux, roomy, edit_ceiling(flux, roomy)).max_dimension == 512
    # A larger size chosen by hand still runs when it fits.
    assert plan_edit(flux, roomy, 1024, exact_size=True).max_dimension == 1024
    # Mage-Flow's own rule is unchanged.
    mage = next(m for m in image_edit.edit_catalog() if m.get("cpu_only"))
    assert edit_ceiling(mage, roomy) == 1024


@pytest.mark.parametrize(("installed", "free"), [(16, 11.2), (32, 22.4)])
def test_a_pc_without_an_editing_gpu_gets_klein_q4_on_the_cpu(installed, free):
    memory = EditMemory(installed * GIB, int(free * GIB))
    candidates = [
        {"model_id": m["model_id"]} for m in image_edit.edit_catalog() if not m.get("kind")
    ]
    results = image_edit.preview_edits("cpu", candidates, sampler=lambda _: memory)
    by_id = {row["model_id"]: row for row in results}
    chosen = next(row for row in results if row["automatic"] and row["plan"])
    assert chosen["model_id"] == "flux2_klein_4b_q4_0"
    assert chosen["device"] == "cpu"
    assert chosen["plan"]["max_dimension"] == 512
    assert chosen["ceiling"] == 512
    assert {512, 768} <= set(chosen["sizes"])
    assert by_id["flux2_klein_4b_q8_0"]["device"] == "cpu"
    # Q8_0 needs about 12.4 GB free beside the reserve: a 32 GB PC, not a 16 GB one.
    assert (by_id["flux2_klein_4b_q8_0"]["plan"] is not None) == (installed == 32)
    # Every other GPU bundle still says it needs a GPU.
    for model_id in ("qwen_edit_2511_q2_k", "flux3_image_klein_q4_k_m"):
        assert by_id[model_id]["reason"] == "unsupported_device"


def test_an_8_gb_pc_without_a_gpu_is_refused_with_the_ram_it_needs():
    memory = EditMemory(8 * GIB, int(5.6 * GIB))
    row = image_edit.preview_edits(
        "cpu", [{"model_id": "flux2_klein_4b_q4_0"}], sampler=lambda _: memory
    )[0]
    assert row["plan"] is None
    assert row["reason"] == "host_memory"
    assert row["message"].startswith("FLUX.2 klein 4B needs about 9.0 GB of free RAM.")


def test_a_gpu_pc_keeps_klein_on_its_gpu():
    memory = EditMemory(32 * GIB, 24 * GIB, gpu_total=12 * GIB, gpu_free=11 * GIB)
    row = image_edit.preview_edits(
        "cuda:0", [{"model_id": "flux2_klein_4b_q4_0"}], sampler=lambda _: memory
    )[0]
    assert row["device"] == "cuda:0"
    assert row["plan"]["gpu_budget"] > 0


def test_validate_request_moves_klein_to_the_cpu_only_when_asked():
    request = {"model_id": "flux2_klein_4b_q4_0", "prompt": "Add snow."}
    on_cpu = image_edit.validate_request({**request, "device": "cpu"})
    assert runs_on_cpu(on_cpu)
    assert not runs_on_cpu(image_edit.validate_request({**request, "device": "cuda:0"}))


def test_expand_stays_gpu_only_and_says_so_on_the_cpu():
    request = {
        "model_id": "flux2_klein_4b_q4_0",
        "prompt": "",
        "device": "cpu",
        "expand": {"left": 64, "top": 0, "right": 0, "bottom": 0},
        "expand_lora_path": "/models/expand.safetensors",
    }
    with pytest.raises(ValueError, match="Expand needs an Apple, NVIDIA or AMD GPU"):
        image_edit.validate_request(request)


def test_a_klein_edit_on_the_cpu_runs_on_the_cpu_backend_with_the_thread_setting(
    monkeypatch, tmp_path
):
    from PIL import Image

    flux = klein("Q4_0")
    request = {
        "job_id": "klein-cpu",
        "model_id": flux["model_id"],
        "prompt": "Add snow.",
        "device": "cpu",
        "runtime_path": str(tmp_path / "sd-cli"),
        "bundle_dir": str(tmp_path),
        "image_path": str(tmp_path / "source.png"),
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
    }
    (tmp_path / "scratch").mkdir()
    (tmp_path / "runtime.json").write_text('{"backend": "CPU"}')
    Image.new("RGB", (128, 96)).save(request["image_path"])
    monkeypatch.setenv("LOCALSR_EDIT_CPU_THREADS", "6")
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda *_: {entry["role"]: Path(entry["filename"]) for entry in flux["files"]},
    )
    monkeypatch.setattr(
        image_edit, "resolve_edit_gpu", lambda *_: pytest.fail("a CPU edit picks no GPU")
    )
    captured = []

    class FixtureProcess:
        def __init__(self, command, **_kwargs):
            native = json.loads(Path(command[-1]).read_text())["command"]
            captured.append(native)
            Image.new("RGB", (128, 96), "blue").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    messages = []
    memory = EditMemory(16 * GIB, 12 * GIB)
    image_edit.run_edit_job(request, threading.Event(), messages.append, sampler=lambda _: memory)
    native = captured[0]
    assert native[native.index("--backend") + 1] == "cpu"
    assert native[native.index("--threads") + 1] == "6"
    assert "--llm_vision" not in native
    completed = json.loads(messages[-1].to_json())
    assert completed["type"] == "job_completed"
    assert completed["data"]["notes"].startswith("Diffusion model, text encoder, and VAE ran on")


def test_the_engine_lists_the_cpu_route_feature():
    from localsr.core.edit_memory import CPU_FALLBACK_FEATURE
    from localsr.core.edition import INTEL_MAC_MISSING_FEATURES
    from localsr.worker import server

    assert CPU_FALLBACK_FEATURE == "edit_cpu_fallback"
    assert CPU_FALLBACK_FEATURE in server._engine_features()
    # The Intel Mac edition has no editing runtime at all.
    assert CPU_FALLBACK_FEATURE in INTEL_MAC_MISSING_FEATURES
