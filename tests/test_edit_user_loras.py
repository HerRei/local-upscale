"""Multi-LoRA user adapter support on native sd-cli Edit models (#279 Part 2)."""

from __future__ import annotations

import hashlib
import io
import json
import threading
from pathlib import Path

import pytest

from localsr.core import edit_conditioning_cache, edit_memory, image_edit
from localsr.core.edit_memory import (
    GIB,
    EditMemory,
    estimate_edit_memory,
    lora_footprint,
    lora_size,
    plan_edit,
    with_addon,
    with_user_loras,
)
from localsr.protocol.messages import EditJobRequest
from localsr.worker.request_validation import InvalidRequest, validate_edit_job

LORA_NAME = "Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"


def qwen(quant: str = "Q2_K") -> dict:
    return next(
        m
        for m in image_edit.edit_catalog()
        if m["family"] == "qwen-image-edit-2511" and m["quantization"] == quant
    )


def flux2(quant: str = "Q4_0") -> dict:
    return next(
        m
        for m in image_edit.edit_catalog()
        if m["family"] == "flux2-klein-4b" and m["quantization"] == quant
    )


def kandinsky() -> dict:
    return next(m for m in image_edit.edit_catalog() if m.get("runtime") == "kandinsky5_i2i")


def lightning() -> dict:
    addon = image_edit.speed_addon("qwen-image-edit-2511", "lightning")
    assert addon is not None
    return addon


def make_lora(directory: Path, name: str, size: int = 1024) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(b"x" * size)
    return path


def request_data(**changes):
    data = {
        "job_id": "job-lora",
        "image_path": "/in/photo.png",
        "output_path": "/out/photo_edit.png",
        "model_id": "flux2_klein_4b_q4_0",
        "bundle_dir": "/models/flux2-klein-4b",
        "runtime_path": "/bin/sd-cli",
        "prompt": "Warm sunset light.",
        "device": "mps",
        "max_dimension": 512,
        "steps": 4,
        "seed": 42,
        "accepted_terms": False,
    }
    data.update(changes)
    return data


def test_engine_lists_edit_user_loras_feature():
    from localsr.worker.server import _engine_features

    assert image_edit.EDIT_USER_LORAS_FEATURE in _engine_features([])


def test_protocol_and_request_validation_accept_and_reject_user_loras():
    valid = request_data(
        user_loras=[
            {"path": "/loras/film_grain.safetensors", "weight": 0.75},
            {"path": "/loras/warm_tone.SAFETENSORS", "weight": 1.0},
        ]
    )
    validate_edit_job(valid)

    req = EditJobRequest(
        "job",
        "/in/photo.png",
        "/out/photo_edit.png",
        "flux2_klein_4b_q4_0",
        "/models/flux2-klein-4b",
        "/bin/sd-cli",
        "Warm light.",
        "mps",
    )
    assert "user_loras" not in json.loads(req.to_json())["data"]
    req_with = EditJobRequest(
        "job",
        "/in/photo.png",
        "/out/photo_edit.png",
        "flux2_klein_4b_q4_0",
        "/models/flux2-klein-4b",
        "/bin/sd-cli",
        "Warm light.",
        "mps",
        user_loras=[{"path": "/loras/a.safetensors", "weight": 0.5}],
    )
    wire = json.loads(req_with.to_json())["data"]
    validate_edit_job(wire)
    assert wire["user_loras"] == [{"path": "/loras/a.safetensors", "weight": 0.5}]

    with pytest.raises(InvalidRequest, match=r"\.safetensors"):
        validate_edit_job(request_data(user_loras=[{"path": "/loras/bad.pth", "weight": 1.0}]))
    with pytest.raises(InvalidRequest, match="user_loras"):
        validate_edit_job(
            request_data(
                user_loras=[{"path": f"/loras/a{i}.safetensors", "weight": 1.0} for i in range(7)]
            )
        )
    with pytest.raises(InvalidRequest, match="weight"):
        validate_edit_job(
            request_data(user_loras=[{"path": "/loras/a.safetensors", "weight": 2.5}])
        )
    with pytest.raises(InvalidRequest, match="weight"):
        validate_edit_job(
            request_data(user_loras=[{"path": "/loras/a.safetensors", "weight": -0.1}])
        )


