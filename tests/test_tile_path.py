"""The tile loop's memory guard in safe-memory mode."""

import gc
import itertools
import threading
import time
import types
import weakref

import numpy as np
import pytest
import torch
from torch import nn
from torch.overrides import TorchFunctionMode

from localsr.core import inference
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo


class _Upscale(nn.Module):
    def __init__(self, scale):
        super().__init__()
        self.scale = scale

    def forward(self, x):
        return torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")


class _Adapter:
    def __init__(self, scale=2, half=False):
        self.model_info = NormalizedModelInfo(
            architecture="Dummy",
            scale=scale,
            in_channels=3,
            out_channels=3,
            tiling_supported=True,
            half_supported=half,
            size_requirements_min=1,
            size_requirements_mult=1,
            filename="dummy.pth",
            warnings=[],
        )

    def load(self, path, device, precision):
        return _Upscale(self.model_info.scale).to(device).to(precision), None

    def release(self):
        pass


class _Memory:
    """Stands in for the allocator and system readings and counts what the guard does."""

    def __init__(self, monkeypatch):
        self.in_use = 0
        self.cap = 1000
        self.system_low = False
        self.now = 0.0
        self.step = 0.0
        self.clears: list[int] = []
        self.tile = 0
        monkeypatch.setattr(
            inference, "_device_memory_in_use", lambda device: self.in_use, raising=False
        )
        monkeypatch.setattr(
            inference, "_device_memory_cap", lambda device, fraction: self.cap, raising=False
        )
        monkeypatch.setattr(inference, "_system_memory_low", lambda: self.system_low, raising=False)
        monkeypatch.setattr(inference, "_monotonic", self.clock, raising=False)
        monkeypatch.setattr(
            inference, "_clear_device_cache", lambda device: self.clears.append(self.tile)
        )

    def clock(self):
        return self.now

    def on_tile(self, tile):
        """Marks where the loop is (for the clears it records) and lets the tile's time pass."""
        self.tile = tile
        self.now += self.step


def _image(engine, adapter, tmp_path, size, tile, *, safe_memory=True, on_tile=None):
    progress = on_tile or (lambda *_: None)
    writer = engine.process_image(
        {"tensor": torch.rand((3, size, size))},
        adapter.model_info,
        "dummy",
        "cpu",
        "fp32",
        tile,
        2,
        threading.Event(),
        progress,
        safe_memory=safe_memory,
        temporary_directory=str(tmp_path),
    )
    writer.cleanup()


def test_safe_memory_keeps_the_cache_while_memory_is_low(monkeypatch, tmp_path):
    memory = _Memory(monkeypatch)
    adapter = _Adapter()
    engine = InferenceEngine(adapter)
    _image(engine, adapter, tmp_path, 64, 16)  # 16 tiles
    assert memory.clears == []


def test_safe_memory_clears_when_the_allocator_runs_high(monkeypatch, tmp_path):
    memory = _Memory(monkeypatch)
    adapter = _Adapter()
    engine = InferenceEngine(adapter)

    def on_tile(done, total, size):
        memory.on_tile(done)
        memory.in_use = 900 if done in (5, 11) else 100

    _image(engine, adapter, tmp_path, 64, 16, on_tile=on_tile)
    assert memory.clears == [5, 11]


def test_safe_memory_clears_at_most_once_a_second_while_the_system_runs_low(monkeypatch, tmp_path):
    # Other programs can keep the system low for the whole job; a clear (50-190 ms with its
    # collection) after every tile would then make safe memory as slow as before.
    memory = _Memory(monkeypatch)
    memory.system_low = True
    memory.step = 0.25
    adapter = _Adapter()
    engine = InferenceEngine(adapter)

    def on_tile(done, total, size):
        memory.on_tile(done)

    _image(engine, adapter, tmp_path, 64, 16, on_tile=on_tile)
    assert memory.clears == [5, 9, 13]


def test_safe_memory_still_clears_every_so_many_tiles(monkeypatch, tmp_path):
    memory = _Memory(monkeypatch)
    memory.step = 1.0
    adapter = _Adapter()
    engine = InferenceEngine(adapter)

    def on_tile(done, total, size):
        memory.on_tile(done)

    _image(engine, adapter, tmp_path, 128, 16, on_tile=on_tile)  # 64 tiles
    every = inference.SAFE_CLEAR_EVERY_TILES
    assert memory.clears == list(range(every, 65, every))


def test_the_floor_waits_for_its_interval_on_fast_tiles(monkeypatch, tmp_path):
    memory = _Memory(monkeypatch)
    memory.step = 0.001
    adapter = _Adapter()
    engine = InferenceEngine(adapter)

    def on_tile(done, total, size):
        memory.on_tile(done)

    _image(engine, adapter, tmp_path, 128, 16, on_tile=on_tile)  # 64 tiles in 64 ms
    assert memory.clears == []


def test_the_floor_counts_tiles_across_video_frames(monkeypatch):
    memory = _Memory(monkeypatch)
    memory.step = 1.0
    adapter = _Adapter()
    engine = InferenceEngine(adapter)
    engine.load_model("dummy", "cpu", "fp32", adapter.model_info, safe_memory=True)
    frames = 3
    for frame in range(frames):

        def on_tile(done, total, size, frame=frame):
            memory.on_tile(frame * total + done)

        engine.process_frame(
            torch.rand((3, 64, 64)), adapter.model_info, 16, 2, threading.Event(), on_tile
        )
    every = inference.SAFE_CLEAR_EVERY_TILES
    assert memory.clears == list(range(every, frames * 16 + 1, every))


def test_normal_mode_never_clears_between_tiles(monkeypatch, tmp_path):
    memory = _Memory(monkeypatch)
    memory.system_low = True
    memory.in_use = 5000
    adapter = _Adapter()
    engine = InferenceEngine(adapter)
    _image(engine, adapter, tmp_path, 64, 16, safe_memory=False)
    assert memory.clears == []


