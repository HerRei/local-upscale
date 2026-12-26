"""Benchmark v3: time-based cleanup and the optional, unscored model-speeds phase."""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from test_speed_probe import Clock, FakeEngine

from localsr.core import benchmark_v3
from localsr.core.model_catalog import (
    CATALOG_BY_ID,
    CATALOG_REVISION,
    PHOTO_MODEL_CATALOG,
    ModelStore,
)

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


class FakeStore(ModelStore):
    def __init__(self, root, installed, bundles=()):
        super().__init__(root)
        self.installed = set(installed)
        self.bundles = set(bundles)
        for model_id in self.installed:
            self.path_for(CATALOG_BY_ID[model_id]).touch()
        for model in PHOTO_MODEL_CATALOG:
            if model.model_id in self.bundles:
                self.bundle_dir_for(model).mkdir(exist_ok=True)
                for file in model.files:
                    self.bundle_file_path(model, file).touch()

    def is_installed(self, model):
        return model.model_id in self.installed

    def is_bundle_installed(self, model):
        return model.model_id in self.bundles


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


def run_benchmark(
    monkeypatch, *, store, clock=None, cancel_event=None, progress_callback=None, **options
):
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
    # Core ML runs every model here; the phase asks per checkpoint (coreml_units_for_checkpoint).
    monkeypatch.setattr(
        "localsr.core.coreml_runtime.coreml_units_for", lambda arch: (benchmark_v3.NEURAL_ENGINE,)
    )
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

    def progress(update):
        events.append(update)
        if progress_callback is not None:
            progress_callback(update)

    result = benchmark_v3.run_benchmark_v3(
        engine=engine,
        model_adapter=adapter,
        cancel_event=cancel_event or threading.Event(),
        store=store,
        progress_callback=progress,
        clock=clock,
        **options,
    )
    return result, engine, events


def test_the_phase_is_off_unless_asked_and_the_result_then_has_no_list(monkeypatch, tmp_path):
    result, _, _ = run_benchmark(monkeypatch, store=FakeStore(tmp_path, {QUICK.model_id}))
    assert "model_speeds" not in result.to_dict()


def test_model_speed_result_carries_the_checkpoint_digest_for_share_filtering(
    monkeypatch, tmp_path
):
    streamed = []
    result, _, _ = run_benchmark(
        monkeypatch,
        store=FakeStore(tmp_path, {QUICK.model_id}),
        include_model_speeds=True,
        model_speed_callback=streamed.append,
    )
    rows = result.to_dict()["model_speeds"]
    assert rows and rows == streamed
    assert all(row["status"] == "ok" and row["model_id"] == QUICK.model_id for row in rows)
    assert all(row.get("model_sha256") == QUICK.sha256 for row in rows)
    assert all(row.get("catalog_revision") == CATALOG_REVISION for row in rows)


def test_successful_unverified_model_speed_has_no_checkpoint_digest(monkeypatch, tmp_path):
    from localsr.core.speed_probe import ProbeItem

    custom = ProbeItem.from_request(
        {
            "model_id": QUICK.model_id,
            "kind": "tiled",
            "device": "mps",
            "precision": "auto",
            "path": "/models/custom.pth",
            "model_sha256": QUICK.sha256,
            "catalog_revision": CATALOG_REVISION,
        }
    )
    monkeypatch.setattr(benchmark_v3, "plan_model_speed_items", lambda *_a, **_k: [custom])
    result, engine, _ = run_benchmark(
        monkeypatch, store=FakeStore(tmp_path, set()), include_model_speeds=True
    )
    (row,) = result.to_dict()["model_speeds"]
    assert row["status"] == "ok"
    assert engine.loads[-1][0] == custom.path
    assert row.get("model_sha256") is None
    assert row.get("catalog_revision") is None


