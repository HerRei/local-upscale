from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
import spandrel

from localsr.core.model_adapter import (
    UNVERIFIED_CHECKPOINT_ENV,
    CheckpointSecurityError,
    ModelAdapter,
)
from localsr.core.model_catalog import CATALOG_BY_FILENAME


@pytest.mark.parametrize("suffix", [".pth", ".pt", ".ckpt"])
def test_unverified_pickle_checkpoint_is_blocked_before_spandrel(tmp_path, monkeypatch, suffix):
    checkpoint = tmp_path / f"downloaded-from-a-forum{suffix}"
    checkpoint.write_bytes(b"not deserialized")
    monkeypatch.delenv(UNVERIFIED_CHECKPOINT_ENV, raising=False)
    adapter = ModelAdapter()
    called = False

    def unexpected_load(_path):
        nonlocal called
        called = True
        raise AssertionError("Spandrel must not receive an unverified pickle checkpoint")

    monkeypatch.setattr(adapter.loader, "load_from_file", unexpected_load)
    with pytest.raises(CheckpointSecurityError, match="blocks unverified"):
        adapter.inspect(str(checkpoint))
    assert called is False


def test_unverified_pickle_checkpoint_requires_explicit_opt_in(tmp_path):
    checkpoint = tmp_path / "trusted-by-user.ckpt"
    checkpoint.write_bytes(b"checkpoint")
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    assert adapter._checkpoint_trust(str(checkpoint)) == "explicitly-trusted"


def test_safetensors_is_allowed_without_opt_in(tmp_path):
    checkpoint = tmp_path / "weights.safetensors"
    checkpoint.write_bytes(b"safe format fixture")
    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    assert adapter._checkpoint_trust(str(checkpoint)) == "safe-format"


def test_catalog_checkpoint_requires_exact_digest_even_with_unsafe_opt_in(tmp_path, monkeypatch):
    expected = b"catalog bytes"
    checkpoint = tmp_path / "catalog-test.pth"
    checkpoint.write_bytes(expected)
    model = SimpleNamespace(
        name="Catalog Test",
        size_bytes=len(expected),
        sha256=hashlib.sha256(expected).hexdigest(),
    )
    monkeypatch.setitem(CATALOG_BY_FILENAME, checkpoint.name, model)
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    assert adapter._checkpoint_trust(str(checkpoint)) == "catalog-verified"

    checkpoint.write_bytes(b"tampered byte")
    with pytest.raises(CheckpointSecurityError, match="SHA-256"):
        adapter._checkpoint_trust(str(checkpoint))


@pytest.mark.parametrize(
    ("keys", "expected"),
    [
        ({"gblocks.0.weight", "gblocks.1.fc1.weight", "gblocks.1.conv.weight"}, "MoSR"),
        ({"in_to_dim.weight", "blocks.0.blocks.0.conv.dwconv_hw.weight"}, "MoESR"),
        ({"unrelated.weight"}, "could not be recognized"),
    ],
)
def test_unsupported_checkpoint_reports_architecture_hint(tmp_path, monkeypatch, keys, expected):
    checkpoint = tmp_path / "custom.safetensors"
    checkpoint.write_bytes(b"fixture")
    adapter = ModelAdapter()

    def unsupported(_path):
        raise spandrel.UnsupportedModelError()

    monkeypatch.setattr(adapter.loader, "load_from_file", unsupported)
    monkeypatch.setattr(
        adapter.loader, "load_state_dict_from_file", lambda _path: dict.fromkeys(keys)
    )
    with pytest.raises(RuntimeError, match=expected) as error:
        adapter.inspect(str(checkpoint))
    if expected in {"MoSR", "MoESR"}:
        assert "not supported yet" in str(error.value)
        assert "https://github.com/HerRei/local-upscale/issues/154" in str(error.value)


def test_remembered_consent_refuses_changed_checkpoint(tmp_path):
    checkpoint = tmp_path / "trusted.pth"
    checkpoint.write_bytes(b"approved")
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    adapter.approved_checkpoint = (str(checkpoint), hashlib.sha256(b"approved").hexdigest())
    assert adapter._checkpoint_trust(str(checkpoint)) == "explicitly-trusted"
    checkpoint.write_bytes(b"replaced")
    with pytest.raises(CheckpointSecurityError, match="changed"):
        adapter._checkpoint_trust(str(checkpoint))


def test_an_approved_job_loads_no_other_pickle_checkpoint(tmp_path):
    approved = tmp_path / "trusted.pth"
    approved.write_bytes(b"approved")
    other = tmp_path / "other.pth"
    other.write_bytes(b"other")
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    adapter.approved_checkpoint = (str(approved), hashlib.sha256(b"approved").hexdigest())
    with pytest.raises(CheckpointSecurityError, match="Only the checkpoint you confirmed"):
        adapter._checkpoint_trust(str(other))
    assert adapter._checkpoint_trust(str(approved)) == "explicitly-trusted"


