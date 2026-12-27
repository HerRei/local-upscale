"""localsr-benchmark-v4: what makes a row count, and how the score is put together.

The engine here is a fake that answers like InferenceEngine (load_model, process_frame,
active_model, release_model), with a clock that advances by a time per device and pass, so
every timing rule runs as written without a real model."""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from localsr.core import benchmark_v4
from localsr.core import benchmark_v4_spec as spec
from localsr.core.coreml_runtime import CORE_ML_GPU, NEURAL_ENGINE

ROOT = Path(__file__).resolve().parents[1]

CPU = {"id": "cpu", "type": "cpu", "name": "Apple M1 Pro", "base_device_id": "cpu"}
MPS = {"id": "mps", "type": "mps", "name": "Apple M1 Pro GPU", "base_device_id": "mps"}
NE = {
    "id": "neural-engine",
    "type": "coreml",
    "name": "Neural Engine (Core ML)",
    "base_device_id": "mps",
    "neural_engine": True,
}
DML = {"id": "directml:0", "type": "directml", "name": "Intel UHD", "base_device_id": "directml:0"}
# Seconds one pass takes per device (the fake clock advances by this much per pass).
PASS_SECONDS = {"cpu": 0.30, "mps": 0.06, "neural-engine": 0.035, "directml:0": 0.2}


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        self.now += 1e-6
        return self.now


class FakeEngine:
    """Answers like InferenceEngine. ``unit`` is the Core ML unit the Neural Engine route
    reports; ``onnx`` the provider the DirectML route reports (None: re-routed to the CPU);
    ``noise`` adds a difference to one device's output."""

    def __init__(self, clock, *, unit=NEURAL_ENGINE, onnx="DmlExecutionProvider", noise=None):
        self.clock = clock
        self.unit = unit
        self.onnx = onnx
        self.noise = noise or {}
        self.neural_engine_enabled = True
        self.active_model = None
        self.device = "cpu"
        self.seen = []

    def load_model(self, path, device, precision, info):
        self.seen.append(("load", device, self.neural_engine_enabled))
        self.device = "neural-engine" if self.neural_engine_enabled and device == "mps" else device
        if self.device == "neural-engine":
            self.active_model = SimpleNamespace(model=SimpleNamespace(active_unit=self.unit))
            return torch.device("cpu"), torch.float32
        if self.device.startswith("directml"):
            self.active_model = SimpleNamespace(
                execution_provider=self.onnx,
                execution_verified=True,
                cpu_tiles=0,
                reset_execution_evidence=lambda: None,
            )
            return torch.device("cpu"), torch.float32
        self.active_model = SimpleNamespace(model=SimpleNamespace())
        return torch.device(device), torch.float32

    def process_frame(self, *, img_tensor, device, **_kwargs):
        # As InferenceEngine.process_frame does before every CPU tile (the Linux governor).
        governor = getattr(self, "_cpu_threads", None)
        if governor is not None and self.device == "cpu":
            governor.refresh()
        self.seen.append(
            (
                "frame",
                self.device,
                torch.get_num_threads(),
                benchmark_v4.pinned_precision_state(),
            )
        )
        self.clock.now += PASS_SECONDS[self.device]
        pixels = (img_tensor.numpy() * 255.0).round().astype(np.uint8)
        output = pixels.repeat(4, axis=1).repeat(4, axis=2)
        if self.device in self.noise:
            rng = np.random.default_rng(0)
            jitter = rng.integers(
                -self.noise[self.device], self.noise[self.device] + 1, output.shape
            )
            output = np.clip(output.astype(np.int64) + jitter, 0, 255).astype(np.uint8)
        return output

    def release_model(self, path=None, **_kwargs):
        self.seen.append(("release", path))


ADAPTER = SimpleNamespace(inspect=lambda _path: SimpleNamespace(scale=4, architecture="PULSE"))


@pytest.fixture
def fast(monkeypatch, tmp_path):
    """Short timing rules, no thermal probe, no golden mismatch from the fake outputs, and
    no real clean-up work: the rules themselves are pinned in test_benchmark_v4_frozen."""
    monkeypatch.setattr(spec, "MEASURE_TARGET_SECONDS", 0.5)
    monkeypatch.setattr(spec, "WARMUP_MAX_SECONDS", 0.5)
    monkeypatch.setattr(spec, "CLEANUP_MIN_SECONDS", 0.0)
    monkeypatch.setattr(spec, "THREAD_PROBE_SECONDS", 0.2)
    monkeypatch.setattr(benchmark_v4, "_thermal_state", lambda *_a: "nominal")
    monkeypatch.setattr(benchmark_v4, "synchronize", lambda _device: None)
    monkeypatch.setattr(benchmark_v4, "golden_delta", lambda *_a: 0.0)
    monkeypatch.setattr(benchmark_v4, "cleanup_pass", lambda tensor: tensor)
    monkeypatch.setattr(benchmark_v4, "cpu_thread_counts", lambda: (8, 10))
    return tmp_path


