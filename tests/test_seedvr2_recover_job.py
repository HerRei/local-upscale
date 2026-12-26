"""Recover (Labs): the SeedVR2-3B Q4 photo model in the catalog, the worker's photo job and
the weight-free plan preview. No checkpoints are downloaded; the engine is a stand-in."""

from __future__ import annotations

import threading
from pathlib import Path

import numpy as np
import pytest

from localsr.core import seedvr2_photo as sp
from localsr.core.model_catalog import (
    COMING_SOON_BY_ID,
    PHOTO_CATALOG_BY_ID,
    VIDEO_CATALOG_BY_ID,
    ModelDetail,
    ModelStore,
)

GIB = 1024**3


def _recover():
    return PHOTO_CATALOG_BY_ID[sp.PHOTO_MODEL_ID]


# ---------------------------------------------------------------- catalog


def test_recover_replaces_the_flux2_klein_stand_in():
    assert "localsr_recover_klein_x4" not in COMING_SOON_BY_ID
    model = _recover()
    assert model.engine_kind == sp.ENGINE_KIND
    assert model.name.endswith(" — Labs") and model.name.startswith("Recover")
    assert model.detail is ModelDetail.GENERATIVE
    assert model.scales == (1, 2, 4)
    assert model.gpu_only
    assert model.parameters == ()


def test_recover_reuses_the_video_q4_bundle_without_a_new_download(tmp_path):
    model = _recover()
    video = VIDEO_CATALOG_BY_ID[sp.MODEL_ID]
    assert model.family == video.family
    assert [(f.filename, f.size_bytes, f.sha256, f.download_url) for f in model.files] == [
        (f.filename, f.size_bytes, f.sha256, f.download_url) for f in video.files
    ]
    assert model.license_name == video.license_name == "Apache-2.0"
    assert {part.license_name for part in model.licenses} == {"Apache-2.0"}
    assert model.total_size_bytes == video.total_size_bytes
    store = ModelStore(tmp_path)
    assert store.bundle_dir_for(model) == store.bundle_dir_for(video)
    # The same files on disk: a video Q4 download counts as Recover's, nothing missing.
    assert store.bundle_missing_bytes(model) == store.bundle_missing_bytes(video)


def test_recover_floors_follow_the_measured_gate():
    model = _recover()
    # Macs: the video Labs floor; graphics cards: the smallest pass (0.26 MP) plus the reserve
    # needs 3.6 GiB free on CUDA and 4.0 GiB on ROCm, so a 6 GB card.
    assert model.min_unified_memory_gb == 16
    assert model.min_vram_gb == 6
    assert sp.need_bytes("cuda", sp.MIN_TILE_PIXELS) + sp.GPU_RESERVE < 6 * GIB
    assert sp.need_bytes("rocm", sp.MIN_TILE_PIXELS) + sp.GPU_RESERVE < 6 * GIB
    # The library's peaks are one 2 MP pass.
    assert abs(model.peak_memory_bytes - sp.need_bytes("mps", 2_000_000)) < 2**20
    assert abs(model.peak_vram_bytes - sp.need_bytes("cuda", 2_000_000)) < 2**20


def test_photo_model_and_factor():
    assert sp.photo_model(sp.PHOTO_MODEL_ID) is _recover()
    assert sp.photo_model("kandinsky_imagesr_2_q8") is None
    assert sp.photo_model(sp.MODEL_ID) is None
    assert [sp.factor_for("upscale", s) for s in (1, 2, 3, 4, None)] == [1, 2, 4, 4, 4]
    assert sp.factor_for("restore", None) == 1
    with pytest.raises(sp.RecoverRefused, match="up to 4"):
        sp.factor_for("upscale", 8)


# ---------------------------------------------------------------- engine feature


def test_the_engine_lists_recover_wherever_seedvr2_runs(monkeypatch):
    """The Labs switch is the user's, in Settings > Labs (the host keeps it); the engine only
    says it can run Recover."""
    from localsr.worker import server

    monkeypatch.delenv("LSR_LABS_SEEDVR2_RECOVER", raising=False)
    assert sp.FEATURE in server._engine_features(video_engines=["spandrel_image", "seedvr2"])
    assert sp.FEATURE not in server._engine_features(video_engines=["spandrel_image"])