def test_failed_timing_has_no_checkpoint_digest(monkeypatch, tmp_path):
    process_frame = ModelEngine.process_frame

    def process(engine, **kwargs):
        if SPAN.filename in engine.current:
            raise RuntimeError("could not time this route")
        return process_frame(engine, **kwargs)

    monkeypatch.setattr(ModelEngine, "process_frame", process)
    result, _, _ = run_benchmark(
        monkeypatch, store=FakeStore(tmp_path, {SPAN.model_id}), include_model_speeds=True
    )
    rows = result.to_dict()["model_speeds"]
    assert rows and all(row["status"] == "failed" for row in rows)
    assert all(row.get("model_sha256") is None for row in rows)


def test_a_checkpoint_changed_after_planning_has_no_digest(monkeypatch, tmp_path):
    contents = b"catalog weights"
    model = replace(QUICK, size_bytes=len(contents), sha256=hashlib.sha256(contents).hexdigest())
    store = ModelStore(tmp_path)
    path = store.path_for(model)
    path.write_bytes(contents)
    monkeypatch.setattr(benchmark_v3, "MODEL_CATALOG", (model,))

    def progress(update):
        if update.stage.startswith("models:") and update.event == "started":
            replacement = tmp_path / "replacement"
            replacement.write_bytes(b"changed weights")
            replacement.replace(path)

    result, _, _ = run_benchmark(
        monkeypatch, store=store, include_model_speeds=True, progress_callback=progress
    )
    rows = result.to_dict()["model_speeds"]
    assert rows and all(row["status"] == "ok" for row in rows)
    assert all(row.get("model_sha256") is None for row in rows)
    result, _, _ = run_benchmark(monkeypatch, store=store, include_model_speeds=True)
    assert result.to_dict()["model_speeds"] == []


def test_kandinsky_bundle_digest_matches_the_host_and_ignores_file_order():
    from localsr.core import model_catalog

    bundle = PHOTO_MODEL_CATALOG[0]
    expected = "404eb3855947839a6fba2b0db821648eebdfb7bcd92b92fca8a1bfb8a3972b97"
    assert model_catalog.bundle_digest(bundle) == expected
    assert model_catalog.bundle_digest(replace(bundle, files=bundle.files[::-1])) == expected


def test_the_phase_times_installed_models_on_the_recommended_device_and_the_neural_engine(
    monkeypatch, tmp_path
):
    store = FakeStore(tmp_path, {QUICK.model_id, SPAN.model_id, DDCOLOR.model_id})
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
    assert payload["workload_version"] == "localsr-benchmark-v3.1"
    scored = {d["preset"] for d in payload["device_results"]}
    assert scored == {"quick"}
    json.dumps(payload, allow_nan=False)


def test_the_model_speed_phase_only_adds_real_neural_engine_routes(monkeypatch, tmp_path):
    from localsr.core.coreml_runtime import CORE_ML_GPU, NEURAL_ENGINE

    gpu_only = CATALOG_BY_ID["realplksr_nomoswebphoto_x4"]
    shared = CATALOG_BY_ID["denoise_realplksr_1x"]
    store = FakeStore(tmp_path, {SPAN.model_id, gpu_only.model_id, shared.model_id})
    unit_choices = {
        SPAN.architecture: (NEURAL_ENGINE, CORE_ML_GPU),
        gpu_only.architecture: (CORE_ML_GPU,),
    }
    monkeypatch.setattr(
        benchmark_v3,
        "coreml_units_for_checkpoint",
        lambda _model_id, architecture, shared_tile_statistics=False: (
            () if shared_tile_statistics else unit_choices.get(architecture, ())
        ),
    )
    items = benchmark_v3.plan_model_speed_items(
        devices=DEVICES,
        winner_id="mps",
        store=store,
        precision="auto",
        tile=256,
        include_kandinsky=False,
    )
    assert {item.model_id for item in items if item.neural_engine} == {SPAN.model_id}