def run(devices, engine, clock, directory, cancel_event=None, **kwargs):
    return benchmark_v4.run_benchmark_v4(
        engine=engine,
        model_adapter=ADAPTER,
        cancel_event=cancel_event or threading.Event(),
        capabilities={"devices": []},
        clock=clock,
        directory=directory,
        **kwargs,
    )


@pytest.fixture
def with_devices(monkeypatch):
    def use(*devices):
        monkeypatch.setattr(
            benchmark_v4,
            "enumerate_benchmark_devices",
            lambda _caps: [{"neural_engine": False, **d} for d in devices],
        )

    return use


def rows_by(result):
    return {(r["preset"], r["device"]): r for r in result["device_results"]}


def test_v4_scores_every_part_with_nothing_downloaded(fast, with_devices):
    with_devices(CPU, MPS, NE)
    clock = FakeClock()
    result = run([CPU, MPS, NE], FakeEngine(clock), clock, fast)
    rows = rows_by(result)
    assert result["workload_version"] == "localsr-benchmark-v4"
    assert result["workload_check"] == "ok"
    assert result["spec_digest"] == spec.spec_digest()
    assert set(rows) == {
        ("quick", "cpu"),
        ("quick", "mps"),
        ("quick", "neural-engine"),
        ("best", "cpu"),
        ("best", "mps"),
        ("cleanup", "cpu"),
    }
    assert all(r["status"] == "ok" and r["matched_cpu"] for r in rows.values())
    # The workload files were written from the frozen manifests, not taken from a catalog.
    for part in ("quick", "best"):
        assert (fast / f"{spec.WORKLOAD_IDS[part]}.safetensors").exists()
    assert rows[("quick", "cpu")]["model_id"] == "bench_v4_pulse_64x8"
    assert rows[("best", "mps")]["model_id"] == "bench_v4_realplksr_64x28"
    # Scores come from the reported (4-digit) seconds.
    quick_ne = rows[("quick", "neural-engine")]
    seconds = quick_ne["seconds_per_input_mp"]
    # The geometric mean over s1 and s2 of seconds per input megapixel, to 4 digits.
    expected = (0.035 / 0.065536 * 0.035 / 0.196608) ** 0.5
    assert seconds == spec.round_significant(seconds)
    assert seconds == pytest.approx(expected, rel=1e-3)
    assert quick_ne["part_score"] == spec.part_score("quick", quick_ne["seconds_per_input_mp"])
    assert result["scores"] == benchmark_v4.scores_for(result["device_results"])
    assert result["scores"]["npu"] == quick_ne["part_score"]
    assert result["scores"]["overall"] is not None
    assert result["stable"] is True


def test_neural_engine_row_needs_the_neural_engine_not_the_core_ml_gpu(fast, with_devices):
    with_devices(CPU, MPS, NE)
    clock = FakeClock()
    result = run([CPU, MPS, NE], FakeEngine(clock, unit=CORE_ML_GPU), clock, fast)
    row = rows_by(result)[("quick", "neural-engine")]
    assert row["status"] == "unavailable"
    assert row["part_score"] is None
    assert "Neural Engine" in row["status_note"]
    assert result["scores"]["npu"] is None


def test_neural_engine_row_gates_on_accuracy_at_the_frozen_floor(fast, with_devices, monkeypatch):
    from localsr.core import coreml_runtime

    floors = []
    original = FakeEngine.process_frame

    def frame(self, **kwargs):
        if self.device == "neural-engine":
            floors.append(coreml_runtime._benchmark_floor)
        return original(self, **kwargs)

    monkeypatch.setattr(FakeEngine, "process_frame", frame)
    with_devices(CPU, NE)
    clock = FakeClock()
    run([CPU, NE], FakeEngine(clock), clock, fast)
    assert floors and set(floors) == {spec.PSNR_FLOOR_DB["npu"]}
    assert coreml_runtime._benchmark_floor is None


def test_an_onnx_device_that_fell_back_to_the_cpu_does_not_count(fast, with_devices):
    # load_model silently runs a model on the CPU when its architecture cannot use the route
    # (inference.py, CPU_ONLY_ON_OTHER_BACKENDS / NPU_ARCHITECTURES); v3.1 counted that row.
    with_devices(CPU, DML)
    clock = FakeClock()
    result = run([CPU, DML], FakeEngine(clock, onnx=None), clock, fast)
    row = rows_by(result)[("quick", "directml:0")]
    assert row["status"] == "unavailable"
    assert row["part_score"] is None
    assert result["scores"]["gpu"] is None


def test_a_gpu_output_below_the_frozen_floor_is_a_mismatch(fast, with_devices):
    with_devices(CPU, MPS)
    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock, noise={"mps": 2}), clock, fast)
    row = rows_by(result)[("quick", "mps")]
    assert row["status"] == "mismatch"
    assert row["matched_cpu"] is False
    assert row["psnr_db"] < spec.PSNR_FLOOR_DB["gpu"]


