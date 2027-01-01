"""Core ML backend: fixed tile windows, the gate and fallbacks, and a real conversion."""

import importlib.util
import json
import logging
import os
import re
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import spandrel
import torch
import torch.nn.functional as F

from localsr.core import coreml_runtime, preparation
from localsr.core.coreml_runtime import (
    COMPUTE_UNITS,
    CORE_ML_GPU,
    NEURAL_ENGINE,
    CoreMLImageDescriptor,
    coreml_available,
)
from localsr.core.inference import InferenceEngine, _fixed_window
from localsr.core.tiling import generate_tiles
from localsr.protocol.messages import EngineStatus, JobRequest


def image(height=30, width=40):
    y, x = torch.meshgrid(torch.linspace(0, 1, height), torch.linspace(0, 1, width), indexing="ij")
    return torch.stack([x, y, (x * 3 + y * 5) % 1])


def regular_input(img, tile):
    """The halo-padded input LocalSR builds on its regular grid."""
    region = img[
        :, tile.halo_y : tile.halo_y + tile.halo_h, tile.halo_x : tile.halo_x + tile.halo_w
    ]
    pads = (tile.pad_left, tile.pad_right, tile.pad_top, tile.pad_bottom)
    return F.pad(region, pads, mode="reflect") if any(pads) else region


def test_fixed_window_matches_the_regular_grid_for_full_tiles():
    img = image(64, 64)
    for tile in generate_tiles(64, 64, 16, 4, 2):
        window, top, left = _fixed_window(img, tile, (24, 24))
        assert (top, left) == (4, 4)
        torch.testing.assert_close(window, regular_input(img, tile), rtol=0, atol=0)


def test_fixed_window_fills_edge_tiles_with_real_pixels():
    img = image(30, 40)
    for tile in generate_tiles(40, 30, 16, 4, 2):
        window, top, left = _fixed_window(img, tile, (32, 32))
        assert window.shape == (3, 32, 32)
        core = window[:, top : top + tile.core_h, left : left + tile.core_w]
        expected = img[
            :, tile.core_y : tile.core_y + tile.core_h, tile.core_x : tile.core_x + tile.core_w
        ]
        torch.testing.assert_close(core, expected, rtol=0, atol=0)
        # The core keeps at least the halo of context on every side.
        assert top >= 4 and left >= 4
        assert 32 - top - tile.core_h >= 4 and 32 - left - tile.core_w >= 4


@pytest.mark.parametrize("size", [(41, 37), (42, 38)])
def test_fixed_window_keeps_shuffle_phase_on_partial_edges(size):
    width, height = size
    img = image(height, width)
    for tile in generate_tiles(width, height, 16, 4, 2):
        window, top, left = _fixed_window(img, tile, (24, 24), phase=2)
        assert (top - 4) % 2 == 0 and (left - 4) % 2 == 0
        assert top >= 4 and left >= 4
        assert 24 - top - tile.core_h >= 4 and 24 - left - tile.core_w >= 4
        torch.testing.assert_close(
            window[:, top : top + tile.core_h, left : left + tile.core_w],
            img[
                :, tile.core_y : tile.core_y + tile.core_h, tile.core_x : tile.core_x + tile.core_w
            ],
            rtol=0,
            atol=0,
        )
        if tile.core_w == tile.core_h == 16:
            old, old_top, old_left = _fixed_window(img, tile, (24, 24))
            assert (top, left) == (old_top, old_left)
            torch.testing.assert_close(window, old, rtol=0, atol=0)


def test_fixed_window_pads_an_image_smaller_than_the_window():
    img = image(10, 12)
    tile = next(generate_tiles(12, 10, 16, 4, 1))
    window, top, left = _fixed_window(img, tile, (32, 32))
    assert window.shape == (3, 32, 32) and (top, left) == (4, 4)
    torch.testing.assert_close(window[:, 4:14, 4:16], img, rtol=0, atol=0)
    # LocalSR's reflected halo at the border, then replicated fill.
    torch.testing.assert_close(window[:, 4:14, 0:4], img[:, :, 1:5].flip(-1), rtol=0, atol=0)
    torch.testing.assert_close(window[:, 4:14, 31], window[:, 4:14, 19], rtol=0, atol=0)


def test_fixed_window_refuses_a_tile_larger_than_the_window():
    tile = next(generate_tiles(64, 64, 32, 8, 1))
    assert _fixed_window(image(64, 64), tile, (40, 40)) is None


class FixedShapeModel:
    """A pointwise x2 model that only accepts one input shape."""

    def __init__(self, side):
        self.fixed_input_shape = (side, side)
        self.input_device = torch.device("cpu")
        self.shapes = []

    def __call__(self, tile):
        self.shapes.append(tuple(tile.shape[-2:]))
        return F.interpolate(tile, scale_factor=2, mode="nearest")


def test_engine_feeds_fixed_shape_models_one_shape_and_stitches_exactly():
    img = image(30, 40)
    model = FixedShapeModel(32)
    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["fake"] = (model, torch.device("cpu"), torch.float32)
    engine._active_path = "fake"
    engine._sync_legacy_fields()
    info = SimpleNamespace(
        architecture="Fake",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )
    output = engine.process_frame(
        img,
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_: None,
        safe_memory=False,
        float_output=True,
    )
    assert set(model.shapes) == {(32, 32)}
    expected = F.interpolate(img[None], scale_factor=2, mode="nearest")[0].numpy()
    np.testing.assert_allclose(output, expected, atol=0)


class WholeFrameModel(FixedShapeModel):
    """A fixed-shape model that also takes a whole frame per call."""

    def __init__(self):
        super().__init__(32)
        self.prepared = []

    def whole_frame_shape(self, height, width, halo):
        return (-(-(height + 2 * halo) // 16) * 16, -(-(width + 2 * halo) // 16) * 16)

    def prepare_tiles(self, tile_size, halo, frame=None):
        self.prepared.append(frame)
        if frame is not None:
            self.fixed_input_shape = self.whole_frame_shape(*frame, halo)


def test_whole_frame_mode_runs_a_video_frame_in_one_call():
    img = image(30, 40)
    model = WholeFrameModel()
    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["fake"] = (model, torch.device("cpu"), torch.float32)
    engine._active_path = "fake"
    engine._sync_legacy_fields()
    info = SimpleNamespace(
        architecture="Fake",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )
    output = engine.process_frame(
        img,
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_: None,
        safe_memory=False,
        float_output=True,
        whole_frame=True,
    )
    assert model.shapes == [(48, 48)] and model.prepared == [(30, 40)]
    expected = F.interpolate(img[None], scale_factor=2, mode="nearest")[0].numpy()
    np.testing.assert_allclose(output, expected, atol=0)
    # Video frames come back with interleaved pixels; the CHW result is a view.
    assert output.transpose(1, 2, 0).flags.c_contiguous


def test_prefetch_keeps_order_and_reraises_the_producers_error():
    from localsr.core.video_pipeline import _prefetch

    threads = []

    def items():
        threads.append(threading.current_thread().name)
        yield from range(5)
        raise ValueError("decoder failed")

    received = []
    with pytest.raises(ValueError, match="decoder failed"):
        for item in _prefetch(items(), 2):
            received.append(item)
    assert received == [0, 1, 2, 3, 4]
    assert threads == ["localsr-video-prefetch"]


def test_prefetch_stops_its_producer_when_the_consumer_stops():
    from localsr.core.video_pipeline import _prefetch

    produced, closed = [], threading.Event()

    def items():
        try:
            for index in range(1000):
                produced.append(index)
                yield index
        finally:
            closed.set()

    frames = _prefetch(items(), 2)
    assert next(frames) == 0
    frames.close()
    assert closed.is_set() and len(produced) < 10


def test_automatic_video_format_prefers_the_system_hardware_encoder():
    from localsr.core.media_bridge import automatic_video_codec
    from localsr.core.system_codecs import SystemCodecsError

    class System:
        def encoder_for(self, codec, *, hdr=False, container="mp4"):
            if container != "mp4":
                raise SystemCodecsError("MP4 only")
            return "hevc_videotoolbox"

    bridge = SimpleNamespace(system=System())
    assert automatic_video_codec(bridge, "mp4", "tone_map") == "hevc"
    assert automatic_video_codec(bridge, "mkv", "tone_map") == "av1"
    assert automatic_video_codec(bridge, "mp4", "preserve") == "av1"
    assert automatic_video_codec(SimpleNamespace(system=None), "mp4", "tone_map") == "av1"
    assert automatic_video_codec(None, "mp4", "tone_map") == "av1"


# Gate and fallback logic, with fake Core ML programs --------------------------


class FakeProgram:
    stores: dict = {}
    conversions = 0
    fail_conversion = False

    def __init__(self, root, architecture, identity, shape):
        self.shape = shape
        self.key = (identity, shape)
        self.compiled = SimpleNamespace(exists=lambda: True)
        self.verdicts = FakeProgram.stores.setdefault(self.key, {})
        self.compiled_ready = False

    def verdict(self, unit):
        return self.verdicts.get(unit)

    def store_verdict(self, unit, verdict):
        self.verdicts[unit] = verdict

    def clear_timeouts(self, units):
        for unit in units:
            if self.verdicts.get(unit, {}).get("timed_out"):
                del self.verdicts[unit]

    def ensure_compiled(self, source, input_channels):
        FakeProgram.conversions += 1
        if FakeProgram.fail_conversion:
            raise RuntimeError("unsupported op")

    def compile_in_child(self, source, input_channels):
        # The real one converts in a child process; here it is the same fake conversion.
        return self.ensure_compiled(source, input_channels)


class FakeRunner:
    def __init__(self, unit, behaviour, reference):
        self.unit, self.behaviour, self.reference, self.calls = unit, behaviour, reference, 0

    release = threading.Event()

    def predict(self, inputs):
        self.calls += 1
        if self.behaviour == "hang-predict":
            FakeRunner.release.wait()
        if self.behaviour == "raise":
            raise RuntimeError("ANE error")
        output = self.reference(torch.from_numpy(inputs["image"])).numpy()
        if self.behaviour == "hang-predict":
            return {"restored": output}
        # "flat-only": right on a tile without detail, wrong on real content, like an
        # FP16 program that overflows only where the picture has structure.
        matches = self.behaviour == "match" or (
            self.behaviour == "flat-only" and float(np.std(inputs["image"])) < 0.01
        )
        return {"restored": output if matches else np.zeros_like(output)}


def tiny_descriptor(name="SPAN"):
    torch.manual_seed(0)
    model = torch.nn.Sequential(torch.nn.Conv2d(3, 12, 3, padding=1), torch.nn.PixelShuffle(2))
    with torch.no_grad():
        model[0].weight.mul_(0.1)
    return spandrel.ImageModelDescriptor(
        model.eval(),
        state_dict=model.state_dict(),
        architecture=SimpleNamespace(name=name),
        purpose="SR",
        tags=[],
        supports_half=True,
        supports_bfloat16=True,
        scale=2,
        input_channels=3,
        output_channels=3,
    )


@pytest.fixture
def fake_coreml(monkeypatch):
    FakeProgram.stores = {}
    FakeProgram.conversions = 0
    FakeProgram.fail_conversion = False
    behaviours = {}
    runners = []
    loads = []
    hang = threading.Event()
    original = tiny_descriptor()

    def reference(image):
        with torch.no_grad():
            return original.model(image)

    def load(path, unit):
        behaviour = behaviours.get(unit, "match")
        loads.append(unit)
        if behaviour == "hang":
            # A compile that does not return until the test lets it.
            hang.wait()
        if behaviour == "memory":
            raise MemoryError("Core ML could not allocate memory")
        runner = FakeRunner(unit, behaviour, reference)
        runners.append(runner)
        return runner

    class Compiled:
        def __truediv__(self, _name):
            return SimpleNamespace(exists=lambda: True)

    def program(root, architecture, identity, shape):
        value = FakeProgram(root, architecture, identity, shape)
        value.compiled = Compiled()
        return value

    monkeypatch.setattr(coreml_runtime, "_Program", program)
    monkeypatch.setattr(coreml_runtime, "_load_compiled", load)
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    preparation._abandoned.clear()
    yield SimpleNamespace(
        behaviours=behaviours, runners=runners, original=original, loads=loads, hang=hang
    )
    hang.set()
    deadline = time.monotonic() + 2
    while preparation.busy_slot("coreml") and time.monotonic() < deadline:
        time.sleep(0.01)


def run(descriptor, side_tile=16, halo=4):
    descriptor.prepare_tiles(side_tile, halo)
    return descriptor(image(20, 20)[None])


def padded_reference(original, sample, shape):
    """What a fixed-shape program computes when called directly on a smaller input."""
    shape = shape if isinstance(shape, tuple) else (shape, shape)
    height, width = sample.shape[-2:]
    padded = F.pad(sample, (0, shape[1] - width, 0, shape[0] - height), mode="replicate")
    return original(padded)[..., : height * original.scale, : width * original.scale]


def test_matching_core_ml_is_accepted_stored_and_reused(fake_coreml):
    messages = []
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="abc"
    )
    converted.set_status_callback(messages.append)
    first = run(converted)
    second = run(converted)
    expected = padded_reference(fake_coreml.original, image(20, 20)[None], 32)
    torch.testing.assert_close(first, expected)
    torch.testing.assert_close(second, expected)
    assert converted.model.active_unit == NEURAL_ENGINE
    assert converted.fixed_input_shape == (32, 32)
    verdict = FakeProgram.stores[("abc", (32, 32))][NEURAL_ENGINE]
    assert verdict["accepted"] and verdict["psnr"] is None  # identical output
    assert any("runs on the Neural Engine" in message for message in messages)
    # A second wrapper (a later job) trusts the stored verdict: no second gate.
    again = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="abc")
    run(again)
    assert fake_coreml.runners[-1].calls == 1


def test_a_prepared_program_is_loaded_and_warmed_before_the_first_tile(fake_coreml):
    # An earlier job accepted the Neural Engine for this model and shape.
    run(CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="pre"))
    loads = len(fake_coreml.loads)
    prepared = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="pre")
    prepared.prepare_tiles(16, 4)
    prepared.load_program()
    assert len(fake_coreml.loads) == loads + 1
    runner = fake_coreml.runners[-1]
    assert runner.calls == 1, "a blank tile took the first prediction"
    assert prepared.model.deadline is None, "the job's budget is the job's own"
    # The job's first tile uses that program: no second load, one more prediction.
    output = run(prepared)
    torch.testing.assert_close(
        output, padded_reference(fake_coreml.original, image(20, 20)[None], 32)
    )
    assert len(fake_coreml.loads) == loads + 1
    assert runner.calls == 2


def test_a_prepared_program_not_yet_checked_keeps_the_check_for_a_real_tile(fake_coreml):
    prepared = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="new")
    prepared.prepare_tiles(16, 4)
    prepared.load_program()
    runner = fake_coreml.runners[-1]
    assert runner.calls == 0
    assert NEURAL_ENGINE not in FakeProgram.stores[("new", (32, 32))]
    run(prepared)
    assert FakeProgram.stores[("new", (32, 32))][NEURAL_ENGINE]["accepted"]
    assert len(fake_coreml.loads) == 1


def test_mismatch_falls_through_to_the_next_unit_then_pytorch(fake_coreml):
    fake_coreml.behaviours.update({NEURAL_ENGINE: "garbage", CORE_ML_GPU: "garbage"})
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="def"
    )
    output = run(converted)
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    verdicts = FakeProgram.stores[("def", (32, 32))]
    assert not verdicts[NEURAL_ENGINE]["accepted"] and not verdicts[CORE_ML_GPU]["accepted"]
    assert converted.model.active_unit is None
    # Once ruled out, tiles go back to LocalSR's regular grid and the GPU.
    assert converted.fixed_input_shape is None and converted.input_device is None


def test_a_tile_without_detail_does_not_decide_the_gate(fake_coreml):
    # RealPLKSR HFA2k in FP16 matches FP32 at 64-76 dB on blank tiles but returns
    # non-finite or 6-15 dB output on manga pages (#97). The verdict is kept for later
    # jobs, so a blank first tile (page margin, sky) must not accept the program.
    fake_coreml.behaviours[CORE_ML_GPU] = "flat-only"
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(CORE_ML_GPU,), identity="flat")
    converted.prepare_tiles(16, 4)
    blank = torch.full((1, 3, 20, 20), 0.97)
    torch.testing.assert_close(converted(blank), padded_reference(fake_coreml.original, blank, 32))
    assert not FakeProgram.stores.get(("flat", (32, 32)))
    detailed = image(20, 20)[None]
    torch.testing.assert_close(converted(detailed), fake_coreml.original(detailed))
    assert not FakeProgram.stores[("flat", (32, 32))][CORE_ML_GPU]["accepted"]
    assert converted.model.active_unit is None


def test_gpu_unit_is_used_when_the_neural_engine_does_not_match(fake_coreml):
    fake_coreml.behaviours[NEURAL_ENGINE] = "garbage"
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="ghi"
    )
    run(converted)
    assert converted.model.active_unit == CORE_ML_GPU


_REAL_TIME = coreml_runtime._CoreMLImage._time


def test_the_gate_times_both_paths_without_another_warm_up_run(fake_coreml, monkeypatch):
    """The one-time check (DEFERRED T25, lane 472) already warms both paths it times: its
    bounded first Core ML prediction runs the same program on the same tile, and its PyTorch
    reference runs the same fallback call the speed timing runs. Each timing is then its three
    timed runs, not a fourth warm-up run before them."""
    monkeypatch.setattr(coreml_runtime._CoreMLImage, "_time", staticmethod(_REAL_TIME))
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="wu")
    model = converted.model
    torch_runs = []
    real_fallback = model._run_fallback
    monkeypatch.setattr(
        model, "_run_fallback", lambda tensor: torch_runs.append(1) or real_fallback(tensor)
    )
    gates = []
    real_gate = model._gate

    def spy_gate(state, padded):
        runner, core_ml_before, torch_before = (
            state["runner"],
            state["runner"].calls,
            len(torch_runs),
        )
        result = real_gate(state, padded)
        gates.append((runner.calls - core_ml_before, len(torch_runs) - torch_before))
        return result

    monkeypatch.setattr(model, "_gate", spy_gate)
    run(converted)
    # Core ML: the bounded prediction + 3 timed. PyTorch: the reference + 3 timed.
    assert gates == [(4, 4)]
    verdict = FakeProgram.stores[("wu", (32, 32))][NEURAL_ENGINE]
    assert verdict["coreml_ms"] is not None and verdict["torch_ms"] is not None


def test_timing_a_path_that_is_not_warm_yet_runs_it_once_first():
    calls = []
    assert _REAL_TIME(lambda: calls.append(1)) >= 0
    assert len(calls) == 4
    calls.clear()
    _REAL_TIME(lambda: calls.append(1), warm=True)
    assert len(calls) == 3


def test_slower_core_ml_keeps_pytorch(fake_coreml, monkeypatch):
    timings = iter([100.0, 10.0])  # Core ML, then PyTorch
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: next(timings)),
    )
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="jk")
    run(converted)
    verdict = FakeProgram.stores[("jk", (32, 32))][NEURAL_ENGINE]
    assert verdict == {**verdict, "accepted": False, "reason": "slower than PyTorch"}
    assert converted.model.active_unit is None


def _times(monkeypatch, values):
    timings = iter(values)
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: next(timings)),
    )