@pytest.mark.parametrize("safe_memory", [False, True])
def test_an_out_of_memory_tile_still_clears_before_the_smaller_retry(
    monkeypatch, tmp_path, safe_memory
):
    memory = _Memory(monkeypatch)
    adapter = _Adapter()
    engine = InferenceEngine(adapter)
    calls = {"n": 0}
    real = engine._run_tile_once

    def flaky(tile, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 3:
            raise RuntimeError("MPS backend out of memory")
        return real(tile, *args, **kwargs)

    monkeypatch.setattr(engine, "_run_tile_once", flaky)
    writer = engine.process_image(
        {"tensor": torch.rand((3, 256, 256))},
        adapter.model_info,
        "dummy",
        "cpu",
        "fp32",
        128,
        2,
        threading.Event(),
        lambda *_: None,
        safe_memory=safe_memory,
        temporary_directory=str(tmp_path),
    )
    try:
        assert writer.get_array().shape == (3, 512, 512)
        assert np.asarray(writer.get_array()).any()
    finally:
        writer.cleanup()
    assert len(memory.clears) == 1


# The tile's output path: cut on the device, rounded where the model ran.

_GPU = (
    "mps" if torch.backends.mps.is_available() else ("cuda" if torch.cuda.is_available() else None)
)
needs_gpu = pytest.mark.skipif(_GPU is None, reason="needs an Apple GPU or a CUDA/ROCm GPU")


def _released_8bit(values: torch.Tensor) -> np.ndarray:
    """The 0.7 tile rounding: float32 on the CPU, clamped, times 255, rounded, to bytes."""
    values = values.to(torch.float32).cpu()
    return (torch.clamp(values, 0, 1) * 255.0).round().byte().numpy()


def _released_tail(
    out, tile, scale, core_top, core_left, pad_w, pad_h, *, float_output=False, bit_depth=8
):
    """The 0.7 code after the model call, kept here as the reference."""
    if not torch.isfinite(out).all():
        raise ValueError("Model produced NaN or Infinity. Precision might be unsupported.")
    out_cpu = out.squeeze(0).to(torch.float32).cpu()
    if pad_w > 0 or pad_h > 0:
        out_cpu = out_cpu[
            :, : out_cpu.shape[1] - (pad_h * scale), : out_cpu.shape[2] - (pad_w * scale)
        ]
    core = out_cpu[
        :,
        core_top * scale : (core_top + tile.core_h) * scale,
        core_left * scale : (core_left + tile.core_w) * scale,
    ]
    if float_output:
        return core.clamp(0, 1).numpy()
    if bit_depth == 16:
        return core.clamp(0, 1).mul_(65535.0).round_().to(torch.int32).numpy().astype(np.uint16)
    return (torch.clamp(core, 0, 1) * 255.0).round().byte().numpy()


def test_the_8bit_rounding_is_the_released_formula_for_every_half_value():
    half, single = inference._quantise_probe()
    for values in (
        half,
        single,
        torch.rand(100_000, generator=torch.Generator().manual_seed(1)) * 1.2 - 0.1,
    ):
        assert np.array_equal(inference._quantise_8bit(values).numpy(), _released_8bit(values))


@needs_gpu
def test_the_gpu_rounds_every_value_like_the_cpu(monkeypatch):
    device = torch.device(_GPU)
    inference._DEVICE_QUANTISES.pop(str(device), None)
    assert inference._quantises_like_cpu(device)
    values = torch.rand(2_000_000, generator=torch.Generator().manual_seed(2)) * 1.2 - 0.1
    for dtype in (torch.float32, torch.float16):
        on_device = inference._quantise_8bit(values.to(dtype).to(device)).cpu().numpy()
        assert np.array_equal(on_device, _released_8bit(values.to(dtype)))

    if device.type == "mps":
        # Tile cores are strided views. The Metal path must keep round-to-even at each
        # decision boundary without materializing an intermediate float32 tile.
        real_to = torch.Tensor.to
        staging = []

        def observe_to(tensor, *args, **kwargs):
            if (
                tensor.device.type == "mps"
                and tensor.ndim == 3
                and args == (torch.float32,)
                and kwargs.get("copy")
            ):
                staging.append(tensor.shape)
            return real_to(tensor, *args, **kwargs)

        monkeypatch.setattr(torch.Tensor, "to", observe_to)
        for probe in inference._quantise_probe():
            padded = torch.zeros((1, 1, probe.numel() + 2), dtype=probe.dtype, device=device)
            padded[0, 0, 1:-1] = probe.to(device)
            core = padded[:, :, 1:-1]
            staging.clear()
            monkeypatch.delenv("LOCALSR_DISABLE_MPS_QUANTISE", raising=False)
            result = inference._quantise_8bit(core).cpu().numpy()
            assert np.array_equal(result.ravel(), _released_8bit(probe))
            assert not staging

            monkeypatch.setenv("LOCALSR_DISABLE_MPS_QUANTISE", "1")
            fallback = inference._quantise_8bit(core).cpu().numpy()
            assert np.array_equal(fallback, result)
            assert staging == [core.shape]


def test_a_device_that_rounds_one_value_differently_keeps_cpu_rounding(monkeypatch):
    real = inference._quantise_8bit
    calls = {"n": 0}

    def off_by_one_on_the_device(values):
        calls["n"] += 1
        result = real(values)
        if calls["n"] % 2 == 1:  # the device side of each comparison
            result = result.clone()
            result[7] += 1
        return result

    monkeypatch.setattr(inference, "_quantise_8bit", off_by_one_on_the_device)
    monkeypatch.setattr(inference, "_DEVICE_QUANTISES", {})
    assert not inference._quantises_like_cpu(torch.device("cpu"))


def test_a_device_that_cannot_run_the_check_keeps_cpu_rounding(monkeypatch):
    monkeypatch.setattr(inference, "_DEVICE_QUANTISES", {})
    assert not inference._quantises_like_cpu(torch.device("meta"))


class _Conv(nn.Module):
    """A small real network: two 3x3 convolutions and a pixel shuffle, fixed weights."""

    def __init__(self, scale):
        super().__init__()
        generator = torch.Generator().manual_seed(3)
        self.body = nn.Conv2d(3, 12, 3, padding=1)
        self.head = nn.Conv2d(12, 3 * scale * scale, 3, padding=1)
        with torch.no_grad():
            for parameter in self.parameters():
                parameter.copy_(torch.randn(parameter.shape, generator=generator) * 0.3)
        self.shuffle = nn.PixelShuffle(scale)

    def forward(self, x):
        return self.shuffle(self.head(torch.relu(self.body(x)))) * 0.6 + 0.2


def _tiles_against_the_released_tail(device, precision, monkeypatch, *, mult=1, **options):
    adapter = _Adapter(scale=2, half=True)
    adapter.model_info.size_requirements_mult = mult
    model = _Conv(2)
    monkeypatch.setattr(adapter, "load", lambda path, d, p: (model.to(d).to(p), None))
    engine = InferenceEngine(adapter)
    dev, dtype = engine.load_model("conv", device, precision, adapter.model_info)
    assert dtype == (torch.float16 if precision == "fp16" and device != "cpu" else torch.float32)
    image = torch.rand((3, 37, 53), generator=torch.Generator().manual_seed(4))
    captured = []
    real_infer = engine._infer_tile

    def capture(tile_input, tile, model_info, d, p, model, core_top, core_left, **kwargs):
        result = real_infer(
            tile_input, tile, model_info, d, p, model, core_top, core_left, **kwargs
        )
        th, tw = tile_input.shape[1:]
        target_h, target_w = -(-th // mult) * mult, -(-tw // mult) * mult
        padded = torch.nn.functional.pad(
            tile_input, (0, target_w - tw, 0, target_h - th), mode="replicate"
        )
        with torch.no_grad():
            out = model(padded.unsqueeze(0).to(d).to(p))
        expected = _released_tail(
            out, tile, model_info.scale, core_top, core_left, target_w - tw, target_h - th, **kwargs
        )
        captured.append((result, expected))
        return result

    monkeypatch.setattr(engine, "_infer_tile", capture)
    for tile in inference.generate_tiles(53, 37, 16, 4, 2):
        engine.run_tile(tile, image, adapter.model_info, dev, dtype, 4, model, **options)
    assert len(captured) == 12
    for result, expected in captured:
        assert result.dtype == expected.dtype and result.shape == expected.shape
        assert np.array_equal(result, expected)


@pytest.mark.parametrize(
    "options", [{}, {"bit_depth": 16}, {"float_output": True}], ids=["8bit", "16bit", "float"]
)
@pytest.mark.parametrize("mult", [1, 8])
def test_cpu_tiles_match_the_released_output_path(monkeypatch, options, mult):
    _tiles_against_the_released_tail("cpu", "fp32", monkeypatch, mult=mult, **options)


@needs_gpu
@pytest.mark.parametrize(
    "options", [{}, {"bit_depth": 16}, {"float_output": True}], ids=["8bit", "16bit", "float"]
)
@pytest.mark.parametrize("precision", ["fp16", "fp32"])
def test_gpu_tiles_match_the_released_output_path(monkeypatch, options, precision):
    _tiles_against_the_released_tail(_GPU, precision, monkeypatch, mult=8, **options)


@pytest.mark.parametrize("device", ["cpu", *([_GPU] if _GPU else [])])
def test_a_non_finite_value_in_the_halo_still_fails_the_tile(device, tmp_path):
    class HaloNaN(nn.Module):
        def forward(self, x):
            out = torch.nn.functional.interpolate(x, scale_factor=2, mode="nearest").clone()
            out[..., 0, 0] = float("nan")  # the top-left corner is halo for every inner tile
            return out

    adapter = _Adapter()
    adapter.load = lambda path, d, p: (HaloNaN(), None)
    engine = InferenceEngine(adapter)
    with pytest.raises(ValueError, match="NaN or Infinity"):
        engine.process_image(
            {"tensor": torch.rand((3, 40, 40))},
            adapter.model_info,
            "nan",
            device,
            "fp32",
            16,
            4,
            threading.Event(),
            lambda *_: None,
            temporary_directory=str(tmp_path),
        )


class _HostReads(TorchFunctionMode):
    """The order in which a tile reads values back to the host: copies and truth tests."""

    def __init__(self):
        super().__init__()
        self.reads = []

    def __torch_function__(self, func, types, args=(), kwargs=None):
        name = getattr(func, "__name__", "")
        if name in {"__bool__", "item", "tolist"}:
            self.reads.append("value")
        elif name == "cpu" or (name == "to" and "cpu" in map(str, args[1:])):
            self.reads.append("pixels")
        return func(*args, **(kwargs or {}))


@pytest.mark.parametrize("architecture", ["SPAN", "NAFNet"])
@pytest.mark.parametrize("device", ["cpu", *([_GPU] if _GPU else [])])
def test_raw_output_checks_wait_for_the_pixels_instead_of_stopping_the_network(
    architecture, device
):
    from dataclasses import replace

    scale = 2 if architecture == "SPAN" else 1

    class Steady(nn.Module):
        def forward(self, x):
            if scale == 1:
                return x * 0.9 + 0.05
            return torch.nn.functional.interpolate(x, scale_factor=scale, mode="nearest")

    class Clipping:
        def __init__(self, model):
            self.model = model

        def __call__(self, value):
            return self.model(value).clamp(0, 1)

    info = replace(_Adapter(scale=scale).model_info, architecture=architecture)
    tile = next(inference.generate_tiles(48, 40, 256, 8, scale))
    image = torch.rand((3, 40, 48), generator=torch.Generator().manual_seed(6))
    model = Clipping(Steady())
    engine = InferenceEngine(None)
    with _HostReads() as log:
        out = engine.run_tile(tile, image, info, torch.device(device), torch.float32, 8, model)
    assert out.shape == (3, 40 * scale, 48 * scale)
    assert "pixels" in log.reads
    assert "value" not in log.reads[: log.reads.index("pixels")], log.reads


def _released_span_verdict(core):
    return bool(not torch.isfinite(core).all() or core.amin() < -4 or core.amax() > 5)


def _released_nafnet_verdict(core, source):
    added_chroma = (core.amax(dim=1) - core.amin(dim=1)) - (source.amax(dim=1) - source.amin(dim=1))
    return bool(
        not torch.isfinite(core).all()
        or core.amin() < -0.25
        or core.amax() > 1.25
        or (core - source).abs().amax() > 0.5
        or added_chroma.amax() > 0.35
        or inference._introduced_periodic_signal(core, source) > 4 / 255
    )


def _verdict_cases():
    generator = torch.Generator().manual_seed(7)
    source = torch.rand((1, 3, 40, 52), generator=generator) * 0.6 + 0.2
    checker = source.clone()
    checker[..., ::2, ::2] += 0.04
    checker[..., 1::2, 1::2] += 0.04
    checker[..., ::2, 1::2] -= 0.04
    checker[..., 1::2, ::2] -= 0.04
    colour = source.clone()
    colour[:, 0] = 0.98
    colour[:, 1:] = 0.02
    cases = [source * 0.9 + 0.05, checker, colour, source + 0.6, source * 0 + 30]
    for value, place in itertools.product(
        (float("nan"), float("inf"), -float("inf"), 6.0, -5.0, 1.3, -0.3, 4.9, -3.9),
        ((0, 0, 0, 0), (0, 2, 39, 51), (0, 1, 17, 23)),
    ):
        case = source.clone()
        case[place] = value
        cases.append(case)
    return source, cases


@pytest.mark.parametrize("dtype", [torch.float32, torch.float16])
@pytest.mark.parametrize("device", ["cpu", *([_GPU] if _GPU else [])])
def test_one_pass_verdicts_match_the_released_checks(device, dtype):
    source, cases = _verdict_cases()
    source = source.to(device, dtype)
    for case in cases:
        case = case.to(device, dtype)
        assert bool(inference._span_unstable(case)) == _released_span_verdict(case)
        assert bool(inference._nafnet_unstable(case, source)) == _released_nafnet_verdict(
            case, source
        )


@pytest.mark.parametrize("dtype", [torch.float32, torch.float16])
@pytest.mark.parametrize("device", ["cpu", *([_GPU] if _GPU else [])])
def test_the_one_pass_finite_check_matches_isfinite_all(device, dtype):
    base = torch.rand((1, 3, 70, 75), generator=torch.Generator().manual_seed(8))
    views = (lambda t: t, lambda t: t[..., 3:61, 5:70])  # whole outputs and cropped views
    positions = [*range(0, 130), *range(3 * 70 * 75 - 70, 3 * 70 * 75)]
    for value, position, view in itertools.product(
        (float("nan"), float("inf"), -float("inf"), 65504.0, -65504.0, 0.5),
        positions[::3],
        views,
    ):
        case = base.clone().view(-1)
        case[position] = value
        case = view(case.view(1, 3, 70, 75).to(device, dtype))
        assert bool(inference._all_finite(case)) == bool(torch.isfinite(case).all())


# One photo on the Neural Engine: two runners of the same program, one tile ahead.


class _Network(nn.Module):
    """A fixed-shape network: nearest x2 with a ramp, NaN or extreme values on chosen tiles."""

    def __init__(self, broken=None):
        super().__init__()
        self.broken = broken or {}
        self.sizes = set()

    def forward(self, x):
        self.sizes.add(tuple(x.shape[-2:]))
        out = torch.nn.functional.interpolate(x.float(), scale_factor=2, mode="nearest")
        out = out * 0.8 + 0.1 * torch.linspace(0, 1, out.shape[-1])
        key = round(float(x[0, 0, 0, 0]) * 1e6)
        if key in self.broken:
            out = out.clone()
            out[0, 0, 40, 40] = self.broken[key]  # inside the core
        return out.to(torch.float16)


class _Runner:
    def __init__(self, network, log, name, fail_on=()):
        self.network, self.log, self.name, self.fail_on = network, log, name, set(fail_on)
        self.unit = "CPU_AND_NE"
        self.calls = 0

    def predict(self, inputs):
        with self.log["lock"]:
            self.log["in_flight"] += 1
            self.log["peak"] = max(self.log["peak"], self.log["in_flight"])
        try:
            time.sleep(0.02)
            self.calls += 1
            if self.calls in self.fail_on:
                raise RuntimeError("Core ML prediction failed")
            with torch.no_grad():
                return {"restored": self.network(torch.from_numpy(inputs["image"])).numpy()}
        finally:
            with self.log["lock"]:
                self.log["in_flight"] -= 1


class _FixedShapeModel:
    """Stands in for CoreMLImageDescriptor: a fixed input shape and Neural Engine lanes."""

    def __init__(self, network, side, *, lanes=True, fail_on=()):
        self.model = network
        self.side = side
        self.log = {"lock": threading.Lock(), "in_flight": 0, "peak": 0, "lane_calls": 0}
        self.runners = [
            _Runner(network, self.log, "a", fail_on),
            _Runner(network, self.log, "b"),
        ]
        self.lanes = lanes
        self.lane_requests = []
        self.forgotten = []
        # Set to make the normal path give up on Core ML at its first call, as after a
        # resource failure: it then runs PyTorch for the rest of the run.
        self.gives_up = False
        self.gave_up = False

    @property
    def fixed_input_shape(self):
        return (self.side, self.side)

    @property
    def input_device(self):
        return torch.device("cpu")

    def batch_lanes(self, sample, shape, *, gpu):
        self.lane_requests.append((tuple(sample.shape), shape, gpu))
        return list(self.runners) if self.lanes else []

    def forget_batch_unit(self, unit):
        self.forgotten.append(unit)

    def normal_path_gave_up(self, shape):
        return self.gave_up

    def __call__(self, image):
        self.gave_up = self.gave_up or self.gives_up
        return self.model(image).clamp(0, 1)


def _fixed_shape_photo(
    tmp_path, model, *, architecture="PULSE", bit_depth=8, cancel=None, safe=False
):
    from dataclasses import replace

    adapter = _Adapter()
    adapter.model_info = replace(adapter.model_info, architecture=architecture)
    adapter.load = lambda path, d, p: (model, None)
    engine = InferenceEngine(adapter)
    image = torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(9))
    events = []

    def on_tile(kind, tile, pixels, index, total, *_):
        events.append((kind, index))
        if cancel is not None and kind == "completed" and index == 3:
            cancel.set()

    writer = engine.process_image(
        {"tensor": image},
        adapter.model_info,
        "fixed",
        "cpu",
        "fp32",
        48,
        8,
        cancel or threading.Event(),
        lambda *_: None,
        safe_memory=safe,
        tile_callback=on_tile,
        temporary_directory=str(tmp_path),
        output_bit_depth=bit_depth,
    )
    pixels = np.array(writer.get_array())
    writer.cleanup()
    return pixels, events


@pytest.mark.parametrize("bit_depth", [8, 16])
def test_one_photo_keeps_two_tiles_in_flight_on_the_neural_engine(tmp_path, bit_depth):
    serial_model = _FixedShapeModel(_Network(), 64, lanes=False)
    serial, serial_events = _fixed_shape_photo(tmp_path, serial_model, bit_depth=bit_depth)
    model = _FixedShapeModel(_Network(), 64)
    pixels, events = _fixed_shape_photo(tmp_path, model, bit_depth=bit_depth)
    assert np.array_equal(pixels, serial)
    assert events == serial_events  # every tile started and completed in order
    assert model.log["peak"] == 2
    assert all(runner.calls > 3 for runner in model.runners)
    assert model.lane_requests == [((1, 3, 64, 64), (64, 64), False)]


def _window_key(index):
    image = torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(9))
    tile = list(inference.generate_tiles(170, 150, 48, 8, 2))[index]
    window = inference._fixed_window(image, tile, (64, 64))[0]
    return round(float(window[0, 0, 0]) * 1e6)