def test_the_model_speed_phase_times_on_the_neural_engine_what_jobs_run_there(
    monkeypatch, tmp_path
):
    """The catalog names RealPLKSR and RealESRGAN differently from the checkpoints; the
    Benchmark must still time the Neural Engine row of every model a job runs there."""
    from localsr.core import coreml_runtime

    monkeypatch.setattr(coreml_runtime, "coreml_available", lambda: True)
    monkeypatch.delenv(coreml_runtime.DISABLE_ENV, raising=False)
    best = CATALOG_BY_ID["realplksr_nomoswebphoto_x4"]
    esrgan = CATALOG_BY_ID["realesrgan_x4plus"]
    shared = CATALOG_BY_ID["denoise_realplksr_1x"]
    hat = CATALOG_BY_ID["hat_s_x4"]
    store = FakeStore(
        tmp_path, {SPAN.model_id, best.model_id, esrgan.model_id, shared.model_id, hat.model_id}
    )
    items = benchmark_v3.plan_model_speed_items(
        devices=DEVICES,
        winner_id="mps",
        store=store,
        precision="auto",
        tile=256,
        include_kandinsky=False,
    )
    assert {item.model_id for item in items if item.neural_engine} == {
        SPAN.model_id,
        best.model_id,
        esrgan.model_id,
    }


def test_the_phase_uses_the_requests_precision_and_tile_and_at_most_a_few_seconds(
    monkeypatch, tmp_path
):
    store = FakeStore(tmp_path, {SPAN.model_id})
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


def test_kandinsky_is_timed_only_when_the_request_asks_for_it(monkeypatch, tmp_path):
    from localsr.core import speed_probe
    from localsr.core.model_catalog import PHOTO_MODEL_CATALOG

    kandinsky = PHOTO_MODEL_CATALOG[0]
    store = FakeStore(tmp_path, {QUICK.model_id}, bundles={kandinsky.model_id})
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
    assert rows[0].get("model_sha256") == (
        "404eb3855947839a6fba2b0db821648eebdfb7bcd92b92fca8a1bfb8a3972b97"
    )
    assert rows[0].get("catalog_revision") == CATALOG_REVISION


def test_a_cancel_during_the_phase_stops_the_benchmark(monkeypatch, tmp_path):
    store = FakeStore(tmp_path, {QUICK.model_id, SPAN.model_id})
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
    engine.cancel_on_path = str(store.path_for(SPAN))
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


def test_model_speed_callback_reports_each_row_between_its_stage_updates(monkeypatch, tmp_path):
    seen = []
    rows = []

    def progress(update):
        if update.stage.startswith("models:"):
            seen.append((update.event, update.stage.rsplit(":", 1)[1]))

    def measured(row):
        rows.append(row)
        seen.append(("measured", row["model_id"]))

    result, _, _ = run_benchmark(
        monkeypatch,
        store=FakeStore(tmp_path, {SPAN.model_id, DDCOLOR.model_id}),
        include_model_speeds=True,
        progress_callback=progress,
        model_speed_callback=measured,
    )
    assert rows == result.to_dict()["model_speeds"]
    assert len(rows) == 3
    assert seen == [
        (event, row["model_id"]) for row in rows for event in ("started", "measured", "completed")
    ]


def test_cancelling_during_the_third_measurement_keeps_only_the_first_two(monkeypatch, tmp_path):
    cancel = threading.Event()
    started = []
    rows = []
    passes_on_third = 0
    process_frame = ModelEngine.process_frame

    def progress(update):
        if update.stage.startswith("models:") and update.event == "started":
            started.append(update.stage)

    def process(engine, **kwargs):
        nonlocal passes_on_third
        if len(started) == 3:
            passes_on_third += 1
            if passes_on_third == 2:
                cancel.set()
                raise InterruptedError("cancelled during timing")
        return process_frame(engine, **kwargs)

    monkeypatch.setattr(ModelEngine, "process_frame", process)
    with pytest.raises(InterruptedError, match="benchmark cancelled"):
        run_benchmark(
            monkeypatch,
            store=FakeStore(tmp_path, {SPAN.model_id, DDCOLOR.model_id}),
            include_model_speeds=True,
            cancel_event=cancel,
            progress_callback=progress,
            model_speed_callback=rows.append,
        )
    assert len(started) == 3 and passes_on_third == 2
    assert [row["model_id"] for row in rows] == [stage.rsplit(":", 1)[1] for stage in started[:2]]
    assert all(row["status"] == "ok" for row in rows)


