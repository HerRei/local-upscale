"""A job that ran out of graphics memory says so in plain words, with what to try."""

from __future__ import annotations

import threading

import pytest
import torch

from localsr.core.disk_space import failure_fields
from localsr.core.inference import InferenceEngine
from localsr.core.memory_errors import (
    DeviceOutOfMemoryError,
    is_device_out_of_memory,
    is_out_of_memory,
    memory_failure_message,
)
from localsr.core.pipeline import PipelineStage, PipelineStageError
from localsr.core.video_io import VideoStageError

# The user's real failure, as PyTorch 2.15 words it on a 16 GB M1 Pro.
MPS_TEXT = (
    "MPS backend out of memory (MPS allocated: 5.57 GiB, other allocations: 552.25 MiB, "
    "max allowed: 7.34 GiB). Tried to allocate 1.44 GiB on shared pool. Use "
    "PYTORCH_MPS_HIGH_WATERMARK_RATIO=0.0 to disable upper limit for memory allocations "
    "(may cause system failure)."
)
CUDA_TEXT = "CUDA out of memory. Tried to allocate 2.00 GiB (GPU 0; 8.00 GiB total capacity)"
VIDEO_AFTER = {"interpolation": "fps120", "interpolation_order": "after_upscale"}


def assert_plain(message: str) -> None:
    assert "PYTORCH" not in message and "MPS backend" not in message and "GiB" not in message
    assert "—" not in message and "–" not in message


def test_the_users_encode_stage_failure_becomes_a_plain_sentence_with_what_to_try():
    error = VideoStageError("encode", MPS_TEXT)
    message = failure_fields(error, "/out/video.mkv", video_request=VIDEO_AFTER)["error_message"]
    assert message == (
        "LocalSR ran out of graphics memory. Turn on Safe memory mode, choose a smaller output "
        "scale or fewer fixes, or set Interpolate to Before upscaling."
    )
    assert_plain(message)


@pytest.mark.parametrize(
    "request_data",
    [{"interpolation": "off"}, {"interpolation": "x2", "interpolation_order": "before_upscale"}],
)
def test_video_advice_names_interpolation_only_when_it_runs_after_upscaling(request_data):
    message = failure_fields(RuntimeError(CUDA_TEXT), None, video_request=request_data)
    assert message["error_message"] == (
        "LocalSR ran out of graphics memory. Turn on Safe memory mode, or choose a smaller "
        "output scale or fewer fixes."
    )


def test_a_photo_that_ran_out_after_the_smallest_tile_names_the_photo_settings():
    gave_up = DeviceOutOfMemoryError(
        "Out of memory. Reduced tile size to minimum and still failed.", device_type="mps"
    )
    stage = PipelineStage(kind="upscale", model_id="m", model_path="/m.pth", role="primary")
    wrapped = PipelineStageError(stage, str(gave_up))
    wrapped.__cause__ = gave_up
    message = failure_fields(wrapped, None)["error_message"]
    assert message == (
        "LocalSR ran out of graphics memory. Turn on Safe memory mode, or choose a smaller "
        "tile size or output scale."
    )


def test_the_cpu_running_out_is_not_called_graphics_memory():
    gave_up = DeviceOutOfMemoryError("Out of memory.", device_type="cpu", step="upscaling")
    assert memory_failure_message(gave_up).startswith("LocalSR ran out of memory during upscaling.")


def test_a_message_that_already_explains_itself_is_kept():
    # SeedVR2 measures and words its own report; its cause is PyTorch's text.
    explained = RuntimeError("SeedVR2 ran out of memory during decode: 3840 × 2160 ...")
    explained.__cause__ = RuntimeError(MPS_TEXT)
    assert failure_fields(explained, None, video_request={})["error_message"] == str(explained)


def test_other_failures_keep_their_text():
    assert failure_fields(ValueError("bad"), None, video_request={}) == {"error_message": "bad"}
    assert not is_device_out_of_memory(RuntimeError("DefaultCPUAllocator: not enough memory"))
    assert is_device_out_of_memory(RuntimeError(MPS_TEXT))
    assert is_device_out_of_memory(RuntimeError(CUDA_TEXT))


def test_any_allocator_that_ran_out_counts_as_out_of_memory():
    # PyTorch 2.15's CPU allocator on macOS, as torch.empty(2**50, dtype=torch.uint8) words it.
    cpu = (
        "[enforce fail at alloc_cpu.cpp:135] err == 0. DefaultCPUAllocator: can't allocate "
        "memory: you tried to allocate 1125899906842624 bytes. Error code 12 (Cannot allocate "
        "memory)"
    )
    for error in (
        RuntimeError(MPS_TEXT),
        RuntimeError(CUDA_TEXT),
        RuntimeError(cpu),
        RuntimeError("DefaultCPUAllocator: not enough memory: you tried to allocate 8 bytes."),
        MemoryError(),
    ):
        assert is_out_of_memory(error)
    assert not is_out_of_memory(RuntimeError("Expected all tensors to be on the same device"))
    assert not is_out_of_memory(ValueError("bad"))


class _Adapter:
    def __init__(self, model):
        from localsr.core.model_adapter import NormalizedModelInfo

        self.model = model
        self.model_info = NormalizedModelInfo(
            architecture="Dummy",
            scale=1,
            in_channels=3,
            out_channels=3,
            tiling_supported=True,
            half_supported=False,
            size_requirements_min=1,
            size_requirements_mult=1,
            filename="dummy.pth",
            warnings=[],
        )

    def load(self, path, device, precision):
        return self.model, None

    def release(self):
        pass