def test_a_bit_identical_accelerator_output_reports_200_db(fast, with_devices):
    # PSNR is infinite then; JSON has no infinity, and the server needs a number for every
    # accelerator row. Real differences on these scenes stay below about 118 dB.
    with_devices(CPU, MPS)
    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock), clock, fast)
    row = rows_by(result)[("quick", "mps")]
    assert row["status"] == "ok"
    assert row["psnr_db"] == benchmark_v4.PSNR_IDENTICAL_DB == 200.0


@pytest.mark.parametrize("scene", spec.SCENES, ids=lambda scene: scene.scene_id)
def test_wrong_size_cpu_reference_fails_accuracy(fast, with_devices, monkeypatch, scene):
    original = FakeEngine.process_frame

    def frame(self, **kwargs):
        output = original(self, **kwargs)
        if tuple(kwargs["img_tensor"].shape[1:]) == (scene.height, scene.width):
            # Decimate the 4x repeated pixels to 2x on every route, preserving block means.
            return output[:, ::2, ::2]
        return output

    monkeypatch.setattr(FakeEngine, "process_frame", frame)
    with_devices(CPU, MPS)
    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock), clock, fast)
    rows = rows_by(result)
    assert result["workload_check"] == "failed"
    for part in ("quick", "best"):
        assert rows[(part, "cpu")]["status"] == "mismatch"
        assert rows[(part, "cpu")]["matched_cpu"] is False
        assert rows[(part, "cpu")]["part_score"] is None
        assert rows[(part, "mps")]["status"] == "unavailable"
        assert rows[(part, "mps")]["part_score"] is None


def test_wrong_size_cleanup_fails_accuracy(fast, with_devices, monkeypatch):
    monkeypatch.setattr(benchmark_v4, "cleanup_pass", lambda tensor: tensor[:, ::2, ::2])
    with_devices(CPU)
    clock = FakeClock()
    result = run([CPU], FakeEngine(clock), clock, fast)
    assert result["workload_check"] == "failed"
    row = rows_by(result)[("cleanup", "cpu")]
    assert row["status"] == "mismatch"
    assert row["matched_cpu"] is False
    assert row["part_score"] is None


def test_the_pin_sets_cudnn_conv_and_cuda_matmul_to_ieee():
    # No GPU needed: the switches live on torch.backends. TF32 or reduced-precision matmul on
    # CUDA (PSNR about 66 dB) would pass the 50 dB floor; only this pin keeps CUDA at FP32.
    flags = benchmark_v4._precision_flags()
    before = [getattr(target, name) for target, name in flags]
    benchmark_before = torch.backends.cudnn.benchmark
    torch.backends.cuda.matmul.fp32_precision = "tf32"
    torch.backends.cudnn.conv.fp32_precision = "tf32"
    torch.backends.cudnn.benchmark = True
    try:
        with benchmark_v4.pinned_float32():
            assert torch.backends.cudnn.conv.fp32_precision == "ieee"
            assert torch.backends.cuda.matmul.fp32_precision == "ieee"
            assert torch.backends.mkldnn.conv.fp32_precision == "ieee"
            assert torch.backends.mkldnn.matmul.fp32_precision == "ieee"
            assert torch.backends.cudnn.benchmark is False
        assert torch.backends.cudnn.conv.fp32_precision == "tf32"
        assert torch.backends.cuda.matmul.fp32_precision == "tf32"
        assert torch.backends.cudnn.benchmark is True
    finally:
        torch.backends.cudnn.benchmark = benchmark_before
        for (target, name), value in zip(flags, before, strict=True):
            setattr(target, name, value)


def test_golden_delta_is_infinite_for_a_wrong_or_broken_output():
    golden = [100.0] * (3 * spec.GOLDEN_GRID * spec.GOLDEN_GRID)
    ok = np.full((3, 64, 64), 100, dtype=np.uint8)
    expected_shape = (3, 64, 64)
    assert benchmark_v4.golden_delta(ok, golden, expected_shape) == 0.0
    assert benchmark_v4.golden_delta(ok[:1], golden, expected_shape) == float("inf")
    assert benchmark_v4.golden_delta(ok[:, ::2, ::2], golden, expected_shape) == float("inf")
    assert benchmark_v4.golden_delta(ok[:, :, ::2], golden, expected_shape) == float("inf")
    assert benchmark_v4.golden_delta(ok[:, ::2, :], golden, expected_shape) == float("inf")
    broken = ok.astype(np.float64)
    broken[0, 0, 0] = np.nan
    assert benchmark_v4.golden_delta(broken, golden, expected_shape) == float("inf")


def test_the_result_never_carries_infinity(fast, with_devices, monkeypatch):
    # json.dumps writes Infinity, which the app cannot parse: the whole result would be lost.
    import json as json_module

    monkeypatch.setattr(benchmark_v4, "golden_delta", lambda *_a: float("inf"))
    with_devices(CPU, MPS)
    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock), clock, fast)
    assert result["workload_check"] == "failed"
    json_module.dumps(result, allow_nan=False)
    assert set(result["golden_delta"].values()) == {benchmark_v4.GOLDEN_DELTA_WORST}