def test_unreadable_custom_checkpoints_report_plain_filename_sentence(tmp_path):

    import torch
    from safetensors.torch import save_file

    from localsr.image_models.nerve import NERVE

    garbage_pth = tmp_path / "garbage_model.pth"
    garbage_pth.write_bytes(b"y\x91\x02\xffnot a pytorch checkpoint")

    text_st = tmp_path / "text_as.safetensors"
    text_st.write_bytes(b"hello world")

    with pytest.raises(RuntimeError) as pth_inspect_err:
        ModelAdapter(allow_unverified_checkpoints=True).inspect(str(garbage_pth))
    assert str(pth_inspect_err.value) == "garbage_model.pth is not a model file LocalSR can read."
    assert pth_inspect_err.value.__cause__ is not None

    with pytest.raises(RuntimeError) as st_inspect_err:
        ModelAdapter(allow_unverified_checkpoints=False).inspect(str(text_st))
    assert str(st_inspect_err.value) == "text_as.safetensors is not a model file LocalSR can read."
    assert st_inspect_err.value.__cause__ is not None

    network = NERVE(in_ch=3, out_ch=3, dim=8, n_blocks=2, upscale=2).eval()
    state_dict = {key: value.contiguous() for key, value in network.state_dict().items()}
    good_pth = tmp_path / "tiny_nerve.pth"
    good_legacy = tmp_path / "tiny_legacy.pth"
    good_st = tmp_path / "tiny_nerve.safetensors"
    torch.save(state_dict, good_pth)
    torch.save(state_dict, good_legacy, _use_new_zipfile_serialization=False)
    save_file(state_dict, str(good_st))

    assert ModelAdapter(allow_unverified_checkpoints=True).inspect(str(good_pth)).scale == 2
    assert ModelAdapter(allow_unverified_checkpoints=False).inspect(str(good_st)).scale == 2
    assert ModelAdapter(allow_unverified_checkpoints=True).inspect(str(good_legacy)).scale == 2


def test_custom_stage_start_failure_uses_plain_sentence_and_keeps_raw_details_in_logs(
    tmp_path, monkeypatch, capsys
):
    from PIL import Image

    import localsr.worker.server as server_mod
    from localsr.protocol.messages import JobFailed

    photo = tmp_path / "fixture.png"
    Image.new("RGB", (8, 8), (64, 96, 128)).save(photo)

    garbage_pth = tmp_path / "garbage_model.pth"
    garbage_pth.write_bytes(b"y\x91\x02\xffnot a pytorch checkpoint")

    text_st = tmp_path / "text_as.safetensors"
    text_st.write_bytes(b"hello world")

    missing_st = tmp_path / "vanished_model.safetensors"

    for model_path, allow_pickle, expected_raw in (
        (garbage_pth, True, "Unsupported operand 121"),
        (text_st, False, "header too large"),
        (missing_st, False, "Model file not found"),
    ):
        emitted = []
        monkeypatch.setattr(server_mod, "send_message", emitted.append)
        server = server_mod.WorkerServer()
        digest = (
            hashlib.sha256(model_path.read_bytes()).hexdigest()
            if allow_pickle and model_path.exists()
            else None
        )
        server._run_image_job(
            {
                "job_id": f"job-{model_path.name}",
                "image_path": str(photo),
                "model_path": str(model_path),
                "output_path": str(tmp_path / f"out-{model_path.stem}.png"),
                "output_format": "png",
                "output_scale": 2,
                "device": "cpu",
                "tile_size": 64,
                "halo": 8,
                "precision": "fp32",
                "jpeg_quality": 95,
                "preserve_metadata": False,
                "safe_memory": True,
                "allow_unverified_checkpoint": allow_pickle,
                "approved_checkpoint_sha256": digest,
                "stages": [
                    {
                        "kind": "upscale",
                        "model_id": "__custom__",
                        "model_path": str(model_path),
                    }
                ],
            }
        )
        failed = [msg for msg in emitted if isinstance(msg, JobFailed)]
        assert len(failed) == 1
        expected = (
            f"{model_path.name} is no longer where it was. Choose the model file again."
            if not model_path.exists()
            else f"{model_path.name} is not a model file LocalSR can read."
        )
        assert failed[0].error_message == expected
        assert "__custom__" not in failed[0].error_message
        err_log = capsys.readouterr().err
        assert expected_raw in err_log