def test_a_tile_with_a_non_finite_value_fails_as_on_one_runner(tmp_path):
    broken = {_window_key(6): float("nan")}
    for lanes in (False, True):
        model = _FixedShapeModel(_Network(broken), 64, lanes=lanes)
        with pytest.raises(ValueError, match="NaN or Infinity"):
            _fixed_shape_photo(tmp_path, model)


def test_span_extremes_from_a_lane_go_through_the_normal_recovery(tmp_path):
    broken = {_window_key(5): 30.0}
    serial_model = _FixedShapeModel(_Network(broken), 64, lanes=False)
    serial, _ = _fixed_shape_photo(tmp_path, serial_model, architecture="SPAN")
    model = _FixedShapeModel(_Network(broken), 64)
    pixels, _ = _fixed_shape_photo(tmp_path, model, architecture="SPAN")
    assert np.array_equal(pixels, serial)
    assert model.log["peak"] == 2
    assert model.model.sizes - {(64, 64)}  # the tile was recovered with more context


def test_a_failed_lane_hands_the_photo_back_to_one_runner(tmp_path):
    serial, _ = _fixed_shape_photo(tmp_path, _FixedShapeModel(_Network(), 64, lanes=False))
    model = _FixedShapeModel(_Network(), 64, fail_on={2})
    pixels, events = _fixed_shape_photo(tmp_path, model)
    assert np.array_equal(pixels, serial)
    assert model.forgotten == ["CPU_AND_NE"]
    assert model.runners[0].calls == 2  # nothing new was started after the failure
    assert [index for kind, index in events if kind == "completed"] == list(range(1, 17))