# ---------------------------------------------------------------- plan preview


def _preview(device, *, total, free, ram_total=32 * GIB, ram_free=20 * GIB, shape=(1448, 1448)):
    from localsr.core.kandinsky_sr import preview_photo_plans

    entries = preview_photo_plans(
        device,
        output_shape=shape,
        model_ids=[sp.PHOTO_MODEL_ID],
        total_ram=ram_total,
        ram_free=ram_free,
        device_total=total,
        device_free=free,
    )
    assert [entry["model_id"] for entry in entries] == [sp.PHOTO_MODEL_ID]
    return entries[0]


@pytest.fixture
def seedvr2_runtime(monkeypatch):
    monkeypatch.setattr(sp, "runtime_issue", lambda: None)
    monkeypatch.setattr(sp, "backend_for", lambda device: "cuda" if "cuda" in device else device)


def test_preview_admits_a_2mp_result_in_one_pass_on_a_free_8gb_card(seedvr2_runtime):
    entry = _preview("cuda:0", total=8 * GIB, free=7 * GIB)
    assert entry["admitted"] and entry["execution_unit"] == "cuda"
    assert entry["runs_in_parts"] is False
    assert entry["required_bytes"] == sp.need_bytes("cuda", 1448 * 1448)


def test_preview_runs_a_large_result_in_parts(seedvr2_runtime):
    entry = _preview("cuda:0", total=8 * GIB, free=7 * GIB, shape=(4000, 6000))
    assert entry["admitted"] and entry["runs_in_parts"] and entry["may_change_seams"]


def test_preview_refuses_a_busy_card_with_the_smallest_pass_need(seedvr2_runtime):
    entry = _preview("cuda:0", total=8 * GIB, free=3 * GIB)
    assert not entry["admitted"] and entry["reason_code"] == "busy_gpu"
    assert entry["required_bytes"] == sp.need_bytes("cuda", sp.MIN_TILE_PIXELS) + sp.GPU_RESERVE
    assert entry["available_bytes"] == 3 * GIB


def test_preview_refuses_small_cards_8gb_macs_and_the_cpu(seedvr2_runtime):
    assert _preview("cuda:0", total=4 * GIB, free=4 * GIB)["reason_code"] == (
        "installed_gpu_too_small"
    )
    mac8 = _preview("mps", total=8 * GIB, free=6 * GIB, ram_total=8 * GIB, ram_free=6 * GIB)
    assert mac8["reason_code"] == "installed_mac_too_small"
    assert _preview("cpu", total=0, free=0)["reason_code"] == "unsupported_cpu"


def test_preview_says_busy_mac_from_unified_memory(seedvr2_runtime):
    busy = _preview("mps", total=16 * GIB, free=5 * GIB, ram_total=16 * GIB, ram_free=5 * GIB)
    assert not busy["admitted"] and busy["reason_code"] == "busy_mac"
    fine = _preview("mps", total=16 * GIB, free=11 * GIB, ram_total=16 * GIB, ram_free=11 * GIB)
    assert fine["admitted"] and fine["pool"] == "unified"


def test_live_mac_preview_reads_the_same_figure_as_the_job(seedvr2_runtime, monkeypatch):
    """Lane 447: the plan preview read psutil's "available" (4.6 GiB on a 16 GB Mac with a
    browser open) and showed busy_mac while the job's gate reads what macOS can free."""
    from localsr.core import kandinsky_sr
    from localsr.core.kandinsky_sr import preview_photo_plans

    monkeypatch.setattr(
        kandinsky_sr, "memory_reading", lambda device, held_bytes=0: (int(4.6 * GIB), "RAM")
    )
    monkeypatch.setattr(sp, "device_memory", lambda device: (16 * GIB, 7 * GIB))
    (entry,) = preview_photo_plans(
        "mps", output_shape=(2000, 2000), model_ids=[sp.PHOTO_MODEL_ID], total_ram=16 * GIB
    )
    assert entry["admitted"] and entry["available_bytes"] == 7 * GIB
    assert entry["runs_in_parts"]  # 4 MP in passes of at most 0.5 MP on a 16 GB Mac