def test_sanitize_lora_stem_handles_unicode_spaces_colons_and_duplicates():
    stems = [
        image_edit.sanitize_lora_stem("my:weird <lora> style v2.safetensors", 0),
        image_edit.sanitize_lora_stem("my:weird <lora> style v2.safetensors", 1),
        image_edit.sanitize_lora_stem("膠片風格_テスト.safetensors", 2),
        image_edit.sanitize_lora_stem("...:::   .safetensors", 3),
    ]
    assert len(set(stems)) == 4
    for stem in stems:
        assert stem.isascii()
        assert ":" not in stem and "<" not in stem and ">" not in stem and " " not in stem
    assert stems[0] == "user_lora_0_my_weird_lora_style_v2"
    assert stems[1] == "user_lora_1_my_weird_lora_style_v2"
    assert stems[2] == "user_lora_2_adapter"
    assert stems[3] == "user_lora_3_adapter"


def test_validate_user_loras_rejects_bad_files_duplicates_kandinsky_and_symlinks_to_non_st(
    tmp_path,
):
    model = flux2()
    good = make_lora(tmp_path, "good.safetensors", 512)
    other = make_lora(tmp_path, "other.safetensors", 256)
    empty = make_lora(tmp_path, "empty.safetensors", 0)
    wrong_ext = make_lora(tmp_path, "not_lora.pt", 512)
    secret = tmp_path / "secret.txt"
    secret.write_text("not weights", encoding="utf-8")
    tricky_link = tmp_path / "sneaky.safetensors"
    tricky_link.symlink_to(secret)

    validated = image_edit.validate_user_loras(
        [{"path": str(good), "weight": 0.8}, {"path": str(other), "weight": 1.25}], model
    )
    assert [v["size_bytes"] for v in validated] == [512, 256]
    assert [v["weight"] for v in validated] == [0.8, 1.25]

    with pytest.raises(ValueError, match="unavailable for this model"):
        image_edit.validate_user_loras([{"path": str(good), "weight": 1.0}], kandinsky())
    with pytest.raises(ValueError, match=r"\.safetensors"):
        image_edit.validate_user_loras([{"path": str(wrong_ext), "weight": 1.0}], model)
    with pytest.raises(ValueError, match=r"\.safetensors"):
        image_edit.validate_user_loras([{"path": str(tricky_link), "weight": 1.0}], model)
    with pytest.raises(FileNotFoundError, match=r"Can’t find missing\.safetensors"):
        image_edit.validate_user_loras(
            [{"path": str(tmp_path / "missing.safetensors"), "weight": 1.0}], model
        )
    with pytest.raises(ValueError, match=r"isn’t a valid LoRA"):
        image_edit.validate_user_loras([{"path": str(empty), "weight": 1.0}], model)
    with pytest.raises(ValueError, match="already added"):
        image_edit.validate_user_loras(
            [{"path": str(good), "weight": 1.0}, {"path": str(good), "weight": 0.5}], model
        )
    with pytest.raises(ValueError, match="up to 6 LoRAs"):
        many = [
            {"path": str(make_lora(tmp_path, f"l{i}.safetensors", 128)), "weight": 1.0}
            for i in range(7)
        ]
        image_edit.validate_user_loras(many, model)