def test_a_stop_waits_for_the_tile_in_flight_and_leaves_no_thread(tmp_path):
    model = _FixedShapeModel(_Network(), 64)
    with pytest.raises(InterruptedError):
        _fixed_shape_photo(tmp_path, model, cancel=threading.Event())
    assert sum(runner.calls for runner in model.runners) <= 5
    assert model.log["in_flight"] == 0


# On a GPU: the next tile is queued before this tile's pixels are read back.


class _Logged(nn.Module):
    def __init__(self, log, broken=None, scale=2):
        super().__init__()
        self.log, self.broken, self.scale = log, broken or {}, scale
        self.inner = _Conv(scale)

    def forward(self, x):
        self.log.append("forward")
        out = self.inner(x)
        key = round(float(x[0, 0, 0, 0].detach().cpu()) * 1e6) if self.broken else None
        if key in self.broken:
            out = out.clone()
            out[0, 0, 20, 20] = self.broken[key]
        return out


class _ReadOrder(TorchFunctionMode):
    """Logs every point where the host waits for the GPU: a blocking copy back, a truth
    test of a device value, or an event wait."""

    def __init__(self, log):
        super().__init__()
        self.log = log

    def __torch_function__(self, func, types, args=(), kwargs=None):
        kwargs = kwargs or {}
        name = getattr(func, "__name__", "")
        on_device = (
            bool(args) and isinstance(args[0], torch.Tensor) and args[0].device.type != "cpu"
        )
        if on_device and (
            name in {"cpu", "__bool__", "item", "tolist"}
            or (name == "to" and "cpu" in map(str, args[1:]) and not kwargs.get("non_blocking"))
        ):
            self.log.append("wait")
        return func(*args, **kwargs)


@pytest.fixture
def logged_event_waits(monkeypatch):
    log = []
    events = [torch.mps.Event] if _GPU == "mps" else [torch.cuda.Event] if _GPU else []
    for event in events:
        real = event.synchronize

        def synchronize(self, real=real):
            log.append("wait")
            return real(self)

        monkeypatch.setattr(event, "synchronize", synchronize)
    return log


def _gpu_photo(
    tmp_path, *, safe, bit_depth=8, architecture="Dummy", broken=None, cancel=None, log=None
):
    from dataclasses import replace

    log = [] if log is None else log
    adapter = _Adapter()
    adapter.model_info = replace(adapter.model_info, architecture=architecture)
    network = _Logged(log, broken)
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False  # the PyTorch route, also for SPAN
    image = torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(10))
    events = []

    def on_tile(kind, tile, pixels, index, total, *_):
        events.append((kind, index))
        if cancel is not None and kind == "completed" and index == 3:
            cancel.set()

    with _ReadOrder(log):
        writer = engine.process_image(
            {"tensor": image},
            adapter.model_info,
            "gpu",
            _GPU,
            "fp32",
            48,
            8,
            cancel or threading.Event(),
            lambda *_: None,
            safe_memory=safe,
            tile_callback=on_tile,
            temporary_directory=str(tmp_path),
            output_bit_depth=bit_depth,
        )
    pixels = np.array(writer.get_array())
    writer.cleanup()
    return pixels, events, log, network


@needs_gpu
@pytest.mark.parametrize("bit_depth", [8, 16])
def test_gpu_tiles_queue_the_next_tile_before_reading_this_one(
    tmp_path, bit_depth, logged_event_waits
):
    serial, serial_events, serial_log, _ = _gpu_photo(tmp_path, safe=True, bit_depth=bit_depth)
    # One at a time: the host waits for the first tile before the second one starts.
    assert serial_log.index("wait") < serial_log.index("forward", 1)
    logged_event_waits.clear()
    pixels, events, log, _ = _gpu_photo(
        tmp_path, safe=False, bit_depth=bit_depth, log=logged_event_waits
    )
    assert np.array_equal(pixels, serial)
    assert events == serial_events
    assert log[: log.index("wait")].count("forward") == 2, log[:8]