def test_thresholds_do_not_follow_the_live_gates(fast, with_devices, monkeypatch):
    from localsr.core import coreml_runtime, onnx_runtime

    monkeypatch.setattr(coreml_runtime, "MINIMUM_PSNR", 99.0)
    monkeypatch.setattr(onnx_runtime, "MINIMUM_PSNR", 99.0)
    monkeypatch.setattr(onnx_runtime, "NPU_MINIMUM_PSNR", 99.0)
    assert spec.psnr_floor("mps") == 50.0
    assert spec.psnr_floor("directml") == 50.0
    assert spec.psnr_floor("coreml") == 45.0
    assert spec.psnr_floor("npu") == 45.0
    with_devices(CPU, MPS)
    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock, noise={"mps": 0}), clock, fast)
    assert rows_by(result)[("quick", "mps")]["status"] == "ok"


def test_score_runs_in_ieee_fp32_and_the_settings_come_back(fast, with_devices):
    # SeedVR2's set-up turns TF32 on for CUDA only (vendor/common/distributed/basic.py:68-69).
    # From then on PyTorch's old switches raise when read; the benchmark must still run.
    before = benchmark_v4.pinned_precision_state()
    torch.backends.cuda.matmul.fp32_precision = "tf32"
    torch.backends.cudnn.conv.fp32_precision = "tf32"
    changed = benchmark_v4.pinned_precision_state()
    try:
        with_devices(CPU, MPS)
        clock = FakeClock()
        engine = FakeEngine(clock)
        run([CPU, MPS], engine, clock, fast)
        frames = [entry[3] for entry in engine.seen if entry[0] == "frame"]
        # Every switch but the umbrella ones (torch, cudnn, mkldnn) reads "ieee" while scoring.
        assert frames and all(
            [value for index, value in enumerate(state) if index not in (0, 2, 5)] == ["ieee"] * 6
            for state in frames
        )
        assert benchmark_v4.pinned_precision_state() == changed
    finally:
        for (target, name), value in zip(benchmark_v4._precision_flags(), before, strict=True):
            setattr(target, name, value)


def test_every_cpu_pass_uses_the_pinned_thread_count(fast, with_devices, monkeypatch):
    # A CPU without SMT (M1 Pro: 10 physical, 10 logical) never ran the probe in v3.1, and
    # its CPU parts ran on whatever count the worker had.
    monkeypatch.setattr(benchmark_v4, "cpu_thread_counts", lambda: (10, 10))
    before = torch.get_num_threads()
    torch.set_num_threads(3)
    try:
        with_devices(CPU)
        clock = FakeClock()
        engine = FakeEngine(clock)
        result = run([CPU], engine, clock, fast)
        cpu_frames = [entry for entry in engine.seen if entry[0] == "frame" and entry[1] == "cpu"]
        assert {entry[2] for entry in cpu_frames} == {10}
        assert result["recommended_cpu_threads"] == 10
        assert torch.get_num_threads() == 3
    finally:
        torch.set_num_threads(before)


def test_the_linux_thread_governor_cannot_change_the_pinned_count(fast, with_devices, monkeypatch):
    # On Linux the engine lowers PyTorch's thread count between CPU tiles while other work
    # runs (cpu_threads.CpuThreads). The score's count is frozen: other load must not move it.
    from localsr.core.cpu_threads import CpuThreads, CpuTimes

    before = torch.get_num_threads()
    torch.set_num_threads(8)
    try:
        ticks = 100
        state = {"when": 0.0, "busy": 0}

        def read():
            # Two CPUs of other work, 5 s between readings.
            state["when"] += 5.0
            state["busy"] += 2 * ticks * 5
            return CpuTimes(state["when"], state["busy"], 0)

        now = [0.0]

        def clock():
            now[0] += 5.0
            return now[0]

        governor = CpuThreads(torch, read, ticks, clock=clock)
        assert governor.default == 8
        governor.refresh()
        assert torch.get_num_threads() == 6  # the governor acts under this load
        torch.set_num_threads(8)
        monkeypatch.setattr(benchmark_v4, "cpu_thread_counts", lambda: (8, 8))
        with_devices(CPU)
        clock_ = FakeClock()
        engine = FakeEngine(clock_)
        engine._cpu_threads = governor
        result = run([CPU], engine, clock_, fast)
        cpu_frames = [entry for entry in engine.seen if entry[0] == "frame" and entry[1] == "cpu"]
        assert cpu_frames and {entry[2] for entry in cpu_frames} == {8}
        assert result["recommended_cpu_threads"] == 8
        # Jobs after the benchmark get their governor back.
        assert engine._cpu_threads is governor
    finally:
        torch.set_num_threads(before)