def test_lora_footprint_and_admission_sum_catalog_and_multiple_user_loras():
    q4 = qwen("Q4_K_M")
    l1 = {"filename": "a.safetensors", "size_bytes": 400 * 1024**2}
    l2 = {"filename": "b.safetensors", "size_bytes": 600 * 1024**2}
    combined = with_user_loras(with_addon(q4, lightning()), [l1, l2])
    expected_total = 849_608_296 + 1000 * 1024**2
    assert lora_size(combined) == expected_total
    assert lora_footprint(combined, False) == expected_total
    assert lora_footprint(combined, True) == int(expected_total * edit_memory.LORA_UNIFIED_SHARE)

    # Measured Q2_K peak adds user LoRA memory on top of both full and Lightning peaks.
    q2 = qwen("Q2_K")
    q2_full = estimate_edit_memory(q2, True, 512)
    q2_user = estimate_edit_memory(with_user_loras(q2, [l1, l2]), True, 512)
    q2_lightning_user = estimate_edit_memory(
        with_user_loras(with_addon(q2, lightning()), [l1, l2]), True, 512
    )
    assert q2_user > q2_full + 1.5 * GIB
    assert (
        q2_lightning_user > estimate_edit_memory(with_addon(q2, lightning()), True, 512) + 1.5 * GIB
    )

    # Huge user LoRAs push an otherwise fitting 8 GB Mac / discrete GPU over admission.
    huge = [{"filename": "huge.safetensors", "size_bytes": 3 * GIB}]
    mac8 = EditMemory(8 * GIB, int(6.0 * GIB), unified=True)
    assert plan_edit(flux2("Q4_0"), mac8).max_dimension == 512
    with pytest.raises(MemoryError):
        plan_edit(with_user_loras(flux2("Q4_0"), huge), mac8)

    gpu8 = EditMemory(32 * GIB, 24 * GIB, gpu_total=8 * GIB, gpu_free=7 * GIB)
    assert plan_edit(flux2("Q4_0"), gpu8, 1024).max_dimension == 768
    gpu12 = EditMemory(32 * GIB, 24 * GIB, gpu_total=12 * GIB, gpu_free=11 * GIB)
    assert plan_edit(flux2("Q4_0"), gpu12, 1024).max_dimension == 1024
    mid_lora = [{"filename": "mid.safetensors", "size_bytes": 4 * GIB}]
    assert plan_edit(with_user_loras(flux2("Q4_0"), mid_lora), gpu12, 1024).max_dimension == 768
    huge_gpu = [{"filename": "huge_gpu.safetensors", "size_bytes": 6 * GIB}]
    with pytest.raises(MemoryError, match="Needs .* GB GPU"):
        plan_edit(with_user_loras(flux2("Q4_0"), huge_gpu), gpu8)


def test_conditioning_cache_disabled_when_user_loras_are_active(tmp_path):
    model = flux2()
    files = {f["role"]: tmp_path / f["filename"] for f in model["files"]}
    assert edit_conditioning_cache.can_use_conditioning_cache(
        tmp_path / "sd-cli",
        model,
        files,
        1.0,
        runtime_supports_cond_file=True,
        has_user_loras=False,
    )
    assert not edit_conditioning_cache.can_use_conditioning_cache(
        tmp_path / "sd-cli",
        model,
        files,
        1.0,
        runtime_supports_cond_file=True,
        has_user_loras=True,
    )