def test_a_video_that_wastes_most_of_the_fixed_shape_runs_on_pytorch(fake_coreml, monkeypatch):
    """Core ML wins per tile, but a 30x30 frame in 24 px tiles needs four full ones."""
    _times(monkeypatch, [10.0, 12.0])
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(CORE_ML_GPU,), identity="pad")
    converted.set_picture((30, 30))
    run(converted, side_tile=24)
    # 4 tiles of 32x32 against (30 + 2 * 2 * 4) ** 2 pixels
    assert converted.model.padding_cost == pytest.approx(4096 / 2116)
    assert FakeProgram.stores[("pad", (32, 32))][CORE_ML_GPU]["accepted"]
    assert converted.model.active_unit is None
    assert converted.fixed_input_shape is None
    loads = len(fake_coreml.loads)
    run(converted, side_tile=24)
    assert len(fake_coreml.loads) == loads  # the next frame decides from the stored timings
    # A frame that fills its tiles, and photos, use the program without another check.
    converted.set_picture((24, 24))
    run(converted, side_tile=24)
    assert converted.model.active_unit == CORE_ML_GPU
    converted.set_picture((30, 30))
    run(converted, side_tile=24)
    assert converted.fixed_input_shape is None
    # The tiles' padding says nothing about a program for the whole frame.
    accepted = {"accepted": True, "coreml_ms": 10.0, "torch_ms": 12.0}
    assert not converted.model._worth_padding(CORE_ML_GPU, accepted, (32, 32))
    assert converted.model._worth_padding(CORE_ML_GPU, accepted, (48, 48))
    converted.set_picture(None)
    run(converted, side_tile=24)
    assert converted.fixed_input_shape == (32, 32)


@pytest.mark.parametrize("video", [True, False])
def test_the_engine_tells_core_ml_the_size_of_a_video_s_frames(fake_coreml, video):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="v")
    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["fix"] = (converted, torch.device("cpu"), torch.float32)
    engine._active_path = "fix"
    engine._sync_legacy_fields()
    # A fix step says only that it runs video frames, not how many (video_chain.py).
    engine.process_frame(
        image(20, 28),
        SimpleNamespace(
            architecture="FBCNN",
            scale=2,
            out_channels=3,
            size_requirements_mult=1,
            size_requirements_min=0,
        ),
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_a: None,
        safe_memory=False,
        whole_frame=video,
    )
    assert converted.model.picture == ((20, 28) if video else None)


def test_the_frames_of_a_video_are_one_use_of_a_speed_rejection(real_program, monkeypatch):
    (real_program.compiled).mkdir(parents=True, exist_ok=True)
    (real_program.compiled / "coremldata.bin").write_bytes(b"ok")
    original = tiny_descriptor("SPAN")
    loads = []
    monkeypatch.setattr(
        coreml_runtime,
        "_load_compiled",
        lambda _path, unit: (loads.append(unit), FakeRunner(unit, "match", original))[1],
    )
    monkeypatch.setattr(coreml_runtime, "_Program", lambda *_args: real_program)
    _times(monkeypatch, [45.0, 25.0, 20.0, 25.0])  # the Neural Engine is slower, the GPU faster
    converted = CoreMLImageDescriptor(
        original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="frames"
    )
    converted.set_picture((24, 24))
    for _ in range(3 * coreml_runtime.SPEED_REJECTION_MAX_USES):
        run(converted, side_tile=24)
    assert loads == [NEURAL_ENGINE, CORE_ML_GPU]
    assert converted.model.active_unit == CORE_ML_GPU
    assert real_program.verdict(NEURAL_ENGINE)["uses"] <= 1

    # The same with no unit left: PyTorch runs the video without another measurement.
    loads.clear()
    real_program.verdicts_path.unlink()
    _times(monkeypatch, [45.0, 25.0])
    slow = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE,), identity="frames")
    slow.set_picture((24, 24))
    for _ in range(3 * coreml_runtime.SPEED_REJECTION_MAX_USES):
        run(slow, side_tile=24)
    assert loads == [NEURAL_ENGINE]
    assert slow.model.active_unit is None


def test_an_acceptance_is_measured_again_after_a_week(real_program, monkeypatch):
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now)
    timed = {"accepted": True, "reason": "matched and fast enough", "coreml_ms": 9, "torch_ms": 9}
    real_program.store_verdict(NEURAL_ENGINE, timed)
    real_program.store_verdict(CORE_ML_GPU, {"accepted": True, "reason": "matched"})
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(days=6))
    assert real_program.verdict(NEURAL_ENGINE)["accepted"]
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(days=8))
    assert real_program.verdict(NEURAL_ENGINE) is None
    assert real_program.verdict(CORE_ML_GPU)["accepted"]  # no timings that could be outdated


@pytest.mark.parametrize("close", [True, False])
def test_fp16_that_no_gate_vouches_for_is_compared_with_fp32_once(fake_coreml, monkeypatch, close):
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PLKSR"), units=(), identity="fp16", fallback_fast_dtype=torch.float16
    )
    model = converted.model
    model.fallback_device = torch.device("meta")  # not "cpu", which has no fast precision
    calls = []

    def call(module, tensor):
        calls.append(module)
        with torch.no_grad():
            result = fake_coreml.original.model(tensor)
        return result if close or module is model.fallback else result + 0.5

    monkeypatch.setattr(model, "fallback_call", call)
    monkeypatch.setattr(model, "_unpark_fallback", lambda: None)
    monkeypatch.setattr(model, "_park_fallback", lambda: None)
    fast = object()
    model._fast_fallback = fast
    monkeypatch.setattr(torch.Tensor, "to", lambda self, *_args, **_kwargs: self)
    flat = torch.full((1, 3, 16, 16), 0.5)
    model._run_fast_fallback(flat)
    assert calls == [fast, model.fallback]  # a tile without detail decides nothing
    calls.clear()
    first = model._run_fast_fallback(image(16, 16)[None])
    torch.testing.assert_close(first, fake_coreml.original.model(image(16, 16)[None]).detach())
    assert calls == [fast, model.fallback]
    calls.clear()
    model._run_fast_fallback(image(16, 16)[None])
    assert calls == [fast if close else model.fallback]
    # The next job asks for FP16 again, and a refusal still holds.
    model.set_fallback_fast_dtype(torch.float16)
    assert model.fallback_fast_dtype == (torch.float16 if close else torch.float32)


def test_conversion_failure_rules_out_every_unit_once(fake_coreml, monkeypatch):
    FakeProgram.fail_conversion = True

    class Missing:
        def __truediv__(self, _name):
            return SimpleNamespace(exists=lambda: False)

    original_program = coreml_runtime._Program

    def program(*args):
        value = original_program(*args)
        value.compiled = Missing()
        return value

    monkeypatch.setattr(coreml_runtime, "_Program", program)
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="lm"
    )
    output = run(converted)
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    assert FakeProgram.conversions == 1
    assert set(FakeProgram.stores[("lm", (32, 32))]) == {NEURAL_ENGINE, CORE_ML_GPU}


def test_runtime_errors_and_compile_timeouts_fall_back(fake_coreml):
    fake_coreml.behaviours.update({NEURAL_ENGINE: "raise", CORE_ML_GPU: "raise"})
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="no"
    )
    output = run(converted)
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    verdicts = FakeProgram.stores[("no", (32, 32))]
    assert "ANE error" in verdicts[CORE_ML_GPU]["reason"]


def test_tiles_larger_than_the_prepared_shape_use_pytorch(fake_coreml):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="pq")
    converted.prepare_tiles(8, 2)  # 12 px rounds up to a 16 px program
    output = converted(image(20, 20)[None])
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    assert fake_coreml.runners == []


def test_a_broken_coremltools_falls_back_instead_of_failing(fake_coreml, monkeypatch):
    def broken(*_args):
        raise ImportError("libcoremlpython missing")

    monkeypatch.setattr(coreml_runtime, "_Program", broken)
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="b")
    assert converted.fixed_input_shape is None
    torch.testing.assert_close(run(converted), fake_coreml.original(image(20, 20)[None]))
    assert fake_coreml.runners == []


def test_realesrgan_keeps_pytorch_above_its_measured_size(fake_coreml):
    converted = CoreMLImageDescriptor(
        tiny_descriptor("ESRGAN"), units=(NEURAL_ENGINE,), identity="big"
    )
    converted.prepare_tiles(512, 32)  # 576 px
    assert converted.fixed_input_shape is None
    converted = CoreMLImageDescriptor(
        tiny_descriptor("ESRGAN"), units=(NEURAL_ENGINE,), identity="ok"
    )
    converted.prepare_tiles(512, 16)  # 544 px
    assert converted.fixed_input_shape == (544, 544)


def test_spans_whole_frames_get_their_own_rectangular_program(fake_coreml):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="wf")
    assert converted.whole_frame_shape(20, 30, 4) == (32, 48)
    assert converted.whole_frame_shape(2000, 2000, 16) is None  # beyond SPAN's limit
    converted.prepare_tiles(16, 4, frame=(20, 30))
    assert converted.fixed_input_shape == (32, 48)
    sample = image(20, 30)[None]
    torch.testing.assert_close(
        converted(sample), padded_reference(fake_coreml.original, sample, (32, 48))
    )
    esrgan = CoreMLImageDescriptor(tiny_descriptor("ESRGAN"), units=(NEURAL_ENGINE,), identity="e")
    assert esrgan.whole_frame_shape(20, 30, 4) is None


def test_whole_frame_compile_needs_free_disk_and_otherwise_falls_back_to_tiles(
    fake_coreml, monkeypatch
):
    """A 1080p SPAN compile took ~6.6 GB of temporary space (QA 0.3.8 F5)."""
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="wf")
    messages = []
    converted.model.status_callback = messages.append
    state = converted.model._state((1088, 1920))
    state["program"].compiled = type(
        "Missing", (), {"__truediv__": lambda self, name: SimpleNamespace(exists=lambda: False)}
    )()
    free = {"bytes": 4 * 1024**3}
    monkeypatch.setattr(
        coreml_runtime.shutil,
        "disk_usage",
        lambda path: SimpleNamespace(total=0, used=0, free=free["bytes"]),
    )
    assert converted.whole_frame_shape(1080, 1920, 0) is None
    assert any("free disk space" in message for message in messages)
    free["bytes"] = 40 * 1024**3
    assert converted.whole_frame_shape(1080, 1920, 0) == (1088, 1920)
    # A program that is already compiled needs no space.
    free["bytes"] = 1
    state["program"].compiled = type(
        "Done", (), {"__truediv__": lambda self, name: SimpleNamespace(exists=lambda: True)}
    )()
    assert converted.whole_frame_shape(1080, 1920, 0) == (1088, 1920)


def test_cancellation_stops_before_core_ml_runs(fake_coreml):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="rs")
    cancelled = threading.Event()
    cancelled.set()
    converted.set_cancel_event(cancelled)
    with pytest.raises(InterruptedError):
        run(converted)


def test_engine_uses_core_ml_only_for_listed_architectures_on_mps(monkeypatch):
    calls = []

    class Adapter:
        def load(self, path, device, precision, **options):
            calls.append(options)
            return SimpleNamespace(), None

    monkeypatch.setattr(coreml_runtime, "COREML_UNITS_OVERRIDE", {"SPAN": (NEURAL_ENGINE,)})
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _id: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda *_: None)
    engine = InferenceEngine(Adapter())
    info = SimpleNamespace(architecture="SPAN", half_supported=False)
    engine.load_model("a.pth", "mps", "fp32", info)
    engine.load_model("b.pth", "mps", "fp32", SimpleNamespace(architecture="HAT", half_supported=0))
    engine.neural_engine_enabled = False
    engine.load_model("c.pth", "mps", "fp32", info)
    assert calls == [{"coreml_units": (NEURAL_ENGINE,)}, {}, {}]
    # Turning the setting off between jobs reloads a cached model without Core ML.
    engine.load_model("a.pth", "mps", "fp32", info)
    assert calls[-1] == {}


def test_only_the_faces_checkpoint_of_the_nafnet_architecture_may_use_core_ml(monkeypatch):
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    assert coreml_runtime.coreml_units_for("NAFNet") == ()
    assert coreml_runtime.coreml_units_for_checkpoint("localsr_faces_x1") == (
        NEURAL_ENGINE,
        CORE_ML_GPU,
    )
    assert coreml_runtime.coreml_units_for_checkpoint("community_nafnet") == ()
    assert coreml_runtime.coreml_units_for_checkpoint(None) == ()
    monkeypatch.setenv(coreml_runtime.DISABLE_ENV, "1")
    assert coreml_runtime.coreml_units_for_checkpoint("localsr_faces_x1") == ()
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV)
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: False)
    assert coreml_runtime.coreml_units_for_checkpoint("localsr_faces_x1") == ()


def test_engine_gives_core_ml_to_the_faces_checkpoint_not_to_other_nafnets(monkeypatch):
    calls = []

    class Adapter:
        def load(self, path, device, precision, **options):
            calls.append((os.path.basename(path), options))
            return SimpleNamespace(), None

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _id: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda *_: None)
    engine = InferenceEngine(Adapter())
    info = SimpleNamespace(architecture="NAFNet", half_supported=False)
    engine.load_model("/models/localsr_faces_x1.safetensors", "mps", "fp32", info)
    engine.load_model("/models/community_nafnet.pth", "mps", "fp32", info)
    assert calls == [
        ("localsr_faces_x1.safetensors", {"coreml_units": (NEURAL_ENGINE, CORE_ML_GPU)}),
        ("community_nafnet.pth", {}),
    ]


def test_checkpoint_compute_unit_flag_maps_checkpoints_and_keeps_default_for_unknown(
    monkeypatch,
):
    from localsr.core.model_catalog import CATALOG_BY_ID

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    assert coreml_runtime.coreml_units_for_checkpoint("localsr_faces_x1", "NAFNet") == (
        NEURAL_ENGINE,
        CORE_ML_GPU,
    )
    assert coreml_runtime.coreml_units_for_checkpoint("unknown_nafnet", "NAFNet") == ()
    assert coreml_runtime.coreml_units_for_checkpoint("unknown_span", "SPAN") == (
        NEURAL_ENGINE,
        CORE_ML_GPU,
    )

    monkeypatch.setitem(coreml_runtime.COMPUTE_UNITS_BY_CHECKPOINT, "span_photo_x4", (CORE_ML_GPU,))
    assert coreml_runtime.coreml_units_for_checkpoint("span_photo_x4", "SPAN") == (CORE_ML_GPU,)
    monkeypatch.setitem(coreml_runtime.COMPUTE_UNITS_BY_CHECKPOINT, "span_disabled", ())
    assert coreml_runtime.coreml_units_for_checkpoint("span_disabled", "SPAN") == ()

    calls = []

    class Adapter:
        def load(self, path, device, precision, **options):
            calls.append((os.path.basename(path), options))
            return SimpleNamespace(), None

    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _id: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda *_: None)
    engine = InferenceEngine(Adapter())
    span_filename = CATALOG_BY_ID["span_photo_x4"].filename
    nafnet_catalog_filename = CATALOG_BY_ID["nafnet_sidd_width64"].filename
    span_info = SimpleNamespace(architecture="SPAN", half_supported=False)
    nafnet_info = SimpleNamespace(architecture="NAFNet", half_supported=False)
    engine.load_model(f"/models/{span_filename}", "mps", "fp32", span_info)
    engine.load_model("/models/unknown_span.safetensors", "mps", "fp32", span_info)
    engine.load_model(f"/models/{nafnet_catalog_filename}", "mps", "fp32", nafnet_info)
    shared_faces_info = SimpleNamespace(
        architecture="NAFNet", half_supported=False, shared_tile_statistics=True
    )
    engine.load_model("/models/localsr_faces_x1.safetensors", "mps", "fp32", shared_faces_info)
    assert calls == [
        (span_filename, {"coreml_units": (CORE_ML_GPU,)}),
        ("unknown_span.safetensors", {"coreml_units": (NEURAL_ENGINE, CORE_ML_GPU)}),
        (nafnet_catalog_filename, {}),
        ("localsr_faces_x1.safetensors", {}),
    ]


def test_faces_checkpoint_falls_back_to_pytorch_when_coreml_is_unavailable(monkeypatch):
    import spandrel.architectures.NAFNet.__arch.NAFNet_arch as nafnet_arch

    calls = []

    class Adapter:
        def load(self, path, device, precision, **options):
            calls.append((os.path.basename(path), options))
            return SimpleNamespace(), None

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: False)
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _id: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda *_: None)
    engine = InferenceEngine(Adapter())
    info = SimpleNamespace(architecture="NAFNet", half_supported=False)
    engine.load_model("/models/localsr_faces_x1.safetensors", "mps", "auto", info)
    assert calls == [("localsr_faces_x1.safetensors", {})]

    torch.manual_seed(0)
    network = nafnet_arch.NAFNet(
        img_channel=3,
        width=8,
        middle_blk_num=1,
        enc_blk_nums=[1, 1, 1, 2],
        dec_blk_nums=[1, 1, 1, 1],
    ).eval()
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()

    def broken(*_args, **_kwargs):
        raise RuntimeError("Core ML unavailable")

    monkeypatch.setattr(coreml_runtime, "_Program", broken)
    converted = CoreMLImageDescriptor(
        original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="faces-fallback"
    )
    crop = image(64, 64)[None]
    got = converted(crop)
    with torch.inference_mode():
        want = original(crop)
    assert torch.allclose(got, want)
    assert converted.model.active_unit is None


def test_catalog_core_ml_units_are_the_rule_the_engine_loads_with(monkeypatch):
    """One rule for the engine, the Benchmark and the window: the catalog's exported
    `core_ml_units` are what load_model asks for on a Mac with Core ML."""
    from localsr.core.coreml_runtime import catalog_coreml_units, coreml_units_for_checkpoint
    from localsr.core.model_catalog import CATALOG_BY_FILENAME

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV, raising=False)
    models = {model.model_id: model for model in CATALOG_BY_FILENAME.values()}
    for model in models.values():
        assert catalog_coreml_units(model) == coreml_units_for_checkpoint(
            model.model_id,
            model.architecture,
            shared_tile_statistics=model.shared_tile_statistics,
        ), model.model_id

    def first(model_id):
        return (catalog_coreml_units(models[model_id]) or (None,))[0]

    # Catalog names reach the architecture table through the engine's aliases.
    assert first("realplksr_nomoswebphoto_x4") == NEURAL_ENGINE
    assert first("realesrgan_x4plus") == NEURAL_ENGINE
    # A checkpoint that shares the photo's statistics runs on PyTorch.
    assert first("denoise_realplksr_1x") is None
    # A per-checkpoint exception wins over its architecture (NAFNet stays on PyTorch).
    assert first("localsr_faces_x1") == NEURAL_ENGINE
    assert first("nafnet_sidd_width64") is None
    assert first("hat_s_x4") is None


def test_desktop_catalog_exports_the_core_ml_units():
    from localsr.core.coreml_runtime import catalog_coreml_units
    from localsr.core.model_catalog import CATALOG_BY_FILENAME

    exported = json.loads(
        (
            Path(__file__).resolve().parents[1] / "desktop/src-tauri/resources/model-catalog.json"
        ).read_text(encoding="utf-8")
    )
    entries = {entry["model_id"]: entry for entry in exported["models"]}
    for model in CATALOG_BY_FILENAME.values():
        if model.model_id in entries:
            assert entries[model.model_id]["core_ml_units"] == list(catalog_coreml_units(model)), (
                model.model_id
            )