def test_preview_without_the_seedvr2_runtime(monkeypatch):
    monkeypatch.setattr(sp, "runtime_issue", lambda: "SeedVR2 needs PyTorch 2.5")
    assert _preview("cuda:0", total=8 * GIB, free=7 * GIB)["reason_code"] == "runtime_unavailable"


# ---------------------------------------------------------------- worker photo job


class _FakeEngine:
    """SeedVR2Engine's photo surface: nearest-neighbour enlargement, one frame per call."""

    made: list[dict] = []
    instances: list[_FakeEngine] = []

    def __init__(self, bundle_dir, device, precision, **kwargs):
        _FakeEngine.made.append(
            {"bundle_dir": bundle_dir, "device": device, "precision": precision, **kwargs}
        )
        _FakeEngine.instances.append(self)
        self.closed = False

    def process_frames(self, frames, *, resolution, batch_size, seed, **_):
        (frame,) = frames
        scale = resolution // min(frame.shape[:2])
        return [np.repeat(np.repeat(frame, scale, 0), scale, 1)]

    def close(self):
        self.closed = True


def _job(tmp_path, monkeypatch, *, scale=4, bit_depth=8, memory=(16 * GIB, 12 * GIB)):
    from PIL import Image
    from test_kandinsky_sr import job_data, make_runner

    from localsr.core import kandinsky_sr

    rng = np.random.default_rng(3)
    pixels = rng.integers(0, 255, (19, 28, 3), dtype=np.uint8)
    source = tmp_path / "input.png"
    Image.fromarray(pixels).save(source)
    data = job_data(tmp_path, source, scale=scale, model_id=sp.PHOTO_MODEL_ID)
    data["device"] = "cuda:0"
    if bit_depth == 16:
        data["output_bit_depth"] = 16
    runner, messages, _ = make_runner(monkeypatch, tmp_path, pipeline=None)
    monkeypatch.setattr(kandinsky_sr, "verify_bundle", lambda model, supplied, **kw: Path(supplied))
    monkeypatch.setattr(sp, "device_memory", lambda device: memory)
    monkeypatch.setattr(sp, "backend_for", lambda device: "cuda")
    monkeypatch.setattr(sp, "_engine_class", lambda: _FakeEngine)
    _FakeEngine.made.clear()
    _FakeEngine.instances.clear()
    return runner, messages, data, pixels


def test_a_photo_job_runs_recover_into_its_output(tmp_path, monkeypatch):
    from PIL import Image

    from localsr.protocol.messages import JobCompleted, TileUpdate
    from localsr.worker.request_validation import validate_image_job

    runner, messages, data, pixels = _job(tmp_path, monkeypatch)
    validate_image_job(data)
    runner.run("recover", data)

    assert any(isinstance(message, JobCompleted) for message in messages), messages
    with Image.open(data["output_path"]) as result:
        assert result.size == (112, 76)
        np.testing.assert_array_equal(
            np.asarray(result.convert("RGB")), np.repeat(np.repeat(pixels, 4, 0), 4, 1)
        )
    (made,) = _FakeEngine.made
    assert made["model_id"] == sp.MODEL_ID and made["total_frames"] == 1
    assert made["bundle_dir"] == data["stages"][0]["model_path"]
    done = [m for m in messages if isinstance(m, TileUpdate) and m.phase == "completed"]
    assert done and done[-1].completed_tiles == done[-1].total_tiles


def test_a_recover_refusal_fails_the_stage_with_its_advice(tmp_path, monkeypatch):
    from localsr.core.pipeline import PipelineStageError

    runner, _, data, _ = _job(tmp_path, monkeypatch, memory=(8 * GIB, 2 * GIB))
    with pytest.raises(PipelineStageError, match="Close other apps") as failed:
        runner.run("recover", data)
    assert "3.6 GiB" in str(failed.value) and "2.0 GiB is free" in str(failed.value)
    assert _FakeEngine.made == []