def test_the_clean_up_step_runs_opencv_on_the_pinned_thread_count(fast, with_devices, monkeypatch):
    # The clean-up part is OpenCV (GaussianBlur, erode, dilate, filter2D), which keeps its own
    # thread count; the score's thread rule is for every CPU part.
    state = {"threads": 3, "set": []}

    def set_threads(count):
        state["set"].append(count)
        state["threads"] = count

    fake_cv2 = SimpleNamespace(getNumThreads=lambda: state["threads"], setNumThreads=set_threads)
    seen = []

    def cleanup(tensor):
        seen.append(state["threads"])
        return tensor

    monkeypatch.setattr(benchmark_v4, "cv2", fake_cv2)
    monkeypatch.setattr(benchmark_v4, "cleanup_pass", cleanup)
    monkeypatch.setattr(benchmark_v4, "cpu_thread_counts", lambda: (10, 10))
    with_devices(CPU)
    clock = FakeClock()
    result = run([CPU], FakeEngine(clock), clock, fast)
    assert result["recommended_cpu_threads"] == 10
    assert seen and set(seen) == {10}
    assert state["threads"] == 3  # given back for the jobs


def test_robust_cv_tolerates_one_slow_pass():
    seconds = [0.0288 + 0.002 * i / 165 for i in range(166)] + [0.300]
    assert benchmark_v4.coefficient_of_variation(seconds) <= spec.TARGET_CV


def test_robust_cv_detects_sustained_throttling():
    # The median absolute deviation is zero despite 40% of passes being slow.
    seconds = [0.029] * 60 + [0.040] * 40
    assert benchmark_v4.coefficient_of_variation(seconds) > spec.TARGET_CV


@pytest.mark.parametrize("count", range(2))
def test_cv_needs_two_passes(count):
    assert benchmark_v4.coefficient_of_variation([0.029] * count) == math.inf


def test_cv_of_two_or_three_passes_is_the_population_cv():
    # A slow scene may time only two passes; those must still be able to count as stable.
    assert benchmark_v4.coefficient_of_variation([8.0, 8.0]) == 0.0
    assert benchmark_v4.coefficient_of_variation([1.0, 3.0]) == pytest.approx(0.5)
    assert benchmark_v4.coefficient_of_variation([2.0, 2.0, 2.0]) == 0.0


@pytest.mark.parametrize("seconds", [[-1, 0, 0, 2], [-2, -1, -1, 5]])
def test_robust_cv_needs_a_positive_median(seconds):
    assert benchmark_v4.coefficient_of_variation(seconds) == math.inf


def test_robust_cv_uses_inclusive_quartiles():
    # Sorted 1, 2, 4, 8 gives Q1 = 1.75, median = 3, Q3 = 5.
    assert benchmark_v4.coefficient_of_variation([8, 2, 1, 4]) == 0.7413 * 3.25 / 3


def test_slow_scene_with_two_passes_can_be_stable(fast, with_devices, monkeypatch):
    with_devices(CPU)
    monkeypatch.setitem(PASS_SECONDS, "cpu", 8.0)
    clock = FakeClock()
    result = run([CPU], FakeEngine(clock), clock, fast)
    row = rows_by(result)[("quick", "cpu")]
    assert row["scenes"][0]["iterations"] == 2
    assert row["part_score"] > 0
    assert row["cv_percent"] == 0 and row["stable"] is True


def test_warm_up_takes_two_passes_even_when_the_first_is_slow():
    clock = FakeClock()

    def slow_pass():
        clock.now += 9.0
        return 9.0

    assert benchmark_v4.warm_up(slow_pass, clock=clock, cancel_event=threading.Event()) == 2


def test_measure_rules():
    clock = FakeClock()

    def pass_of(seconds):
        def run():
            clock.now += seconds
            return seconds

        return run

    event = threading.Event()
    # 5 s and 4 passes.
    assert len(benchmark_v4.measure(pass_of(0.5), clock=clock, cancel_event=event)) == 10
    assert len(benchmark_v4.measure(pass_of(2.0), clock=clock, cancel_event=event)) == 4
    # After 14 s, two passes are enough.
    assert len(benchmark_v4.measure(pass_of(8.0), clock=clock, cancel_event=event)) == 2


def test_bucket_scores_never_mix_two_devices():
    rows = [
        {"preset": "quick", "device_type": "cpu", "device_slot": 0, "part_score": 120},
        {"preset": "best", "device_type": "cpu", "device_slot": 0, "part_score": 101},
        {"preset": "cleanup", "device_type": "cpu", "device_slot": 0, "part_score": 1003},
        {"preset": "quick", "device_type": "cuda", "device_slot": 0, "part_score": 2000},
        {"preset": "best", "device_type": "cuda", "device_slot": 1, "part_score": 1500},
    ]
    scores = benchmark_v4.scores_for(rows)
    assert scores["gpu"] is None
    assert scores["overall"] == spec.weighted_geomean(
        {"quick": 2000, "best": 1500, "cleanup": 1003}
    )
    rows.append({"preset": "best", "device_type": "cuda", "device_slot": 0, "part_score": 900})
    assert benchmark_v4.scores_for(rows)["gpu"] == spec.weighted_geomean(
        {"quick": 2000, "best": 900}
    )


