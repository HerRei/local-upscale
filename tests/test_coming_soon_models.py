"""Tests for coming-soon catalog entries, refusals, export, and developer stand-in loading."""

from __future__ import annotations

import importlib.util
import json
import logging
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core.model_catalog import (
    CATALOG_BY_ID,
    HELD_VINTAGE_MODELS,
    LOCALSR_VINTAGE_MODELS_RELEASE,
    MODEL_CATALOG,
    UNSET_REVISION,
    VIDEO_CATALOG_BY_ID,
    VIDEO_MODEL_CATALOG,
    ModelDownloadError,
    ModelStore,
    download_model,
)
from localsr.core.pipeline import resolve_image_pipeline
from localsr.core.presets import PresetMode, rank_models_for_preset

ROOT = Path(__file__).resolve().parents[1]


def _load_exporter():
    spec = importlib.util.spec_from_file_location(
        "export_desktop_catalog", ROOT / "scripts" / "export_desktop_catalog.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _write_tiny_pulse_safetensors(path: Path, *, scale: int = 4) -> Path:
    from safetensors.torch import save_file

    from localsr.image_models.pulse.arch import PULSE

    model = PULSE(dim=16, scale=scale, n_blocks=2)
    save_file(model.state_dict(), str(path))
    return path


def test_catalog_exposes_availability_state_and_all_planned_coming_soon_models() -> None:
    from localsr.core.model_catalog import (
        COMING_SOON_MODELS,
        COMING_SOON_VIDEO_MODELS,
        ModelAvailability,
    )

    for model in MODEL_CATALOG:
        assert model.availability == ModelAvailability.AVAILABLE
    for model in VIDEO_MODEL_CATALOG:
        assert model.availability == ModelAvailability.AVAILABLE

    expected_image_ids = {
        "localsr_dust_v3",
        "localsr_text_v3",
        "localsr_scans_s_x4_v1",
        "localsr_scans_m_x4_v1",
        "localsr_descreen_x1",
        "localsr_colour_v2",
        "localsr_face_realistic_x1",
        "localsr_astro_denoise_x1",
        "localsr_astro_deconv_x1",
        "localsr_raw_bayer_x1",
        "localsr_raw_xtrans_x1",
        "localsr_raw_linear_x1",
        "localsr_manga_x4",
        "localsr_cgi_art_x4",
        "localsr_deblur_x1",
        "localsr_recover_klein_x4",
        "localsr_reflections_x1",
    }
    coming_by_id = {model.model_id: model for model in COMING_SOON_MODELS}
    assert expected_image_ids <= set(coming_by_id)
    for model in COMING_SOON_MODELS:
        assert model.availability == ModelAvailability.COMING_SOON
        assert model.download_url == ""
        assert model.sha256 == ""
        assert model.size_bytes == 0
        assert model.filename == ""
        assert model.preset_eligible is False
        assert model.architecture and model.architecture != "Unknown"
        assert model.license_name
        assert model.license_url.startswith("https://")
        assert model.description
        assert model.role
        assert model.author
        assert model.source_url.startswith("https://")

    assert coming_by_id["localsr_colour_v2"].license_name == "PolyForm-Shield-1.0.0"
    assert coming_by_id["localsr_colour_v2"].fixes == ("colour",)
    assert coming_by_id["localsr_face_realistic_x1"].license_name == "PolyForm-Shield-1.0.0"
    assert coming_by_id["localsr_face_realistic_x1"].stage_kind == "face_recovery"
    assert coming_by_id["localsr_scans_s_x4_v1"].native_scale == 4
    assert coming_by_id["localsr_scans_m_x4_v1"].native_scale == 4
    assert coming_by_id["localsr_descreen_x1"].native_scale == 1
    assert coming_by_id["localsr_descreen_x1"].fixes == ()
    assert coming_by_id["localsr_astro_denoise_x1"].stage_kind == "astro"
    assert coming_by_id["localsr_astro_deconv_x1"].stage_kind == "astro"
    assert coming_by_id["localsr_raw_bayer_x1"].stage_kind == "raw"
    assert coming_by_id["localsr_raw_xtrans_x1"].stage_kind == "raw"
    assert coming_by_id["localsr_raw_linear_x1"].stage_kind == "raw"
    assert coming_by_id["localsr_raw_linear_x1"].display_name == "LocalSR RAW Linear"
    for model_id in (
        "localsr_manga_x4",
        "localsr_cgi_art_x4",
        "localsr_deblur_x1",
        "localsr_recover_klein_x4",
        "localsr_reflections_x1",
    ):
        planned = coming_by_id[model_id]
        assert planned.license_name == "PolyForm-Shield-1.0.0"
        assert planned.source_url == "https://github.com/HerRei/localsr-app-models"
    assert coming_by_id["localsr_deblur_x1"].fixes == ("blur",)
    assert coming_by_id["localsr_manga_x4"].native_scale == 4
    assert coming_by_id["localsr_cgi_art_x4"].native_scale == 4
    assert coming_by_id["localsr_recover_klein_x4"].native_scale == 4
    assert coming_by_id["localsr_reflections_x1"].native_scale == 1

    expected_video_ids = {
        "localsr_video_denoise",
        "localsr_vsr_x2",
        "localsr_vsr_x4",
        "localsr_deint_clean",
        "localsr_analog_vhs_dvd",
        "localsr_video_flicker",
    }
    video_coming_by_id = {model.model_id: model for model in COMING_SOON_VIDEO_MODELS}
    assert expected_video_ids <= set(video_coming_by_id)
    for model in COMING_SOON_VIDEO_MODELS:
        assert model.availability == ModelAvailability.COMING_SOON
        assert model.files == ()
        assert model.total_size_bytes == 0
        assert model.architecture
        assert model.license_name
        assert model.license_url.startswith("https://")
        assert model.description
        assert model.summary
        assert model.author
        assert model.source_url.startswith("https://")
    assert video_coming_by_id["localsr_vsr_x2"].scales == (2,)
    assert video_coming_by_id["localsr_vsr_x4"].scales == (4,)


def test_held_vintage_models_stay_unchanged_and_presets_ignore_coming_soon() -> None:
    from localsr.core.model_catalog import COMING_SOON_MODELS, all_catalog_models

    assert LOCALSR_VINTAGE_MODELS_RELEASE == UNSET_REVISION
    held_ids = {model.model_id for model in HELD_VINTAGE_MODELS}
    assert held_ids.isdisjoint(CATALOG_BY_ID)
    assert held_ids.isdisjoint({model.model_id for model in COMING_SOON_MODELS})

    combined = all_catalog_models()
    for mode in (PresetMode.QUICK_UPSCALE, PresetMode.BEST_UPSCALE, PresetMode.BEST_DENOISE):
        ranked = rank_models_for_preset(combined, mode)
        assert all(model.availability == "available" for model in ranked)
        assert all(model.model_id != "localsr_raw_linear_x1" for model in ranked)


def test_coming_soon_models_are_exported_and_export_check_passes() -> None:
    exporter = _load_exporter()
    manifest = exporter.build_manifest()
    shipped = json.loads(
        (ROOT / "desktop" / "src-tauri" / "resources" / "model-catalog.json").read_text(
            encoding="utf-8"
        )
    )
    assert shipped == manifest

    models_by_id = {entry["model_id"]: entry for entry in manifest["models"]}
    assert models_by_id["localsr_quick_x4_v1"]["availability"] == "available"
    for model_id in (
        "localsr_dust_v3",
        "localsr_text_v3",
        "localsr_scans_s_x4_v1",
        "localsr_colour_v2",
        "localsr_face_realistic_x1",
        "localsr_astro_denoise_x1",
        "localsr_raw_bayer_x1",
        "localsr_raw_xtrans_x1",
        "localsr_raw_linear_x1",
    ):
        entry = models_by_id[model_id]
        assert entry["availability"] == "coming_soon"
        assert entry["automated_download_allowed"] is False
        assert entry["preset_eligible"] is False
        assert entry["download_url"] == ""
        assert entry["sha256"] == ""
        assert entry["size_bytes"] == 0

    video_by_id = {entry["model_id"]: entry for entry in manifest["video_models"]}
    assert video_by_id["seedvr2_3b"]["availability"] == "available"
    for model_id in (
        "localsr_video_denoise",
        "localsr_vsr_x2",
        "localsr_vsr_x4",
        "localsr_deint_clean",
        "localsr_analog_vhs_dvd",
        "localsr_video_flicker",
    ):
        entry = video_by_id[model_id]
        assert entry["availability"] == "coming_soon"
        assert entry["automated_download_allowed"] is False
        assert entry["files"] == []

    for section in ("interpolation_models", "audio_models", "photo_models", "step_downloads"):
        assert all(entry["availability"] == "available" for entry in manifest[section])

    check = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "export_desktop_catalog.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert check.returncode == 0, check.stderr


def test_coming_soon_models_are_refused_for_download_and_never_report_installed(
    tmp_path: Path,
) -> None:
    from localsr.core.model_catalog import COMING_SOON_MODELS, COMING_SOON_VIDEO_MODELS

    store = ModelStore(tmp_path)
    for model in COMING_SOON_MODELS:
        assert not store.is_installed(model)
        with pytest.raises(
            ModelDownloadError,
            match=f"{model.name} is coming soon and can't be used yet\\.",
        ):
            download_model(
                model,
                tmp_path / f"{model.model_id}.safetensors",
                opener=lambda _req, _timeout: pytest.fail("must not open network"),
            )

    for vmodel in COMING_SOON_VIDEO_MODELS:
        (tmp_path / vmodel.family).mkdir(parents=True, exist_ok=True)
        assert not store.is_bundle_installed(vmodel)
        assert vmodel.model_id not in VIDEO_CATALOG_BY_ID


def test_coming_soon_models_are_refused_in_normal_jobs(tmp_path: Path) -> None:
    from localsr.core.model_catalog import COMING_SOON_MODELS, COMING_SOON_VIDEO_MODELS
    from localsr.worker.server import WorkerServer

    dummy_ckpt = _write_tiny_pulse_safetensors(tmp_path / "standin.safetensors")
    source_img = tmp_path / "in.png"
    Image.fromarray(np.full((16, 16, 3), 128, dtype=np.uint8)).save(source_img)

    colour_v2 = next(m for m in COMING_SOON_MODELS if m.model_id == "localsr_colour_v2")
    scans_s = next(m for m in COMING_SOON_MODELS if m.model_id == "localsr_scans_s_x4_v1")
    video_denoise = next(
        m for m in COMING_SOON_VIDEO_MODELS if m.model_id == "localsr_video_denoise"
    )

    with pytest.raises(ValueError, match=f"{scans_s.name} is coming soon and can't be used yet\\."):
        resolve_image_pipeline(
            raw_stages=[
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": scans_s.model_id,
                    "model_path": str(dummy_ckpt),
                }
            ],
            model_path=str(dummy_ckpt),
            output_scale=4,
        )

    with pytest.raises(
        ValueError, match=f"{colour_v2.name} is coming soon and can't be used yet\\."
    ):
        resolve_image_pipeline(
            raw_stages=[
                {
                    "kind": "restore",
                    "role": "fix",
                    "fix": "colour",
                    "model_id": colour_v2.model_id,
                    "model_path": "",
                },
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": "localsr_quick_x4_v1",
                    "model_path": str(dummy_ckpt),
                },
            ],
            model_path=str(dummy_ckpt),
            output_scale=4,
        )

    server = WorkerServer(requests=[])
    with pytest.raises(
        ValueError, match=f"{video_denoise.name} is coming soon and can't be used yet\\."
    ):
        server._run_video_job(
            "job-video-cs",
            {
                "job_id": "job-video-cs",
                "video_path": str(tmp_path / "in.mp4"),
                "output_video_path": str(tmp_path / "out.mp4"),
                "model_kind": video_denoise.engine_kind,
                "video_model_id": video_denoise.model_id,
                "bundle_dir": str(tmp_path),
                "model_path": "",
                "device": "cpu",
                "tile_size": 128,
                "halo": 16,
                "precision": "fp32",
                "safe_memory": True,
            },
        )

    from localsr.automation import AutomationError, _trusted_model

    with pytest.raises(
        AutomationError, match=f"{scans_s.name} is coming soon and can't be used yet\\."
    ):
        _trusted_model(scans_s.model_id)