def test_recover_honours_the_stop_button(tmp_path, monkeypatch):
    from localsr.protocol.messages import JobCancelled

    runner, messages, data, _ = _job(tmp_path, monkeypatch)
    runner.cancel_event.set()
    runner.run("recover", data)
    assert any(isinstance(m, JobCancelled) for m in messages), messages


def test_recover_writes_16_bit_outputs(tmp_path, monkeypatch):
    from PIL import Image

    runner, messages, data, pixels = _job(tmp_path, monkeypatch, scale=2, bit_depth=16)
    data["output_format"] = "png"
    runner.run("recover", data)
    with Image.open(data["output_path"]) as result:
        assert result.size == (56, 38)
        assert result.mode in ("I;16", "I;16B", "RGB", "I")


def test_recover_stays_loaded_across_a_photo_batch_and_evicts_on_switch_or_unload(
    tmp_path, monkeypatch
):
    """L5: consecutive Recover jobs with matching model/device/precision reuse one loaded
    SeedVR2Engine across the batch; switching model/device/precision, running another step
    needing VRAM, hitting memory pressure, cancelling or unloading deterministically closes it."""
    from types import SimpleNamespace

    import torch
    from PIL import Image

    from localsr.protocol.messages import JobCancelled, JobCompleted

    runner, messages, data, pixels = _job(tmp_path, monkeypatch)

    # 1. Batch reuse: 3 consecutive Recover photos load once and keep the runner warm.
    for index, scale in enumerate((4, 2, 4)):
        src = tmp_path / f"batch_{index}.png"
        Image.fromarray(np.roll(pixels, index, axis=0)).save(src)
        item = {
            **data,
            "image_path": str(src),
            "output_path": str(tmp_path / f"out_{index}.png"),
            "output_scale": scale,
            "stages": [{**data["stages"][0], "scale": scale}],
        }
        runner.run(f"recover-{index}", item)

    completed = [m for m in messages if isinstance(m, JobCompleted)]
    assert len(completed) == 3
    assert len(_FakeEngine.made) == 1
    first_instance = _FakeEngine.instances[0]
    assert not first_instance.closed

    # 2. Changing precision (or device) evicts the old runner before loading the new one.
    fp16_job = {
        **data,
        "precision": "fp16",
        "output_path": str(tmp_path / "out_fp16.png"),
    }
    runner.run("recover-fp16", fp16_job)
    assert first_instance.closed
    assert len(_FakeEngine.made) == 2
    second_instance = _FakeEngine.instances[1]
    assert not second_instance.closed

    # 3. Switching to a different primary model evicts Recover before the new model loads.
    evicted_on_switch = []

    def inspect_checkpoint(path):
        if path.endswith("photo_s.pth"):
            evicted_on_switch.append(second_instance.closed)
            return SimpleNamespace(
                architecture="PULSE",
                scale=4,
                in_channels=3,
                out_channels=3,
                half_supported=False,
                bfloat16_supported=False,
                size_requirements_min=1,
                size_requirements_mult=1,
                model_id="localsr_photo_s_x4_v1",
                tags=[],
            )
        evicted_before_step.append(third_instance.closed)
        return SimpleNamespace(
            architecture="RealPLKSR",
            scale=1,
            in_channels=3,
            out_channels=3,
            half_supported=False,
            bfloat16_supported=False,
            size_requirements_min=1,
            size_requirements_mult=1,
            model_id="denoise_realplksr_1x",
            tags=[],
        )

    def load_checkpoint(path, _dev, _prec, **_kw):
        import spandrel

        is_upscaler = path.endswith("photo_s.pth")
        scale = 4 if is_upscaler else 1
        net = (
            torch.nn.Sequential(
                torch.nn.Conv2d(3, 3 * 16, 1),
                torch.nn.PixelShuffle(4),
            )
            if is_upscaler
            else torch.nn.Conv2d(3, 3, 1)
        )
        with torch.no_grad():
            for param in net.parameters():
                param.zero_()
        desc = spandrel.ImageModelDescriptor(
            net,
            state_dict=net.state_dict(),
            architecture=SimpleNamespace(name="PULSE" if is_upscaler else "RealPLKSR"),
            purpose="SR" if is_upscaler else "Restoration",
            tags=[],
            supports_half=False,
            supports_bfloat16=False,
            scale=scale,
            input_channels=3,
            output_channels=3,
            size_requirements=spandrel.SizeRequirements(minimum=1, multiple_of=1),
        )
        return desc, None

    runner.model_adapter.inspect = inspect_checkpoint
    runner.model_adapter.load = load_checkpoint

    photo_s_path = str(tmp_path / "photo_s.pth")
    other_primary_job = {
        **data,
        "device": "cpu",
        "model_path": photo_s_path,
        "stages": [
            {
                "step_id": "upscale",
                "kind": "upscale",
                "model_id": "localsr_photo_s_x4_v1",
                "model_path": photo_s_path,
                "scale": 4,
                "params": {},
            }
        ],
        "output_path": str(tmp_path / "out_other_primary.png"),
    }
    runner.run("other-primary", other_primary_job)
    assert second_instance.closed
    assert evicted_on_switch == [True]

    # Reload Recover, then run a job with a preprocess model stage needing VRAM -> evicted first.
    runner.run("recover-warm-again", {**data, "output_path": str(tmp_path / "out_warm.png")})
    assert len(_FakeEngine.made) == 3
    third_instance = _FakeEngine.instances[2]
    assert not third_instance.closed

    evicted_before_step = []
    denoise_then_recover = {
        **data,
        "device": "cpu",
        "output_path": str(tmp_path / "out_after_denoise.png"),
        "stages": [
            {
                "step_id": "noise",
                "kind": "restore",
                "model_id": "denoise_realplksr_1x",
                "model_path": str(tmp_path / "denoise.pth"),
                "scale": 1,
                "params": {},
            },
            data["stages"][0],
        ],
    }
    monkeypatch.setattr(sp, "backend_for", lambda device: "cuda")
    runner.run("denoise-and-recover", denoise_then_recover)
    assert evicted_before_step == [True]
    assert len(_FakeEngine.made) == 4
    fourth_instance = _FakeEngine.instances[3]
    assert not fourth_instance.closed

    # 4. Memory pressure (release_under_memory_pressure) deterministically closes and evicts it.
    runner.engine.release_under_memory_pressure()
    assert fourth_instance.closed
    assert runner.engine.loaded_entry(data["stages"][0]["model_path"]) is None

    # 5. Cancellation before or mid-tile during a Recover job deterministically evicts any cached runner.
    runner.run("recover-before-cancel", {**data, "output_path": str(tmp_path / "out_c0.png")})
    fifth_instance = _FakeEngine.instances[4]
    assert not fifth_instance.closed
    runner.cancel_event.set()
    runner.run("recover-cancelled", {**data, "output_path": str(tmp_path / "out_c1.png")})
    assert fifth_instance.closed
    assert any(isinstance(m, JobCancelled) for m in messages)

    runner.cancel_event.clear()
    runner.run("recover-before-midtile", {**data, "output_path": str(tmp_path / "out_c2.png")})
    sixth_instance = _FakeEngine.instances[5]
    assert not sixth_instance.closed

    original_frames = sixth_instance.process_frames

    def cancel_mid_pass(*args, **kwargs):
        runner.cancel_event.set()
        return original_frames(*args, **kwargs)

    sixth_instance.process_frames = cancel_mid_pass
    runner.run("recover-cancelled-midtile", {**data, "output_path": str(tmp_path / "out_c3.png")})
    assert sixth_instance.closed
    assert runner.engine.loaded_entry(data["stages"][0]["model_path"]) is None