def test_unscored_work_after_the_score_cannot_change_it(fast, with_devices):
    with_devices(CPU, MPS)
    clock = FakeClock()
    plain = run([CPU, MPS], FakeEngine(clock), clock, fast)

    def sweep(_ctx, rows):
        for row in rows:
            row["part_score"] = 1
            row["seconds_per_input_mp"] = 999.0
        return {"model_speeds": [{"model_id": "arch-x", "seconds": 0.001}], "sweep_revision": 1}

    clock = FakeClock()
    swept = run([CPU, MPS], FakeEngine(clock), clock, fast, after_score=sweep)
    assert swept["scores"] == plain["scores"]
    assert [r["part_score"] for r in swept["device_results"]] == [
        r["part_score"] for r in plain["device_results"]
    ]
    assert swept["sweep_revision"] == 1


@pytest.mark.parametrize(
    "failure", [InterruptedError("benchmark cancelled"), OSError("No space left on device")]
)
def test_a_cancel_or_error_in_the_sweep_keeps_the_finished_score(fast, with_devices, failure):
    # The sweep is unscored and runs after the score (DESIGN 3.4, 3.11): Cancel during it, or
    # a disk-full while it writes a profile, must not throw the verified score away.
    with_devices(CPU, MPS)
    clock = FakeClock()
    plain = run([CPU, MPS], FakeEngine(clock), clock, fast)
    event = threading.Event()

    def sweep(ctx, _rows):
        if isinstance(failure, InterruptedError):
            ctx.cancel_event.set()  # what run_sweep sees before it raises
        raise failure

    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock), clock, fast, cancel_event=event, after_score=sweep)
    assert result["scores"] == plain["scores"]
    assert result["workload_check"] == "ok"
    assert "model_speeds" not in result and "sweep_revision" not in result
    # The worker sends the result, not a cancel, and its next job starts clean.
    assert not event.is_set()


@pytest.mark.parametrize("fail_at", [3, 15], ids=["warm-up", "timing"])
def test_a_device_error_after_the_accuracy_pass_fails_only_that_row(
    fast, with_devices, monkeypatch, fail_at
):
    # DirectML "device removed", an MPS command-buffer error or an out-of-memory error at the
    # smallest tile can come after the accuracy pass passed. Every other row still counts.
    original = FakeEngine.process_frame
    calls = {"mps": 0}

    def frame(self, **kwargs):
        if self.device == "mps":
            calls["mps"] += 1
            if calls["mps"] == fail_at:
                raise RuntimeError("command buffer failed")
        return original(self, **kwargs)

    monkeypatch.setattr(FakeEngine, "process_frame", frame)
    with_devices(CPU, MPS)
    clock = FakeClock()
    result = run([CPU, MPS], FakeEngine(clock), clock, fast)
    rows = rows_by(result)
    assert rows[("quick", "mps")]["status"] == "error"
    assert rows[("quick", "mps")]["status_note"] == "command buffer failed"
    assert rows[("quick", "mps")]["part_score"] is None
    assert rows[("best", "mps")]["status"] == "ok"
    assert all(rows[(part, "cpu")]["status"] == "ok" for part in spec.PARTS)
    assert result["scores"]["cpu"] is not None
    assert result["scores"]["gpu"] is None


@pytest.mark.parametrize("at", [1, 15], ids=["accuracy pass", "timing"])
def test_a_smaller_tile_after_running_out_of_memory_fails_the_row(
    fast, with_devices, monkeypatch, at
):
    # process_frame halves the tile and retries when a device runs out of memory, and only
    # leaves a note (inference._record_tile_fallback). The score times the frozen tile size:
    # PULSE would be timed with failed attempts in every pass, and RealPLKSR's output changes
    # with the tile (it would fail as "did not match the CPU", the wrong reason).
    from localsr.core.inference import InferenceEngine

    original = FakeEngine.process_frame
    calls = {"mps": 0}

    def frame(self, **kwargs):
        if self.device == "mps":
            calls["mps"] += 1
            if calls["mps"] == at:
                InferenceEngine._record_tile_fallback(
                    self, 256, 128, torch.device("mps"), RuntimeError("MPS backend out of memory")
                )
        return original(self, **kwargs)

    monkeypatch.setattr(FakeEngine, "process_frame", frame)
    monkeypatch.setattr(FakeEngine, "add_note", InferenceEngine.add_note, raising=False)
    monkeypatch.setattr(FakeEngine, "take_notes", InferenceEngine.take_notes, raising=False)
    monkeypatch.setattr(FakeEngine, "status_callback", None, raising=False)
    with_devices(CPU, MPS)
    clock = FakeClock()
    engine = FakeEngine(clock)
    engine.notes = ["Tile size reduced from 512 to 256 after running out of memory."]  # a job's
    result = run([CPU, MPS], engine, clock, fast)
    rows = rows_by(result)
    assert rows[("quick", "mps")]["status"] == "memory"
    assert rows[("quick", "mps")]["part_score"] is None
    assert rows[("best", "mps")]["status"] == "ok"
    assert all(rows[(part, "cpu")]["status"] == "ok" for part in spec.PARTS)


