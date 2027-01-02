"""Memory policy and failure evidence without allocating GPU checkpoints."""

import pytest

from localsr.core.video_memory import VideoMemoryMonitor, seed_memory_plan


@pytest.mark.parametrize(
    "device,low,frames,tile,overlap,blocks,tensors",
    [
        ("cuda:0", True, 5, 128, 0, 32, True),  # CUDA and ROCm use this same API.
        ("cuda:0", False, 5, 128, 0, 0, False),
        ("mps", True, 5, 256, 64, 0, False),
        ("mps:0", False, 5, 256, 64, 0, False),
        ("cpu", True, 5, 128, 0, 0, False),
    ],
)
def test_platform_memory_plan(device, low, frames, tile, overlap, blocks, tensors):
    plan = seed_memory_plan(device, low)
    assert (
        plan.clip_frames,
        plan.vae_tile_size,
        plan.vae_tile_overlap,
        plan.blocks_to_swap,
        plan.offload_tensors,
    ) == (
        frames,
        tile,
        overlap,
        blocks,
        tensors,
    )


def test_oom_freezes_pre_cleanup_evidence_and_emits_independent_packets():
    packets = []
    measurements = dict(
        gpu_sample_available=True,
        device_total_memory=16 * 2**30,
        device_free_memory=2**30,
        device_allocated_memory=12 * 2**30,
        device_reserved_memory=14 * 2**30,
        device_peak_memory=13 * 2**30,
    )
    monitor = VideoMemoryMonitor(
        "test", "cuda:0", False, packets.append, sampler=lambda _: measurements
    )
    monitor.configure(2160, 3840, 9)
    monitor.phase("decoding")
    monitor.sample()
    monitor.capture_oom()
    measurements.update(
        device_allocated_memory=0,
        device_free_memory=15 * 2**30,
        device_reserved_memory=0,
        device_peak_memory=0,
    )
    monitor.sample()
    message = monitor.oom_message()
    assert "decoding: 2160 × 3840" in message
    assert "13.00 GiB allocated" in message
    assert "1.00 GiB free of 16.00 GiB" in message
    assert "Enable Reduce GPU memory" in message
    assert packets[-1].oom and not packets[0].oom
    assert packets[-1].device_allocated_memory == 12 * 2**30


def test_sampler_failure_is_unavailable_and_monitor_stops_with_job():
    packets = []

    def unavailable(_):
        raise RuntimeError("device disappeared")

    with VideoMemoryMonitor(
        "test", "cpu", True, packets.append, sampler=unavailable, interval=0.01
    ) as monitor:
        assert not packets[-1].gpu_sample_available
    count = len(packets)
    assert len(packets) == count
    assert not monitor.thread.is_alive()


def test_peak_survives_a_later_lower_allocation():
    packets = []
    sample = {"device_allocated_memory": 100}
    monitor = VideoMemoryMonitor("test", "cpu", True, packets.append, sampler=lambda _: sample)
    monitor.sample()
    sample["device_allocated_memory"] = 20
    monitor.sample()
    assert packets[-1].device_peak_memory == 100
    assert packets[0].device_allocated_memory == 100


@pytest.mark.parametrize(
    "model_kind,expected_name",
    [
        ("flashvsr", "FlashVSR"),
        ("kandinsky_vsr", "Kandinsky VSR 2.0"),
        ("seedvr2", "SeedVR2"),
        ("other_vsr", "other_vsr"),
    ],
)
def test_temporal_oom_message_names_the_engine_that_ran(
    tmp_path, monkeypatch, model_kind, expected_name
):
    import threading
    from types import SimpleNamespace

    import torch
    from test_video_timing import IdentityEngine, make_vfr

    from localsr.core.disk_space import failure_fields
    from localsr.worker.server import WorkerServer

    messages = []
    monkeypatch.setattr("localsr.worker.server.send_message", messages.append)

    class OutOfMemory(IdentityEngine):
        def process_frames(self, frames, **kwargs):
            raise torch.OutOfMemoryError(
                "CUDA out of memory. Tried to allocate 2.00 GiB. GPU 0 has a total capacity "
                "of 7.79 GiB of which 1.10 GiB is free."
            )

    source = make_vfr(tmp_path / "input.mp4")
    output = tmp_path / "output.mp4"
    worker = SimpleNamespace(cancel_event=threading.Event(), _emit_live_preview=lambda _: None)
    with pytest.raises(RuntimeError) as failure:
        WorkerServer._run_temporal_video_job(
            worker,
            "oom",
            {
                "video_path": str(source),
                "output_video_path": str(output),
                "preview_enabled": False,
                "model_kind": model_kind,
                "device": "cuda:0",
            },
            lambda *_a, **_k: OutOfMemory(),
        )
    shown = failure_fields(failure.value, str(output), video_request={})["error_message"]
    assert shown.startswith(f"{expected_name} ran out of memory"), shown
    if model_kind != "seedvr2":
        assert "SeedVR2" not in shown, shown
        assert "Memory saving" not in shown, shown
        assert "Reduce GPU memory" not in shown, shown
        assert "Close other programs that use the GPU" in shown, shown
        assert "smaller Size or Target" in shown, shown
        assert "another video model" in shown or "tiled HAT-S" in shown, shown