def test_cached_recover_evicts_on_memory_shortage_and_credits_own_held_vram(tmp_path, monkeypatch):
    """A cached Recover runner does not double-charge its own resident VRAM on consecutive photos,
    and evicts cleanly when external memory pressure leaves too little room."""
    from types import SimpleNamespace

    import torch

    runner, _, data, _ = _job(tmp_path, monkeypatch, memory=(8 * GIB, 7 * GIB))

    class _ResidentFakeEngine(_FakeEngine):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            weight = torch.empty((1,), dtype=torch.uint8)
            self.runner = SimpleNamespace(
                dit=SimpleNamespace(
                    parameters=lambda: [weight],
                    buffers=lambda: [],
                ),
                vae=None,
            )

    monkeypatch.setattr(sp, "_engine_class", lambda: _ResidentFakeEngine)
    monkeypatch.setattr(
        sp._CachedRecover,
        "held_bytes",
        lambda self, device, backend: 0 if self.closed else 3 * GIB,
    )
    runner.run("photo-1", data)
    assert len(_FakeEngine.instances) == 1 and not _FakeEngine.instances[0].closed

    # Photo plan preview while Recover is cached does not crash and credits Recover's held VRAM.
    from localsr.core.kandinsky_sr import preview_photo_plans

    monkeypatch.setattr(sp, "runtime_issue", lambda: None)
    (plan_row,) = preview_photo_plans(
        "cuda:0",
        model_ids=[sp.PHOTO_MODEL_ID],
        engine=runner.engine,
        device_total=8 * GIB,
        device_free=4 * GIB,
    )
    assert plan_row["admitted"] is True
    assert plan_row["available_bytes"] == 7 * GIB

    # Photo 2 sees 4 GiB free + 3 GiB held by Recover itself = 7 GiB effective -> reuses without reload.
    monkeypatch.setattr(sp, "device_memory", lambda device: (8 * GIB, 4 * GIB))
    runner.run("photo-2", {**data, "output_path": str(tmp_path / "out2.png")})
    assert len(_FakeEngine.instances) == 1 and not _FakeEngine.instances[0].closed

    # External GPU app eats VRAM (only 0.4 GiB free + 3 GiB held = 3.4 GiB < 4.1 GiB floor) -> refuses AND evicts!
    from localsr.core.pipeline import PipelineStageError

    monkeypatch.setattr(sp, "device_memory", lambda device: (8 * GIB, int(0.4 * GIB)))
    with pytest.raises(PipelineStageError, match="Close other apps"):
        runner.run("photo-3", {**data, "output_path": str(tmp_path / "out3.png")})
    assert _FakeEngine.instances[0].closed