def test_running_out_of_memory_at_the_smallest_tile_is_a_memory_row(
    fast, with_devices, monkeypatch
):
    from localsr.core.inference import InferenceEngine

    original = FakeEngine.process_frame
    calls = {"mps": 0}

    def frame(self, **kwargs):
        if self.device == "mps":
            calls["mps"] += 1
            if calls["mps"] == 15:
                InferenceEngine._record_tile_fallback(
                    self, 8, 4, torch.device("mps"), RuntimeError("MPS backend out of memory")
                )
                raise RuntimeError("Out of memory. Reduced tile size to minimum and still failed.")
        return original(self, **kwargs)

    monkeypatch.setattr(FakeEngine, "process_frame", frame)
    monkeypatch.setattr(FakeEngine, "add_note", InferenceEngine.add_note, raising=False)
    monkeypatch.setattr(FakeEngine, "take_notes", InferenceEngine.take_notes, raising=False)
    monkeypatch.setattr(FakeEngine, "status_callback", None, raising=False)
    with_devices(CPU, MPS)
    clock = FakeClock()
    engine = FakeEngine(clock)
    engine.notes = []
    result = run([CPU, MPS], engine, clock, fast)
    assert rows_by(result)[("quick", "mps")]["status"] == "memory"


def test_a_cancel_during_timing_still_cancels_the_run(fast, with_devices, monkeypatch):
    event = threading.Event()
    original = FakeEngine.process_frame
    calls = {"mps": 0}

    def frame(self, **kwargs):
        if self.device == "mps":
            calls["mps"] += 1
            if calls["mps"] == 15:
                event.set()
        return original(self, **kwargs)

    monkeypatch.setattr(FakeEngine, "process_frame", frame)
    with_devices(CPU, MPS)
    clock = FakeClock()
    with pytest.raises(InterruptedError):
        run([CPU, MPS], FakeEngine(clock), clock, fast, cancel_event=event)


def test_a_changed_workload_file_is_rewritten(tmp_path):
    path, ok = benchmark_v4.prepare_workload("bench_v4_pulse_64x8", tmp_path)
    assert ok
    path.write_bytes(path.read_bytes()[:100])
    path, ok = benchmark_v4.prepare_workload("bench_v4_pulse_64x8", tmp_path)
    assert ok


def test_worst_thermal_state_is_reported():
    assert benchmark_v4.worst_thermal_state(["nominal", "fair", "nominal"]) == "fair"
    assert benchmark_v4.worst_thermal_state(["nominal", "unknown"]) == "nominal"
    assert benchmark_v4.worst_thermal_state(["fair", "critical"]) == "critical"
    assert benchmark_v4.worst_thermal_state(["not exposed by this backend"]) == (
        "not exposed by this backend"
    )


def test_worker_runs_v4_without_preset_models(monkeypatch):
    from localsr.core import hardware
    from localsr.worker import server as module

    events = []
    monkeypatch.setattr(
        module, "send_message", lambda event: events.append(json.loads(event.to_json()))
    )
    monkeypatch.setattr(
        hardware,
        "get_capability_report",
        lambda: {"devices": [{"id": "cpu", "type": "cpu", "name": "CPU"}]},
    )
    calls = {}

    def fake_run(**kwargs):
        calls.update(kwargs)
        return {"workload_version": spec.VERSION, "device_results": [], "workload_check": "ok"}

    monkeypatch.setattr(benchmark_v4, "run_benchmark_v4", fake_run)
    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        engine=SimpleNamespace(neural_engine_enabled=False),
        model_adapter=SimpleNamespace(),
        model_store=SimpleNamespace(),
    )
    module.WorkerServer._run_benchmark(
        worker, "bench-v4", {"workload": "v4", "estimate_all": False}
    )
    assert events[0]["type"] == "benchmark_started"
    assert events[0]["data"]["workload_version"] == "localsr-benchmark-v4"
    assert events[-1]["type"] == "benchmark_completed"
    assert events[-1]["data"]["result"]["workload_version"] == "localsr-benchmark-v4"
    assert calls["after_score"] is None


def test_the_engine_advertises_benchmark_v4():
    from localsr.worker import server as module

    assert "benchmark_v4" in module._engine_features([])


def test_worker_benchmark_v4_passes_app_work_directory_to_sweep(monkeypatch, tmp_path):
    from localsr.core import benchmark_sweep, hardware
    from localsr.worker import server as module

    app_work = tmp_path / "app" / "work"
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(app_work))
    monkeypatch.setattr(module, "send_message", lambda _event: None)
    monkeypatch.setattr(
        hardware,
        "get_capability_report",
        lambda: {"devices": [{"id": "cpu", "type": "cpu", "name": "CPU"}]},
    )
    captured = {}

    def fake_after_score(devices, *, model_speed_callback=None, work_directory=None):
        captured["work_directory"] = work_directory
        return (lambda ctx, rows: {"model_speeds": [], "sweep_revision": 1}), 1

    monkeypatch.setattr(benchmark_sweep, "after_score", fake_after_score)
    monkeypatch.setattr(
        benchmark_v4,
        "run_benchmark_v4",
        lambda **kwargs: {
            "workload_version": spec.VERSION,
            "device_results": [],
            "workload_check": "ok",
        },
    )
    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        engine=SimpleNamespace(neural_engine_enabled=False),
        model_adapter=SimpleNamespace(),
        model_store=SimpleNamespace(),
    )
    module.WorkerServer._run_benchmark(worker, "bench-v4", {"workload": "v4", "estimate_all": True})
    assert captured["work_directory"] == app_work