def _cuda_24gb_sample(_device):
    gib = 1024**3
    return dict(
        gpu_sample_available=True,
        device_total_memory=24 * gib,
        device_free_memory=1 * gib,
        device_allocated_memory=20 * gib,
        device_reserved_memory=22 * gib,
        device_peak_memory=21 * gib,
    )


def test_seedvr2_cuda_oom_describes_actual_resident_plan_and_never_asks_to_enable_checked_box(
    monkeypatch,
):
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID

    monkeypatch.delenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", raising=False)
    gib = 1024**3
    q4_bytes = VIDEO_CATALOG_BY_ID["seedvr2_3b_q4"].files[0].size_bytes
    plan = seed_memory_plan(
        "cuda:0",
        True,
        free_bytes=22 * gib,
        dit_bytes=q4_bytes,
        output_size=(1920, 1080),
        total_frames=300,
    )
    assert plan.keep_dit_resident is True
    assert (plan.clip_frames, plan.vae_tile_size, plan.blocks_to_swap, plan.offload_tensors) == (
        21,
        128,
        0,
        False,
    )

    packets = []
    monitor = VideoMemoryMonitor("job", "cuda:0", True, packets.append, sampler=_cuda_24gb_sample)
    monitor.configure(1920, 1080, plan.clip_frames)
    monitor.use_seed_plan(plan)
    monitor.phase("decoding")
    message = monitor.oom_message()

    assert "Enable Reduce GPU memory" not in message, message
    assert "up to 21 frames/clip" in message, message
    assert "128 px VAE tiles" in message, message
    assert "CPU block swap and tensor offload off" in message, message


def test_seedvr2_cuda_oom_resident_with_box_off_does_not_advise_box(monkeypatch):
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID

    monkeypatch.delenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", raising=False)
    gib = 1024**3
    q4_bytes = VIDEO_CATALOG_BY_ID["seedvr2_3b_q4"].files[0].size_bytes
    plan = seed_memory_plan(
        "cuda:0",
        False,
        free_bytes=22 * gib,
        dit_bytes=q4_bytes,
        output_size=(1920, 1080),
        total_frames=300,
    )
    assert plan.keep_dit_resident is True

    packets = []
    monitor = VideoMemoryMonitor("job", "cuda:0", False, packets.append, sampler=_cuda_24gb_sample)
    monitor.configure(1920, 1080, plan.clip_frames)
    monitor.use_seed_plan(plan)
    monitor.phase("decoding")
    message = monitor.oom_message()

    assert "Enable Reduce GPU memory" not in message, message
    assert "up to 21 frames/clip" in message, message
    assert "128 px VAE tiles" in message, message
    assert "CPU block swap and tensor offload off" in message, message


def test_seedvr2_cuda_oom_offloaded_plan_describes_block_swap_and_offload_on(monkeypatch):
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID

    monkeypatch.delenv("LSR_SEEDVR2_CUDA_MEMORY_PLAN", raising=False)
    gib = 1024**3
    q4_bytes = VIDEO_CATALOG_BY_ID["seedvr2_3b_q4"].files[0].size_bytes
    plan = seed_memory_plan(
        "cuda:0",
        False,
        free_bytes=7 * gib,
        dit_bytes=q4_bytes,
        output_size=(1920, 1080),
        total_frames=300,
    )
    assert plan.keep_dit_resident is False
    assert (plan.clip_frames, plan.vae_tile_size, plan.blocks_to_swap, plan.offload_tensors) == (
        5,
        128,
        32,
        True,
    )

    packets = []
    monitor = VideoMemoryMonitor("job", "cuda:0", False, packets.append, sampler=_cuda_24gb_sample)
    monitor.configure(1920, 1080, plan.clip_frames)
    monitor.use_seed_plan(plan)
    monitor.phase("decoding")
    message = monitor.oom_message()

    assert "Enable Reduce GPU memory" not in message, message
    assert "up to 5 frames/clip" in message, message
    assert "128 px VAE tiles" in message, message
    assert "CPU block swap (32 blocks) and tensor offload on" in message, message
    assert "already active" in message, message


def test_flashvsr_free_gpu_refusal_does_not_advise_a_smaller_output():
    # The 9 GB gate does not depend on the output size, so a smaller output would not help.
    from localsr.core.model_catalog import all_video_models
    from localsr.core.video_memory import preview_video_bundle

    gib = 1024**3
    model = next(m for m in all_video_models() if m.model_id == "flashvsr_v11")
    preview = preview_video_bundle(
        model,
        device_id="cuda:0",
        device_type="cuda",
        video_engines=("flashvsr",),
        total_gpu_bytes=16 * gib,
        free_gpu_bytes=8 * gib,
        total_ram_bytes=32 * gib,
        free_ram_bytes=24 * gib,
        output_size=(1280, 720),
    )
    assert preview.admitted is False
    assert preview.reason == (
        "FlashVSR needs about 9 GB of free GPU memory. Close GPU apps or use Per frame."
    )
