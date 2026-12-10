"""Tests for the 500-image soak test harness (scripts/soak/run_soak.py)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from PIL import Image

from localsr.core.image_io import ImageManager
from localsr.core.model_catalog import CATALOG_BY_ID
from localsr.core.pipeline import resolve_image_pipeline
from localsr.worker.request_validation import validate_image_job

ROOT = Path(__file__).resolve().parents[1]
SOAK_PATH = ROOT / "scripts" / "soak" / "run_soak.py"


def _load_soak_module():
    spec = importlib.util.spec_from_file_location("_test_run_soak", SOAK_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


soak = _load_soak_module()
MIB = 1024 * 1024


def _make_outcome(
    index: int,
    *,
    outcome: str = "passed",
    input_format: str = "jpeg",
    output_format: str = "png",
    width: int = 1280,
    height: int = 960,
    fixes: list[str] | None = None,
    steps: list[str] | None = None,
    wall_seconds: float = 1.5,
    inference_seconds: float = 1.0,
    rss_before_mib: float = 400.0,
    rss_peak_mib: float = 520.0,
    rss_after_mib: float = 420.0,
    error_message: str = "",
    worker_restarted: bool = False,
):
    return soak.PhotoOutcome(
        index=index,
        job_id=f"soak-{index:04d}",
        outcome=outcome,
        input_format=input_format,
        input_variant="rgb",
        output_format=output_format,
        output_bit_depth=8,
        width=width,
        height=height,
        input_megapixels=round((width * height) / 1_000_000, 3),
        recipe_label="sharpen" if steps else "upscale_only",
        fixes=fixes or [],
        steps=steps or [],
        output_scale=4,
        target_size=None,
        wall_seconds=wall_seconds,
        engine_elapsed_seconds=wall_seconds * 0.9,
        inference_seconds=inference_seconds,
        rss_before_bytes=int(rss_before_mib * MIB),
        rss_peak_bytes=int(rss_peak_mib * MIB),
        rss_after_bytes=int(rss_after_mib * MIB),
        rss_delta_bytes=int((rss_after_mib - rss_before_mib) * MIB),
        output_bytes=1024 * 1024 if outcome == "passed" else 0,
        output_width=width * 4 if outcome == "passed" else None,
        output_height=height * 4 if outcome == "passed" else None,
        error_message=error_message,
        worker_restarted=worker_restarted,
    )


def test_analyze_rss_leak_empty_and_insufficient_samples():
    empty = soak.analyze_rss_leak([])
    assert empty["status"] == "insufficient_samples"
    assert empty["leak_detected"] is False
    assert empty["total_samples"] == 0

    few = [
        soak.RssSample(index=i, rss_after_bytes=400 * MIB, rss_peak_bytes=500 * MIB)
        for i in range(4)
    ]
    short = soak.analyze_rss_leak(few)
    assert short["status"] == "insufficient_samples"
    assert short["leak_detected"] is False
    assert short["steady_state_samples"] == 3


def test_analyze_rss_leak_flat_with_warmup_and_transient_spike():
    samples = []
    for i in range(25):
        # Warmup jumps from 200 -> 450 MiB across the first 2 photos, then stays flat.
        after_mib = 200.0 if i == 0 else (380.0 if i == 1 else 450.0 + ((i % 3) - 1) * 4.0)
        # Photo 18 has a large transient 50 MP peak that is released afterward.
        peak_mib = 1800.0 if i == 18 else after_mib + 120.0
        samples.append(
            soak.RssSample(
                index=i,
                rss_after_bytes=int(after_mib * MIB),
                rss_peak_bytes=int(peak_mib * MIB),
            )
        )
    result = soak.analyze_rss_leak(samples)
    assert result["status"] == "ok"
    assert result["leak_detected"] is False
    assert result["overall_peak_rss_bytes"] == 1800 * MIB
    assert abs(result["half_split_growth_mib"]) < 10.0
    assert abs(result["slope_mib_per_100_photos"]) < 15.0


def test_analyze_rss_leak_detects_steady_growth_and_watch_band():
    # Steady +8 MiB/photo leak across 30 photos -> +800 MiB/100 photos, ~120 MiB half-split.
    leaking = [
        soak.RssSample(
            index=i,
            rss_after_bytes=int((400.0 + i * 10.0) * MIB),
            rss_peak_bytes=int((500.0 + i * 10.0) * MIB),
        )
        for i in range(30)
    ]
    leak_res = soak.analyze_rss_leak(leaking)
    assert leak_res["status"] == "leak_suspected"
    assert leak_res["leak_detected"] is True
    assert leak_res["slope_mib_per_100_photos"] == pytest.approx(1000.0, abs=5.0)
    assert leak_res["r_squared"] > 0.99

    # Moderate drift in the "watch" band (between 0.5x and 1.0x thresholds).
    watching = [
        soak.RssSample(
            index=i,
            rss_after_bytes=int((400.0 + i * 0.2) * MIB),
            rss_peak_bytes=int((500.0 + i * 0.2) * MIB),
        )
        for i in range(20)
    ]
    watch_res = soak.analyze_rss_leak(
        watching,
        warmup_count=2,
        max_slope_mib_per_100=30.0,
        max_half_growth_mib=3.0,
    )
    assert watch_res["status"] == "watch"
    assert watch_res["leak_detected"] is False


def test_build_soak_report_and_markdown_rendering(tmp_path: Path):
    outcomes = [
        _make_outcome(
            0, input_format="jpeg", output_format="png", width=640, height=480, wall_seconds=0.8
        ),
        _make_outcome(
            1,
            input_format="png",
            output_format="jpg",
            width=2400,
            height=1800,
            steps=["sharpen"],
            wall_seconds=2.2,
            rss_peak_mib=640.0,
        ),
        _make_outcome(
            2,
            outcome="failed",
            input_format="raw",
            output_format="dng",
            width=8000,
            height=6250,
            fixes=["noise"],
            wall_seconds=5.5,
            rss_peak_mib=1400.0,
            error_message="Simulated | failure\nline 2",
            worker_restarted=True,
        ),
    ]
    report = soak.build_soak_report(
        outcomes,
        config={
            "device": "mps",
            "precision": "auto",
            "neural_engine": True,
            "primary_model_id": "localsr_quick_x4_v1",
            "installed_fix_models": ["noise"],
        },
    )
    assert report["passed"] is False
    assert report["summary"]["total"] == 3
    assert report["summary"]["passed"] == 2
    assert report["summary"]["failed"] == 1
    assert report["summary"]["worker_restarts"] == 1
    assert "<1 MP" in report["summary"]["by_size_bucket"]
    assert ">=35 MP" in report["summary"]["by_size_bucket"]
    assert "sharpen" in report["summary"]["by_fix_or_step"]
    assert "noise" in report["summary"]["by_fix_or_step"]

    json_path = tmp_path / "soak-report.json"
    md_path = tmp_path / "soak-report.md"
    soak.write_reports(report, json_path=json_path, md_path=md_path)

    loaded_json = json.loads(json_path.read_text(encoding="utf-8"))
    assert loaded_json["summary"]["failed"] == 1
    md = md_path.read_text(encoding="utf-8")
    assert "# LocalSR Soak Test Report (FAIL)" in md
    assert "2 / 3 passed" in md
    assert "Simulated / failure line 2" in md
    assert "By Input Format" in md
    assert "By Size Bucket" in md


def test_build_soak_report_passes_when_all_pass_and_no_leak():
    outcomes = [
        _make_outcome(
            i,
            input_format="jpeg",
            output_format="png",
            wall_seconds=1.0 + (i % 3) * 0.2,
            rss_after_mib=450.0 + (i % 2) * 2.0,
            rss_peak_mib=550.0,
        )
        for i in range(15)
    ]
    report = soak.build_soak_report(
        outcomes,
        config={
            "device": "cpu",
            "precision": "fp32",
            "neural_engine": False,
            "primary_model_id": "localsr_quick_x4_v1",
            "installed_fix_models": [],
        },
    )
    assert report["passed"] is True
    assert report["leak_analysis"]["status"] == "ok"
    assert "# LocalSR Soak Test Report (PASS)" in soak.render_markdown_report(report)


def test_build_soak_plan_covers_sizes_formats_and_validates_requests(tmp_path: Path):
    fake_models_dir = tmp_path / "models"
    fake_models_dir.mkdir()
    installed = soak.InstalledModels(
        primary=CATALOG_BY_ID["localsr_quick_x4_v1"],
        secondary_upscale=CATALOG_BY_ID["realplksr_nomoswebphoto_x4"],
        fix_models={
            "jpeg": CATALOG_BY_ID["fbcnn_color"],
            "noise": CATALOG_BY_ID["scunet_color_real_psnr"],
        },
        local_override_path=fake_models_dir / "quick.safetensors",
    )
    specs = soak.build_soak_plan(
        25,
        installed,
        seed=42,
        heic_enabled=True,
    )
    assert len(specs) == 25
    assert {s.input_format for s in specs} == {"jpeg", "png", "tiff", "heic", "raw"}
    assert min(s.input_megapixels for s in specs) <= 0.35
    assert max(s.input_megapixels for s in specs) >= 49.0
    assert any(s.output_format == "dng" for s in specs)
    assert any(s.target_size is not None for s in specs)
    assert any(s.output_scale == 1 for s in specs)
    assert any(s.needs_mask for s in specs)
    for spec in specs:
        if spec.input_megapixels >= 15.0 and any(
            step in {"dehalo", "sharpen", "grain"} for step in spec.steps
        ):
            assert spec.output_scale == 1
            assert spec.model_path == ""

    dummy_input = tmp_path / "in.dng"
    dummy_input.write_bytes(b"0")
    dummy_mask = tmp_path / "mask.png"
    dummy_mask.write_bytes(b"0")
    for spec in specs:
        stages = []
        for stage in spec.stages:
            entry = dict(stage)
            if entry.get("step") in ("repair", "remove"):
                entry["mask_path"] = str(dummy_mask)
            stages.append(entry)
        payload = {
            "job_id": spec.job_id,
            "image_path": str(tmp_path / ("in.dng" if spec.input_format == "raw" else "in.png")),
            "model_path": spec.model_path,
            "output_path": str(tmp_path / f"{spec.job_id}.{spec.output_format}"),
            "output_format": spec.output_format,
            "output_bit_depth": spec.output_bit_depth,
            "device": "cpu",
            "tile_size": 256,
            "halo": 32,
            "precision": "auto",
            "jpeg_quality": 92,
            "preserve_metadata": spec.preserve_metadata,
            "safe_memory": True,
            "stages": stages,
        }
        if spec.output_scale is not None:
            payload["output_scale"] = spec.output_scale
        if spec.target_size is not None:
            payload["target_size"] = spec.target_size
            if spec.output_ppi is not None:
                payload["output_ppi"] = spec.output_ppi
        if payload["image_path"] != str(dummy_input):
            Path(payload["image_path"]).write_bytes(b"0")
        validate_image_job(payload)
        resolve_image_pipeline(
            raw_stages=stages,
            model_path=spec.model_path,
            output_scale=spec.output_scale,
        )


def test_build_soak_plan_non_mac_falls_back_from_heic():
    installed = soak.InstalledModels(
        primary=CATALOG_BY_ID["localsr_quick_x4_v1"],
        secondary_upscale=None,
        fix_models={},
    )
    specs = soak.build_soak_plan(15, installed, heic_enabled=False)
    assert all(s.input_format != "heic" for s in specs)
    assert all(s.output_format != "heic" for s in specs)


def test_generate_synthetic_images_are_decodable(tmp_path: Path):
    cases = [
        ("jpeg", "exif_rot6", "png", 8, True),
        ("png", "rgba", "png", 8, False),
        ("png", "rgb16", "png", 16, False),
        ("tiff", "rgb16", "tif", 16, False),
        ("raw", "bayer_dng", "dng", 16, False),
    ]
    if sys.platform == "darwin":
        cases.append(("heic", "heic_8bit", "heic", 8, False))

    manager = ImageManager()
    for index, (in_fmt, variant, out_fmt, depth, needs_mask) in enumerate(cases):
        spec = soak.SoakPhotoSpec(
            index=index,
            job_id=f"gen-{index}",
            width=128,
            height=96,
            input_megapixels=0.012,
            input_format=in_fmt,
            input_variant=variant,
            output_format=out_fmt,
            output_bit_depth=depth,
            output_scale=1,
            target_size=None,
            output_ppi=None,
            recipe_label="test",
            fixes=[],
            steps=["repair"] if needs_mask else [],
            model_id="",
            model_path="",
            stages=[{"step": "repair"}] if needs_mask else [],
            needs_mask=needs_mask,
            preserve_metadata=True,
            preview_enabled=False,
        )
        img_path, mask_path = soak.generate_synthetic_image(spec, tmp_path, seed=123)
        assert img_path.is_file()
        loaded = manager.load(str(img_path), bit_depth=depth)
        expected_shape = (3, 128, 96) if variant == "exif_rot6" else (3, 96, 128)
        assert tuple(loaded["tensor"].shape) == expected_shape
        if needs_mask:
            assert mask_path is not None and mask_path.is_file()
            with Image.open(mask_path) as m:
                assert m.size == (128, 96)
        else:
            assert mask_path is None


def test_soak_worker_preserves_venv_symlink_executable(tmp_path: Path, monkeypatch):
    real_exe = tmp_path / "real_python"
    real_exe.write_text("#!/bin/sh\n", encoding="utf-8")
    venv_dir = tmp_path / ".venv" / "bin"
    venv_dir.mkdir(parents=True)
    symlink_exe = venv_dir / "python"
    symlink_exe.symlink_to(real_exe)

    recorded: dict[str, object] = {}

    class DummyStdout:
        def __iter__(self):
            return iter(())

        def close(self):
            pass

    class DummyStdin:
        def write(self, _text):
            pass

        def flush(self):
            pass

        def close(self):
            pass

    class DummyProc:
        pid = 999999
        stdin = DummyStdin()
        stdout = DummyStdout()

        def poll(self):
            return 0

        def wait(self, timeout=None):
            return 0

    def fake_popen(command, **_kwargs):
        recorded["command"] = command
        return DummyProc()

    monkeypatch.setattr(soak.subprocess, "Popen", fake_popen)
    worker = soak.SoakWorker(symlink_exe, tmp_path, source_root=ROOT)
    worker.close()
    assert recorded["command"] == [str(symlink_exe), "-m", "localsr.worker.server"]