def test_desktop_names_the_same_core_ml_architectures_as_the_worker():
    from localsr.core.model_catalog import CATALOG_BY_FILENAME

    source = (
        Path(__file__).resolve().parents[1] / "desktop" / "src" / "lib" / "neuralEngine.ts"
    ).read_text(encoding="utf-8")

    def listed(name):
        found = re.search(rf"{name} = new Set\(\[(.*?)\]", source, re.S)
        return set(re.findall(r"'(\w+)'", found[1]))

    # The catalog names two Spandrel architectures differently, and names one of them twice.
    from localsr.core.inference import _GATE_ARCH_ALIASES

    catalog = {model.architecture for model in CATALOG_BY_FILENAME.values()}

    def expected(unit):
        return {
            name
            for name in catalog
            if COMPUTE_UNITS.get(_GATE_ARCH_ALIASES.get(name, name), (None,))[0] == unit
        }

    assert listed("NEURAL_ENGINE_ARCHITECTURES") == expected(NEURAL_ENGINE)
    assert listed("CORE_ML_GPU_ARCHITECTURES") == expected(CORE_ML_GPU)
    assert {_GATE_ARCH_ALIASES.get(name, name) for name in catalog} >= set(COMPUTE_UNITS)


def test_protocol_carries_the_setting_and_the_status_message():
    assert JobRequest.__dataclass_fields__["neural_engine"].default is True
    message = json.loads(EngineStatus(job_id="j", message="SPAN runs on X.").to_json())
    assert message == {
        "type": "engine_status",
        "data": {"job_id": "j", "message": "SPAN runs on X."},
    }


# A real conversion on Apple silicon --------------------------------------------


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
def test_real_conversion_runs_and_matches_pytorch(tmp_path, monkeypatch):
    from spandrel.architectures.SPAN import SPAN

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    # Decide on accuracy alone; tiny CPU models make timing meaningless.
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(0)
    network = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    with torch.no_grad():
        # Untrained SPAN weights produce values far outside [0, 1], which the
        # gate treats as an unstable reference; shrink them like a real model.
        for parameter in network.parameters():
            parameter.mul_(0.3)
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    assert original.architecture.name == "SPAN"
    converted = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="t")
    sample = image(24, 24)[None]
    converted.prepare_tiles(16, 4)
    output = converted(sample)
    expected = padded_reference(original, sample, 32)
    assert output.shape == expected.shape == (1, 3, 48, 48)
    error = float(torch.mean((output.clamp(0, 1) - expected.clamp(0, 1)) ** 2))
    assert error < 1e-4
    verdicts = json.loads(next(tmp_path.glob("SPAN-*/verdicts.json")).read_text())
    assert verdicts[next(iter(verdicts))]["accepted"]
    if importlib.util.find_spec("CoreML") is not None:
        # Predictions go through PyObjC, which releases the GIL.
        state = next(iter(converted.model.states.values()))
        assert isinstance(state["runner"], coreml_runtime._NativeRunner)
    assert converted.model.active_unit in {NEURAL_ENGINE, CORE_ML_GPU}


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
def test_real_pulse_conversion_runs_and_matches_pytorch(tmp_path, monkeypatch):
    from localsr.core.model_adapter import MODEL_REGISTRY
    from localsr.image_models.pulse import PULSE

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(0)
    network = PULSE(dim=16, scale=4, n_blocks=2).eval()
    original = (
        spandrel.ModelLoader(registry=MODEL_REGISTRY)
        .load_from_state_dict(network.state_dict())
        .eval()
    )
    assert original.architecture.name == "PULSE"
    converted = CoreMLImageDescriptor(
        original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="pulse"
    )
    sample = image(24, 24)[None]
    converted.prepare_tiles(16, 4)
    output = converted(sample)
    expected = padded_reference(original, sample, 32)
    assert output.shape == expected.shape == (1, 3, 96, 96)
    error = float(torch.mean((output.clamp(0, 1) - expected.clamp(0, 1)) ** 2))
    assert error < 1e-4
    verdicts = json.loads(next(tmp_path.glob("PULSE-*/verdicts.json")).read_text())
    assert verdicts[next(iter(verdicts))]["accepted"]
    if importlib.util.find_spec("CoreML") is not None:
        state = next(iter(converted.model.states.values()))
        assert isinstance(state["runner"], coreml_runtime._NativeRunner)
    assert converted.model.active_unit in {NEURAL_ENGINE, CORE_ML_GPU}


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
def test_real_faces_nafnet_conversion_passes_gate_on_neural_engine(tmp_path, monkeypatch):
    import spandrel.architectures.NAFNet.__arch.NAFNet_arch as nafnet_arch

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(1)
    network = nafnet_arch.NAFNet(
        img_channel=3,
        width=8,
        middle_blk_num=1,
        enc_blk_nums=[1, 1, 1, 2],
        dec_blk_nums=[1, 1, 1, 1],
    ).eval()
    with torch.no_grad():
        for name, parameter in network.named_parameters():
            if name.endswith((".beta", ".gamma")):
                parameter.normal_(0, 0.2)
            elif "ending" in name:
                parameter.mul_(0.1)
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    assert original.architecture.name == "NAFNet" and original.scale == 1
    converted = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE,), identity="faces-gate")
    converted.prepare_tiles(512, 0)

    # Gate crops at the face model's 512x512 input: gradient, high-contrast pattern, noise.
    ys, xs = torch.meshgrid(torch.linspace(0, 1, 512), torch.linspace(0, 1, 512), indexing="ij")
    gradient = torch.stack([xs, ys, 0.5 * (xs + ys)], dim=0)[None]
    checker = (((xs * 16).long() + (ys * 16).long()) % 2).float()
    high_contrast = torch.stack([checker, 1.0 - checker, 0.5 * checker], dim=0)[None]
    generator = torch.Generator().manual_seed(7)
    noise = torch.rand(1, 3, 512, 512, generator=generator)

    for crop in (gradient, high_contrast, noise):
        with torch.inference_mode():
            ref = original(crop).clamp(0, 1)
        cand = converted(crop).clamp(0, 1)
        assert torch.isfinite(cand).all()
        ref_u8 = (ref * 255.0).round().numpy()
        cand_u8 = (cand * 255.0).round().numpy()
        mse = float(((ref_u8 - cand_u8) ** 2).mean())
        psnr = 99.0 if mse == 0 else float(10.0 * np.log10((255.0**2) / mse))
        max_abs = int(np.abs(ref_u8 - cand_u8).max())
        assert psnr >= 50.0
        assert max_abs <= 4
    assert converted.model.active_unit == NEURAL_ENGINE


def test_gate_times_fallback_on_fallback_device(fake_coreml, monkeypatch):
    devices = []
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="sync")
    converted.model.fallback_device = torch.device("mps")
    monkeypatch.setattr(
        converted.model, "_run_fallback", lambda tensor: fake_coreml.original(tensor)
    )
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(
            lambda function, synchronize=None, repeats=2, warm=False: (
                devices.append(synchronize) or 1.0
            )
        ),
    )
    run(converted)
    assert devices == [None, torch.device("mps")]


def test_parking_the_fallback_leaves_an_unusable_gpu_backend_alone(fake_coreml, monkeypatch):
    """A Mac without a usable Metal device (CI's macOS VMs) crashed in torch.mps.empty_cache.

    The runtime turns an exception in a tile into a quiet fallback, so the test records the
    call instead of raising."""
    emptied = []
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="park")
    converted.model.fallback_device = torch.device("mps")
    monkeypatch.setattr(
        converted.model, "_run_fallback", lambda tensor: fake_coreml.original(tensor)
    )
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: emptied.append("mps"))
    run(converted)
    assert converted.model._fallback_parked
    assert emptied == []


def test_clearing_a_device_cache_leaves_an_unusable_gpu_backend_alone(monkeypatch):
    from localsr.core import inference

    def refuse():
        raise AssertionError("emptied the cache of a backend that is not available")

    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: False)
    monkeypatch.setattr(torch.mps, "empty_cache", refuse)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(torch.cuda, "empty_cache", refuse)
    inference._clear_device_cache(torch.device("mps"))
    inference._clear_device_cache(torch.device("cuda"))


def test_batch_lanes_gate_both_units_at_one_shape_and_own_their_buffers(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="batch"
    )
    lanes = descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True)
    assert len(lanes) == 4 and len({id(runner) for runner in lanes}) == 4
    assert [runner.unit for runner in lanes] == [NEURAL_ENGINE] * 2 + [CORE_ML_GPU] * 2
    verdicts = FakeProgram.stores[("batch", (32, 32))]
    assert all(verdicts[unit]["accepted"] for unit in (NEURAL_ENGINE, CORE_ML_GPU))
    assert descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True) == lanes
    battery = descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=False)
    assert battery == lanes[:2]
    descriptor.batch_lanes(image(48, 48)[None], (48, 48), gpu=False)
    assert FakeProgram.stores[("batch", (48, 48))][NEURAL_ENGINE]["accepted"]


@pytest.mark.parametrize("unit", [NEURAL_ENGINE, CORE_ML_GPU])
def test_batch_lanes_never_use_a_unit_rejected_by_the_gate(fake_coreml, monkeypatch, unit):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    fake_coreml.behaviours[unit] = "wrong"
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="reject-batch"
    )
    lanes = descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True)
    assert len(lanes) == (0 if unit == NEURAL_ENGINE else 2)
    assert not FakeProgram.stores[("reject-batch", (32, 32))][unit]["accepted"]


def test_batch_requires_native_gil_releasing_runners(fake_coreml):
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="no-native"
    )
    assert descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True) == []


def test_batch_lanes_say_which_units_share_the_work(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="status"
    )
    messages = []
    descriptor.set_status_callback(messages.append)
    descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True)
    assert messages[-1] == "SPAN runs on the Neural Engine and the GPU (Core ML)."
    descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=False)
    assert messages[-1] == "SPAN runs on the Neural Engine."


def test_batch_lanes_keep_the_normal_path_when_the_gate_is_inconclusive(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="unstable"
    )
    # A reference that leaves the normal value range cannot decide the gate.
    descriptor.model.fallback_call = lambda _model, value: torch.full_like(value, 9.0)
    assert descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True) == []
    assert NEURAL_ENGINE not in FakeProgram.stores[("unstable", (32, 32))]


def test_a_unit_with_a_stored_rejection_is_never_loaded_as_a_lane(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    FakeProgram.stores[("stored", (32, 32))] = {CORE_ML_GPU: {"accepted": False}}
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="stored"
    )
    lanes = descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True)
    assert [runner.unit for runner in lanes] == [NEURAL_ENGINE] * 2
    assert CORE_ML_GPU not in {runner.unit for runner in fake_coreml.runners}
    # A gate that rejects a unit leaves no runner of it in the lanes either.
    fake_coreml.behaviours[NEURAL_ENGINE] = "wrong"
    fresh = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="fresh-reject"
    )
    assert fresh.batch_lanes(image(32, 32)[None], (32, 32), gpu=True) == []


def test_a_forgotten_batch_unit_gets_fresh_runners(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="forget"
    )
    first = descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True)
    descriptor.forget_batch_unit(CORE_ML_GPU)
    second = descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=True)
    assert second[:2] == first[:2]
    assert not {id(runner) for runner in second[2:]} & {id(runner) for runner in first[2:]}
    assert [runner.unit for runner in second[2:]] == [CORE_ML_GPU] * 2


def test_old_cached_verdict_is_not_trusted(tmp_path, monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    program = coreml_runtime._Program(tmp_path, "SPAN", "abc", (32, 32))
    program.directory.mkdir(parents=True)
    program.verdicts_path.write_text(
        json.dumps({program._verdict_key(CORE_ML_GPU): {"accepted": True}})
    )
    assert program.verdict(CORE_ML_GPU) is None


def test_uniform_coloured_tile_does_not_decide_gate(fake_coreml):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(CORE_ML_GPU,), identity="colour")
    converted.prepare_tiles(16, 4)
    tile = torch.tensor([1.0, 0.8, 0.6]).view(1, 3, 1, 1).expand(1, 3, 20, 20)
    torch.testing.assert_close(converted(tile), padded_reference(fake_coreml.original, tile, 32))
    assert not FakeProgram.stores.get(("colour", (32, 32)))


def test_automatic_video_format_never_picks_a_codec_the_mov_container_refuses():
    from localsr.core.media_bridge import automatic_video_codec
    from localsr.core.media_codecs import MOV_CODECS

    for bridge in (None, SimpleNamespace(system=None)):
        for hdr_mode in ("reject", "tone_map", "preserve"):
            assert automatic_video_codec(bridge, "mov", hdr_mode) in MOV_CODECS


MPS_OUT_OF_MEMORY = (
    "MPS backend out of memory (MPS allocated 7.02 GiB, other allocations 1.00 GiB, "
    "max allowed 7.34 GiB). Tried to allocate 1.00 GiB on private pool."
)


def test_a_reference_out_of_memory_stores_no_rejection_and_falls_back(fake_coreml, monkeypatch):
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="oom"
    )
    real = coreml_runtime._CoreMLImage._run_fallback
    calls = []

    def fallback(self, padded):
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError(MPS_OUT_OF_MEMORY)
        return real(self, padded)

    monkeypatch.setattr(coreml_runtime._CoreMLImage, "_run_fallback", fallback)
    output = run(converted)
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    assert not FakeProgram.stores.get(("oom", (32, 32)))
    assert converted.model.active_unit is None


def test_an_accuracy_failure_is_still_stored(fake_coreml):
    fake_coreml.behaviours.update({NEURAL_ENGINE: "garbage"})
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="acc")
    run(converted)
    assert not FakeProgram.stores[("acc", (32, 32))][NEURAL_ENGINE]["accepted"]


def test_a_stored_out_of_memory_rejection_is_ignored_when_read(tmp_path, monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    program = coreml_runtime._Program(tmp_path, "SPAN", "abc", (32, 32))
    program.store_verdict(NEURAL_ENGINE, {"accepted": False, "reason": MPS_OUT_OF_MEMORY})
    program.store_verdict(CORE_ML_GPU, {"accepted": False, "reason": "did not match PyTorch"})
    assert program.verdict(NEURAL_ENGINE) is None
    assert program.verdict(CORE_ML_GPU)["accepted"] is False


# A compile that does not finish -------------------------------------------------


def wait_for_idle_slot():
    deadline = time.monotonic() + 2
    while preparation.busy_slot("coreml") and time.monotonic() < deadline:
        time.sleep(0.01)


@pytest.fixture
def short_budget(monkeypatch):
    monkeypatch.setattr(coreml_runtime, "PREPARE_BUDGET_SECONDS", 0.4)
    monkeypatch.setattr(preparation, "WAIT_SLICE_SECONDS", 0.02)
    monkeypatch.setattr(preparation, "STATUS_INTERVAL_SECONDS", 0.1)


def test_a_compile_that_never_returns_is_stored_and_the_next_job_skips_the_unit(
    fake_coreml, short_budget
):
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang"
    first = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="hang"
    )
    started = time.monotonic()
    output = run(first)
    assert time.monotonic() - started < 2.0
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    verdict = FakeProgram.stores[("hang", (32, 32))][NEURAL_ENGINE]
    assert verdict["timed_out"] and not verdict["accepted"] and verdict["retry_after"]
    # One budget for the whole route: the GPU unit is not tried after the budget is gone.
    assert fake_coreml.loads == [NEURAL_ENGINE]

    second = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="hang"
    )
    fake_coreml.loads.clear()
    started = time.monotonic()
    run(second)
    assert time.monotonic() - started < 0.3
    # The stored timeout skips the Neural Engine at once. The abandoned compile still runs
    # and is the one background compile, so the GPU unit waits for the next job.
    assert fake_coreml.loads == []


def test_a_job_that_skips_a_unit_for_a_stored_timeout_says_so_in_its_notes(fake_coreml):
    FakeProgram.stores[("stored", (32, 32))] = {
        NEURAL_ENGINE: coreml_runtime.timeout_verdict(120.0)
    }
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE,), identity="stored"
    )
    messages, notes = [], []
    converted.set_status_callback(messages.append)
    converted.set_note_callback(notes.append)
    output = run(converted)
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    assert fake_coreml.loads == []
    expected = (
        "Running on the standard path: the faster one was not ready in time for this model earlier."
    )
    # Only the result carries it: a video asks for every frame, and a status line would repeat.
    assert notes == [expected] and messages == []
    # The next job (or frame) looks at the stored timeout again.
    run(converted)
    assert notes == [expected, expected]


def test_a_stored_timeout_is_not_a_fallback_when_another_unit_runs(fake_coreml):
    FakeProgram.stores[("other", (32, 32))] = {NEURAL_ENGINE: coreml_runtime.timeout_verdict(120.0)}
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="other"
    )
    notes = []
    converted.set_note_callback(notes.append)
    run(converted)
    assert converted.model.active_unit == CORE_ML_GPU and notes == []


def test_the_budget_is_shared_by_every_unit_of_a_job(fake_coreml, short_budget):
    fake_coreml.behaviours.update({NEURAL_ENGINE: "hang", CORE_ML_GPU: "hang"})
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="shared"
    )
    started = time.monotonic()
    run(converted)
    assert time.monotonic() - started < 0.4 * 1.8
    assert fake_coreml.loads == [NEURAL_ENGINE]
    # The route is given up for the rest of this job; the next tile does not wait again.
    started = time.monotonic()
    converted(image(20, 20)[None])
    assert time.monotonic() - started < 0.1


def test_a_hung_conversion_is_bounded_and_stored_for_every_unit(
    fake_coreml, short_budget, monkeypatch
):
    release = threading.Event()
    monkeypatch.setattr(
        FakeProgram, "ensure_compiled", lambda self, source, channels: release.wait()
    )

    class Missing:
        def __truediv__(self, _name):
            return SimpleNamespace(exists=lambda: False)

    original_program = coreml_runtime._Program

    def program(*args):
        value = original_program(*args)
        value.compiled = Missing()
        return value

    monkeypatch.setattr(coreml_runtime, "_Program", program)
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="conv"
    )
    started = time.monotonic()
    output = run(converted)
    assert time.monotonic() - started < 2.0
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    verdicts = FakeProgram.stores[("conv", (32, 32))]
    assert verdicts[NEURAL_ENGINE]["timed_out"] and verdicts[CORE_ML_GPU]["timed_out"]
    release.set()


def test_cancelling_while_core_ml_prepares_returns_at_once_and_the_engine_stays_usable(
    fake_coreml,
):
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang"
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="cx")
    cancel = threading.Event()
    converted.set_cancel_event(cancel)
    threading.Timer(0.2, cancel.set).start()
    started = time.monotonic()
    with pytest.raises(InterruptedError):
        run(converted)
    assert time.monotonic() - started < 2.0
    # Nothing is stored: the user, not the program, ended the wait.
    assert not FakeProgram.stores.get(("cx", (32, 32)))
    fake_coreml.hang.set()
    deadline = time.monotonic() + 2
    while preparation.busy_slot("coreml") and time.monotonic() < deadline:
        time.sleep(0.01)
    # The same engine runs the next job.
    fake_coreml.behaviours[NEURAL_ENGINE] = "match"
    again = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="cx2")
    run(again)
    assert again.model.active_unit == NEURAL_ENGINE