def test_developer_standin_is_off_by_default_safetensors_only_and_logs_loudly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.model_catalog import (
        resolve_standin_checkpoint,
        standin_env_var,
    )

    env_name = standin_env_var("localsr_scans_s_x4_v1")
    monkeypatch.delenv(env_name, raising=False)
    assert resolve_standin_checkpoint("localsr_scans_s_x4_v1") is None

    # Non-safetensors checkpoints are strictly refused for stand-ins.
    bad_ckpt = tmp_path / "model.pth"
    torch.save({"a": torch.zeros(1)}, bad_ckpt)
    monkeypatch.setenv(env_name, str(bad_ckpt))
    with pytest.raises(ValueError, match=r"\.safetensors"):
        resolve_standin_checkpoint("localsr_scans_s_x4_v1")

    # Missing file is refused.
    monkeypatch.setenv(env_name, str(tmp_path / "missing.safetensors"))
    with pytest.raises(FileNotFoundError):
        resolve_standin_checkpoint("localsr_scans_s_x4_v1")

    # Valid .safetensors checkpoint works and logs loudly.
    good_ckpt = _write_tiny_pulse_safetensors(tmp_path / "scans_s_dev.safetensors", scale=4)
    monkeypatch.setenv(env_name, str(good_ckpt))
    caplog.set_level(logging.WARNING)
    pipeline = resolve_image_pipeline(
        raw_stages=[
            {
                "kind": "upscale",
                "role": "primary",
                "model_id": "localsr_scans_s_x4_v1",
                "model_path": "",
            }
        ],
        model_path="",
        output_scale=4,
    )
    assert pipeline.primary is not None
    assert Path(pipeline.primary.model_path) == good_ckpt.resolve()
    assert any("stand-in" in record.message.lower() for record in caplog.records)

    adapter = ModelAdapter()
    info = adapter.inspect(pipeline.primary.model_path)
    assert info.architecture == "PULSE"
    assert info.scale == 4

    # Stand-in env var never applies to an already-available pinned catalog model.
    available_env = standin_env_var("localsr_quick_x4_v1")
    monkeypatch.setenv(available_env, str(good_ckpt))
    assert resolve_standin_checkpoint("localsr_quick_x4_v1") is None