def test_a_frame_that_never_fits_ends_in_the_typed_error_after_smaller_tiles():
    sizes: list[int] = []

    class AlwaysFull(torch.nn.Module):
        def forward(self, x):
            sizes.append(int(x.shape[-1]))
            raise RuntimeError(MPS_TEXT)

    adapter = _Adapter(AlwaysFull())
    engine = InferenceEngine(adapter)
    engine.load_model("dummy", "cpu", "fp32", adapter.model_info)
    with pytest.raises(DeviceOutOfMemoryError) as caught:
        engine.process_frame(
            torch.rand(3, 64, 64),
            adapter.model_info,
            64,
            0,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
        )
    assert caught.value.device_type == "cpu"
    assert sizes[0] == 64 and sizes[-1] == 4  # every smaller tile was tried first
    assert memory_failure_message(caught.value) is not None


def test_edit_oom_failure_uses_clear_message_while_preflight_keeps_its_text():
    expected = (
        "Not enough memory for this size. Choose a smaller size or let LocalSR "
        "place the models automatically."
    )
    assert (
        failure_fields(
            RuntimeError("Editing stopped (exit 1). ggml_vulkan: Error OutOfDeviceMemory"),
            None,
            edit_request={"job_id": "e1"},
        )["error_message"]
        == expected
    )
    assert (
        failure_fields(
            DeviceOutOfMemoryError("oom", device_type="cuda", step="edit"),
            None,
            edit_request={"job_id": "e1"},
        )["error_message"]
        == expected
    )
    assert (
        failure_fields(
            MemoryError("Choose a smaller editing model for this GPU."),
            None,
            edit_request={"job_id": "e1"},
        )["error_message"]
        == "Choose a smaller editing model for this GPU."
    )


def _reflections_failure(gave_up: DeviceOutOfMemoryError) -> str:
    """The status line of a job whose Reflections step ended in ``gave_up``, wrapped as the
    job wraps a failed stage (image_job.ImageJobRunner._run_stage)."""
    stage = PipelineStage(kind="dereflect", model_id="windowseat_q4", model_path="/ws")
    try:
        try:
            raise gave_up
        except DeviceOutOfMemoryError as error:
            raise PipelineStageError(stage, str(error)) from error
    except PipelineStageError as wrapped:
        return failure_fields(wrapped, None)["error_message"]


def test_reflections_running_out_keeps_the_guards_reason():
    from localsr.core.memory_errors import EditMemoryStop

    guard = (
        "Editing stopped to protect system memory: only 1.2 GiB of memory was left. "
        "Close apps or choose a smaller model, and retry."
    )
    message = _reflections_failure(EditMemoryStop(guard, device_type="cuda", step="dereflect"))
    assert message == guard


@pytest.mark.parametrize(("device_type", "what"), [("cpu", "memory"), ("cuda", "graphics memory")])
def test_reflections_running_out_names_the_reflections_size_not_tiles_or_scale(device_type, what):
    from localsr.core.memory_errors import EDIT_OUT_OF_MEMORY_MESSAGE

    message = _reflections_failure(
        DeviceOutOfMemoryError(
            EDIT_OUT_OF_MEMORY_MESSAGE, device_type=device_type, step="dereflect"
        )
    )
    assert message == (
        f"Reflections ran out of {what}. Choose a smaller size in the Reflections row."
    )
    assert "during dereflect" not in message and "tile size" not in message


def test_remove_background_does_not_advise_what_cannot_help_it():
    """The matte is one fixed 1024 px pass: Safe memory mode gives the GPU a smaller share (and
    made this step fail in a fresh worker), and tile size and output scale are not used."""
    stage = PipelineStage(
        kind="remove_background",
        step_id="remove_background",
        model_id="birefnet_general",
        model_path="/birefnet.safetensors",
    )
    for raw in (RuntimeError(MPS_TEXT), RuntimeError(CUDA_TEXT)):
        wrapped = PipelineStageError(stage, str(raw))
        wrapped.__cause__ = raw
        message = failure_fields(wrapped, None)["error_message"]
        assert message.startswith("Remove background ran out of graphics memory.")
        assert "Close other apps" in message
        assert "Turn on Safe memory mode" not in message
        assert_plain(message)


def test_another_step_keeps_the_tile_advice():
    stage = PipelineStage(kind="upscale", model_id="m", model_path="/m.pth", role="primary")
    wrapped = PipelineStageError(stage, MPS_TEXT)
    wrapped.__cause__ = RuntimeError(MPS_TEXT)
    assert "Turn on Safe memory mode" in failure_fields(wrapped, None)["error_message"]


def test_reflections_refusal_keeps_its_own_sentence_and_other_failures_keep_the_prefix():
    from localsr.core.dereflect import DereflectRefused

    stage = PipelineStage("dereflect", "windowseat_q2", "/b", step_id="dereflect")
    sentence = (
        "Reflections needs about 4.2 GB of free memory, and 3.1 GB is free now. Close other "
        "apps and start again, or choose a smaller size in the Reflections row."
    )
    refused = DereflectRefused(sentence)
    assert isinstance(refused, MemoryError)  # still a MemoryError for the callers that catch it
    wrapped = PipelineStageError(stage, str(refused))
    wrapped.__cause__ = refused
    assert str(wrapped) == sentence
    assert failure_fields(wrapped, "/out/photo.png")["error_message"] == sentence

    other = RuntimeError("the matte has the wrong shape")
    plain = PipelineStageError(stage, str(other))
    plain.__cause__ = other
    assert str(plain) == "dereflect stage (windowseat_q2) failed: the matte has the wrong shape"