def test_a_prepare_stopped_mid_compile_leaves_the_job_the_neural_engine(fake_coreml):
    """A prepare (worker/prepare.py) stopped while the program loads ends at once, and the job
    that follows on the same loaded model still tries the Neural Engine."""
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang"
    prepared = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="ps")
    stop = threading.Event()
    prepared.set_cancel_event(stop)
    prepared.prepare_tiles(16, 4)
    threading.Timer(0.2, stop.set).start()
    started = time.monotonic()
    with pytest.raises(InterruptedError):
        prepared.load_program()
    assert time.monotonic() - started < 2.0
    fake_coreml.hang.set()
    deadline = time.monotonic() + 2
    while preparation.busy_slot("coreml") and time.monotonic() < deadline:
        time.sleep(0.01)
    fake_coreml.behaviours[NEURAL_ENGINE] = "match"
    prepared.set_cancel_event(None)
    run(prepared)
    assert prepared.model.active_unit == NEURAL_ENGINE


def test_an_out_of_memory_load_stores_nothing(fake_coreml):
    fake_coreml.behaviours[NEURAL_ENGINE] = "memory"
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="mem")
    output = run(converted)
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    assert not FakeProgram.stores.get(("mem", (32, 32)))


def test_a_compile_left_running_by_an_earlier_job_is_not_joined_by_a_second(
    fake_coreml, short_budget
):
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang"
    run(CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="a1"))
    fake_coreml.behaviours[NEURAL_ENGINE] = "match"
    fake_coreml.loads.clear()
    started = time.monotonic()
    other = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="a2")
    messages = []
    other.set_status_callback(messages.append)
    run(other)
    assert time.monotonic() - started < 0.3
    assert fake_coreml.loads == []
    # Not the program's fault, so nothing is stored for it.
    assert not FakeProgram.stores.get(("a2", (32, 32)))
    assert messages[-1] == (
        "Running on the standard path: the faster one is still being prepared for an earlier model."
    )


def test_the_wait_says_what_happens_and_when_the_route_is_given_up(fake_coreml, monkeypatch):
    now = [0.0]
    load_started = threading.Event()
    load = coreml_runtime._load_compiled

    def signal_load(*args):
        load_started.set()
        return load(*args)

    monkeypatch.setattr(coreml_runtime, "_load_compiled", signal_load)
    monkeypatch.setattr(coreml_runtime, "PREPARE_BUDGET_SECONDS", 4.0)
    monkeypatch.setattr(preparation, "WAIT_SLICE_SECONDS", 1.0)
    monkeypatch.setattr(preparation, "STATUS_INTERVAL_SECONDS", 1.0)
    box_type = preparation._Box

    def box_with_fake_wait():
        box = box_type()

        def wait(seconds):
            assert load_started.wait(5)
            now[0] += seconds
            return False

        box.done.wait = wait
        return box

    monkeypatch.setattr(preparation, "_Box", box_with_fake_wait)
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang"
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="msg")
    converted.model.clock = lambda: now[0]
    messages, notes = [], []
    converted.set_status_callback(messages.append)
    converted.set_note_callback(notes.append)
    run(converted)
    waiting = [m for m in messages if m.startswith("Preparing")]
    assert waiting == [
        "Preparing the Neural Engine (once per model and tile size). "
        f"{elapsed} s so far; continues on the CPU in {4 - elapsed} s if it is not ready."
        for elapsed in range(4)
    ]
    assert not any("can take a minute" in message for message in messages)
    expected = "Running on the standard path: the faster one was not ready in time."
    assert messages[-1] == expected and notes == [expected]


def test_the_fallback_is_named_after_the_device_it_runs_on(fake_coreml):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="dev")
    assert converted.model._fallback_label() == "the CPU"
    converted.model.fallback_device = torch.device("mps")
    assert converted.model._fallback_label() == "the Apple GPU"


@pytest.fixture
def real_program(tmp_path, monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    return coreml_runtime._Program(tmp_path, "PLKSR", "abc", (400, 400))


def test_a_stored_timeout_holds_for_a_week_and_for_this_app_version(real_program, monkeypatch):
    now = datetime.now(UTC)
    real_program.store_verdict(CORE_ML_GPU, coreml_runtime.timeout_verdict(120.0, now))
    stored = real_program.verdict(CORE_ML_GPU)
    assert stored["timed_out"] and not stored["accepted"]
    # The wording must not be taken for a resource failure and ignored.
    assert not coreml_runtime._is_resource_failure(stored["reason"])
    later = coreml_runtime.TIMEOUT_RETRY_SECONDS
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(seconds=later - 60))
    assert real_program.verdict(CORE_ML_GPU) is not None
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(seconds=later + 60))
    assert real_program.verdict(CORE_ML_GPU) is None
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now)
    monkeypatch.setattr(coreml_runtime, "APP_VERSION", "9.9.9")
    assert real_program.verdict(CORE_ML_GPU) is None


def test_a_compile_that_finishes_late_lifts_its_stored_timeout(real_program):
    real_program.store_verdict(CORE_ML_GPU, coreml_runtime.timeout_verdict(120.0))
    real_program.store_verdict(NEURAL_ENGINE, {"accepted": False, "reason": "did not match"})
    real_program.clear_timeouts((CORE_ML_GPU, NEURAL_ENGINE))
    assert real_program.verdict(CORE_ML_GPU) is None
    # A rejection for a wrong result stays.
    assert real_program.verdict(NEURAL_ENGINE)["accepted"] is False


def test_conversion_does_not_load_the_program_it_has_just_made(tmp_path, monkeypatch):
    """ct.convert loads its result on every compute unit unless told not to, which
    compiles a second time for the Neural Engine, without a bound and for as long as
    that compiler takes on a large 17x17 kernel."""
    calls = {}

    class Converted:
        def save(self, path):
            Path(path).mkdir()

    def convert(traced, **options):
        calls.update(options)
        return Converted()

    def compile_model(package):
        target = Path(package).with_suffix(".mlmodelc")
        target.mkdir()
        (target / "coremldata.bin").write_bytes(b"")
        return str(target)

    fake = SimpleNamespace(
        __version__="test",
        convert=convert,
        TensorType=lambda **options: options,
        precision=SimpleNamespace(FLOAT16="fp16"),
        target=SimpleNamespace(macOS14="macOS14"),
        models=SimpleNamespace(utils=SimpleNamespace(compile_model=compile_model)),
    )
    monkeypatch.setitem(__import__("sys").modules, "coremltools", fake)
    program = coreml_runtime._Program(tmp_path, "SPAN", "abc", (16, 16))
    program.ensure_compiled(tiny_descriptor().model.eval(), 3)
    assert calls["skip_model_load"] is True
    assert (program.compiled / "coremldata.bin").exists()


def test_a_compile_that_finishes_in_the_background_is_used_by_the_next_job(
    fake_coreml, short_budget
):
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang"
    run(CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="late"))
    assert FakeProgram.stores[("late", (32, 32))][NEURAL_ENGINE]["timed_out"]
    # The compile ends; loading again is quick, so the system kept the result.
    fake_coreml.behaviours[NEURAL_ENGINE] = "match"
    fake_coreml.hang.set()
    wait_for_idle_slot()
    assert NEURAL_ENGINE not in FakeProgram.stores[("late", (32, 32))]
    again = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="late")
    run(again)
    assert again.model.active_unit == NEURAL_ENGINE


def test_a_first_prediction_that_never_returns_is_bounded_like_the_load(fake_coreml, short_budget):
    fake_coreml.behaviours[NEURAL_ENGINE] = "hang-predict"
    FakeRunner.release.clear()
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="fp")
    notes = []
    converted.set_note_callback(notes.append)
    started = time.monotonic()
    output = run(converted)
    assert time.monotonic() - started < 2.0
    torch.testing.assert_close(output, fake_coreml.original(image(20, 20)[None]))
    assert FakeProgram.stores[("fp", (32, 32))][NEURAL_ENGINE]["timed_out"]
    assert notes == ["Running on the standard path: the faster one was not ready in time."]
    FakeRunner.release.set()


def test_elapsed_time_counts_from_the_start_of_the_whole_preparation(fake_coreml, monkeypatch):
    seen = []
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(CORE_ML_GPU,), identity="clock")
    converted.set_status_callback(seen.append)
    now = [100.0]
    converted.model.clock = lambda: now[0]
    converted.model.prepare(16, 4)
    converted.model._bounded(CORE_ML_GPU, lambda: now.__setitem__(0, 140.0))
    converted.model._bounded(CORE_ML_GPU, lambda: None)
    seen = [message for message in seen if message]
    assert "Preparing the faster path (once per model and tile size)" in seen[0]
    assert "0 s so far" in seen[0] and "40 s so far" in seen[1]
    assert "starts on the standard path in 80 s" in seen[1]


def test_esrgan_traces_small_while_converting_the_target_shape(tmp_path, monkeypatch):
    calls = {}

    class Converted:
        def save(self, path):
            Path(path).mkdir()

    def convert(traced, **options):
        calls.update(options)
        return Converted()

    def compile_model(package):
        target = Path(package).with_suffix(".mlmodelc")
        target.mkdir()
        (target / "coremldata.bin").write_bytes(b"")
        return str(target)

    fake = SimpleNamespace(
        __version__="test",
        convert=convert,
        TensorType=lambda **options: options,
        precision=SimpleNamespace(FLOAT16="fp16"),
        target=SimpleNamespace(macOS14="macOS14"),
        models=SimpleNamespace(utils=SimpleNamespace(compile_model=compile_model)),
    )
    monkeypatch.setitem(__import__("sys").modules, "coremltools", fake)

    class RecordingNet(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.conv = torch.nn.Conv2d(3, 3, 3, padding=1)
            self.seen_shapes = []

        def forward(self, x):
            self.seen_shapes.append(tuple(int(d) for d in x.shape))
            return self.conv(x)

    esrgan_net = RecordingNet().eval()
    esrgan_program = coreml_runtime._Program(tmp_path, "ESRGAN", "abc", (576, 576))
    esrgan_program.ensure_compiled(esrgan_net, 3)
    assert len(esrgan_net.seen_shapes) == 1
    assert esrgan_net.seen_shapes[0][2] == esrgan_net.seen_shapes[0][3] <= 32
    assert calls["inputs"][0]["shape"] == (1, 3, 576, 576)
    assert coreml_runtime.RECIPE_VERSION == 1

    # Non-ESRGAN architectures (e.g. FBCNN with AdaptiveAvgPool2d) keep full-shape tracing.
    fbcnn_net = RecordingNet().eval()
    fbcnn_program = coreml_runtime._Program(tmp_path, "FBCNN", "def", (128, 128))
    fbcnn_program.ensure_compiled(fbcnn_net, 3)
    assert fbcnn_net.seen_shapes == [(1, 3, 128, 128)]


def test_span_whole_frame_1080p_traces_small_while_converting_target_shape(tmp_path, monkeypatch):
    calls = {}

    class Converted:
        def save(self, path):
            Path(path).mkdir()

    def convert(traced, **options):
        calls.update(options)
        return Converted()

    def compile_model(package):
        target = Path(package).with_suffix(".mlmodelc")
        target.mkdir()
        (target / "coremldata.bin").write_bytes(b"")
        return str(target)

    fake = SimpleNamespace(
        __version__="test",
        convert=convert,
        TensorType=lambda **options: options,
        precision=SimpleNamespace(FLOAT16="fp16"),
        target=SimpleNamespace(macOS14="macOS14"),
        models=SimpleNamespace(utils=SimpleNamespace(compile_model=compile_model)),
    )
    monkeypatch.setitem(__import__("sys").modules, "coremltools", fake)

    class RecordingSpanNet(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.conv = torch.nn.Conv2d(3, 3, 3, padding=1)
            self.seen_shapes = []

        def forward(self, x):
            self.seen_shapes.append(tuple(int(d) for d in x.shape))
            return self.conv(x)

    span_net = RecordingSpanNet().eval()
    span_program = coreml_runtime._Program(tmp_path, "SPAN", "span1080p", (1152, 1984))
    span_program.ensure_compiled(span_net, 3)
    assert len(span_net.seen_shapes) == 1
    assert span_net.seen_shapes[0][2] == span_net.seen_shapes[0][3] <= 32
    assert calls["inputs"][0]["shape"] == (1, 3, 1152, 1984)
    assert coreml_runtime.RECIPE_VERSION == 1


@pytest.mark.parametrize(
    "error",
    [
        MemoryError("cannot allocate memory during whole-frame conversion"),
        RuntimeError("unsupported op during whole-frame conversion"),
    ],
)
def test_span_whole_frame_conversion_failure_falls_back_to_tiles(fake_coreml, monkeypatch, error):
    class Missing:
        def __truediv__(self, _name):
            return SimpleNamespace(exists=lambda: False)

    original_program = coreml_runtime._Program
    real_ensure = FakeProgram.ensure_compiled

    def program(root, architecture, identity, shape):
        value = original_program(root, architecture, identity, shape)
        if shape == (48, 64):
            value.compiled = Missing()
        return value

    def failing_whole_frame(self, source, input_channels):
        if self.shape == (48, 64):
            raise error
        return real_ensure(self, source, input_channels)

    monkeypatch.setattr(coreml_runtime, "_Program", program)
    monkeypatch.setattr(FakeProgram, "ensure_compiled", failing_whole_frame)
    # Fast enough to pay for what these small tiles waste of the program's 32x32 shape.
    _times(monkeypatch, [1.0, 4.0])

    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE,), identity=f"wf-fail-{type(error).__name__}"
    )
    fallback_shapes = []
    real_fallback = converted.model._run_fallback

    def track_fallback(tensor):
        fallback_shapes.append(tuple(tensor.shape[-2:]))
        return real_fallback(tensor)

    monkeypatch.setattr(converted.model, "_run_fallback", track_fallback)

    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["span"] = (converted, torch.device("cpu"), torch.float32)
    engine._active_path = "span"
    engine._sync_legacy_fields()
    info = SimpleNamespace(
        architecture="SPAN",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )
    frame = image(30, 48)
    counts = []
    output = engine.process_frame(
        frame,
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda _, total, __: counts.append(total),
        safe_memory=False,
        float_output=True,
        whole_frame=True,
    )
    assert counts[-1] > 1, "expected fallback to tiles after whole-frame conversion failed"
    assert not any(h > 32 or w > 32 for h, w in fallback_shapes), (
        f"PyTorch fallback ran on whole-frame input {fallback_shapes}"
    )
    assert converted.model.active_unit == NEURAL_ENGINE
    assert output.shape == (3, 60, 96)


def test_large_whole_frame_gate_tiles_the_pytorch_reference(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "MAXIMUM_PIXELS", 32 * 32)
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE,), identity="tiled-gate"
    )
    fallback_shapes = []
    real_fallback = converted.model._run_fallback

    def track_fallback(tensor):
        fallback_shapes.append(tuple(tensor.shape[-2:]))
        return real_fallback(tensor)

    monkeypatch.setattr(converted.model, "_run_fallback", track_fallback)
    converted.prepare_tiles(16, 4, frame=(40, 56))  # aligned shape (48, 64) > 32*32
    sample = image(40, 56)[None]
    output = converted(sample)
    expected = padded_reference(fake_coreml.original, sample, (48, 64))
    torch.testing.assert_close(output, expected)
    assert converted.model.active_unit == NEURAL_ENGINE
    assert fallback_shapes, "expected gate to call PyTorch reference"
    assert all(h * w <= 32 * 32 for h, w in fallback_shapes), (
        f"gate ran PyTorch fallback on oversized whole frame: {fallback_shapes}"
    )


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
def test_real_span_small_trace_whole_frame_matches_pytorch(tmp_path, monkeypatch):
    from spandrel.architectures.SPAN import SPAN

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(2)
    network = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.mul_(0.3)
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    assert original.architecture.name == "SPAN"
    converted = CoreMLImageDescriptor(
        original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="span-wf-rect"
    )
    sample = image(40, 68)[None]
    converted.prepare_tiles(16, 4, frame=(40, 68))  # rectangular (48, 80), traced at (16, 16)
    assert converted.fixed_input_shape == (48, 80)
    assert converted.model._state((48, 80))["program"]._trace_shape() == (16, 16)
    output = converted(sample)
    expected = padded_reference(original, sample, (48, 80))
    assert output.shape == expected.shape == (1, 3, 80, 136)
    error = float(torch.mean((output.clamp(0, 1) - expected.clamp(0, 1)) ** 2))
    assert error < 1e-4
    assert converted.model.active_unit in {NEURAL_ENGINE, CORE_ML_GPU}


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
@pytest.mark.parametrize("shuffle_factor", [None, 2])
def test_real_esrgan_small_trace_matches_pytorch(tmp_path, monkeypatch, shuffle_factor):
    from spandrel.architectures.ESRGAN.__arch.RRDB import RRDBNet

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(0)
    in_nc = 3 * (shuffle_factor**2) if shuffle_factor else 3
    network = RRDBNet(
        in_nc=in_nc,
        out_nc=3,
        num_filters=8,
        num_blocks=1,
        scale=4,
        shuffle_factor=shuffle_factor,
    ).eval()
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.mul_(0.2)
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    assert original.architecture.name == "ESRGAN"
    converted = CoreMLImageDescriptor(
        original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity=f"esrgan-{shuffle_factor}"
    )
    sample = image(48, 48)[None]
    converted.prepare_tiles(56, 4)  # 64 px target shape, traced at 16 px
    assert converted.fixed_input_shape == (64, 64)
    output = converted(sample)
    expected = padded_reference(original, sample, 64)
    assert output.shape == expected.shape == (1, 3, 48 * original.scale, 48 * original.scale)
    error = float(torch.mean((output.clamp(0, 1) - expected.clamp(0, 1)) ** 2))
    assert error < 1e-4
    assert converted.model.active_unit in {NEURAL_ENGINE, CORE_ML_GPU}