def _gpu_window_key(index):
    image = torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(10))
    tile = list(inference.generate_tiles(170, 150, 48, 8, 2))[index]
    return round(float(image[0, tile.halo_y, tile.halo_x]) * 1e6)


@needs_gpu
def test_a_gpu_tile_with_a_non_finite_value_fails_as_one_at_a_time(tmp_path):
    broken = {_gpu_window_key(6): float("nan")}
    for safe in (True, False):
        with pytest.raises(ValueError, match="NaN or Infinity"):
            _gpu_photo(tmp_path, safe=safe, broken=broken)


@needs_gpu
def test_span_extremes_on_the_gpu_queue_go_through_the_normal_recovery(tmp_path):
    broken = {_gpu_window_key(5): 30.0, _gpu_window_key(9): float("inf")}
    serial, *_ = _gpu_photo(tmp_path, safe=True, architecture="SPAN", broken=broken)
    pixels, _, log, network = _gpu_photo(tmp_path, safe=False, architecture="SPAN", broken=broken)
    assert np.array_equal(pixels, serial)
    assert log.count("forward") > 16  # the two tiles ran again, then with more context


@needs_gpu
def test_a_stop_lets_the_queued_gpu_copies_land(tmp_path, monkeypatch):
    serial, *_ = _gpu_photo(tmp_path, safe=True)
    closes = []
    real_close = inference._GpuAhead.close

    def close(self):
        queued = {index: entry[0] for index, entry in self.pending.items()}
        real_close(self)
        closes.append((queued, dict(self.pending), dict(self.sources)))

    monkeypatch.setattr(inference._GpuAhead, "close", close)
    with pytest.raises(InterruptedError):
        _gpu_photo(tmp_path, safe=False, cancel=threading.Event())
    (queued, pending, sources), *_ = closes
    tiles = list(inference.generate_tiles(170, 150, 48, 8, 2))
    assert list(queued) == [3]  # stopped before tile 3, which tile 2 had queued
    for index, pixels in queued.items():
        tile = tiles[index]
        region = serial[
            :, tile.out_y : tile.out_y + tile.out_h, tile.out_x : tile.out_x + tile.out_w
        ]
        assert np.array_equal(pixels.numpy(), region)  # the copy landed before the close
    assert pending == {} and sources == {}


@needs_gpu
@pytest.mark.parametrize("float_output", [False, True])
def test_video_frames_on_the_gpu_queue_match_one_tile_at_a_time(float_output):
    adapter = _Adapter(half=True)
    network = _Conv(2)
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    engine.load_model("conv", _GPU, "fp16", adapter.model_info)
    assert engine._loaded_precision == torch.float16
    frame = torch.rand((3, 90, 130), generator=torch.Generator().manual_seed(11))
    results = [
        engine.process_frame(
            frame,
            adapter.model_info,
            32,
            6,
            threading.Event(),
            lambda *_: None,
            safe_memory=safe,
            float_output=float_output,
        )
        for safe in (True, False)
    ]
    assert results[0].dtype == (np.float32 if float_output else np.uint8)
    assert np.array_equal(results[0], results[1])


# SPAN fuses its three-branch convolutions once, not on every tile.


def _small_span(seed=12):
    from spandrel.architectures.SPAN.__arch.span import SPAN

    torch.manual_seed(seed)
    network = SPAN(num_in_ch=3, num_out_ch=3, upscale=2, feature_channels=16).eval()
    with torch.no_grad():
        for parameter in network.parameters():
            parameter.mul_(0.2)
    return network


def _span_photo(tmp_path, network, device="cpu", precision="fp32"):
    from dataclasses import replace

    adapter = _Adapter(half=True)
    adapter.model_info = replace(adapter.model_info, architecture="SPAN")
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    image = torch.rand((3, 70, 90), generator=torch.Generator().manual_seed(13))
    writer = engine.process_image(
        {"tensor": image},
        adapter.model_info,
        "span",
        device,
        precision,
        32,
        6,
        threading.Event(),
        lambda *_: None,
        temporary_directory=str(tmp_path),
    )
    pixels = np.array(writer.get_array())
    writer.cleanup()
    return pixels, engine._loaded_precision


def test_span_fuses_its_convolutions_once_at_load(tmp_path, monkeypatch):
    from spandrel.architectures.SPAN.__arch.span import Conv3XC

    calls = []
    real = Conv3XC.update_params
    monkeypatch.setattr(Conv3XC, "update_params", lambda self: calls.append(1) or real(self))
    network = _small_span()
    modules = sum(isinstance(m, Conv3XC) for m in network.modules())
    calls.clear()
    _span_photo(tmp_path, network)  # 3 x 3 tiles
    assert len(calls) == modules


@pytest.mark.parametrize(
    ("device", "precision"),
    [("cpu", "fp32"), *([(_GPU, "fp32"), (_GPU, "fp16")] if _GPU else [])],
)
def test_fused_span_gives_the_bytes_of_fusing_on_every_tile(
    tmp_path, monkeypatch, device, precision
):
    import copy

    network = _small_span()
    reference_network = copy.deepcopy(network)
    fused, dtype = _span_photo(tmp_path, network, device, precision)
    assert dtype == (torch.float16 if precision == "fp16" else torch.float32)
    monkeypatch.setattr(inference, "_fuse_span_once", lambda model: None)
    reference, _ = _span_photo(tmp_path, reference_network, device, precision)
    assert np.array_equal(fused, reference)


# Video frames of a network that sees no further than the halo run in one piece on the
# Apple GPU: one launch instead of a tile grid, the same bytes.

needs_mps = pytest.mark.skipif(not torch.backends.mps.is_available(), reason="needs an Apple GPU")


@pytest.fixture
def measured_small_networks(monkeypatch):
    """The small PULSE and SPAN below count as measured, with the real models' memory."""
    monkeypatch.setitem(inference.WHOLE_FRAME_MEASURED, ("PULSE", 8, 2, 2), 1536)
    monkeypatch.setitem(inference.WHOLE_FRAME_MEASURED, ("SPAN", 16, 6, 2), 3072)


def _small_pulse(fail_above=None):
    from localsr.image_models.pulse.arch import PULSE

    torch.manual_seed(14)
    network = PULSE(dim=8, scale=2, n_blocks=2).eval()  # sees 2 + 2 * 2 = 6 pixels
    sizes = []

    def record(module, inputs):
        sizes.append(tuple(inputs[0].shape[-2:]))
        if fail_above is not None and inputs[0].shape[-1] > fail_above:
            raise RuntimeError("MPS backend out of memory (MPS allocated: 1 GB)")

    network.register_forward_pre_hook(record)
    return network, sizes