def test_run_edit_job_stages_catalog_and_multiple_user_loras_and_strips_prompt_injection(
    monkeypatch, tmp_path
):
    from PIL import Image

    models_dir = tmp_path / "models"
    models_dir.mkdir()
    lightning_bytes = b"lightning weights"
    (models_dir / LORA_NAME).write_bytes(lightning_bytes)
    addon = dict(lightning())
    addon["files"] = [
        {
            **lightning()["files"][0],
            "size_bytes": len(lightning_bytes),
            "sha256": hashlib.sha256(lightning_bytes).hexdigest(),
        }
    ]
    monkeypatch.setattr(
        image_edit,
        "speed_addon",
        lambda family, speed: addon if family == "qwen-image-edit-2511" else None,
    )

    dir_a = tmp_path / "folder a"
    dir_b = tmp_path / "folder b"
    lora_a = make_lora(dir_a, "film:grain v1.safetensors", 2048)
    lora_b = make_lora(dir_b, "film:grain v1.safetensors", 4096)
    lora_c = make_lora(dir_b, "膠片_テスト.safetensors", 1024)

    data = request_data(
        model_id="qwen_edit_2511_q2_k",
        bundle_dir=str(models_dir),
        runtime_path=str(tmp_path / "sd-cli"),
        image_path=str(tmp_path / "source.png"),
        output_path=str(tmp_path / "output.png"),
        scratch_directory=str(tmp_path / "scratch"),
        speed="lightning",
        lightning_lora_path=str(models_dir / LORA_NAME),
        prompt="Warm sunset <lora:/etc/passwd:9.9> <LoRA:evil:2>",
        user_loras=[
            {"path": str(lora_a), "weight": 0.75},
            {"path": str(lora_b), "weight": 1.25},
            {"path": str(lora_c), "weight": 0.5},
        ],
    )
    (tmp_path / "scratch").mkdir()
    Image.new("RGB", (128, 96)).save(data["image_path"])
    monkeypatch.setattr(image_edit, "check_runtime", lambda _: tmp_path / "sd-cli")
    monkeypatch.setattr(image_edit, "require_lora_support", lambda *_args, **_kw: None)
    monkeypatch.setattr(
        image_edit,
        "verify_bundle",
        lambda bundle, directory, *_: {
            entry["role"]: Path(directory) / entry["filename"] for entry in bundle["files"]
        },
    )

    captured = {}

    class FixtureProcess:
        def __init__(self, guard_command, **_kwargs):
            spec = json.loads(Path(guard_command[-1]).read_text())
            native = spec["command"]
            lora_dir = Path(native[native.index("--lora-model-dir") + 1])
            captured["command"] = native
            captured["staged_files"] = sorted(p.name for p in lora_dir.iterdir())
            captured["lora_dir"] = str(lora_dir)
            Image.new("RGB", (128, 96), "blue").save(native[native.index("-o") + 1])
            self.stdin = io.BytesIO()
            self.stdout = io.BytesIO(b"fixture log\n")
            self.returncode = 0

        def poll(self):
            return self.returncode

    monkeypatch.setattr(image_edit.subprocess, "Popen", FixtureProcess)
    messages = []
    memory = EditMemory(24 * GIB, int(20 * GIB), unified=True)
    image_edit.run_edit_job(data, threading.Event(), messages.append, sampler=lambda _: memory)

    native = captured["command"]
    sent_prompt = native[native.index("-p") + 1]
    assert "/etc/passwd" not in sent_prompt
    assert "evil" not in sent_prompt
    assert sent_prompt.startswith("Warm sunset ")
    assert "<lora:catalog_lora_0_Qwen-Image-Edit-2511-Lightning-4steps-V1_0-bf16:1>" in sent_prompt
    assert "<lora:user_lora_0_film_grain_v1:0.75>" in sent_prompt
    assert "<lora:user_lora_1_film_grain_v1:1.25>" in sent_prompt
    assert "<lora:user_lora_2_adapter:0.5>" in sent_prompt
    assert captured["staged_files"] == [
        "catalog_lora_0_Qwen-Image-Edit-2511-Lightning-4steps-V1_0-bf16.safetensors",
        "user_lora_0_film_grain_v1.safetensors",
        "user_lora_1_film_grain_v1.safetensors",
        "user_lora_2_adapter.safetensors",
    ]
    assert captured["lora_dir"] != str(models_dir)
    assert not Path(captured["lora_dir"]).exists()
    done = json.loads(messages[-1].to_json())
    assert done["type"] == "job_completed"
    assert "3 LoRAs applied." in done["data"]["notes"]
    assert str(tmp_path) not in done["data"]["notes"]


def test_preview_edits_counts_user_loras_and_ignores_them_for_kandinsky(tmp_path):
    mac8 = EditMemory(8 * GIB, int(6.0 * GIB), unified=True)
    without = image_edit.preview_edits(
        "mps",
        [{"model_id": "flux2_klein_4b_q4_0", "max_dimension": 512, "speed": "full"}],
        sampler=lambda _: mac8,
    )
    assert without[0]["plan"] is not None

    with_big = image_edit.preview_edits(
        "mps",
        [
            {
                "model_id": "flux2_klein_4b_q4_0",
                "max_dimension": 512,
                "speed": "full",
                "user_loras": [{"filename": "big.safetensors", "size_bytes": 3 * GIB}],
            }
        ],
        sampler=lambda _: mac8,
    )
    assert with_big[0]["plan"] is None
    assert with_big[0]["required_bytes"] > without[0]["required_bytes"]

    # Missing file reports missing_lora without leaking the directory path.
    missing = image_edit.preview_edits(
        "mps",
        [
            {
                "model_id": "flux2_klein_4b_q4_0",
                "max_dimension": 512,
                "speed": "full",
                "user_loras": [{"path": str(tmp_path / "gone.safetensors"), "weight": 1.0}],
            }
        ],
        sampler=lambda _: mac8,
    )
    assert missing[0]["reason"] == "missing_lora"
    assert "gone.safetensors" in missing[0]["message"]
    assert str(tmp_path) not in missing[0]["message"]

    # Kandinsky ignores user_loras in preview.
    gpu24 = EditMemory(32 * GIB, 24 * GIB, gpu_total=24 * GIB, gpu_free=20 * GIB)
    kand = image_edit.preview_edits(
        "cuda:0",
        [
            {
                "model_id": "kandinsky_5_i2i_lite_int8",
                "max_dimension": 512,
                "speed": "full",
                "user_loras": [{"filename": "big.safetensors", "size_bytes": 3 * GIB}],
            }
        ],
        sampler=lambda _: gpu24,
    )
    assert kand[0]["plan"] is not None