def test_worker_server_refuses_coming_soon_and_runs_with_safetensors_standin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import localsr.worker.server as server_mod
    from localsr.core.model_catalog import standin_env_var
    from localsr.protocol.messages import JobCompleted, JobFailed, LogMessage
    from localsr.worker.server import WorkerServer

    sent: list[object] = []
    monkeypatch.setattr(server_mod, "send_message", sent.append)

    standin_ckpt = _write_tiny_pulse_safetensors(tmp_path / "scans_s_standin.safetensors", scale=4)
    src = tmp_path / "input.png"
    dst = tmp_path / "output.png"
    Image.fromarray(np.full((16, 16, 3), 128, dtype=np.uint8)).save(src)

    job_data = {
        "job_id": "job-cs-1",
        "image_path": str(src),
        "output_path": str(dst),
        "scratch_directory": str(tmp_path / "scratch"),
        "model_path": "",
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 95,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_scale": 4,
        "preview_enabled": False,
        "allow_unverified_checkpoint": True,
        "stages": [
            {
                "kind": "upscale",
                "role": "primary",
                "model_id": "localsr_scans_s_x4_v1",
                "model_path": str(standin_ckpt),
            }
        ],
    }

    env_name = standin_env_var("localsr_scans_s_x4_v1")
    monkeypatch.delenv(env_name, raising=False)
    server = WorkerServer(requests=[])
    server._run_image_job(dict(job_data))
    failed = [msg for msg in sent if isinstance(msg, JobFailed)]
    assert len(failed) == 1
    assert "LocalSR Scans S is coming soon and can't be used yet." in failed[0].error_message
    assert not dst.exists()

    sent.clear()
    monkeypatch.setenv(env_name, str(standin_ckpt))
    server._run_image_job({**job_data, "job_id": "job-cs-2", "model_path": str(standin_ckpt)})
    completed = [msg for msg in sent if isinstance(msg, JobCompleted)]
    warnings = [msg for msg in sent if isinstance(msg, LogMessage) and msg.level == "warning"]
    assert len(completed) == 1
    assert dst.is_file()
    assert any("stand-in" in msg.message.lower() for msg in warnings)


def test_docs_model_licenses_lists_planned_models() -> None:
    doc = (ROOT / "docs" / "model-licenses.md").read_text(encoding="utf-8")
    for needle in (
        "localsr_dust_v3",
        "localsr_text_v3",
        "localsr_scans_s_x4_v1",
        "localsr_scans_m_x4_v1",
        "localsr_descreen_x1",
        "localsr_colour_v2",
        "localsr_face_realistic_x1",
        "localsr_astro_denoise_x1",
        "localsr_astro_deconv_x1",
        "localsr_raw_bayer_x1",
        "localsr_raw_xtrans_x1",
        "localsr_raw_linear_x1",
        "localsr_video_denoise",
        "localsr_vsr_x2",
        "localsr_vsr_x4",
        "localsr_deint_clean",
        "localsr_analog_vhs_dvd",
        "localsr_video_flicker",
    ):
        assert needle in doc
