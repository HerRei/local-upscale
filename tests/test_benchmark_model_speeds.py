"""Benchmark v3: time-based cleanup and the optional, unscored model-speeds phase."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import pytest
from test_speed_probe import Clock, FakeEngine

from localsr.core import benchmark_v3
from localsr.core.model_catalog import CATALOG_BY_ID

QUICK = CATALOG_BY_ID["localsr_quick_x4_v1"]
SPAN = CATALOG_BY_ID["span_photo_x4"]
DDCOLOR = CATALOG_BY_ID["ddcolor_modelscope"]


def test_the_cleanup_workload_times_at_least_three_seconds(monkeypatch):
    clock = Clock()
    calls = []

    def fake_run(_step, tensor, scale):
        calls.append(clock.now)
        clock.now += 0.05
        return tensor

    monkeypatch.setattr("localsr.core.sharpen_steps.run_on_tensor", fake_run)
    result = benchmark_v3._run_v3_builtin_cleanup(
        devices=[{"id": "cpu", "type": "cpu", "name": "Test CPU"}],
        recommended_threads=2,
        cancel_event=threading.Event(),
        clock=clock,
    )
    assert result is not None
    timed = result.scenes[0]["iterations"]
    # Two calls per iteration at 0.05 s: 0.1 s each. The old rule stopped at 12 iterations.
    assert timed >= 30 and timed * 0.1 >= benchmark_v3.CLEANUP_MIN_SECONDS


class FakeStore:
    def __init__(self, installed, bundles=()):
        self.installed = set(installed)
        self.bundles = set(bundles)

    def is_installed(self, model):
        return model.model_id in self.installed

    def path_for(self, model):
        return f"/models/{model.filename}"

    def is_bundle_installed(self, model):
        return model.model_id in self.bundles

    def bundle_dir_for(self, model):
        return f"/models/{model.family}"


DEVICES = [
    {"id": "cpu", "type": "cpu", "name": "CPU", "base_device_id": "cpu", "neural_engine": False},
    {
        "id": "neural-engine",
        "type": "coreml",
        "name": "Neural Engine (Core ML)",
        "base_device_id": "mps",
        "neural_engine": True,
    },
    {
        "id": "mps",
        "type": "mps",
        "name": "Apple GPU",
        "base_device_id": "mps",
        "neural_engine": False,
    },
]


class ModelEngine(FakeEngine):
    """A fake engine: the CPU is slowest, the Neural Engine fastest."""

    def load_model(self, path, device_id, precision, info):
        self.dev = device_id
        return super().load_model(path, device_id, precision, info)

    def process_frame(self, **kwargs):
        self.pass_seconds = 0.2 if self.neural_engine_enabled else 0.6 if self.dev == "cpu" else 0.4
        return super().process_frame(**kwargs)


def run_benchmark(monkeypatch, *, store, clock=None, **options):
    clock = clock or Clock()
    quick = {
        "preset": "quick",
        "preset_label": "Quick",
        "model": QUICK,
        "model_path": "/models/quick",
    }
    monkeypatch.setattr(benchmark_v3, "resolve_benchmark_preset_models", lambda **_k: ([quick], []))
    monkeypatch.setattr(benchmark_v3, "enumerate_benchmark_devices", lambda *_a: DEVICES)
    monkeypatch.setattr(benchmark_v3, "cpu_thread_counts", lambda: (4, 4))
    monkeypatch.setattr(benchmark_v3, "_cool_down", lambda *_a, **_k: "nominal")
    monkeypatch.setattr(benchmark_v3, "_thermal_state", lambda *_a: "nominal")
    monkeypatch.setattr(benchmark_v3, "_run_v3_builtin_cleanup", lambda **_k: None)
    monkeypatch.setattr(benchmark_v3, "MEASURE_TARGET_SECONDS", 0.5)
    monkeypatch.setattr(benchmark_v3, "WARMUP_MAX_SECONDS", 0.5)
    monkeypatch.setattr("localsr.core.coreml_runtime.coreml_units_for", lambda arch: ("all",))
    monkeypatch.setattr(
        benchmark_v3, "coreml_units_for", lambda arch: (benchmark_v3.NEURAL_ENGINE,)
    )
    engine = ModelEngine(clock)
    adapter = SimpleNamespace(
        inspect=lambda path: SimpleNamespace(
            architecture="DDColor" if "ddcolor" in path else "PULSE",
            scale=4,
            in_channels=3,
            out_channels=3,
        )
    )
    events: list = []
    result = benchmark_v3.run_benchmark_v3(
        engine=engine,
        model_adapter=adapter,
        cancel_event=threading.Event(),
        store=store,
        progress_callback=events.append,
        clock=clock,
        **options,
    )
    return result, engine, events


def test_the_phase_is_off_unless_asked_and_the_result_then_has_no_list(monkeypatch):
    result, _, _ = run_benchmark(monkeypatch, store=FakeStore({QUICK.model_id}))
    assert "model_speeds" not in result.to_dict()


def test_the_phase_times_installed_models_on_the_recommended_device_and_the_neural_engine(
    monkeypatch,
):
    store = FakeStore({QUICK.model_id, SPAN.model_id, DDCOLOR.model_id})
    result, engine, _ = run_benchmark(monkeypatch, store=store, include_model_speeds=True)
    payload = result.to_dict()
    rows = payload["model_speeds"]
    by_key = {(r["model_id"], r["neural_engine"]): r for r in rows}
    # Installed models only, each on the Apple GPU, and on the Neural Engine where Core ML runs it.
    assert {r["model_id"] for r in rows} == {QUICK.model_id, SPAN.model_id, DDCOLOR.model_id}
    assert (SPAN.model_id, False) in by_key and (SPAN.model_id, True) in by_key
    assert {r["device"] for r in rows} == {"mps"}, rows
    assert by_key[(DDCOLOR.model_id, False)]["unit"] == "run"
    assert by_key[(SPAN.model_id, True)]["backend"] == "mps+coreml"
    for row in rows:
        assert row["status"] == "ok" and row["measured_at"] > 1_700_000_000
        assert "job_id" not in row
        assert {"unit", "seconds", "samples", "cv_percent", "load_seconds", "precision"} <= set(row)
    # Not part of the score, and the scored workload keeps its name.
    assert payload["workload_version"] == "localsr-benchmark-v3"
    scored = {d["preset"] for d in payload["device_results"]}
    assert scored == {"quick"}
    json.dumps(payload, allow_nan=False)


def test_the_model_speed_phase_only_adds_real_neural_engine_routes(monkeypatch):
    from localsr.core.coreml_runtime import CORE_ML_GPU, NEURAL_ENGINE

    gpu_only = CATALOG_BY_ID["realplksr_nomoswebphoto_x4"]
    shared = CATALOG_BY_ID["denoise_realplksr_1x"]
    store = FakeStore({SPAN.model_id, gpu_only.model_id, shared.model_id})
    unit_choices = {
        SPAN.architecture: (NEURAL_ENGINE, CORE_ML_GPU),
        gpu_only.architecture: (CORE_ML_GPU,),
    }
    monkeypatch.setattr(benchmark_v3, "coreml_units_for", unit_choices.get)
    items = benchmark_v3.plan_model_speed_items(
        devices=DEVICES,
        winner_id="mps",
        store=store,
        precision="auto",
        tile=256,
        include_kandinsky=False,
    )
    assert {item.model_id for item in items if item.neural_engine} == {SPAN.model_id}


def test_the_phase_uses_the_requests_precision_and_tile_and_at_most_a_few_seconds(monkeypatch):
    store = FakeStore({SPAN.model_id})
    result, engine, _ = run_benchmark(
        monkeypatch,
        store=store,
        include_model_speeds=True,
        speed_precision="fp16",
        speed_tile=128,
    )
    rows = [r for r in result.to_dict()["model_speeds"] if r["model_id"] == SPAN.model_id]
    assert {r["tile"] for r in rows} == {128} and {r["precision"] for r in rows} == {"float16"}
    assert {row["requested_precision"] for row in rows} == {"fp16"}
    assert {load[2] for load in engine.loads if "span" in load[0]} == {"fp16"}
    # 0.2-0.4 s per pass: the timed part of a model stops by the 4 s cap.
    assert all(2 <= r["samples"] <= 21 for r in rows)


def test_kandinsky_is_timed_only_when_the_request_asks_for_it(monkeypatch):
    from localsr.core import speed_probe
    from localsr.core.model_catalog import PHOTO_MODEL_CATALOG

    kandinsky = PHOTO_MODEL_CATALOG[0]
    store = FakeStore({QUICK.model_id}, bundles={kandinsky.model_id})
    ran: list[str] = []

    class Runner:
        def __init__(self, *_a, **_k):
            pass

        def load(self, item, directory):
            return object()

        def run_one_tile(self, handle, item):
            ran.append(item.model_id)

        def resolved(self, handle):
            return "mps", "bfloat16"

    monkeypatch.setattr(speed_probe, "EngineKandinsky", Runner)
    result, _, _ = run_benchmark(monkeypatch, store=store, include_model_speeds=True)
    assert kandinsky.model_id not in {r["model_id"] for r in result.to_dict()["model_speeds"]}
    assert ran == []
    result, _, _ = run_benchmark(
        monkeypatch, store=store, include_model_speeds=True, include_kandinsky=True
    )
    rows = [r for r in result.to_dict()["model_speeds"] if r["model_id"] == kandinsky.model_id]
    assert ran == [kandinsky.model_id]
    assert len(rows) == 1 and rows[0]["unit"] == "tile1024" and rows[0]["status"] == "ok"


def test_a_cancel_during_the_phase_stops_the_benchmark(monkeypatch):
    store = FakeStore({QUICK.model_id, SPAN.model_id})
    clock = Clock()
    cancel = threading.Event()
    seen = []

    def stop_on_span(event):
        seen.append(event.stage)
        if ":span_photo_x4" in event.stage:
            cancel.set()

    quick = {"preset": "quick", "preset_label": "Quick", "model": QUICK, "model_path": "/models/q"}
    monkeypatch.setattr(benchmark_v3, "resolve_benchmark_preset_models", lambda **_k: ([quick], []))
    monkeypatch.setattr(
        benchmark_v3, "enumerate_benchmark_devices", lambda *_a: DEVICES[:1] + DEVICES[2:]
    )
    monkeypatch.setattr(benchmark_v3, "cpu_thread_counts", lambda: (4, 4))
    monkeypatch.setattr(benchmark_v3, "_cool_down", lambda *_a, **_k: "nominal")
    monkeypatch.setattr(benchmark_v3, "_thermal_state", lambda *_a: "nominal")
    monkeypatch.setattr(benchmark_v3, "_run_v3_builtin_cleanup", lambda **_k: None)
    monkeypatch.setattr(benchmark_v3, "MEASURE_TARGET_SECONDS", 0.5)
    monkeypatch.setattr(benchmark_v3, "WARMUP_MAX_SECONDS", 0.5)
    engine = ModelEngine(clock, cancel=cancel)
    engine.cancel_on_path = "/models/" + SPAN.filename
    with pytest.raises(InterruptedError):
        benchmark_v3.run_benchmark_v3(
            engine=engine,
            model_adapter=SimpleNamespace(
                inspect=lambda _p: SimpleNamespace(architecture="PULSE", scale=4)
            ),
            cancel_event=cancel,
            store=store,
            progress_callback=stop_on_span,
            clock=clock,
            include_model_speeds=True,
        )
    assert any(stage.startswith("models:") for stage in seen)


def bench_request(**extra):
    return {
        "job_id": "b1",
        "model_path": "/m/q",
        "model_id": QUICK.model_id,
        "model_name": QUICK.name,
        "device": "cpu",
        "workload": "v3",
        **extra,
    }


def test_the_request_can_skip_the_phase_ask_for_kandinsky_and_name_precision_and_tile():
    from localsr.worker.request_validation import InvalidRequest, validate_benchmark_request

    validate_benchmark_request(bench_request())
    validate_benchmark_request(
        bench_request(skip_model_speeds=True, include_kandinsky=True, precision="fp16", tile=512)
    )
    for bad in ({"precision": "fp8"}, {"tile": 8}, {"skip_model_speeds": "yes"}):
        with pytest.raises(InvalidRequest):
            validate_benchmark_request(bench_request(**bad))


def run_worker_benchmark(monkeypatch, tmp_path, **extra):
    from localsr.worker import server as module

    quick = {
        "preset": "quick",
        "preset_label": "Quick",
        "model": QUICK,
        "model_path": str(tmp_path / QUICK.filename),
    }
    monkeypatch.setattr(module, "send_message", lambda _event: None)
    monkeypatch.setattr(benchmark_v3, "resolve_benchmark_preset_models", lambda **_k: ([quick], []))
    monkeypatch.setattr("localsr.core.hardware.get_capability_report", lambda: {"devices": []})
    monkeypatch.setattr(benchmark_v3, "enumerate_benchmark_devices", lambda *_a: DEVICES)
    seen = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(to_dict=lambda: {"workload_version": "localsr-benchmark-v3"})

    monkeypatch.setattr(benchmark_v3, "run_benchmark_v3", fake_run)
    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        engine=SimpleNamespace(),
        model_adapter=SimpleNamespace(),
        model_store=SimpleNamespace(),
    )
    module.WorkerServer._run_benchmark_v3(worker, "b1", bench_request(**extra))
    return seen


def test_the_worker_runs_the_phase_by_default_and_passes_the_requests_options(
    monkeypatch, tmp_path
):
    seen = run_worker_benchmark(monkeypatch, tmp_path)
    assert seen["include_model_speeds"] is True and seen["include_kandinsky"] is False
    assert (seen["speed_precision"], seen["speed_tile"]) == ("auto", 256)
    seen = run_worker_benchmark(
        monkeypatch, tmp_path, include_kandinsky=True, precision="fp16", tile=512
    )
    assert seen["include_kandinsky"] is True
    assert (seen["speed_precision"], seen["speed_tile"]) == ("fp16", 512)
    seen = run_worker_benchmark(monkeypatch, tmp_path, skip_model_speeds=True)
    assert seen["include_model_speeds"] is False