def _pulse_frames(network, halo, safe, frames=1, tile=32, cancel=None):
    from dataclasses import replace

    adapter = _Adapter()
    adapter.model_info = replace(adapter.model_info, architecture="PULSE")
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    engine.load_model("pulse", "mps", "fp16", adapter.model_info)
    frame = torch.rand((3, 90, 130), generator=torch.Generator().manual_seed(15))
    return [
        engine.process_frame(
            frame,
            adapter.model_info,
            tile,
            halo,
            threading.Event() if cancel is None else cancel(index),
            lambda *_: None,
            safe_memory=safe,
            whole_frame=True,
        )
        for index in range(frames)
    ]


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_video_frame_runs_in_one_piece_when_the_network_sees_no_further_than_the_halo():
    network, sizes = _small_pulse()
    tiled = _pulse_frames(network, 8, safe=True)[0]
    sizes.clear()
    whole = _pulse_frames(network, 8, safe=False)[0]
    # After the probe: the frame and its padded border, in one piece.
    assert sizes[-1] == (90 + 2 * 8, 130 + 2 * 8) and len(sizes) == 5 + 1
    assert np.array_equal(whole, tiled)


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_network_that_sees_past_the_halo_keeps_its_tiles():
    network, sizes = _small_pulse()
    _pulse_frames(network, 4, safe=False)
    assert len(sizes) > 1


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_whole_frame_out_of_memory_falls_back_to_the_tiles_and_stays_there():
    network, sizes = _small_pulse(fail_above=100)
    tiled = _pulse_frames(network, 8, safe=True)[0]
    sizes.clear()
    first, second = _pulse_frames(network, 8, safe=False, frames=2)
    assert sizes[5] == (106, 146)  # right after the probe
    assert sizes.count((106, 146)) == 1  # the second frame went straight to tiles
    assert np.array_equal(first, tiled)
    assert np.array_equal(second, tiled)


def test_a_fused_span_moved_to_another_precision_fuses_again():
    import copy

    network = _small_span()
    inference._fuse_span_once(network)
    reference = copy.deepcopy(network)
    for module in reference.modules():
        module.__dict__.pop("forward", None)  # spandrel's own forward: fuses at every call
    image = torch.rand((1, 3, 20, 24), generator=torch.Generator().manual_seed(16))
    with torch.inference_mode():
        network(image)
        network.double()
        reference.double()
        assert torch.equal(network(image.double()), reference(image.double()))


def _marked_span():
    """A small SPAN that sends one marked pixel to an extreme value, but only upright:
    mirrored, the mark's partner sits on the other side, which the recovery relies on."""
    network = _small_span()
    sizes = []

    def mark(module, args, output):
        channel = args[0][0, 0]
        sizes.append(tuple(channel.shape))
        for y, x in torch.nonzero(channel == 0.125).tolist():
            if x + 1 < channel.shape[1] and channel[y, x + 1] == 0.375:
                output[0, :, 2 * y, 2 * x] = 30.0
        return output

    network.register_forward_hook(mark)
    return network, sizes


def _span_frame(network, safe):
    from dataclasses import replace

    adapter = _Adapter()
    adapter.model_info = replace(adapter.model_info, architecture="SPAN")
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    engine.load_model("span", "mps", "fp32", adapter.model_info)
    frame = torch.rand((3, 90, 130), generator=torch.Generator().manual_seed(17))
    # Outside the probe's top-left 2 x 2 tiles, which therefore match.
    frame[:, 40, 100], frame[:, 40, 101] = 0.125, 0.375
    return engine.process_frame(
        frame,
        adapter.model_info,
        32,
        24,  # SPAN sees 21 pixels
        threading.Event(),
        lambda *_: None,
        safe_memory=safe,
        whole_frame=True,
    )


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_an_unstable_whole_frame_is_recovered_tile_by_tile_as_before():
    network, sizes = _marked_span()
    tiled = _span_frame(network, safe=True)
    sizes.clear()
    whole = _span_frame(network, safe=False)
    assert sizes[5] == (90 + 48, 130 + 48)  # tried whole first, after the probe
    assert len(sizes) > 2
    assert np.array_equal(whole, tiled)


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_whole_frame_the_gpu_refuses_for_another_reason_goes_to_the_tiles(monkeypatch):
    network, sizes = _small_pulse()

    def refuse_large(module, inputs):
        if inputs[0].shape[-1] > 100:
            raise RuntimeError("Invalid buffer size: 9.12 GB")

    network.register_forward_pre_hook(refuse_large)
    tiled = _pulse_frames(network, 8, safe=True)[0]
    sizes.clear()
    first, second = _pulse_frames(network, 8, safe=False, frames=2)
    assert sizes.count((106, 146)) == 1  # tried once, then tiles for this frame size
    assert np.array_equal(first, tiled)
    assert np.array_equal(second, tiled)


def test_a_stop_inside_a_neural_engine_lane_stops_the_photo_and_keeps_the_unit(tmp_path):
    model = _FixedShapeModel(_Network(), 64)
    for runner in model.runners:
        runner.predict = lambda inputs: (_ for _ in ()).throw(InterruptedError("Cancelled"))
    with pytest.raises(InterruptedError):
        _fixed_shape_photo(tmp_path, model)
    assert model.forgotten == []


@needs_gpu
def test_out_of_memory_lets_the_queued_tile_go_before_clearing(tmp_path, monkeypatch):
    order = []
    real_close = inference._GpuAhead.close

    def close(self):
        order.append("close")
        return real_close(self)

    monkeypatch.setattr(inference._GpuAhead, "close", close)
    monkeypatch.setattr(
        InferenceEngine, "_cleared_after_out_of_memory", lambda self, device: order.append("clear")
    )
    adapter = _Adapter()
    network = _Conv(2)
    calls = []

    def fail_third(module, inputs):
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("MPS backend out of memory")

    network.register_forward_pre_hook(fail_third)
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    writer = engine.process_image(
        {"tensor": torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(19))},
        adapter.model_info,
        "conv",
        _GPU,
        "fp32",
        48,
        8,
        threading.Event(),
        lambda *_: None,
        safe_memory=False,
        temporary_directory=str(tmp_path),
    )
    writer.cleanup()
    assert order[:2] == ["close", "clear"]


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_tiles_off_the_8_pixel_grid_keep_their_tiles():
    # The GPU's convolution blocks would see the pixels at other places in one piece.
    network, sizes = _small_pulse()
    _pulse_frames(network, 8, safe=False, tile=36)
    assert len(sizes) > 1


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_whole_frame_that_would_take_much_of_the_memory_cap_keeps_its_tiles(monkeypatch):
    # 106 x 146 padded pixels at 1.5 KB (PULSE), twice that in fp32 (this model has no fp16),
    # need about 48 MB: half of a 40 MB cap is too little, half of 100 MB is enough.
    monkeypatch.setattr(inference, "_device_memory_cap", lambda device, fraction: 40 * 2**20)
    network, sizes = _small_pulse()
    _pulse_frames(network, 8, safe=False)
    assert len(sizes) > 1
    monkeypatch.setattr(inference, "_device_memory_cap", lambda device, fraction: 100 * 2**20)
    sizes.clear()
    _pulse_frames(network, 8, safe=False)
    assert sizes[-1] == (106, 146) and len(sizes) == 5 + 1  # the probe, then one piece


# CUDA and ROCm: the queue marks the stream of the GPU the user chose, and it runs only behind
# a switch until it has been measured there.


class _TwoGpus:
    """Stands in for torch.cuda on a machine with two GPUs whose current device is cuda:0."""

    def __init__(self, monkeypatch):
        self.recorded = []
        gpus = self

        class Stream:
            def __init__(self, device):
                self.device = device

        class Event:
            def record(self, stream=None):
                gpus.recorded.append((stream or gpus.current_stream()).device)

            def synchronize(self):
                pass

        self.stream = Stream
        monkeypatch.setattr(torch.cuda, "Event", Event)
        monkeypatch.setattr(torch.cuda, "current_stream", self.current_stream)
        monkeypatch.setattr(torch.cuda, "synchronize", lambda device=None: None)
        monkeypatch.setattr(inference, "_DEVICE_QUANTISES", {})

    def current_stream(self, device=None):
        return self.stream(torch.device("cuda", 0) if device is None else torch.device(device))


class _HostTiles:
    """An engine whose tiles run on the host, for the queue's own bookkeeping."""

    def _tile_input(self, tile, image, model, halo):
        return image[:, :8, :8], 0, 0

    def _launch_tile(self, tile_input, *args, **kwargs):
        core = tile_input.clone()
        return types.SimpleNamespace(core=core, finite=torch.tensor(True), unstable=[])