def test_shuffle_esrgan_trace_has_no_size_arithmetic(tmp_path, monkeypatch):
    """The trace must not hold integer operations on the tensor size.

    spandrel's shuffle-factor forward pass (pad, crop to size * scale) adds them when
    traced, and coremltools casts them with int(array), which NumPy 2.4 rejects:
    RealESRGAN x2 then fell back to PyTorch.
    """
    from spandrel.architectures.ESRGAN.__arch.RRDB import RRDBNet

    seen = {}

    class Converted:
        def save(self, path):
            Path(path).mkdir()

    def convert(traced, **options):
        seen["graph"] = str(traced.graph)
        return Converted()

    def compile_model(package):
        target = Path(package).with_suffix(".mlmodelc")
        target.mkdir()
        (target / "coremldata.bin").write_bytes(b"")
        return str(target)

    fake = SimpleNamespace(
        __version__="test",
        convert=convert,
        TensorType=lambda **options: options,
        precision=SimpleNamespace(FLOAT16="fp16"),
        target=SimpleNamespace(macOS14="macOS14"),
        models=SimpleNamespace(utils=SimpleNamespace(compile_model=compile_model)),
    )
    monkeypatch.setitem(__import__("sys").modules, "coremltools", fake)
    network = RRDBNet(
        in_nc=12, out_nc=3, num_filters=8, num_blocks=1, scale=4, shuffle_factor=2
    ).eval()
    program = coreml_runtime._Program(tmp_path, "ESRGAN", "shuffle", (64, 64))
    program.trace_shape = (16, 16)
    program.ensure_compiled(network, 3)
    assert "aten::Int" not in seen["graph"]
    assert "aten::remainder" not in seen["graph"]
    assert "forward" not in vars(network)  # the shortcut is gone after the trace
    # The shortcut computes the same output as the real forward pass on an aligned shape.
    sample = torch.rand(1, 3, 16, 16)
    with torch.no_grad():
        plain = network(sample)
        with program._static_shuffle(network, (16, 16)):
            shortcut = network(sample)
    torch.testing.assert_close(shortcut, plain)

    # A shape that is not a multiple of the shuffle factor keeps the real padding.
    seen.clear()
    odd = coreml_runtime._Program(tmp_path, "ESRGAN", "shuffle-odd", (65, 65))
    odd.trace_shape = (65, 65)
    odd.ensure_compiled(network, 3)
    assert "aten::remainder" in seen["graph"]


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
@pytest.mark.parametrize("shuffle_factor", [None, 2])
@pytest.mark.parametrize("size", [(101, 91), (41, 39)])
def test_shuffle_esrgan_photo_partial_edges_match_pytorch(
    tmp_path, monkeypatch, shuffle_factor, size
):
    """Partial photo tiles use the same context and shuffle phase on both backends."""
    from PIL import Image
    from spandrel.architectures.ESRGAN.__arch.RRDB import RRDBNet

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(1)
    network = RRDBNet(
        in_nc=12 if shuffle_factor else 3,
        out_nc=3,
        num_filters=8,
        num_blocks=1,
        scale=4,
        shuffle_factor=shuffle_factor,
    ).eval()
    # Route the top-left pixel of each shuffle cell through an otherwise zeroed RRDB.
    # This makes a one-pixel phase shift visible on an ordinary photo.
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.zero_()
        for channel in range(3):
            network.model[0].weight[channel, channel * (4 if shuffle_factor else 1), 1, 1] = 1
            for layer in (3, 6, 8, 10):
                network.model[layer].weight[channel, channel, 1, 1] = 1
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    converted = CoreMLImageDescriptor(
        original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="edge-photo"
    )
    path = Path(__file__).parent / "fixtures/faces/two_faces_colour.jpg"
    photo = Image.open(path).convert("RGB").resize(size, Image.Resampling.LANCZOS)
    img = torch.from_numpy(np.array(photo)).permute(2, 0, 1).float().div_(255)
    info = SimpleNamespace(
        architecture="ESRGAN",
        scale=original.scale,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )

    def run(model):
        engine = InferenceEngine(model_adapter=None)
        engine._loaded_models["photo"] = (model, torch.device("cpu"), torch.float32)
        engine._active_path = "photo"
        engine._sync_legacy_fields()
        return engine.process_frame(
            img,
            info,
            64,
            16,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
            float_output=True,
        )

    expected = run(original)
    actual = run(converted)
    assert converted.model.active_unit in {NEURAL_ENGINE, CORE_ML_GPU}
    edge = (64 if min(size) > 64 else 0) * original.scale
    for band in (np.s_[:, :, edge:], np.s_[:, edge:, :]):
        error = np.mean((actual[band] - expected[band]) ** 2)
        assert error < 1e-6, f"edge MSE {error}"


def test_lanes_say_their_unit_once_for_a_run_of_photos(fake_coreml, monkeypatch, caplog):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="once"
    )
    messages = []
    descriptor.set_status_callback(messages.append)
    with caplog.at_level(logging.INFO, logger=coreml_runtime.__name__):
        for _ in range(3):  # three photos
            assert len(descriptor.batch_lanes(image(32, 32)[None], (32, 32), gpu=False)) == 2
    assert [message for message in messages if " runs on " in message] == [
        "SPAN runs on the Neural Engine."
    ]
    assert [r.getMessage() for r in caplog.records].count("SPAN runs on the Neural Engine.") == 1


def test_no_lanes_once_the_normal_path_gave_up_on_core_ml(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "_NativeRunner", FakeRunner)
    descriptor = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE,), identity="gave-up"
    )
    messages = []
    descriptor.set_status_callback(messages.append)
    run(descriptor)  # the gate accepts the Neural Engine and stores it
    shape = descriptor.model.shape
    assert FakeProgram.stores[("gave-up", shape)][NEURAL_ENGINE]["accepted"]
    assert not descriptor.normal_path_gave_up(shape)

    def out_of_resources(inputs):
        raise MemoryError("Core ML could not allocate memory")

    fake_coreml.runners[0].predict = out_of_resources
    run(descriptor)  # this run continues on PyTorch
    assert descriptor.normal_path_gave_up(shape)
    loads = len(fake_coreml.loads)
    assert descriptor.batch_lanes(image(*shape)[None], shape, gpu=False) == []
    assert len(fake_coreml.loads) == loads  # no runner was loaded for lanes
    assert messages[-1] == "SPAN runs on the GPU, not the Neural Engine."


def test_benchmark_gate_takes_a_slower_neural_engine_on_accuracy_alone(fake_coreml, monkeypatch):
    # The jobs' speed margin would keep PyTorch here (see test_slower_core_ml_keeps_pytorch);
    # the benchmark's Neural Engine row asks only whether the result matches.
    timings = iter([100.0, 10.0])
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: next(timings)),
    )
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE,), identity="bench"
    )
    with coreml_runtime.benchmark_gate(45.0):
        run(converted)
    verdict = FakeProgram.stores[("bench", (32, 32))][NEURAL_ENGINE]
    assert verdict == {**verdict, "accepted": True, "reason": "matched", "coreml_ms": None}
    assert converted.model.active_unit == NEURAL_ENGINE
    assert coreml_runtime._benchmark_floor is None


def test_benchmark_gate_still_refuses_a_result_that_does_not_match(fake_coreml):
    fake_coreml.behaviours[NEURAL_ENGINE] = "garbage"
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE,), identity="bench-garbage"
    )
    with coreml_runtime.benchmark_gate(45.0):
        run(converted)
    assert converted.model.active_unit is None


def test_benchmark_gate_verdicts_are_never_read_by_a_job(real_program):
    with coreml_runtime.benchmark_gate(45.0):
        real_program.store_verdict(NEURAL_ENGINE, {"accepted": True, "reason": "matched"})
        assert real_program.verdict(NEURAL_ENGINE)["accepted"]
    assert real_program.verdict(NEURAL_ENGINE) is None


def test_coreml_probe_times_optimized_pytorch_path_at_real_tile_shape(fake_coreml, monkeypatch):
    from spandrel.architectures.ESRGAN.__arch.RRDB import RRDBNet
    from spandrel.architectures.NAFNet.__arch.NAFNet_arch import NAFNet
    from spandrel.architectures.PLKSR import RealPLKSR
    from spandrel.architectures.SPAN import SPAN

    from localsr.core import fast_cnn, restore_kernels

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.delenv(fast_cnn.DISABLE_ARCHS_ENV, raising=False)
    monkeypatch.delenv(restore_kernels.DISABLE_ACCEL_ENV, raising=False)

    torch.manual_seed(0)
    plksr_net = RealPLKSR(
        dim=16, n_blocks=2, upscaling_factor=2, kernel_size=17, split_ratio=0.25
    ).eval()
    with torch.no_grad():
        for parameter in plksr_net.parameters():
            parameter.mul_(0.2)
    plksr_desc = spandrel.ModelLoader().load_from_state_dict(plksr_net.state_dict()).eval()
    assert plksr_desc.architecture.name == "PLKSR"

    # Load through InferenceEngine.load_model (the production path) with Core ML active.
    # This test is about the PyTorch probe, so it keeps RealPLKSR on its GPU unit alone.
    monkeypatch.setitem(coreml_runtime.COMPUTE_UNITS, "PLKSR", (CORE_ML_GPU,))

    class Adapter:
        def load(self, path, device, precision, *, coreml_units=(), **_options):
            assert coreml_units == (CORE_ML_GPU,)
            return CoreMLImageDescriptor(plksr_desc, units=coreml_units, identity="plksr-opt"), None

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _id: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda *_: None)
    engine = InferenceEngine(Adapter())
    info = SimpleNamespace(architecture="PLKSR", half_supported=False)
    engine.load_model("4xNomosWebPhoto_RealPLKSR.pth", "mps", "auto", info)
    converted = engine.active_model
    # The Core ML fallback must carry LocalSR's fast PyTorch optimizations.
    plk_convs = [m for m in converted.model.fallback.modules() if type(m).__name__ == "PLKConv2d"]
    assert plk_convs and all(hasattr(m, "_lsr_orig_forward") for m in plk_convs)

    # Probe runs at the real prepared tile+halo shape and invokes the timed PyTorch path.
    seen_shapes: list[tuple[int, int]] = []
    seen_optimized: list[bool] = []
    orig_fallback = converted.model._run_fallback

    def spy_fallback(tensor, **kwargs):
        seen_shapes.append(tuple(int(d) for d in tensor.shape[-2:]))
        seen_optimized.append(all(hasattr(m, "_lsr_orig_forward") for m in plk_convs))
        return orig_fallback(tensor, **kwargs)

    monkeypatch.setattr(converted.model, "_run_fallback", spy_fallback)

    def fake_load(_path, unit):
        def ref(x):
            with torch.no_grad():
                return plksr_desc.model(x)

        return FakeRunner(unit, "match", ref)

    monkeypatch.setattr(coreml_runtime, "_load_compiled", fake_load)

    # Execute both timed functions (Core ML, then PyTorch) and report PyTorch faster.
    timings = iter([335.0, 290.0])

    def run_and_time(function, synchronize=None, repeats=2, warm=False):
        function()
        return next(timings)

    monkeypatch.setattr(coreml_runtime._CoreMLImage, "_time", staticmethod(run_and_time))
    converted.prepare_tiles(48, 8)  # 48 + 2*8 = 64x64
    sample = image(64, 64)[None]
    with torch.no_grad():
        converted(sample)

    assert seen_shapes and set(seen_shapes) == {(64, 64)}
    assert all(seen_optimized)
    verdict = FakeProgram.stores[("plksr-opt", (64, 64))][CORE_ML_GPU]
    assert verdict["accepted"] is False and verdict["reason"] == "slower than PyTorch"
    assert converted.model.active_unit is None
    assert converted.fixed_input_shape is None

    # Every other Core ML-covered architecture with PyTorch optimizations also gets them.
    span_net = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    span_desc = spandrel.ModelLoader().load_from_state_dict(span_net.state_dict()).eval()
    span_cm = CoreMLImageDescriptor(span_desc, units=(NEURAL_ENGINE,), identity="span-opt")
    assert hasattr(span_cm.model.fallback, "_lsr_orig_forward")
    assert any(hasattr(m, "_fused_from") for m in span_cm.model.fallback.modules())

    rrdb_net = RRDBNet(in_nc=3, out_nc=3, num_filters=8, num_blocks=1, scale=4).eval()
    rrdb_desc = spandrel.ModelLoader().load_from_state_dict(rrdb_net.state_dict()).eval()
    rrdb_cm = CoreMLImageDescriptor(rrdb_desc, units=(NEURAL_ENGINE,), identity="rrdb-opt")
    assert hasattr(rrdb_cm.model.fallback, "_lsr_rrdb_wrapped")

    naf_net = NAFNet(
        img_channel=3, width=8, middle_blk_num=1, enc_blk_nums=[1, 1], dec_blk_nums=[1, 1]
    ).eval()
    naf_desc = spandrel.ModelLoader().load_from_state_dict(naf_net.state_dict()).eval()
    naf_cm = CoreMLImageDescriptor(naf_desc, units=(NEURAL_ENGINE,), identity="naf-opt")
    assert any(getattr(m, "_localsr_accel", False) for m in naf_cm.model.fallback.modules())


def test_coreml_probe_times_auto_fp16_pytorch_path_when_production_would_use_fp16(
    fake_coreml, monkeypatch
):
    from spandrel.architectures.SPAN import SPAN

    torch.manual_seed(0)
    span_net = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    with torch.no_grad():
        for parameter in span_net.parameters():
            parameter.mul_(0.2)
    span_desc = spandrel.ModelLoader().load_from_state_dict(span_net.state_dict()).eval()

    class Adapter:
        def load(self, path, device, precision, *, coreml_units=(), **_options):
            return CoreMLImageDescriptor(span_desc, units=coreml_units, identity="span-fp16"), None

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _id: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda *_: None)
    engine = InferenceEngine(Adapter())
    info = SimpleNamespace(architecture="SPAN", half_supported=True)
    _dev, prec = engine.load_model("4xNomosUni_span_multijpg.pth", "mps", "auto", info)
    assert prec == torch.float32
    converted = engine.active_model
    assert converted.model.fallback_dtype == torch.float32
    assert converted.model.fallback_fast_dtype == torch.float16

    timed_dtypes: list[torch.dtype] = []

    def fake_load(_path, unit):
        def ref(x):
            with torch.no_grad():
                return span_desc.model(x)

        return FakeRunner(unit, "match", ref)

    monkeypatch.setattr(coreml_runtime, "_load_compiled", fake_load)

    def spy_time_torch(padded):
        timed_dtypes.append(converted.model.fallback_fast_dtype)
        return 12.0

    monkeypatch.setattr(converted.model, "_time_torch_path", spy_time_torch)
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 20.0),
    )
    converted.prepare_tiles(16, 4)
    with torch.no_grad():
        converted(image(32, 32)[None])
    assert timed_dtypes == [torch.float16, torch.float16]  # NEURAL_ENGINE, then CORE_ML_GPU
    assert converted.model.active_unit is None


def test_coreml_gate_version_invalidates_stale_v1_verdicts(tmp_path, monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    assert coreml_runtime.GATE_VERSION >= 2
    program = coreml_runtime._Program(tmp_path, "PLKSR", "stale", (288, 288))
    program.directory.mkdir(parents=True)
    program.verdicts_path.write_text(
        json.dumps(
            {
                program._verdict_key(CORE_ML_GPU): {
                    "accepted": True,
                    "gate_version": 1,
                    "coreml_ms": 335.0,
                    "torch_ms": 481.0,
                }
            }
        ),
        encoding="utf-8",
    )
    assert program.verdict(CORE_ML_GPU) is None


def test_coreml_force_and_disable_switches(fake_coreml, monkeypatch):
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setenv(coreml_runtime.DISABLE_ENV, "1")
    assert coreml_runtime.coreml_units_for("PLKSR") == ()
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV)

    # Without force, slower Core ML is rejected.
    timings = iter([335.0, 290.0])
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: next(timings)),
    )
    default_desc = CoreMLImageDescriptor(fake_coreml.original, units=(CORE_ML_GPU,), identity="sw")
    run(default_desc)
    assert default_desc.model.active_unit is None

    # With LOCALSR_FORCE_COREML=1, Core ML is forced even when slower.
    monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
    forced_desc = CoreMLImageDescriptor(
        fake_coreml.original, units=(CORE_ML_GPU,), identity="sw-forced"
    )
    run(forced_desc)
    assert forced_desc.model.active_unit == CORE_ML_GPU
    monkeypatch.delenv(coreml_runtime.FORCE_ENV)


def test_coreml_forced_verdicts_are_never_read_by_a_default_job(real_program, monkeypatch):
    monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
    real_program.store_verdict(CORE_ML_GPU, {"accepted": True, "reason": "matched (forced)"})
    assert real_program.verdict(CORE_ML_GPU)["accepted"] is True
    monkeypatch.delenv(coreml_runtime.FORCE_ENV)
    assert real_program.verdict(CORE_ML_GPU) is None


def test_coreml_conversion_strips_runtime_patches_and_preserves_fallback(monkeypatch):
    from spandrel.architectures.PLKSR import RealPLKSR

    from localsr.core import fast_cnn, restore_kernels
    from localsr.core.onnx_runtime import _RawImage

    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.delenv(restore_kernels.DISABLE_ACCEL_ENV, raising=False)

    torch.manual_seed(0)
    plksr_net = RealPLKSR(
        dim=16, n_blocks=2, upscaling_factor=2, kernel_size=17, split_ratio=0.25
    ).eval()
    plksr_desc = spandrel.ModelLoader().load_from_state_dict(plksr_net.state_dict()).eval()
    converted = CoreMLImageDescriptor(plksr_desc, units=(CORE_ML_GPU,), identity="strip-check")
    plk_convs = [m for m in converted.model.fallback.modules() if type(m).__name__ == "PLKConv2d"]
    assert plk_convs and all(hasattr(m, "_lsr_orig_forward") for m in plk_convs)

    with coreml_runtime._without_runtime_patches(converted.model.source_descriptor.model):
        raw = _RawImage(converted.model.source_descriptor).eval()
    # The copied export model has no runtime patches or closures, while the live fallback keeps them.
    raw_convs = [m for m in raw.model.modules() if type(m).__name__ == "PLKConv2d"]
    assert raw_convs and all("_lsr_orig_forward" not in m.__dict__ for m in raw_convs)
    assert all(hasattr(m, "_lsr_orig_forward") for m in plk_convs)
    with torch.no_grad():
        traced = torch.jit.trace(raw, torch.rand(1, 3, 32, 32), check_trace=False)
    assert traced is not None


def test_rejected_coreml_descriptor_uses_gpu_ahead_queue(fake_coreml, monkeypatch):
    from localsr.core import inference

    timings = iter([335.0, 290.0])
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: next(timings)),
    )
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(CORE_ML_GPU,), identity="qa")
    run(converted)
    assert converted.fixed_input_shape is None
    assert converted.input_device is None

    engine = InferenceEngine(model_adapter=None)
    monkeypatch.setattr(
        inference,
        "_queue_backend",
        lambda _dev: (lambda: SimpleNamespace(synchronize=lambda: None), lambda: None),
    )
    monkeypatch.setattr(inference, "_quantises_like_cpu", lambda _dev: False)
    img = image(40, 40)
    tiles = list(generate_tiles(40, 40, 16, 4, 2))
    info = SimpleNamespace(
        architecture="PLKSR",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )
    ahead = engine._tiles_ahead(
        converted,
        tiles,
        img,
        info,
        torch.device("cpu"),
        torch.float32,
        4,
        safe_memory=False,
        photo=True,
    )
    assert isinstance(ahead, inference._GpuAhead)
    ahead.close()


def test_compact_coreml_route_requires_explicit_opt_in(monkeypatch):
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.delenv("LOCALSR_COREML_COMPACT", raising=False)
    assert coreml_runtime.coreml_units_for("RealESRGAN Compact") == ()
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "1")
    assert coreml_runtime.coreml_units_for("RealESRGAN Compact") == (NEURAL_ENGINE, CORE_ML_GPU)


def test_pulse_whole_frame_opt_in_is_memory_and_shape_gated(fake_coreml, monkeypatch):
    import psutil

    monkeypatch.setenv("LOCALSR_COREML_PULSE_WHOLE", "1")
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=6 * 1024**3))
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PULSE"), units=(NEURAL_ENGINE,), identity="p"
    )
    monkeypatch.setattr(converted.model, "_room_to_compile", lambda shape: True)
    assert converted.whole_frame_shape(360, 640, 32) == (432, 704)
    assert converted.whole_frame_shape(1080, 1920, 32) is None
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=2 * 1024**3))
    assert converted.whole_frame_shape(360, 640, 32) is None
    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE")
    assert converted.whole_frame_shape(360, 640, 32) is None