def test_v4_gpu_only_skips_cpu_passes_and_omits_overall_and_cpu_scores(fast, with_devices):
    with_devices(CPU, MPS, NE)
    clock = FakeClock()
    engine = FakeEngine(clock)
    result = run([CPU, MPS, NE], engine, clock, fast, gpu_only=True)
    rows = rows_by(result)
    assert result["gpu_only"] is True
    assert result["workload_check"] == "gpu_only"
    assert set(rows) == {
        ("quick", "mps"),
        ("quick", "neural-engine"),
        ("best", "mps"),
    }
    assert not [entry for entry in engine.seen if entry[0] == "load" and entry[1] == "cpu"]
    assert result["scores"]["cpu"] is None
    assert result["scores"]["overall"] is None
    assert result["scores"]["gpu"] is not None and result["scores"]["gpu"] > 0
    assert result["scores"]["npu"] is not None and result["scores"]["npu"] > 0
    assert result["recommended_device"] in {"mps", "neural-engine"}
    assert result["cpu_threads"]["tested"] is False


def test_v4_gpu_only_requires_an_accelerator(fast, with_devices):
    with_devices(CPU)
    clock = FakeClock()
    with pytest.raises(ValueError, match="GPU-only"):
        run([CPU], FakeEngine(clock), clock, fast, gpu_only=True)


def test_v4_forwards_tile_level_progress_monotonically_under_100_percent(
    fast, with_devices, monkeypatch
):
    from localsr.worker import server as module

    with_devices(CPU, MPS)
    mono = [100.0]
    monkeypatch.setattr(benchmark_v4.time, "monotonic", lambda: mono[0])

    class TileSlowCpuEngine(FakeEngine):
        def process_frame(self, *, img_tensor, device, progress_callback=None, **kwargs):
            out = super().process_frame(img_tensor=img_tensor, device=device, **kwargs)
            total_tiles = 4 if img_tensor.shape[2] > 256 else 1
            for tile_idx in range(1, total_tiles + 1):
                if self.device == "cpu":
                    mono[0] += 0.25
                if progress_callback is not None:
                    progress_callback(tile_idx, total_tiles, 256)
            return out

    clock = FakeClock()
    engine = TileSlowCpuEngine(clock)
    events = []
    monkeypatch.setattr(
        module, "send_message", lambda msg: events.append(json.loads(msg.to_json()))
    )
    monkeypatch.setattr(
        "localsr.core.hardware.get_capability_report",
        lambda: {"devices": [CPU, MPS]},
    )

    def fake_after_score(_devices, **_kwargs):
        def sweep(ctx, _rows):
            ctx.stage_index = ctx.stage_count - 1
            ctx.emit("started", "models:mps:arch-span")
            ctx.emit("progress", "models:mps:arch-span", completed=1, fraction=0.5)
            ctx.emit("completed", "models:mps:arch-span", completed=3, fraction=1.0)
            return {"model_speeds": [], "sweep_revision": 1}

        return sweep, 1

    monkeypatch.setattr("localsr.core.benchmark_sweep.after_score", fake_after_score)
    monkeypatch.setattr(
        benchmark_v4,
        "prepare_workload",
        lambda workload_id, _dir=None: (
            benchmark_v4.prepare_workload.__wrapped__(workload_id, fast)
            if hasattr(benchmark_v4.prepare_workload, "__wrapped__")
            else (fast / f"{workload_id}.safetensors", True)
        ),
    )
    for part in ("quick", "best"):
        (fast / f"{spec.WORKLOAD_IDS[part]}.safetensors").write_bytes(b"stub")

    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        engine=engine,
        model_adapter=ADAPTER,
        model_store=SimpleNamespace(),
    )
    module.WorkerServer._run_benchmark(
        worker, "bench-progress", {"workload": "v4", "estimate_all": True}
    )

    progress_events = [
        e for e in events if e["type"] in {"benchmark_progress", "benchmark_stage_progress"}
    ]
    best_cpu_s2 = [
        e
        for e in events
        if e["type"] == "benchmark_stage_progress" and e["data"]["stage"] == "best:cpu:s2"
    ]
    assert len(best_cpu_s2) >= 4
    percentages = [e["data"]["percentage"] for e in progress_events]
    assert percentages == sorted(percentages)
    assert max(percentages) <= 99.0
    assert events[-1]["type"] == "benchmark_completed"