def test_the_cuda_queue_marks_the_stream_of_the_chosen_gpu(monkeypatch):
    gpus = _TwoGpus(monkeypatch)
    monkeypatch.setenv("LOCALSR_GPU_QUEUE_CUDA", "1")
    tiles = list(inference.generate_tiles(40, 40, 16, 4, 2))
    ahead = inference._GpuAhead(
        _HostTiles(),
        tiles,
        torch.rand((3, 40, 40)),
        _Adapter().model_info,
        torch.device("cuda", 1),
        torch.float16,
        None,
        4,
        float_output=False,
        bit_depth=8,
    )
    ahead.take(0)
    ahead.close()
    assert gpus.recorded == [torch.device("cuda", 1)] * 2


def test_a_cuda_gpu_takes_one_tile_at_a_time_without_the_switch(monkeypatch):
    _TwoGpus(monkeypatch)
    monkeypatch.delenv("LOCALSR_GPU_QUEUE_CUDA", raising=False)
    engine = InferenceEngine(_Adapter())
    arguments = (
        _Conv(2),
        list(inference.generate_tiles(100, 100, 32, 4, 2)),
        torch.rand((3, 100, 100)),
        _Adapter().model_info,
        torch.device("cuda", 1),
        torch.float16,
        4,
    )
    assert engine._tiles_ahead(*arguments, safe_memory=False) is None
    monkeypatch.setenv("LOCALSR_GPU_QUEUE_CUDA", "1")
    assert isinstance(engine._tiles_ahead(*arguments, safe_memory=False), inference._GpuAhead)


class _Uploads(TorchFunctionMode):
    """Weak references to the host tensors of every queued upload to a device."""

    def __init__(self):
        super().__init__()
        self.sources = []

    def __torch_function__(self, func, types, args=(), kwargs=None):
        kwargs = kwargs or {}
        if (
            getattr(func, "__name__", "") == "to"
            and kwargs.get("non_blocking")
            and isinstance(args[0], torch.Tensor)
            and args[0].device.type == "cpu"
        ):
            self.sources.append(weakref.ref(args[0]))
        return func(*args, **kwargs)


@needs_gpu
def test_a_queued_upload_keeps_its_source_until_the_queue_lets_it_go():
    network = _Conv(2).to(_GPU)
    calls = []

    def fail_second(module, inputs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("the second tile failed")

    network.register_forward_pre_hook(fail_second)
    image = torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(20))
    ahead = inference._GpuAhead(
        InferenceEngine(_Adapter()),
        list(inference.generate_tiles(170, 150, 48, 8, 2)),
        image,
        _Adapter().model_info,
        torch.device(_GPU),
        torch.float32,
        network,
        8,
        float_output=False,
        bit_depth=8,
    )
    uploads = _Uploads()
    try:
        with uploads:
            ahead.take(0)  # queues tile 1, whose network fails after its upload was queued
    except RuntimeError:
        pass
    gc.collect()
    assert len(uploads.sources) == 2
    assert uploads.sources[1]() is not None
    ahead.close()
    gc.collect()
    assert uploads.sources[1]() is None


# Neural Engine lanes: photos only, never in safe mode, and not once the normal path has given
# up on Core ML.


def test_safe_memory_keeps_one_runner(tmp_path):
    model = _FixedShapeModel(_Network(), 64)
    serial, _ = _fixed_shape_photo(tmp_path, _FixedShapeModel(_Network(), 64, lanes=False))
    pixels, _ = _fixed_shape_photo(tmp_path, model, safe=True)
    assert np.array_equal(pixels, serial)
    assert model.lane_requests == []
    assert model.log["peak"] == 0


def test_video_frames_take_no_neural_engine_lanes():
    model = _FixedShapeModel(_Network(), 64)
    adapter = _Adapter()
    adapter.load = lambda path, d, p: (model, None)
    engine = InferenceEngine(adapter)
    engine.load_model("fixed", "cpu", "fp32", adapter.model_info)
    frame = torch.rand((3, 150, 170), generator=torch.Generator().manual_seed(9))
    for _ in range(2):
        engine.process_frame(
            frame, adapter.model_info, 48, 8, threading.Event(), lambda *_: None, safe_memory=False
        )
    assert model.lane_requests == []
    assert model.log["peak"] == 0


def test_lanes_stop_once_the_normal_path_gives_up_on_core_ml(tmp_path):
    broken = {_window_key(5): 30.0}  # lane tile 5 goes to the normal path, which gives up
    serial, _ = _fixed_shape_photo(
        tmp_path, _FixedShapeModel(_Network(broken), 64, lanes=False), architecture="SPAN"
    )
    model = _FixedShapeModel(_Network(broken), 64)
    model.gives_up = True
    pixels, events = _fixed_shape_photo(tmp_path, model, architecture="SPAN")
    assert np.array_equal(pixels, serial)
    # Tiles 0-6 were started on the lanes (6 before the normal path gave up at 5); none after.
    assert sum(runner.calls for runner in model.runners) == 7
    assert [index for kind, index in events if kind == "completed"] == list(range(1, 17))


# Device types without measured paths of their own (DirectML, XPU) keep the released tile path.


class _OtherDeviceOutput(torch.Tensor):
    """Output on a device type such as DirectML: no aminmax, and only dense tensors are
    copied to the host."""

    @property
    def device(self):
        return torch.device("privateuseone", 0)

    @classmethod
    def __torch_function__(cls, func, types, args=(), kwargs=None):
        kwargs = kwargs or {}
        name = getattr(func, "__name__", "")
        if name == "aminmax":
            raise RuntimeError("aminmax is not implemented for this device")
        to_host = name == "cpu" or (name == "to" and "cpu" in map(str, args[1:]))
        if to_host and not args[0].is_contiguous():
            raise RuntimeError("only dense tensors are copied to the host")
        result = super().__torch_function__(func, types, args, kwargs)
        return result.as_subclass(torch.Tensor) if to_host else result


class _OnOtherDevice(nn.Module):
    def __init__(self, network):
        super().__init__()
        self.network = network

    def forward(self, x):
        return self.network(x).as_subclass(_OtherDeviceOutput)


@pytest.mark.parametrize("architecture", ["Dummy", "SPAN"])
@pytest.mark.parametrize("bit_depth", [8, 16])
def test_another_device_type_keeps_the_released_tile_path(tmp_path, architecture, bit_depth):
    from dataclasses import replace

    results = []
    for wrap in (False, True):
        adapter = _Adapter()
        adapter.model_info = replace(adapter.model_info, architecture=architecture)
        network = _Conv(2)
        model = _OnOtherDevice(network) if wrap else network
        adapter.load = lambda path, d, p, model=model: (model, None)
        engine = InferenceEngine(adapter)
        engine.neural_engine_enabled = False
        writer = engine.process_image(
            {"tensor": torch.rand((3, 70, 90), generator=torch.Generator().manual_seed(21))},
            adapter.model_info,
            "other",
            "cpu",
            "fp32",
            32,
            6,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
            temporary_directory=str(tmp_path),
            output_bit_depth=bit_depth,
        )
        frame = engine.process_frame(
            torch.rand((3, 50, 70), generator=torch.Generator().manual_seed(22)),
            adapter.model_info,
            32,
            6,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
            float_output=True,
        )
        results.append((np.array(writer.get_array()), frame))
        writer.cleanup()
    assert np.array_equal(results[0][0], results[1][0])
    assert np.array_equal(results[0][1], results[1][1])


def test_safe_memory_on_another_device_type_clears_after_every_tile(monkeypatch):
    clears = []
    monkeypatch.setattr(inference, "_clear_device_cache", lambda device: clears.append(device))
    engine = InferenceEngine(_Adapter())
    for _ in range(3):
        engine.after_tile(torch.device("privateuseone", 0), True)
    assert len(clears) == 3


