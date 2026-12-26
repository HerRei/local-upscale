"""A model step hands the device's memory back, so the next job in the same worker fits.

Remove background is one forward pass of about 6 GiB at its fixed 1024 px. The allocator
kept those blocks, and in a worker that ran jobs back to back (Low light, then Remove
background, then another photo) the next request for 960 MiB found the allowance full of
cached blocks of other sizes and failed while nothing was in use.
"""

from types import SimpleNamespace

import pytest
import torch

from localsr.worker import image_job
from localsr.worker.image_job import ImageJobRunner


def _runner_with(monkeypatch, step):
    events: list = []
    monkeypatch.setattr(
        image_job, "free_device_memory", lambda device: events.append(("free", device))
    )

    def run(self, *args):
        events.append(("run",))
        return step()

    monkeypatch.setattr(ImageJobRunner, "_load_and_run_model_step", run)
    return object.__new__(ImageJobRunner), events


def _call(runner):
    stage = SimpleNamespace(step_id="remove_background")
    return runner._run_model_step({}, stage, 0, {"device": "mps"}, None, [])


def test_a_model_step_frees_the_device_before_it_runs_and_the_job_after_it(monkeypatch):
    runner, events = _runner_with(monkeypatch, lambda: "matte")
    assert _call(runner) == "matte"
    assert events == [("free", "mps"), ("run",)]
    # The step's own blocks go back when the job is over, not while its photo waits.
    runner._free_after_steps()
    assert events == [("free", "mps"), ("run",), ("free", "mps")]
    runner._free_after_steps()
    assert events[-1] == ("free", "mps") and len(events) == 3


def test_a_failed_model_step_frees_the_device_at_the_end_of_the_job_too(monkeypatch):
    def fail():
        raise RuntimeError("MPS backend out of memory")

    runner, events = _runner_with(monkeypatch, fail)
    with pytest.raises(RuntimeError, match="out of memory"):
        _call(runner)
    runner._free_after_steps()
    assert events == [("free", "mps"), ("run",), ("free", "mps")]


def test_a_job_without_a_model_step_leaves_the_cache_alone(monkeypatch):
    runner, events = _runner_with(monkeypatch, lambda: "matte")
    runner._free_after_steps()
    assert events == []


def test_a_device_torch_does_not_know_is_not_an_error():
    # DirectML and OpenVINO ids are no torch device: nothing to flush, nothing raised.
    image_job.free_device_memory("directml:0")
    image_job.free_device_memory("openvino:GPU")


def test_free_device_memory_goes_to_the_jobs_device(monkeypatch):
    from localsr.core import lowlight

    seen = []
    monkeypatch.setattr(lowlight, "free_device_memory", seen.append)
    monkeypatch.setattr(image_job, "_cached_device_bytes", lambda device: 2 * 2**30)
    image_job.free_device_memory("cpu")
    assert seen == [torch.device("cpu")]


def test_a_nearly_empty_cache_costs_nothing(monkeypatch):
    from localsr.core import lowlight

    seen = []
    monkeypatch.setattr(lowlight, "free_device_memory", seen.append)
    monkeypatch.setattr(
        image_job, "_cached_device_bytes", lambda device: image_job.DEVICE_CACHE_FLUSH_BYTES - 1
    )
    image_job.free_device_memory("mps")
    assert seen == []


@pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")
def test_the_apple_gpu_gives_its_cached_blocks_back():
    # Counted from what the device holds once its cache is flushed: tests that ran before in
    # the same process may keep tensors of their own on it.
    image_job.free_device_memory_now("mps")
    baseline = torch.mps.driver_allocated_memory()
    block = torch.empty(256 * 1024 * 1024, dtype=torch.float32, device="mps")  # 1 GiB
    del block
    cached = torch.mps.driver_allocated_memory()
    assert cached >= baseline + 2**30, (baseline, cached)  # nothing refers to it
    image_job.free_device_memory("mps")
    after = torch.mps.driver_allocated_memory()
    assert after < baseline + 2**29, (baseline, cached, after)