def test_coreml_fp16_input_verdict_does_not_reuse_fp32_verdict(real_program, monkeypatch):
    real_program.store_verdict(NEURAL_ENGINE, {"accepted": True, "reason": "matched"})
    monkeypatch.setenv("LOCALSR_COREML_FP16_IO", "1")
    half_program = coreml_runtime._Program(
        real_program.directory.parent, "PLKSR", "abc", (400, 400)
    )
    assert half_program.compiled == real_program.compiled
    assert half_program.verdict(NEURAL_ENGINE) is None
    half_program.store_verdict(NEURAL_ENGINE, {"accepted": False, "reason": "did not match"})
    assert real_program.verdict(NEURAL_ENGINE)["accepted"]


def test_measured_pulse_whole_frame_auto_requires_amortization(fake_coreml, monkeypatch):
    import psutil

    from localsr.core.model_catalog import CATALOG_BY_ID

    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE", raising=False)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    identity = CATALOG_BY_ID["localsr_quick_x4_v1"].sha256
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PULSE"), units=(NEURAL_ENGINE, CORE_ML_GPU), identity=identity
    )
    converted.model.fallback_device = torch.device("mps")
    monkeypatch.setattr(converted.model, "_room_to_compile", lambda shape: True)
    assert converted.whole_frame_shape(360, 640, 32, expected_frames=100) == (432, 704)
    assert converted.whole_frame_shape(360, 640, 32, expected_frames=10) is None
    assert converted.whole_frame_shape(720, 1280, 32, expected_frames=100) is None
    monkeypatch.setenv("LOCALSR_COREML_PULSE_WHOLE", "0")
    assert converted.whole_frame_shape(360, 640, 32, expected_frames=100) is None


def test_measured_whole_frame_table_names_each_checkpoint_and_shape():
    from localsr.core.model_catalog import CATALOG_BY_ID, VIDEO_CATALOG_BY_ID

    photo_s = CATALOG_BY_ID["localsr_quick_x4_v1"].sha256
    live = VIDEO_CATALOG_BY_ID["localsr_live_x2_v1"].files[0].sha256
    rules = {(rule.sha256, rule.shape): rule for rule in coreml_runtime.MEASURED_PULSE_WHOLE_FRAMES}
    assert set(rules) == {(photo_s, (432, 704)), (live, (720, 1280)), (live, (1280, 720))}
    assert rules[photo_s, (432, 704)].chip == "Apple M1 Pro"
    assert rules[photo_s, (432, 704)].cold_frames == 100
    assert coreml_runtime.measured_whole_frame(photo_s, (432, 704)) is rules[photo_s, (432, 704)]
    assert coreml_runtime.measured_whole_frame(photo_s, (720, 1280)) is None
    assert coreml_runtime.measured_whole_frame(live, (432, 704)) is None
    assert coreml_runtime.measured_whole_frame("unknown", (720, 1280)) is None


def test_live_student_runs_whole_720p_frames_on_any_apple_chip(fake_coreml, monkeypatch):
    import psutil

    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID

    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE", raising=False)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M2")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=3 * 1024**3, total=8 * 1024**3),
    )
    identity = VIDEO_CATALOG_BY_ID["localsr_live_x2_v1"].files[0].sha256
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PULSE"), units=(NEURAL_ENGINE, CORE_ML_GPU), identity=identity
    )
    converted.model.fallback_device = torch.device("mps")
    monkeypatch.setattr(converted.model, "_room_to_compile", lambda shape: True)
    converted.model.prepare(0, 0, frame=(720, 1280))
    # 921,600 px is above PULSE's tile limit: the measured rule lifts it for this program.
    assert converted.model.maximum_pixels >= 720 * 1280
    # A live job starts at once: no cold-compile amortisation.
    assert converted.whole_frame_shape(720, 1280, 0, expected_frames=1) == (720, 1280)
    assert converted.whole_frame_shape(1280, 720, 0, expected_frames=1) == (1280, 720)
    # Unmeasured shapes stay off.
    assert converted.whole_frame_shape(1080, 1920, 0, expected_frames=1) is None
    assert converted.whole_frame_shape(360, 640, 0, expected_frames=1) is None
    # The Neural Engine only: the GPU unit is dropped from the program's routes.
    state = converted.model._state((720, 1280))
    assert state["remaining"] == [NEURAL_ENGINE]


def test_live_student_whole_frame_needs_the_apple_gpu_reference(fake_coreml, monkeypatch):
    import psutil

    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID

    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE", raising=False)
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=3 * 1024**3, total=8 * 1024**3),
    )
    identity = VIDEO_CATALOG_BY_ID["localsr_live_x2_v1"].files[0].sha256
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PULSE"), units=(NEURAL_ENGINE,), identity=identity
    )
    monkeypatch.setattr(converted.model, "_room_to_compile", lambda shape: True)
    converted.model.fallback_device = torch.device("cpu")
    assert converted.whole_frame_shape(720, 1280, 0, expected_frames=1) is None
    converted.model.fallback_device = torch.device("mps")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=1 * 1024**3, total=8 * 1024**3),
    )
    assert converted.whole_frame_shape(720, 1280, 0, expected_frames=1) is None


def test_photo_s_whole_frame_rule_keeps_its_measured_chip_and_memory(fake_coreml, monkeypatch):
    import psutil

    from localsr.core.model_catalog import CATALOG_BY_ID

    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE", raising=False)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M2")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PULSE"),
        units=(NEURAL_ENGINE,),
        identity=CATALOG_BY_ID["localsr_quick_x4_v1"].sha256,
    )
    converted.model.fallback_device = torch.device("mps")
    monkeypatch.setattr(converted.model, "_room_to_compile", lambda shape: True)
    assert converted.whole_frame_shape(360, 640, 32, expected_frames=100) is None


def test_auto_pulse_whole_frame_rejection_retries_as_tiles(fake_coreml, monkeypatch):
    monkeypatch.delenv("LOCALSR_COREML_PULSE_WHOLE", raising=False)
    fake_coreml.behaviours[NEURAL_ENGINE] = "garbage"
    converted = CoreMLImageDescriptor(
        tiny_descriptor("PULSE"), units=(NEURAL_ENGINE,), identity="rejected"
    )
    monkeypatch.setattr(converted, "whole_frame_shape", lambda *args, **kwargs: (48, 48))
    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["pulse"] = (converted, torch.device("cpu"), torch.float32)
    engine._active_path = "pulse"
    engine._sync_legacy_fields()
    info = SimpleNamespace(
        architecture="PULSE",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )
    counts = []
    engine.process_frame(
        image(30, 40),
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda _, total, __: counts.append(total),
        safe_memory=False,
        whole_frame=True,
        expected_video_frames=100,
    )
    assert counts[-1] > 1


def test_pulse_compact_and_fp16_io_verdicts_are_keyed_and_invalidated_by_gate_version(
    tmp_path, monkeypatch
):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO", raising=False)
    monkeypatch.delenv(coreml_runtime.FORCE_ENV, raising=False)
    for arch, shape in (("PULSE", (432, 704)), ("RealESRGAN Compact", (288, 288))):
        program = coreml_runtime._Program(tmp_path, arch, "v1-stale", shape)
        program.torch_tag = "float16"
        program.directory.mkdir(parents=True, exist_ok=True)
        program.verdicts_path.write_text(
            json.dumps(
                {
                    program._verdict_key(NEURAL_ENGINE): {
                        "accepted": True,
                        "gate_version": 1,
                        "reason": "matched and fast enough",
                    }
                }
            ),
            encoding="utf-8",
        )
        assert program.verdict(NEURAL_ENGINE) is None

        program.store_verdict(
            NEURAL_ENGINE, {"accepted": True, "reason": "matched and fast enough"}
        )
        assert program.verdict(NEURAL_ENGINE)["accepted"] is True

        # FP16 I/O, torch_tag, and forced runs each stay isolated under distinct verdict keys.
        monkeypatch.setenv("LOCALSR_COREML_FP16_IO", "1")
        fp16_io_program = coreml_runtime._Program(tmp_path, arch, "v1-stale", shape)
        fp16_io_program.torch_tag = "float16"
        assert fp16_io_program.verdict(NEURAL_ENGINE) is None
        monkeypatch.delenv("LOCALSR_COREML_FP16_IO")

        fp32_program = coreml_runtime._Program(tmp_path, arch, "v1-stale", shape)
        fp32_program.torch_tag = ""
        assert fp32_program.verdict(NEURAL_ENGINE) is None

        monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
        assert program.verdict(NEURAL_ENGINE) is None
        monkeypatch.delenv(coreml_runtime.FORCE_ENV)


def test_speed_rejection_verdict_expires_after_7_days_or_20_uses_while_accuracy_stays_permanent(
    real_program, monkeypatch
):
    now = datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now)

    real_program.store_verdict(
        CORE_ML_GPU,
        {"accepted": False, "reason": "slower than PyTorch", "coreml_ms": 45.0, "torch_ms": 25.0},
    )
    real_program.store_verdict(
        NEURAL_ENGINE,
        {"accepted": False, "reason": "did not match PyTorch", "psnr": 12.0},
    )

    stored = real_program.verdict(CORE_ML_GPU)
    assert stored is not None and stored["accepted"] is False

    # Time expiry: holds just under 7 days, expires after 7 days (even with 0 uses).
    week = 7 * 86400
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(seconds=week - 60))
    assert real_program.verdict(CORE_ML_GPU) is not None
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(seconds=week + 60))
    assert real_program.verdict(CORE_ML_GPU) is None

    # Accuracy rejections stay permanent regardless of age.
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(days=30))
    assert real_program.verdict(NEURAL_ENGINE)["accepted"] is False

    # Use expiry: holds for 20 uses, expires after 20 uses (even within the same day).
    monkeypatch.setattr(coreml_runtime, "_now", lambda: now + timedelta(hours=1))
    assert real_program.verdict(CORE_ML_GPU) is not None
    for _ in range(19):
        real_program.record_verdict_use(CORE_ML_GPU)
        assert real_program.verdict(CORE_ML_GPU) is not None
    real_program.record_verdict_use(CORE_ML_GPU)
    assert real_program.verdict(CORE_ML_GPU) is None

    # Accuracy rejections stay permanent even if record_verdict_use is called.
    for _ in range(25):
        real_program.record_verdict_use(NEURAL_ENGINE)
    assert real_program.verdict(NEURAL_ENGINE)["accepted"] is False


def test_coreml_reprobes_once_after_speed_rejection_expires_by_uses_or_age(tmp_path, monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.delenv(coreml_runtime.FORCE_ENV, raising=False)
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV, raising=False)
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)

    current_time = [datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)]
    monkeypatch.setattr(coreml_runtime, "_now", lambda: current_time[0])

    # Pre-seed compiled program markers so ensure_compiled is skipped.
    original = tiny_descriptor("SPAN")
    loads: list[str] = []
    behaviours = {NEURAL_ENGINE: "match", CORE_ML_GPU: "match"}

    def fake_load(_path, unit):
        loads.append(unit)
        return FakeRunner(unit, behaviours[unit], original)

    monkeypatch.setattr(coreml_runtime, "_load_compiled", fake_load)

    def seed_compiled(arch, identity, shape=(32, 32)):
        prog = coreml_runtime._Program(tmp_path, arch, identity, shape)
        prog.compiled.mkdir(parents=True, exist_ok=True)
        (prog.compiled / "coremldata.bin").write_bytes(b"ok")
        return prog

    # 1. Use-based expiry: ANE initially busy -> falls back to GPU; after 20 uses, re-probes ANE.
    seed_compiled("SPAN", "ane-busy")
    timings = iter([45.0, 25.0, 20.0, 25.0])  # ANE slow (45 vs 25), GPU fast (20 vs 25)
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=3, warm=False: next(timings)),
    )
    desc = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="ane-busy")
    run(desc)
    assert desc.model.active_unit == CORE_ML_GPU
    assert loads == [NEURAL_ENGINE, CORE_ML_GPU]

    # 20 subsequent jobs (10 on the same descriptor + 10 on fresh descriptors) reuse GPU without
    # re-probing ANE.
    loads.clear()
    for _ in range(10):
        run(desc)
        assert desc.model.active_unit == CORE_ML_GPU
    assert loads == []
    for _ in range(10):
        fresh = CoreMLImageDescriptor(
            original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="ane-busy"
        )
        run(fresh)
        assert fresh.model.active_unit == CORE_ML_GPU
    assert loads == [CORE_ML_GPU] * 10

    # After 20 uses, ANE is idle again: next job re-probes ANE once and accepts it.
    loads.clear()
    timings = iter([14.0, 25.0])  # ANE now faster than PyTorch
    run(desc)
    assert desc.model.active_unit == NEURAL_ENGINE
    assert loads == [NEURAL_ENGINE]

    # 2. Time-based expiry: single-unit route rejected for speed -> re-probes once after 7 days;
    # if still slower, waits another 7 days / 20 uses instead of re-probing every job.
    seed_compiled("PLKSR", "gpu-busy")
    plksr_orig = tiny_descriptor("PLKSR")
    monkeypatch.setattr(
        coreml_runtime,
        "_load_compiled",
        lambda _path, unit: (loads.append(unit), FakeRunner(unit, "match", plksr_orig))[1],
    )
    loads.clear()
    timings = iter([335.0, 290.0])  # slower than PyTorch
    plksr = CoreMLImageDescriptor(plksr_orig, units=(CORE_ML_GPU,), identity="gpu-busy")
    run(plksr)
    assert plksr.model.active_unit is None
    assert loads == [CORE_ML_GPU]

    # 6 days later: still cached, no re-probe.
    loads.clear()
    current_time[0] += timedelta(days=6)
    run(plksr)
    assert plksr.model.active_unit is None
    assert loads == []

    # Past 7 days: re-probes once; still slow -> caches fresh rejection and does not re-probe next.
    current_time[0] += timedelta(days=1, minutes=5)
    timings = iter([330.0, 290.0])
    run(plksr)
    assert plksr.model.active_unit is None
    assert loads == [CORE_ML_GPU]

    loads.clear()
    run(plksr)
    assert plksr.model.active_unit is None
    assert loads == []

    # After another 7 days, GPU is now faster -> accepts on re-probe.
    current_time[0] += timedelta(days=7, minutes=5)
    timings = iter([250.0, 290.0])
    run(plksr)
    assert plksr.model.active_unit == CORE_ML_GPU
    assert loads == [CORE_ML_GPU]

    # 3. Accuracy rejection stays permanent even after 30 days and 25 jobs.
    seed_compiled("SPAN", "bad-acc")
    monkeypatch.setattr(
        coreml_runtime,
        "_load_compiled",
        lambda _path, unit: (loads.append(unit), FakeRunner(unit, "garbage", original))[1],
    )
    loads.clear()
    bad = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE,), identity="bad-acc")
    run(bad)
    assert bad.model.active_unit is None
    assert loads == [NEURAL_ENGINE]

    loads.clear()
    current_time[0] += timedelta(days=30)
    for _ in range(25):
        run(bad)
    assert loads == []


def test_compact_sustained_auto_load_eligible_is_hardware_and_opt_out_gated(monkeypatch):
    import psutil

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    monkeypatch.delenv("LOCALSR_COREML_COMPACT", raising=False)
    monkeypatch.delenv("LOCALSR_DISABLE_COREML", raising=False)
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO", raising=False)

    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is True
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "auto")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is True
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "0")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    monkeypatch.delenv("LOCALSR_COREML_COMPACT")
    monkeypatch.setenv("LOCALSR_DISABLE_COREML", "1")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    monkeypatch.delenv("LOCALSR_DISABLE_COREML")
    monkeypatch.setenv("LOCALSR_COREML_FP16_IO", "1")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 2) is False
    assert coreml_runtime.compact_sustained_auto_load_eligible("HAT", 4) is False

    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M3 Max")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=4 * 1024**3, total=8 * 1024**3),
    )
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False


def test_compact_scoped_auto_requires_sustained_1080p_video_and_stays_off_for_photos(
    fake_coreml, monkeypatch
):
    import psutil

    monkeypatch.delenv("LOCALSR_COREML_COMPACT", raising=False)
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO", raising=False)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    descriptor = tiny_descriptor("RealESRGAN Compact")
    descriptor.scale = 4
    converted = CoreMLImageDescriptor(
        descriptor, units=(NEURAL_ENGINE,), identity="compact", scoped_compact_auto=True
    )
    converted.model.fallback_device = torch.device("mps")

    # Inactive by default so photo prepare / load_program never compiles or loads Compact.
    converted.prepare_tiles(256, 32)
    assert converted.fixed_input_shape is None
    assert converted.input_device is None
    converted.load_program()
    assert fake_coreml.loads == []

    # Small photos, short videos, sub-1080p, safe memory, float output, or non-measured tile sizes stay off.
    assert not converted.configure_video_scope(
        height=320,
        width=320,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=None,
    )
    assert not converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=30,
    )
    assert not converted.configure_video_scope(
        height=720,
        width=1280,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=100,
    )
    assert not converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=True,
        float_output=False,
        expected_frames=100,
    )
    assert not converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=True,
        expected_frames=100,
    )
    assert not converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=128,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=100,
    )
    assert converted.fixed_input_shape is None

    # Measured sustained 1080p video enables ANE (320x320 tiles).
    assert converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=60,
    )
    converted.prepare_tiles(256, 32)
    assert converted.fixed_input_shape == (320, 320)
    assert converted.input_device == torch.device("cpu")

    # Explicit opt-out turns it back off, and a subsequent photo call resets scope to off.
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "0")
    assert not converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=100,
    )
    assert converted.fixed_input_shape is None
    monkeypatch.delenv("LOCALSR_COREML_COMPACT")
    assert converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=60,
    )
    assert not converted.configure_video_scope(
        height=1080,
        width=1920,
        tile_size=256,
        halo=32,
        safe_memory=False,
        float_output=False,
        expected_frames=None,
    )
    assert converted.fixed_input_shape is None


def test_compact_scoped_auto_runs_fallback_for_short_jobs_and_ane_for_sustained_video(
    fake_coreml, monkeypatch
):
    import psutil

    monkeypatch.delenv("LOCALSR_COREML_COMPACT", raising=False)
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO", raising=False)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    descriptor = tiny_descriptor("RealESRGAN Compact")
    converted = CoreMLImageDescriptor(
        descriptor, units=(NEURAL_ENGINE,), identity="compact-video", scoped_compact_auto=True
    )
    converted.model.fallback_device = torch.device("mps")
    # Keep unit test fast on CPU while exercising the real InferenceEngine routing hook.
    monkeypatch.setattr(converted.model, "_run_fallback", lambda x: descriptor(x))

    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["compact"] = (converted, torch.device("cpu"), torch.float32)
    engine._active_path = "compact"
    engine._sync_legacy_fields()
    info = SimpleNamespace(
        architecture="RealESRGAN Compact",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
    )

    # Short job (10 frames) must stay on PyTorch fallback with zero Core ML loads.
    engine.process_frame(
        image(24, 24),
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_a: None,
        safe_memory=False,
        whole_frame=True,
        expected_video_frames=10,
    )
    assert fake_coreml.loads == []
    assert converted.checked_tile_runner() is None

    # When scope matches a sustained 1080p video, InferenceEngine activates the ANE runner.
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_MIN_PIXELS", 24 * 24)
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_TILE_SIZE", 16)
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_HALO", 4)
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_SCALE", 2)
    engine.process_frame(
        image(24, 24),
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_a: None,
        safe_memory=False,
        whole_frame=True,
        expected_video_frames=60,
    )
    assert fake_coreml.loads == [NEURAL_ENGINE]
    assert converted.checked_tile_runner() is not None
    assert converted.checked_tile_runner().unit == NEURAL_ENGINE

    # Turning the switch off routes the next frame back to PyTorch fallback.
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "0")
    engine.process_frame(
        image(24, 24),
        info,
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_a: None,
        safe_memory=False,
        whole_frame=True,
        expected_video_frames=60,
    )
    assert converted.checked_tile_runner() is None