@needs_mps
def test_a_network_whose_whole_frames_were_not_measured_keeps_its_tiles():
    network, sizes = _small_pulse()  # 8 channels and 2 blocks: no measured configuration
    _pulse_frames(network, 8, safe=False)
    assert (90 + 2 * 8, 130 + 2 * 8) not in sizes


# Whole frames run only after a one-time probe on this device found them equal to the tiles.


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_whole_frames_run_after_a_probe_that_matches_the_tiles():
    network, sizes = _small_pulse()
    tiled = _pulse_frames(network, 8, safe=True)[0]
    sizes.clear()
    first, second = _pulse_frames(network, 8, safe=False, frames=2)
    whole = (90 + 2 * 8, 130 + 2 * 8)
    probe = sizes[: sizes.index(whole)]
    # 64 x 64 pixels, 2 x 2 tiles of 32: once in one piece and once in tiles, then never again.
    assert probe.count((64 + 2 * 8, 64 + 2 * 8)) == 1 and len(probe) == 5
    assert sizes[len(probe) :] == [whole, whole]
    assert np.array_equal(first, tiled) and np.array_equal(second, tiled)


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_probe_that_sees_a_difference_keeps_the_tiles():
    network, sizes = _small_pulse()

    def differ_in_one_piece(module, inputs, output):
        # A GPU whose larger inputs come out with other bytes.
        if inputs[0].shape[-1] > 64:
            return output + 2 / 255

    network.register_forward_hook(differ_in_one_piece)
    tiled = _pulse_frames(network, 8, safe=True)[0]
    sizes.clear()
    first, second = _pulse_frames(network, 8, safe=False, frames=2)
    assert sizes.count((64 + 2 * 8, 64 + 2 * 8)) == 1  # probed once
    assert (90 + 2 * 8, 130 + 2 * 8) not in sizes
    assert np.array_equal(first, tiled) and np.array_equal(second, tiled)


@needs_mps
@pytest.mark.usefixtures("measured_small_networks")
def test_a_stop_is_checked_before_every_whole_frame():
    network, sizes = _small_pulse()
    stopped = threading.Event()
    stopped.set()
    with pytest.raises(InterruptedError):
        _pulse_frames(
            network, 8, safe=False, frames=2, cancel=lambda i: stopped if i else threading.Event()
        )
    assert sizes.count((90 + 2 * 8, 130 + 2 * 8)) == 1  # the second frame never started


class _PhaseSensitive(nn.Module):
    """Upscaler whose output depends on input parity modulo 2 (like shuffle-factor ESRGAN)."""

    shuffle_factor = 2

    def forward(self, x):
        # Average the 2x2 cell starting at each even coordinate and expand by 2x.
        h, w = x.shape[-2], x.shape[-1]
        even = x[:, :, : h - (h % 2), : w - (w % 2)]
        cell = even[:, :, 0::2, 0::2]
        out = nn.functional.interpolate(cell, scale_factor=4, mode="nearest")
        return nn.functional.interpolate(out, size=(h * 2, w * 2), mode="nearest")


@needs_gpu
def test_gpu_queue_matches_serial_on_esrgan_partial_edges(tmp_path):
    from dataclasses import replace

    adapter = _Adapter(scale=2)
    adapter.model_info = replace(adapter.model_info, architecture="ESRGAN")
    network = _PhaseSensitive()
    adapter.load = lambda path, d, p: (network.to(d).to(p), None)
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    image = torch.rand((3, 101, 91), generator=torch.Generator().manual_seed(31))

    photo_results = []
    frame_results = []
    for safe in (True, False):
        writer = engine.process_image(
            {"tensor": image},
            adapter.model_info,
            "esrgan-edge",
            _GPU,
            "fp32",
            64,
            16,
            threading.Event(),
            lambda *_: None,
            safe_memory=safe,
            temporary_directory=str(tmp_path),
        )
        photo_results.append(np.array(writer.get_array()))
        writer.cleanup()
        frame_results.append(
            engine.process_frame(
                image,
                adapter.model_info,
                64,
                16,
                threading.Event(),
                lambda *_: None,
                safe_memory=safe,
            )
        )
    assert np.array_equal(photo_results[0], photo_results[1])
    assert np.array_equal(frame_results[0], frame_results[1])


def test_neural_engine_lanes_align_edge_windows_with_window_phase(tmp_path):
    from dataclasses import replace

    class _PhasedFixedModel(_FixedShapeModel):
        window_phase = 2

    image = torch.rand((3, 101, 91), generator=torch.Generator().manual_seed(32))
    results = []
    for lanes in (False, True):
        model = _PhasedFixedModel(_PhaseSensitive(), 96, lanes=lanes)
        adapter = _Adapter(scale=2)
        adapter.model_info = replace(adapter.model_info, architecture="ESRGAN")
        adapter.load = lambda path, d, p, m=model: (m, None)
        engine = InferenceEngine(adapter)
        writer = engine.process_image(
            {"tensor": image},
            adapter.model_info,
            "esrgan-ne-edge",
            "cpu",
            "fp32",
            64,
            16,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
            temporary_directory=str(tmp_path),
        )
        results.append(np.array(writer.get_array()))
        writer.cleanup()
        if lanes:
            assert sum(runner.calls for runner in model.runners) == 4
    assert np.array_equal(results[0], results[1])


def test_cpu_pulse_whole_frame_requires_opt_in_and_memory(monkeypatch):
    from types import SimpleNamespace

    import psutil

    from localsr.image_models.pulse.arch import PULSE

    engine = InferenceEngine(_Adapter())
    network = PULSE(dim=64, scale=4, n_blocks=8).eval()
    info = SimpleNamespace(architecture="PULSE", scale=4)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=6 * 1024**3))
    monkeypatch.delenv("LOCALSR_CPU_PULSE_WHOLE", raising=False)

    def select(h=360, w=640, safe=False):
        return engine._whole_frame_on_cpu(
            network, info, torch.device("cpu"), h, w, 256, 32, torch.float32, safe
        )

    assert not select()
    monkeypatch.setenv("LOCALSR_CPU_PULSE_WHOLE", "1")
    assert select()
    assert not select(1080, 1920)
    assert not select(safe=True)
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(available=2 * 1024**3))
    assert not select()


def test_cpu_pulse_auto_only_for_measured_video_and_thread_count(monkeypatch):
    from types import SimpleNamespace

    import psutil

    from localsr.image_models.pulse.arch import PULSE

    engine = InferenceEngine(_Adapter())
    engine._active_path = "4xLocalSRPhoto_PULSE-64x8.safetensors"
    model = PULSE(dim=64, scale=4, n_blocks=8).eval()
    info = SimpleNamespace(architecture="PULSE", scale=4)
    monkeypatch.delenv("LOCALSR_CPU_PULSE_WHOLE", raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(available=6 * 1024**3, total=16 * 1024**3)
    )
    monkeypatch.setattr(inference, "_cpu_pulse_m1_pro", lambda: True)
    monkeypatch.setattr(torch, "get_num_threads", lambda: 4)

    def select(h=360, w=640, frames=30):
        return engine._whole_frame_on_cpu(
            model,
            info,
            torch.device("cpu"),
            h,
            w,
            256,
            32,
            torch.float32,
            False,
            expected_frames=frames,
        )

    assert select()
    assert not select(180, 320)
    assert not select(frames=10)
    assert not select(720, 1280)
    monkeypatch.setattr(torch, "get_num_threads", lambda: 8)
    assert not select()
    assert select(frames=120)
    monkeypatch.setattr(torch, "get_num_threads", lambda: 2)
    assert not select()
    monkeypatch.setattr(torch, "get_num_threads", lambda: 4)
    monkeypatch.setenv("LOCALSR_CPU_PULSE_WHOLE", "0")
    assert not select()