def test_a_cancel_event_reaches_the_tile_loop():
    event = threading.Event()
    event.set()
    image = np.zeros((40, 40, 3), np.uint8)
    with pytest.raises(InterruptedError):
        sp.recover(
            image,
            2,
            lambda t: np.repeat(np.repeat(t, 2, 0), 2, 1),
            tile_pixels=40 * 40,
            cancel_event=event,
        )


def test_worker_shutdown_and_cancel_evict_cached_recover(tmp_path, monkeypatch):
    """WorkerServer cancel_request and shutdown_request deterministically close cached Recover."""
    from localsr.worker import server as worker

    runner, _, data, _ = _job(tmp_path, monkeypatch)
    runner.run("recover-warm", data)
    assert len(_FakeEngine.instances) == 1 and not _FakeEngine.instances[0].closed

    srv = worker.WorkerServer()
    srv.engine = runner.engine
    monkeypatch.setattr(srv, "reader_thread_func", lambda: None)
    monkeypatch.setattr(worker, "send_message", lambda _msg: None)
    srv.message_queue.put({"type": "cancel_request", "data": {"job_id": "idle-cancel"}})
    srv.message_queue.put({"type": "shutdown_request"})
    srv.run()
    assert _FakeEngine.instances[0].closed
    assert runner.engine.loaded_entry(data["stages"][0]["model_path"]) is None

    runner.run("recover-warm-2", {**data, "output_path": str(tmp_path / "out_s2.png")})
    assert len(_FakeEngine.instances) == 2 and not _FakeEngine.instances[1].closed

    srv2 = worker.WorkerServer()
    srv2.engine = runner.engine
    monkeypatch.setattr(srv2, "reader_thread_func", lambda: None)
    monkeypatch.setattr(worker, "send_message", lambda _msg: None)
    srv2.message_queue.put({"type": "shutdown_request"})
    srv2.run()
    assert _FakeEngine.instances[1].closed
    assert runner.engine.loaded_entry(data["stages"][0]["model_path"]) is None