def test_load_model_wires_compact_scoped_auto_and_honors_opt_out(tmp_path, monkeypatch):
    import psutil

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    monkeypatch.delenv("LOCALSR_COREML_COMPACT", raising=False)
    monkeypatch.delenv("LOCALSR_DISABLE_COREML", raising=False)
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO", raising=False)
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _d: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda _d, _s: 0.75)

    weight_path = tmp_path / "compact.safetensors"
    weight_path.write_bytes(b"compact")
    calls = []

    class RecordingAdapter:
        def load(self, path, device, precision, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(eval=lambda: None), None

    info = SimpleNamespace(
        architecture="RealESRGAN Compact",
        scale=4,
        half_supported=True,
        shared_tile_statistics=False,
        safe_memory=False,
    )

    engine = InferenceEngine(RecordingAdapter())
    engine.neural_engine_enabled = True
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {"coreml_units": (NEURAL_ENGINE,), "scoped_compact_auto": True}

    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "0")
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {}

    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "1")
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {"coreml_units": (NEURAL_ENGINE, CORE_ML_GPU)}


def test_compact_switch_precedence_and_scoped_verdict_expiry(tmp_path, monkeypatch):
    import json
    from datetime import UTC, datetime, timedelta

    import psutil

    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )
    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV, raising=False)
    monkeypatch.delenv(coreml_runtime.FORCE_ENV, raising=False)
    monkeypatch.delenv("LOCALSR_COREML_COMPACT", raising=False)
    monkeypatch.delenv("LOCALSR_COREML_FP16_IO", raising=False)
    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.setattr(coreml_runtime, "_chip_name", lambda: "Apple M1 Pro")
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3),
    )
    monkeypatch.setattr(
        "localsr.core.inference._resolve_torch_device", lambda _d: torch.device("mps")
    )
    monkeypatch.setattr("localsr.core.inference._apply_gpu_memory_limit", lambda _d, _s: 0.75)

    weight_path = tmp_path / "compact.safetensors"
    weight_path.write_bytes(b"compact")
    calls = []

    class RecordingAdapter:
        def load(self, path, device, precision, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(eval=lambda: None), None

    info = SimpleNamespace(
        architecture="RealESRGAN Compact",
        scale=4,
        half_supported=True,
        shared_tile_statistics=False,
        safe_memory=False,
    )
    engine = InferenceEngine(RecordingAdapter())
    engine.neural_engine_enabled = True

    # 1. LOCALSR_DISABLE_COREML wins over LOCALSR_FORCE_COREML and LOCALSR_COREML_COMPACT=1/auto.
    monkeypatch.setenv(coreml_runtime.DISABLE_ENV, "1")
    monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "1")
    assert coreml_runtime._coreml_forced() is False
    assert coreml_runtime.coreml_units_for("RealESRGAN Compact") == ()
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {}

    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "auto")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {}

    # 2. Explicit LOCALSR_COREML_COMPACT=0 wins over auto and LOCALSR_FORCE_COREML=1.
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV)
    monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "0")
    assert coreml_runtime.coreml_units_for("RealESRGAN Compact") == ()
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {}

    # 3. Explicit LOCALSR_COREML_COMPACT=1 takes unconditional Core ML even with FORCE;
    # auto + LOCALSR_FORCE_COREML=1 still wires scoped auto (not unconditional Core ML).
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "1")
    assert coreml_runtime._coreml_forced() is True
    assert coreml_runtime.coreml_units_for("RealESRGAN Compact") == (NEURAL_ENGINE, CORE_ML_GPU)
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is False
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {"coreml_units": (NEURAL_ENGINE, CORE_ML_GPU)}

    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "auto")
    assert coreml_runtime.compact_sustained_auto_load_eligible("RealESRGAN Compact", 4) is True
    engine.load_model(str(weight_path), "mps", "auto", info, safe_memory=False)
    assert calls[-1] == {"coreml_units": (NEURAL_ENGINE,), "scoped_compact_auto": True}

    # 4. Scoped Compact uses 374's verdict keys (GATE_VERSION=2, torch_tag, forced) and 374b expiry.
    monkeypatch.delenv(coreml_runtime.FORCE_ENV)
    current_time = [datetime(2026, 12, 21, 12, 0, 0, tzinfo=UTC)]
    monkeypatch.setattr(coreml_runtime, "_now", lambda: current_time[0])
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_MIN_PIXELS", 24 * 24)
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_TILE_SIZE", 16)
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_HALO", 8)
    monkeypatch.setattr(coreml_runtime, "COMPACT_AUTO_SCALE", 2)

    original = tiny_descriptor("RealESRGAN Compact")
    prog = coreml_runtime._Program(tmp_path, "RealESRGAN Compact", "compact-scoped", (32, 32))
    prog.compiled.mkdir(parents=True, exist_ok=True)
    (prog.compiled / "coremldata.bin").write_bytes(b"ok")

    loads: list[str] = []
    monkeypatch.setattr(
        coreml_runtime,
        "_load_compiled",
        lambda _path, unit: (loads.append(unit), FakeRunner(unit, "match", original))[1],
    )
    timings = iter([45.0, 25.0])  # ANE initially slower than PyTorch
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=3, warm=False: next(timings)),
    )

    def make_scoped():
        desc = CoreMLImageDescriptor(
            original,
            units=(NEURAL_ENGINE,),
            identity="compact-scoped",
            fallback_fast_dtype=torch.float16,
            scoped_compact_auto=True,
        )
        desc.model.fallback_device = torch.device("mps")
        monkeypatch.setattr(desc.model, "_run_fallback", lambda x: original(x))
        monkeypatch.setattr(desc.model, "_run_fast_fallback", lambda x: original(x))
        monkeypatch.setattr(
            desc.model,
            "_time_torch_path",
            lambda padded: coreml_runtime._CoreMLImage._time(lambda: original(padded)),
        )
        return desc

    scoped = make_scoped()
    scope_kwargs = dict(
        height=24,
        width=24,
        tile_size=16,
        halo=8,
        safe_memory=False,
        float_output=False,
        expected_frames=60,
    )
    assert scoped.configure_video_scope(**scope_kwargs) is True
    scoped.prepare_tiles(16, 8)
    scoped(image(20, 20)[None])
    assert scoped.model.active_unit is None
    assert loads == [NEURAL_ENGINE]

    verdicts = json.loads(prog.verdicts_path.read_text(encoding="utf-8"))
    non_forced_keys = [k for k in verdicts if "|float16" in k and not k.endswith("|forced")]
    assert len(non_forced_keys) == 1
    assert verdicts[non_forced_keys[0]]["gate_version"] == coreml_runtime.GATE_VERSION
    assert verdicts[non_forced_keys[0]]["reason"] == coreml_runtime.SPEED_REJECTION_REASON

    # Still within 7 days: skipped without re-probing and increments use count.
    loads.clear()
    current_time[0] += timedelta(days=2)
    assert scoped.configure_video_scope(**scope_kwargs) is True
    scoped.prepare_tiles(16, 8)
    scoped(image(20, 20)[None])
    assert loads == []
    verdicts = json.loads(prog.verdicts_path.read_text(encoding="utf-8"))
    assert verdicts[non_forced_keys[0]]["uses"] == 1

    # LOCALSR_FORCE_COREML=1 bypasses the speed rejection under its own |forced key,
    # while explicit LOCALSR_COREML_COMPACT=0 or LOCALSR_DISABLE_COREML=1 still shuts it off.
    monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "0")
    assert scoped.configure_video_scope(**scope_kwargs) is False
    monkeypatch.setenv("LOCALSR_COREML_COMPACT", "auto")
    monkeypatch.setenv(coreml_runtime.DISABLE_ENV, "1")
    assert scoped.configure_video_scope(**scope_kwargs) is False
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV)

    assert scoped.configure_video_scope(**scope_kwargs) is True
    scoped.prepare_tiles(16, 8)
    scoped(image(20, 20)[None])
    assert scoped.model.active_unit == NEURAL_ENGINE
    assert loads == [NEURAL_ENGINE]
    verdicts = json.loads(prog.verdicts_path.read_text(encoding="utf-8"))
    forced_keys = [k for k in verdicts if k.endswith("|float16|forced")]
    assert len(forced_keys) == 1
    assert verdicts[forced_keys[0]]["accepted"] is True

    # Past 7 days (non-forced): speed rejection expires and fresh scoped descriptor re-probes once.
    monkeypatch.delenv(coreml_runtime.FORCE_ENV)
    loads.clear()
    current_time[0] += timedelta(days=6)
    timings = iter([14.0, 25.0])  # ANE now faster
    fresh = make_scoped()
    assert fresh.configure_video_scope(**scope_kwargs) is True
    fresh.prepare_tiles(16, 8)
    fresh(image(20, 20)[None])
    assert fresh.model.active_unit == NEURAL_ENGINE
    assert loads == [NEURAL_ENGINE]


def test_large_whole_frame_gate_times_optimized_production_precision_pytorch_tiled(
    tmp_path, monkeypatch
):
    from spandrel.architectures.SPAN import SPAN

    from localsr.core import fast_cnn, restore_kernels

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.delenv(fast_cnn.DISABLE_ENV, raising=False)
    monkeypatch.delenv(fast_cnn.DISABLE_ARCHS_ENV, raising=False)
    monkeypatch.delenv(restore_kernels.DISABLE_ACCEL_ENV, raising=False)
    monkeypatch.delenv(coreml_runtime.FORCE_ENV, raising=False)
    monkeypatch.setattr(coreml_runtime, "MAXIMUM_PIXELS", 32 * 32)
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="test")
    )

    torch.manual_seed(0)
    span_net = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    with torch.no_grad():
        for parameter in span_net.parameters():
            parameter.mul_(0.2)
    use_mps = torch.backends.mps.is_available()
    span_desc = spandrel.ModelLoader().load_from_state_dict(span_net.state_dict()).eval()
    if use_mps:
        span_desc.model.to(torch.device("mps"))

    prog = coreml_runtime._Program(tmp_path, "SPAN", "span-wf-opt", (48, 64))
    prog.compiled.mkdir(parents=True, exist_ok=True)
    (prog.compiled / "coremldata.bin").write_bytes(b"ok")

    def fake_load(_path, unit):
        def ref(x):
            with torch.no_grad():
                dev = next(span_desc.model.parameters()).device
                return span_desc.model(x.to(dev)).to("cpu", torch.float32)

        return FakeRunner(unit, "match", ref)

    monkeypatch.setattr(coreml_runtime, "_load_compiled", fake_load)

    converted = CoreMLImageDescriptor(
        span_desc,
        units=(NEURAL_ENGINE,),
        identity="span-wf-opt",
        fallback_fast_dtype=torch.float16,
    )
    assert hasattr(converted.model.fallback, "_lsr_orig_forward")
    assert any(hasattr(m, "_fused_from") for m in converted.model.fallback.modules())

    recorded_calls: list[tuple[tuple[int, int], torch.dtype, bool, bool]] = []
    real_call = converted.model.fallback_call

    def spy_call(model, tensor):
        recorded_calls.append(
            (
                tuple(int(d) for d in tensor.shape[-2:]),
                tensor.dtype,
                hasattr(model, "_lsr_orig_forward"),
                any(hasattr(m, "_fused_from") for m in model.modules()),
            )
        )
        return real_call(model, tensor)

    monkeypatch.setattr(converted.model, "fallback_call", spy_call)

    time_repeats: list[int] = []
    timings = iter([50.0, 10.0])  # Core ML slower than optimized PyTorch

    def run_and_time(function, synchronize=None, repeats=3, warm=False):
        time_repeats.append(repeats)
        function()
        return next(timings)

    monkeypatch.setattr(coreml_runtime._CoreMLImage, "_time", staticmethod(run_and_time))

    converted.prepare_tiles(16, 4, frame=(40, 56))  # aligned shape (48, 64) > 32*32
    sample = image(40, 56)[None]
    output = converted(sample)
    assert output.shape == (1, 3, 80, 112)
    assert converted.model.active_unit is None
    assert converted.normal_path_gave_up((48, 64))

    # Every PyTorch call (gate accuracy ref, gate speed probe, and large fallback) was tiled
    # and ran on an optimized SPAN model.
    assert recorded_calls
    assert all(h * w <= 32 * 32 for (h, w), _, _, _ in recorded_calls), recorded_calls
    assert all(opt and fused for _, _, opt, fused in recorded_calls), recorded_calls
    assert any(dtype == torch.float32 for _, dtype, _, _ in recorded_calls)
    if use_mps:
        assert any(dtype == torch.float16 for _, dtype, _, _ in recorded_calls), (
            f"expected tiled production FP16 PyTorch timing/fallback, saw {recorded_calls}"
        )
    assert time_repeats == [3, 1]

    verdicts = json.loads(prog.verdicts_path.read_text(encoding="utf-8"))
    default_keys = [k for k in verdicts if "|float16" in k and not k.endswith("|forced")]
    assert len(default_keys) == 1
    assert verdicts[default_keys[0]]["gate_version"] == coreml_runtime.GATE_VERSION
    assert verdicts[default_keys[0]]["accepted"] is False
    assert verdicts[default_keys[0]]["reason"] == coreml_runtime.SPEED_REJECTION_REASON

    # LOCALSR_FORCE_COREML=1 bypasses the speed rejection under its own |forced key.
    monkeypatch.setenv(coreml_runtime.FORCE_ENV, "1")
    forced = CoreMLImageDescriptor(
        span_desc,
        units=(NEURAL_ENGINE,),
        identity="span-wf-opt",
        fallback_fast_dtype=torch.float16,
    )
    forced.prepare_tiles(16, 4, frame=(40, 56))
    forced_out = forced(sample)
    assert forced_out.shape == (1, 3, 80, 112)
    assert forced.model.active_unit == NEURAL_ENGINE
    verdicts = json.loads(prog.verdicts_path.read_text(encoding="utf-8"))
    forced_keys = [k for k in verdicts if k.endswith("|float16|forced")]
    assert len(forced_keys) == 1
    assert verdicts[forced_keys[0]]["accepted"] is True
    assert verdicts[default_keys[0]]["accepted"] is False


# The first compile of a model on a Mac (lane 395) ---------------------------------------


@pytest.fixture
def slow_first_compile(fake_coreml, monkeypatch):
    """A program that is not compiled yet and whose conversion runs until the test ends it,
    like the 9-10 s Real-ESRGAN conversion on an M1 Pro. A finished conversion leaves the
    compiled program on disk for every later job."""
    compiled: set = set()
    release = threading.Event()
    sources: list = []
    events: list = []

    class Compiled:
        def __init__(self, key):
            self.key = key

        def __truediv__(self, _name):
            return SimpleNamespace(exists=lambda: self.key in compiled)

    def ensure_compiled(self, source, input_channels):
        sources.append(source)
        events.append("conversion")
        assert release.wait(3), "the test did not end the conversion"
        FakeProgram.conversions += 1
        compiled.add(self.key)

    monkeypatch.setattr(FakeProgram, "ensure_compiled", ensure_compiled)
    original_program = coreml_runtime._Program

    def program(*args):
        value = original_program(*args)
        value.compiled = Compiled(value.key)
        return value

    monkeypatch.setattr(coreml_runtime, "_Program", program)
    yield SimpleNamespace(compiled=compiled, release=release, sources=sources, events=events)
    release.set()
    wait_for_idle_slot()


def _engine_with(descriptor, path="first.pth"):
    from localsr.core import inference

    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models[path] = (descriptor, torch.device("cpu"), torch.float32)
    engine._active_path = path
    engine._sync_legacy_fields()
    engine._torch_route = not isinstance(descriptor, CoreMLImageDescriptor)
    engine.load_model = lambda *_a, **_k: (torch.device("cpu"), torch.float32)
    engine._quantises = inference._quantises_like_cpu
    return engine


def _photo(engine, height=40, width=40, events=None):
    info = SimpleNamespace(
        architecture="SPAN",
        scale=2,
        out_channels=3,
        size_requirements_mult=1,
        size_requirements_min=0,
        half_supported=True,
    )
    writer = engine.process_image(
        {"tensor": image(height, width)},
        info,
        "first.pth",
        "cpu",
        "fp32",
        tile_size=16,
        halo=4,
        cancel_event=threading.Event(),
        progress_callback=lambda *_: events.append("tile") if events is not None else None,
        safe_memory=False,
    )
    try:
        return np.array(writer.mmap, copy=True)
    finally:
        writer.cleanup()


BACKGROUND_NOTE = (
    "Running on the standard path: the faster one is being prepared in the background "
    "for the next photos."
)


def test_a_photo_does_not_wait_for_the_first_compile_and_the_next_photo_uses_core_ml(
    fake_coreml, slow_first_compile
):
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="first"
    )
    notes = []
    converted.set_note_callback(notes.append)
    engine = _engine_with(converted)
    started = time.monotonic()
    output = _photo(engine, events=slow_first_compile.events)
    assert time.monotonic() - started < 1.0, "the photo waited for the compile"
    # The conversion starts once the photo's tiles are done: beside them it would slow them.
    assert slow_first_compile.events[-1] == "conversion"
    assert slow_first_compile.events.count("conversion") == 1
    assert set(slow_first_compile.events[:-1]) == {"tile"}
    # The photo ran on the standard path: the same pixels as a plain PyTorch job.
    plain = _photo(_engine_with(fake_coreml.original))
    np.testing.assert_array_equal(output, plain)
    assert fake_coreml.loads == [] and converted.model.active_unit is None
    assert notes == [BACKGROUND_NOTE]
    assert converted.fixed_input_shape is None
    # The conversion got its own CPU copy: the photo's model stayed on its device, untouched.
    (source,) = slow_first_compile.sources
    assert source is not converted.model.fallback
    # The compile finishes in the background, and its program is loaded once there so the
    # system's compile cache holds it before the next photo.
    slow_first_compile.release.set()
    wait_for_idle_slot()
    assert FakeProgram.conversions == 1
    assert fake_coreml.loads == [NEURAL_ENGINE]
    # The next photo runs on the Neural Engine (its check runs on its first tile).
    _photo(engine)
    assert converted.model.active_unit == NEURAL_ENGINE
    assert FakeProgram.stores[("first", (32, 32))][NEURAL_ENGINE]["accepted"]
    assert FakeProgram.conversions == 1 and notes == [BACKGROUND_NOTE]


@pytest.mark.parametrize("width, height", [(1152, 864), (864, 1152), (4000, 3000), (1000, 750)])
def test_every_tile_of_a_real_photo_size_fits_the_one_core_ml_window(width, height):
    """Photos that are not tile multiples keep the Core ML program: each partial edge tile
    gets a full-size window of real pixels (tile 256, halo 16: the 288 x 288 program), so no
    tile is padded past the image or larger than the program, which would send it to PyTorch."""
    img = torch.zeros(3, height, width)
    shape = (288, 288)
    tiles = list(generate_tiles(width, height, 256, 16, 4))
    assert any(t.core_w < 256 or t.core_h < 256 for t in tiles)
    for tile in tiles:
        window, core_top, core_left = _fixed_window(img, tile, shape)
        assert tuple(window.shape[-2:]) == shape
        assert 0 <= core_top <= shape[0] - tile.core_h
        assert 0 <= core_left <= shape[1] - tile.core_w