def test_a_custom_model_that_fails_while_running_keeps_its_own_error_text():
    from localsr.core.pipeline import PipelineStage, PipelineStageError

    stage = PipelineStage(kind="upscale", model_id="__custom__", model_path="/m/4xFoo.pth")
    try:
        try:
            raise RuntimeError("MPS backend out of buffers")
        except RuntimeError as error:
            raise PipelineStageError(stage, str(error)) from error
    except PipelineStageError as wrapped:
        text = str(wrapped)
    assert "is not a model file" not in text
    assert "4xFoo.pth" in text and "__custom__" not in text and "MPS backend" in text

    import pickle

    try:
        try:
            raise pickle.UnpicklingError("invalid load key, 'y'.")
        except pickle.UnpicklingError as error:
            raise PipelineStageError(stage, str(error)) from error
    except PipelineStageError as wrapped:
        assert str(wrapped) == "4xFoo.pth is not a model file LocalSR can read."


def test_pth_loader_uses_weights_only_and_refuses_reduce_and_torchscript(tmp_path, monkeypatch):
    import pickle
    from pathlib import Path

    import torch

    from localsr.core.model_adapter import _SingleReadLoader

    marker = tmp_path / "pwned.txt"

    class ReducePayload:
        def __reduce__(self):
            return (Path.write_text, (marker, "executed"))

    raw_payload = tmp_path / "reduce_raw.pth"
    with raw_payload.open("wb") as handle:
        pickle.dump(ReducePayload(), handle)

    zip_payload = tmp_path / "reduce_zip.pth"
    torch.save(ReducePayload(), zip_payload, _use_new_zipfile_serialization=True)

    class TinyModule(torch.nn.Module):
        def forward(self, x):
            return x + 1

    torchscript_pth = tmp_path / "torchscript_bypass.pth"
    torch.jit.save(torch.jit.trace(TinyModule(), torch.zeros(1)), torchscript_pth)

    loader = _SingleReadLoader()

    # Crafted __reduce__ payloads must be refused without executing.
    for path in (zip_payload, raw_payload):
        with pytest.raises((pickle.UnpicklingError, RuntimeError)):
            loader._load_pth(path)
        assert not marker.exists()

    # TorchScript archives must be refused rather than bypassing the unpickler via torch.jit.load.
    with pytest.raises(RuntimeError, match="weights_only"):
        loader._load_pth(torchscript_pth)

    # Normal zip and legacy state dicts still load with weights_only=True (keeping mmap fast path).
    zip_state = tmp_path / "weights_zip.pth"
    legacy_state = tmp_path / "weights_legacy.pth"
    expected = {"weight": torch.tensor([1.0, 2.0])}
    torch.save(expected, zip_state, _use_new_zipfile_serialization=True)
    torch.save(expected, legacy_state, _use_new_zipfile_serialization=False)

    calls: list[dict] = []
    real_load = torch.load

    def spy_load(*args, **kwargs):
        calls.append(dict(kwargs))
        return real_load(*args, **kwargs)

    monkeypatch.setattr(torch, "load", spy_load)
    loaded_zip = loader._load_pth(zip_state)
    assert torch.equal(loaded_zip["weight"], expected["weight"])
    assert calls[-1].get("weights_only") is True
    assert calls[-1].get("mmap") is True

    calls.clear()
    loaded_legacy = loader._load_pth(legacy_state)
    assert torch.equal(loaded_legacy["weight"], expected["weight"])
    assert all(call.get("weights_only") is True for call in calls)


def test_intel_mac_edition_drops_unverified_checkpoint_approval_path(tmp_path, monkeypatch):
    import torch
    from safetensors.torch import save_file

    import localsr.core.hardware as hardware
    from localsr.core.model_adapter import CheckpointSecurityError, ModelAdapter

    pth_file = tmp_path / "custom_unverified.pth"
    pth_file.write_bytes(b"fake pickle checkpoint bytes")
    digest = hashlib.sha256(pth_file.read_bytes()).hexdigest()

    st_file = tmp_path / "custom_safe.safetensors"
    save_file({"weight": torch.tensor([1.0])}, str(st_file))

    monkeypatch.setattr(hardware.sys, "platform", "darwin")
    monkeypatch.setattr(hardware.platform, "machine", lambda: "x86_64")

    # Even with explicit hash approval or allow_unverified_checkpoints=True, Intel Mac edition
    # refuses unverified .pth/.pt/.ckpt files (CVE-2025-32434 on torch 2.2.2).
    approved_adapter = ModelAdapter(allow_unverified_checkpoints=True)
    approved_adapter.approved_checkpoint = (str(pth_file), digest)
    with pytest.raises(CheckpointSecurityError, match="Intel Mac"):
        approved_adapter._checkpoint_trust(str(pth_file))

    # .safetensors stays allowed.
    assert approved_adapter._checkpoint_trust(str(st_file)) == "safe-format"