def test_model_speed_warmup_forwards_live_tiles_and_preview(monkeypatch, tmp_path):
    from localsr.core.tiling import generate_tiles

    events = []
    passes = []
    process_frame = ModelEngine.process_frame

    def process(engine, **kwargs):
        callback = kwargs.get("tile_callback")
        if "span" not in engine.current:
            return process_frame(engine, **kwargs)
        passes.append(callback is not None)
        if callback is None:
            return process_frame(engine, **kwargs)
        side = kwargs["img_tensor"].shape[1]
        size = kwargs["tile_size"]
        tile = next(generate_tiles(side, side, size, kwargs["halo"], 4))
        callback("started", tile, None, 0, 4, side * 4, side * 4, size)
        out = process_frame(engine, **kwargs)
        callback(
            "completed", tile, out[:, : tile.out_h, : tile.out_w], 1, 4, side * 4, side * 4, size
        )
        return out

    def tile_callback(model, device, scene, scale, phase, _tile, pixels, done, count, *_rest):
        if model["model"].model_id == SPAN.model_id:
            events.append((phase, device["id"], scene.scene_id))
            assert (scale, done, count) == (4, int(phase == "completed"), 4)
            assert (pixels is not None) == (phase == "completed")

    def preview_callback(render):
        if render["model_name"] == SPAN.name:
            events.append(("preview", render["device"], render["scene_id"]))
            assert render["input_width"] == 256 and render["output_width"] == 1024
            assert render["output_data_url"].startswith("data:image/jpeg;base64,")

    monkeypatch.setattr(ModelEngine, "process_frame", process)
    run_benchmark(
        monkeypatch,
        store=FakeStore(tmp_path, {SPAN.model_id}),
        include_model_speeds=True,
        speed_tile=128,
        tile_callback=tile_callback,
        preview_callback=preview_callback,
    )
    assert events == [
        (phase, device, "probe-2x2")
        for device in ("mps", "neural-engine")
        for phase in ("reset", "started", "completed", "preview")
    ]
    assert len(passes) > 2 and sum(passes) == 2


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


def run_worker_benchmark(monkeypatch, tmp_path, *, on_run=None, messages=None, **extra):
    from localsr.worker import server as module

    quick = {
        "preset": "quick",
        "preset_label": "Quick",
        "model": QUICK,
        "model_path": str(tmp_path / QUICK.filename),
    }

    def send_message(event):
        if messages is not None:
            messages.append(json.loads(event.to_json()))

    monkeypatch.setattr(module, "send_message", send_message)
    monkeypatch.setattr(benchmark_v3, "resolve_benchmark_preset_models", lambda **_k: ([quick], []))
    monkeypatch.setattr("localsr.core.hardware.get_capability_report", lambda: {"devices": []})
    monkeypatch.setattr(benchmark_v3, "enumerate_benchmark_devices", lambda *_a: DEVICES)
    seen = {}

    def fake_run(**kwargs):
        seen.update(kwargs)
        if on_run is not None:
            on_run(kwargs, quick)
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


def test_the_worker_sends_model_tiles_previews_and_measurements_before_completion(
    monkeypatch, tmp_path
):
    messages = []
    measurement = {"model_id": QUICK.model_id, "device": "mps", "status": "ok"}
    preview = {"device": "mps", "scene_id": "probe-2x2", "model_name": QUICK.name}

    def on_run(callbacks, model):
        scene = SimpleNamespace(scene_id="probe-2x2")
        callbacks["tile_callback"](
            model, DEVICES[2], scene, 4, "reset", None, None, 0, 4, 1024, 1024, 128
        )
        callbacks["preview_callback"](preview)
        callbacks["model_speed_callback"](measurement)

    run_worker_benchmark(monkeypatch, tmp_path, on_run=on_run, messages=messages)
    assert [message["type"] for message in messages] == [
        "benchmark_started",
        "benchmark_tile",
        "benchmark_preview",
        "benchmark_model_speed",
        "benchmark_completed",
    ]
    assert messages[1]["data"]["model_name"] == QUICK.name
    assert messages[2]["data"] == {"job_id": "b1", "render": preview}
    assert messages[3]["data"] == {"job_id": "b1", "measurement": measurement}