@pytest.mark.parametrize("safe_memory", [True, False])
def test_a_photo_with_partial_edge_tiles_runs_every_tile_on_core_ml(
    fake_coreml, monkeypatch, safe_memory
):
    """A non-multiple photo of a later job uses only the accepted Core ML runner: no tile,
    edge tiles included, loads or runs the PyTorch fallback, and the result matches PyTorch."""
    fallback_calls = []
    for name in ("_run_fallback", "_run_fast_fallback", "_unpark_fallback"):
        real = getattr(coreml_runtime._CoreMLImage, name)

        def spy(self, *args, _real=real, _name=name):
            fallback_calls.append(_name)
            return _real(self, *args)

        monkeypatch.setattr(coreml_runtime._CoreMLImage, name, spy)

    def photo(engine):
        info = SimpleNamespace(
            architecture="SPAN",
            scale=2,
            out_channels=3,
            size_requirements_mult=1,
            size_requirements_min=0,
            half_supported=True,
        )
        writer = engine.process_image(
            {"tensor": image(37, 43)},
            info,
            "first.pth",
            "cpu",
            "fp32",
            tile_size=16,
            halo=4,
            cancel_event=threading.Event(),
            progress_callback=lambda *_: None,
            safe_memory=safe_memory,
        )
        try:
            return np.array(writer.mmap, copy=True)
        finally:
            writer.cleanup()

    # An earlier job checked the program against PyTorch and stored the verdict.
    first = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="edge")
    photo(_engine_with(first))
    assert FakeProgram.stores[("edge", (32, 32))][NEURAL_ENGINE]["accepted"]
    fallback_calls.clear()

    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="edge")
    output = photo(_engine_with(converted))
    tiles = list(generate_tiles(43, 37, 16, 4, 2))
    assert len(tiles) == 9 and any(t.core_w < 16 or t.core_h < 16 for t in tiles)
    assert fake_coreml.runners[-1].calls == len(tiles)
    assert fallback_calls == []
    assert converted.model.active_unit == NEURAL_ENGINE
    expected = photo(_engine_with(fake_coreml.original))
    np.testing.assert_allclose(output, expected, atol=1)


def test_a_photo_during_the_background_compile_does_not_start_a_second_one(
    fake_coreml, slow_first_compile
):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="b")
    notes = []
    converted.set_note_callback(notes.append)
    engine = _engine_with(converted)
    _photo(engine)
    started = time.monotonic()
    _photo(engine)
    assert time.monotonic() - started < 1.0
    assert len(slow_first_compile.sources) == 1
    assert notes == [BACKGROUND_NOTE, BACKGROUND_NOTE]
    slow_first_compile.release.set()
    wait_for_idle_slot()
    assert FakeProgram.conversions == 1


def test_a_failed_background_conversion_is_stored_like_a_job_s_own(
    fake_coreml, slow_first_compile, monkeypatch
):
    def fail(self, source, input_channels):
        raise RuntimeError("unsupported op")

    monkeypatch.setattr(FakeProgram, "ensure_compiled", fail)
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="bad"
    )
    engine = _engine_with(converted)
    _photo(engine)
    wait_for_idle_slot()
    verdicts = FakeProgram.stores[("bad", (32, 32))]
    assert not verdicts[NEURAL_ENGINE]["accepted"] and not verdicts[CORE_ML_GPU]["accepted"]
    assert "unsupported op" in verdicts[NEURAL_ENGINE]["reason"]
    # Later photos do not try again and say nothing about a background compile.
    notes = []
    converted.set_note_callback(notes.append)
    _photo(engine)
    assert notes == [] and fake_coreml.loads == []


def test_photo_batch_lanes_do_not_wait_for_the_first_compile(fake_coreml, slow_first_compile):
    """Without a program the batch hands its photos to the normal path, which does not wait
    for it either and starts the conversion after its first photo."""
    converted = CoreMLImageDescriptor(
        fake_coreml.original, units=(NEURAL_ENGINE, CORE_ML_GPU), identity="lanes"
    )
    sample = image(32, 32)[None]
    started = time.monotonic()
    assert converted.batch_lanes(sample, (32, 32), gpu=True) == []
    assert time.monotonic() - started < 1.0
    assert slow_first_compile.sources == [] and fake_coreml.loads == []


def test_a_video_still_waits_for_its_compile(fake_coreml, slow_first_compile):
    """Only a photo goes ahead without the program: a video job compiles first, as before."""
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="v")
    threading.Timer(0.3, slow_first_compile.release.set).start()
    run(converted)
    assert converted.model.active_unit == NEURAL_ENGINE
    assert len(slow_first_compile.sources) == 1


def test_another_model_is_read_only_after_the_background_compile(
    fake_coreml, slow_first_compile, monkeypatch
):
    """The background compile and another model's inference never share a 16 GB Mac."""
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="m")
    _photo(_engine_with(converted))
    read = []

    class Adapter:
        cancel_event = None

        def load(self, path, device, precision, **_kwargs):
            read.append(preparation.busy_slot("coreml"))
            return fake_coreml.original, None

    engine = InferenceEngine(model_adapter=Adapter())
    info = SimpleNamespace(architecture="DAT", scale=2, half_supported=False)
    threading.Timer(0.3, slow_first_compile.release.set).start()
    engine.load_model("other.pth", "cpu", "fp32", info, safe_memory=False)
    assert read == [False]


def test_a_prepare_waits_for_the_background_conversion_and_its_stop_leaves_it_running(
    fake_coreml, slow_first_compile
):
    """A prepare (worker/prepare.py) waits for the conversion; the photo that stops it neither
    waits nor starts a second one, and the conversion's program serves the next photo."""
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="pp")
    stop = threading.Event()
    converted.set_cancel_event(stop)
    converted.prepare_tiles(16, 4)
    threading.Timer(0.2, stop.set).start()
    with pytest.raises(InterruptedError):
        converted.load_program()
    assert len(slow_first_compile.sources) == 1
    converted.set_cancel_event(None)
    notes = []
    converted.set_note_callback(notes.append)
    engine = _engine_with(converted)
    started = time.monotonic()
    _photo(engine)
    assert time.monotonic() - started < 1.0
    assert notes == [BACKGROUND_NOTE] and len(slow_first_compile.sources) == 1
    slow_first_compile.release.set()
    wait_for_idle_slot()
    assert fake_coreml.loads == [NEURAL_ENGINE]
    _photo(engine)
    assert converted.model.active_unit == NEURAL_ENGINE


def test_a_background_conversion_that_overruns_the_budget_is_stored_and_lifted_when_done(
    fake_coreml, slow_first_compile, monkeypatch
):
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="o")
    engine = _engine_with(converted)
    _photo(engine)
    monkeypatch.setattr(coreml_runtime, "PREPARE_BUDGET_SECONDS", 0.2)
    time.sleep(0.3)
    notes = []
    converted.set_note_callback(notes.append)
    _photo(engine)
    assert FakeProgram.stores[("o", (32, 32))][NEURAL_ENGINE]["timed_out"]
    assert notes == [
        "Running on the standard path: the faster one was not ready in time for this model earlier."
    ]
    slow_first_compile.release.set()
    wait_for_idle_slot()
    assert NEURAL_ENGINE not in FakeProgram.stores[("o", (32, 32))]
    _photo(engine)
    assert converted.model.active_unit == NEURAL_ENGINE


def test_a_compiled_program_is_keyed_by_checkpoint_toolchain_shape_and_its_verdicts_by_unit(
    tmp_path, monkeypatch
):
    """A program on disk belongs to one checkpoint digest, coremltools minor version, recipe and
    shape; a verdict to one compute unit, chip and macOS version. Anything else starts over."""
    fake_ct = SimpleNamespace(__version__="9.0")
    monkeypatch.setitem(__import__("sys").modules, "coremltools", fake_ct)
    base = coreml_runtime._Program(tmp_path, "ESRGAN", "a" * 64, (288, 288))
    assert (
        base.directory.name == f"ESRGAN-{'a' * 16}-288x288-r{coreml_runtime.RECIPE_VERSION}-ct9.0"
    )
    other_checkpoint = coreml_runtime._Program(tmp_path, "ESRGAN", "b" * 64, (288, 288))
    other_shape = coreml_runtime._Program(tmp_path, "ESRGAN", "a" * 64, (544, 544))
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="9.1")
    )
    other_toolchain = coreml_runtime._Program(tmp_path, "ESRGAN", "a" * 64, (288, 288))
    directories = {p.directory for p in (base, other_checkpoint, other_shape, other_toolchain)}
    assert len(directories) == 4
    base.store_verdict(NEURAL_ENGINE, {"accepted": True, "reason": "matched"})
    assert base.verdict(NEURAL_ENGINE)["accepted"]
    assert base.verdict(CORE_ML_GPU) is None
    base.macos = "99.0"
    assert base.verdict(NEURAL_ENGINE) is None, "a macOS update checks the program again"


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
def test_real_corrupt_program_or_left_over_staging_falls_back_to_pytorch(tmp_path, monkeypatch):
    """A compile killed halfway leaves only a staging folder, which is never loaded; a program
    damaged on disk fails its load, and the photo runs on PyTorch with PyTorch's pixels."""
    from spandrel.architectures.SPAN import SPAN

    monkeypatch.setenv(coreml_runtime.CACHE_ENV, str(tmp_path))
    monkeypatch.setattr(
        coreml_runtime._CoreMLImage,
        "_time",
        staticmethod(lambda function, synchronize=None, repeats=2, warm=False: 1.0),
    )
    torch.manual_seed(0)
    network = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.mul_(0.3)
    original = spandrel.ModelLoader().load_from_state_dict(network.state_dict()).eval()
    sample = image(24, 24)[None]
    # A killed compile: a staging folder with a partial program and nothing else.
    staging = tmp_path / ".staging-killed"
    (staging / "model.mlmodelc").mkdir(parents=True)
    (staging / "model.mlmodelc" / "coremldata.bin").write_bytes(b"partial")
    converted = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE,), identity="corrupt")
    converted.prepare_tiles(16, 4)
    output = converted(sample)
    assert converted.model.active_unit == NEURAL_ENGINE
    (program,) = tmp_path.glob("SPAN-*")
    # Damage the program the next job would load.
    for path in (program / "model.mlmodelc").rglob("*"):
        if path.is_file():
            path.write_bytes(b"\0" * 16)
    later = CoreMLImageDescriptor(original, units=(NEURAL_ENGINE,), identity="corrupt")
    later.prepare_tiles(16, 4)
    fallback = later(sample)
    assert later.model.active_unit is None
    with torch.no_grad():
        expected = original(sample)
    torch.testing.assert_close(fallback, expected)
    assert output.shape == fallback.shape
    verdicts = json.loads((program / "verdicts.json").read_text())
    (key,) = [key for key in verdicts if key.startswith(NEURAL_ENGINE)]
    assert verdicts[key]["accepted"] is False


# The background conversion in its own process ------------------------------------


# The converter only runs where Core ML does (coreml_available: macOS on Apple silicon, and
# the engine reaches compile_in_child only for an "mps" job). Linux runs these tests too, for
# the child-process handling; the stub child and the checks use POSIX priorities and signals,
# which Windows does not have.
posix_converter = pytest.mark.skipif(
    os.name == "nt", reason="the Core ML converter child runs only on macOS; the stub needs POSIX"
)


def _stub_converter(monkeypatch, tmp_path, action):
    """Replace the converter child with a small script: it records its pid and priority, then
    runs ``action`` (Python source with ``staging`` bound)."""
    import sys
    import textwrap

    record = tmp_path / "child.json"
    script = tmp_path / "converter.py"
    script.write_text(
        textwrap.dedent(
            f"""
            import json, os, sys, time
            from pathlib import Path
            traced, staging = Path(sys.argv[1]), Path(sys.argv[2])
            end = time.monotonic() + 2
            while os.getpriority(os.PRIO_PROCESS, 0) == 0 and time.monotonic() < end:
                time.sleep(0.01)
            # Written aside and renamed, so a reader never sees the file before its content.
            Path({str(record) + ".part"!r}).write_text(json.dumps({{
                "pid": os.getpid(),
                "nice": os.getpriority(os.PRIO_PROCESS, 0),
                "traced": traced.stat().st_size,
                "arguments": sys.argv[3:],
            }}))
            os.replace({str(record) + ".part"!r}, {str(record)!r})
            """
        )
        + textwrap.dedent(action)
    )
    monkeypatch.setattr(
        coreml_runtime,
        "_converter_command",
        lambda arguments: [sys.executable, str(script), *arguments],
    )
    return record


def _fake_toolchain(monkeypatch):
    monkeypatch.setitem(
        __import__("sys").modules, "coremltools", SimpleNamespace(__version__="9.0")
    )


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@posix_converter
def test_a_background_conversion_runs_in_its_own_low_priority_process(tmp_path, monkeypatch):
    """coremltools holds the GIL while it converts, so in a thread it slowed the next photo's
    tiles 4x. In a child process it cannot; the child runs at nice 10 and its program lands at
    the same cache path as an in-process conversion."""
    _fake_toolchain(monkeypatch)
    record = _stub_converter(
        monkeypatch,
        tmp_path,
        """
        (staging / "model.mlmodelc").mkdir()
        (staging / "model.mlmodelc" / "coremldata.bin").write_bytes(b"program")
        """,
    )
    program = coreml_runtime._Program(tmp_path / "cache", "SPAN", "abc", (16, 16))
    program.compile_in_child(tiny_descriptor().model.eval(), 3)
    child = json.loads(record.read_text())
    assert child["pid"] != os.getpid()
    assert child["nice"] >= 10
    assert child["traced"] > 0
    assert child["arguments"] == ["16", "16", "3"]
    assert (program.compiled / "coremldata.bin").read_bytes() == b"program"
    # Only the program is kept: no traced graph, log or staging folder.
    assert sorted(path.name for path in program.directory.iterdir()) == ["model.mlmodelc"]
    assert [path.name for path in program.directory.parent.iterdir()] == [program.directory.name]


@posix_converter
def test_a_conversion_that_never_returns_is_stopped_and_frees_the_helper(tmp_path, monkeypatch):
    _fake_toolchain(monkeypatch)
    record = _stub_converter(monkeypatch, tmp_path, "time.sleep(600)\n")
    monkeypatch.setattr(coreml_runtime, "BACKGROUND_CONVERSION_SECONDS", 1.0)
    program = coreml_runtime._Program(tmp_path / "cache", "SPAN", "abc", (16, 16))
    started = time.monotonic()
    with pytest.raises(TimeoutError) as raised:
        program.compile_in_child(tiny_descriptor().model.eval(), 3)
    assert time.monotonic() - started < 10
    assert raised.value.seconds == 1.0
    assert not _alive(json.loads(record.read_text())["pid"])
    assert not (program.compiled / "coremldata.bin").exists()
    assert list(program.directory.parent.iterdir()) == []


@posix_converter
def test_a_failed_child_conversion_reports_the_converter_s_error(tmp_path, monkeypatch):
    _fake_toolchain(monkeypatch)
    _stub_converter(
        monkeypatch,
        tmp_path,
        f"""
        print("Traceback: lots of detail", file=sys.stderr)
        print({coreml_runtime.CONVERT_ERROR_PREFIX!r} + "unsupported op", file=sys.stderr)
        sys.exit(1)
        """,
    )
    program = coreml_runtime._Program(tmp_path / "cache", "SPAN", "abc", (16, 16))
    with pytest.raises(RuntimeError, match="^unsupported op$"):
        program.compile_in_child(tiny_descriptor().model.eval(), 3)
    assert list(program.directory.parent.iterdir()) == []


@posix_converter
def test_a_killed_converter_is_a_resource_failure_and_stores_nothing(tmp_path, monkeypatch):
    _fake_toolchain(monkeypatch)
    _stub_converter(monkeypatch, tmp_path, "os.kill(os.getpid(), 9)\n")
    program = coreml_runtime._Program(tmp_path / "cache", "SPAN", "abc", (16, 16))
    with pytest.raises(Exception) as raised:
        program.compile_in_child(tiny_descriptor().model.eval(), 3)
    assert coreml_runtime._is_resource_failure(raised.value)


@posix_converter
def test_engine_shutdown_stops_a_background_conversion(tmp_path, monkeypatch):
    from localsr.core import child_processes

    _fake_toolchain(monkeypatch)
    record = _stub_converter(monkeypatch, tmp_path, "time.sleep(600)\n")
    program = coreml_runtime._Program(tmp_path / "cache", "SPAN", "abc", (16, 16))
    errors = []

    def convert():
        try:
            program.compile_in_child(tiny_descriptor().model.eval(), 3)
        except Exception as error:  # noqa: BLE001 - recorded for the test
            errors.append(error)

    helper = threading.Thread(target=convert)
    helper.start()
    try:
        deadline = time.monotonic() + 10
        while not record.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        pid = json.loads(record.read_text())["pid"]
    finally:
        child_processes.stop_all()  # what the engine runs on exit and on SIGTERM
        helper.join(10)
    assert not helper.is_alive() and not _alive(pid)
    assert len(errors) == 1 and coreml_runtime._is_resource_failure(errors[0])


def test_a_background_conversion_that_overran_is_stored_as_a_timeout(
    fake_coreml, slow_first_compile, monkeypatch
):
    """A conversion stopped at its limit does not hold the helper: the next photo runs on
    PyTorch at once and says why, without trying again."""

    def overran(self, source, input_channels):
        raise coreml_runtime._ConversionOverran(600.0)

    monkeypatch.setattr(FakeProgram, "ensure_compiled", overran)
    converted = CoreMLImageDescriptor(fake_coreml.original, units=(NEURAL_ENGINE,), identity="ov")
    engine = _engine_with(converted)
    _photo(engine)
    wait_for_idle_slot()
    assert not preparation.busy_slot("coreml")
    assert FakeProgram.stores[("ov", (32, 32))][NEURAL_ENGINE]["timed_out"]
    notes = []
    converted.set_note_callback(notes.append)
    started = time.monotonic()
    _photo(engine)
    assert time.monotonic() - started < 1.0
    assert notes == [
        "Running on the standard path: the faster one was not ready in time for this model earlier."
    ]
    assert fake_coreml.loads == [] and FakeProgram.conversions == 0


@pytest.mark.skipif(not coreml_available(), reason="needs Core ML on Apple silicon")
def test_real_conversion_in_its_own_process_matches_the_in_process_program(tmp_path):
    from spandrel.architectures.SPAN import SPAN

    torch.manual_seed(0)
    network = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=8, upscale=2).eval()
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.mul_(0.3)
    inside = coreml_runtime._Program(tmp_path / "inside", "SPAN", "real", (16, 16))
    inside.ensure_compiled(network, 3)
    child = coreml_runtime._Program(tmp_path / "child", "SPAN", "real", (16, 16))
    child.compile_in_child(network, 3)
    sample = {"image": image(16, 16)[None].numpy()}
    outputs = [
        np.asarray(
            coreml_runtime._load_compiled(program.compiled, CORE_ML_GPU).predict(sample)["restored"]
        )
        for program in (inside, child)
    ]
    np.testing.assert_array_equal(outputs[0], outputs[1])
    assert sorted(path.name for path in child.directory.iterdir()) == ["model.mlmodelc"]
