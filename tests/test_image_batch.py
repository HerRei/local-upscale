"""The Mac photo batch with real image files and fake Core ML runners."""

import itertools
import json
import os
import threading
import time
from types import SimpleNamespace

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from PIL import Image

from localsr.core.coreml_runtime import CORE_ML_GPU, NEURAL_ENGINE
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.worker import image_batch
from localsr.worker.image_batch import ImageBatchRunner, PowerSource, batch_settings, read_ac_power

pytestmark = pytest.mark.timeout(60)


def job(tmp_path, index, size=(19, 17)):
    source = tmp_path / f"{index}.png"
    if not source.exists():
        rng = np.random.default_rng(index)
        Image.fromarray(rng.integers(0, 256, (size[1], size[0], 3), dtype=np.uint8)).save(source)
    scratch = tmp_path / f"scratch-{index}"
    scratch.mkdir(exist_ok=True)
    return dict(
        job_id=str(index),
        image_path=str(source),
        model_path="span.pth",
        output_path=str(tmp_path / f"out-{index}.png"),
        output_format="png",
        device="mps",
        precision="fp32",
        tile_size=256,
        halo=16,
        jpeg_quality=98,
        preserve_metadata=True,
        safe_memory=True,
        neural_engine=True,
        preview_enabled=False,
        scratch_directory=str(scratch),
        output_temporary_directory=str(scratch),
    )


class Runner:
    """A native runner stand-in: nearest-neighbour 2x at a fixed input shape."""

    def __init__(self, unit, calls, behaviour):
        self.unit, self.calls, self.behaviour = unit, calls, behaviour

    def predict(self, inputs):
        image = inputs["image"]
        self.calls.append((self.unit, image.shape))
        output = F.interpolate(torch.from_numpy(np.array(image)), scale_factor=2, mode="nearest")
        return {"restored": self.behaviour(output, image) if self.behaviour else output}


class Setup:
    def __init__(
        self,
        tmp_path,
        architecture="SPAN",
        ac=True,
        lanes=True,
        behaviour=None,
        memory_budget=None,
    ):
        self.calls, self.messages, self.samples, self.order = [], [], [], []
        self.forgotten = []
        self.engine_notes = []
        self.lane_notes = []
        self.tmp_path = tmp_path
        self.cancel = threading.Event()
        test = self

        class Model:
            def set_cancel_event(self, event):
                test.order.append("cancel event")

            def batch_lanes(self, sample, shape, *, gpu):
                test.samples.append((tuple(sample.shape), shape, gpu))
                test.engine_notes.extend(test.lane_notes)
                if not lanes:
                    return []
                units = [NEURAL_ENGINE] * 2 + ([CORE_ML_GPU] * 2 if gpu else [])
                return [Runner(unit, test.calls, behaviour) for unit in units]

            def forget_batch_unit(self, unit):
                test.forgotten.append(unit)

        def load_model(*_args, **_kwargs):
            test.order.append("load")

        self.engine = SimpleNamespace(
            release_models_except=lambda keep: test.order.append(("release except", keep)),
            load_model=load_model,
            active_model=Model(),
            neural_engine_enabled=False,
            status_callback=None,
            take_notes=lambda: [test.engine_notes[:], test.engine_notes.clear()][0],
        )
        info = NormalizedModelInfo(architecture, 2, 3, 3, True, True, 1, 1, "span.pth", [])

        def inspect(path):
            test.order.append(("inspect", self.adapter.cancel_event, self.adapter.status_callback))
            return info

        self.adapter = SimpleNamespace(inspect=inspect, cancel_event=None, status_callback=None)
        self.power = PowerSource(read=ac if callable(ac) else (lambda: ac), interval=0)

        def emit(message):
            if message.__class__.__name__ == "JobStarted":
                test.order.append(("started", message.job_id))
            self.messages.append(json.loads(message.to_json()))

        self.runner = ImageBatchRunner(
            engine=self.engine,
            model_adapter=self.adapter,
            cancel_event=self.cancel,
            emit=emit,
            emit_preview=lambda _packet: None,
            power=self.power,
            memory_budget=memory_budget,
        )

    def run(self, jobs):
        return self.runner.run(jobs)

    def terminal(self):
        return sorted(
            (m["data"]["job_id"], m["type"])
            for m in self.messages
            if m["type"] in {"job_completed", "job_failed", "job_cancelled"}
        )

    def of(self, kind, job_id):
        return [
            m["data"] for m in self.messages if m["type"] == kind and m["data"]["job_id"] == job_id
        ]


def expected_output(path):
    pixels = np.array(Image.open(path))
    return pixels.repeat(2, axis=0).repeat(2, axis=1)


def test_each_photo_is_written_whole_with_its_own_progress_and_completion(tmp_path):
    setup = Setup(tmp_path)
    jobs = [job(tmp_path, i, size=(720 + 9 * i, 380)) for i in range(5)]
    started = time.monotonic()
    assert setup.run(jobs) == []
    wall = time.monotonic() - started
    assert setup.terminal() == [(str(i), "job_completed") for i in range(5)]
    for data in jobs:
        np.testing.assert_array_equal(
            np.array(Image.open(data["output_path"])), expected_output(data["image_path"])
        )
        assert len(setup.of("job_started", data["job_id"])) == 1
        progress = setup.of("progress", data["job_id"])
        assert progress[-1]["percentage"] == pytest.approx(100.0)
        assert progress[-1]["completed_tiles"] == progress[-1]["total_tiles"] == 6
        completed = setup.of("job_completed", data["job_id"])[0]
        assert completed["output_path"] == data["output_path"] and completed["notes"] == ""
        assert completed["inference_seconds"] > 0
        assert not list((tmp_path / f"scratch-{data['job_id']}").iterdir())
    # Elapsed times are each photo's share of the batch, so queue estimates add up.
    elapsed = [setup.of("job_completed", str(i))[0]["elapsed_seconds"] for i in range(5)]
    assert sum(elapsed) <= wall + 0.01
    # Every tile used the one fixed input shape, on both units.
    assert {shape for _, shape in setup.calls} == {(1, 3, 384, 384)}
    assert {unit for unit, _ in setup.calls} == {NEURAL_ENGINE, CORE_ML_GPU}
    assert setup.runner.lane_tile_counts == {
        NEURAL_ENGINE: sum(1 for unit, _ in setup.calls if unit == NEURAL_ENGINE),
        CORE_ML_GPU: sum(1 for unit, _ in setup.calls if unit == CORE_ML_GPU),
    }


def test_the_photos_of_a_batch_share_one_measured_speed(tmp_path):
    setup = Setup(tmp_path)
    ticks = itertools.count()
    setup.runner.clock = lambda: next(ticks) * 0.5
    jobs = [job(tmp_path, i, size=(720, 380)) for i in range(4)]
    assert setup.run(jobs) == []
    # The first photo measures the lanes' speed; the others start with it and do not say
    # "measuring" again.
    first = [m["estimated_remaining_seconds"] for m in setup.of("progress", "0")]
    later = [m["estimated_remaining_seconds"] for m in setup.of("progress", "2")]
    assert first[0] == 0
    assert all(estimate > 0 for estimate in later[:-1])
    assert later[-1] == 0 or later[-1] < later[0]


def test_the_first_photo_is_announced_before_the_model_loads(tmp_path):
    setup = Setup(tmp_path)
    setup.run([job(tmp_path, i) for i in range(3)])
    assert setup.order.index(("started", "0")) < setup.order.index("load")
    assert setup.order.index("load") < setup.order.index(("started", "1"))
    assert ("release except", {"span.pth"}) in setup.order
    assert setup.engine.neural_engine_enabled is True


def test_what_the_lanes_gave_up_is_in_the_notes_of_every_photo_they_finish(tmp_path):
    setup = Setup(tmp_path)
    note = "Running on the standard path: the faster one was not ready in time."
    setup.lane_notes = [note, "A second sentence."]
    setup.engine_notes.append("left over from an earlier job")
    assert setup.run([job(tmp_path, i) for i in range(3)]) == []
    for i in range(3):
        assert setup.of("job_completed", str(i))[0]["notes"] == f"{note} A second sentence."
    # Handed over once: the engine keeps nothing for the next job to find.
    assert setup.engine_notes == []


def test_the_checkpoint_read_of_a_batch_can_be_cancelled_and_reports_to_the_batch(tmp_path):
    setup = Setup(tmp_path)
    setup.adapter.status_callback = lambda message: setup.order.append("stale job's callback")
    setup.run([job(tmp_path, i) for i in range(2)])
    read = next(entry for entry in setup.order if entry[0] == "inspect")
    # Cancellable from the first read, and never reporting to an earlier job.
    assert read[1] is setup.cancel and read[2] is None
    assert "stale job's callback" not in setup.order
    # Once the first photo is announced, the adapter reports on the batch's current photo.
    assert setup.adapter.status_callback is setup.engine.status_callback
    assert setup.adapter.status_callback is not None


def test_battery_runs_the_neural_engine_lanes_only(tmp_path):
    setup = Setup(tmp_path, ac=False)
    assert setup.run([job(tmp_path, i) for i in range(3)]) == []
    # The GPU lanes are ready but idle, so they can join once the Mac is plugged in.
    assert [gpu for *_, gpu in setup.samples] == [True]
    assert {unit for unit, _ in setup.calls} == {NEURAL_ENGINE}
    assert setup.terminal() == [(str(i), "job_completed") for i in range(3)]


def test_gpu_lanes_join_a_batch_once_the_mac_is_plugged_in(tmp_path):
    power = {"ac": False}

    def plug_in(output, _image):
        power["ac"] = True
        time.sleep(0.005)
        return output

    setup = Setup(tmp_path, ac=lambda: power["ac"], behaviour=plug_in)
    assert setup.run([job(tmp_path, i, size=(800, 400)) for i in range(6)]) == []
    assert CORE_ML_GPU in {unit for unit, _ in setup.calls}
    assert setup.terminal() == [(str(i), "job_completed") for i in range(6)]


def test_large_outputs_save_one_at_a_time_within_the_memory_budget(tmp_path, monkeypatch):
    lock = threading.Lock()
    counts = {"now": 0, "peak": 0}
    real_save = image_batch.save_output
    # With room for several saves, each one waits (bounded) for a second save to start, so
    # the overlap does not depend on how fast the next photo is inferred on a busy machine.
    pair = {"wait": False, "started": threading.Event()}

    def counting_save(*args):
        with lock:
            counts["now"] += 1
            counts["peak"] = max(counts["peak"], counts["now"])
            if counts["now"] >= 2:
                pair["started"].set()
        if pair["wait"]:
            pair["started"].wait(timeout=2)
        else:
            time.sleep(0.05)
        try:
            real_save(*args)
        finally:
            with lock:
                counts["now"] -= 1

    monkeypatch.setattr(image_batch, "save_output", counting_save)
    # Each 19x17 photo saves a 38x34 output: 8 bytes per pixel is 10336 bytes.
    one = image_batch.save_bytes(38, 34, scale=2, output_scale=2, alpha=False)
    assert one == 8 * 38 * 34
    setup = Setup(tmp_path, memory_budget=one + one // 2)
    assert setup.run([job(tmp_path, i) for i in range(5)]) == []
    assert setup.terminal() == [(str(i), "job_completed") for i in range(5)]
    assert counts["peak"] == 1
    counts["peak"] = 0
    pair["wait"] = True
    roomy = Setup(tmp_path / "roomy", memory_budget=100 * one)
    (tmp_path / "roomy").mkdir()
    assert roomy.run([job(tmp_path / "roomy", i) for i in range(5)]) == []
    assert counts["peak"] >= 2


def test_save_memory_counts_the_copies_pillow_holds():
    native = 16128 * 12096  # a 12 MP photo at 4x
    assert image_batch.save_bytes(16128, 12096, 4, 4, alpha=False) == 8 * native
    # Downscaled to 2x: the resized copy; alpha: the RGBA image and the alpha plane.
    final = 8064 * 6048
    assert image_batch.save_bytes(16128, 12096, 4, 2, alpha=False) == 8 * native + 4 * final
    assert image_batch.save_bytes(16128, 12096, 4, 4, alpha=True) == 8 * native + 5 * native


def test_the_default_memory_budget_is_a_quarter_of_the_memory(monkeypatch):
    memory = SimpleNamespace(total=16 * 2**30)
    monkeypatch.setattr(image_batch.psutil, "virtual_memory", lambda: memory)
    assert image_batch.default_memory_budget() == 4 * 2**30

    def unavailable():
        raise OSError("no memory information")

    monkeypatch.setattr(image_batch.psutil, "virtual_memory", unavailable)
    assert image_batch.default_memory_budget() == 2 * 2**30


def test_the_first_photo_is_released_once_it_is_inferred(tmp_path, monkeypatch):
    import gc
    import weakref

    loaded = []

    class Recording(image_batch.ImageManager):
        def load(self, path):
            image = super().load(path)
            loaded.append(weakref.ref(image["tensor"]))
            return image

    monkeypatch.setattr(image_batch, "ImageManager", Recording)
    seen = {}
    real_save = image_batch.save_output

    def check_then_save(*args):
        # A photo saves after its last tile: its decoded input must be gone by then.
        if args[4]["job_id"] == "0":
            gc.collect()
            seen["first"] = loaded[0]() is not None
        real_save(*args)

    monkeypatch.setattr(image_batch, "save_output", check_then_save)
    setup = Setup(tmp_path)
    assert setup.run([job(tmp_path, i, size=(400, 400)) for i in range(4)]) == []
    assert seen == {"first": False}


def test_a_retried_tile_keeps_progress_in_range_and_its_lane_is_not_reused(tmp_path):
    failures = []

    def fail_once(output, _image):
        if not failures:
            failures.append(True)
            raise RuntimeError("Error computing NN outputs")
        return output

    setup = Setup(tmp_path, behaviour=fail_once)
    assert setup.run([job(tmp_path, i, size=(800, 400)) for i in range(3)]) == []
    assert setup.terminal() == [(str(i), "job_completed") for i in range(3)]
    for message in setup.messages:
        if message["type"] == "tile_update" and message["data"]["phase"] == "started":
            assert message["data"]["completed_tiles"] < message["data"]["total_tiles"]
    # The failed runner leaves the model's cache, so the next batch loads a fresh one.
    assert len(setup.forgotten) == 1


def test_batch_output_matches_the_normal_runner_for_a_real_convolution(tmp_path):
    """Halo, windows and stitching agree with the per-photo path, not only for pointwise fakes."""
    from localsr.core.inference import InferenceEngine

    torch.manual_seed(3)
    network = torch.nn.Sequential(
        torch.nn.Conv2d(3, 8, 3, padding=1),
        torch.nn.Tanh(),
        torch.nn.Conv2d(8, 12, 3, padding=1),
        torch.nn.PixelShuffle(2),
        torch.nn.Sigmoid(),
    ).eval()

    def convolve(_output, image):
        with torch.no_grad():
            return network(torch.from_numpy(np.array(image)))

    setup = Setup(tmp_path, behaviour=convolve)
    jobs = [job(tmp_path, i, size=(731, 389)) for i in range(2)]
    assert setup.run(jobs) == []
    info = NormalizedModelInfo("SPAN", 2, 3, 3, True, True, 1, 1, "span.pth", [])
    engine = InferenceEngine(model_adapter=None)
    engine._loaded_models["span.pth"] = (network, torch.device("cpu"), torch.float32)
    engine._loaded_backend_ids["span.pth"] = "cpu"
    engine._memory_cap_safe["cpu"] = False
    for data in jobs:
        manager = image_batch.ImageManager()
        normal = engine.process_image(
            manager.load(data["image_path"]),
            info,
            "span.pth",
            "cpu",
            "fp32",
            256,
            16,
            threading.Event(),
            lambda *_: None,
            safe_memory=False,
            temporary_directory=str(tmp_path),
        )
        try:
            expected = np.transpose(np.asarray(normal.get_array()), (1, 2, 0)).astype(int)
        finally:
            normal.cleanup()
        actual = np.array(Image.open(data["output_path"])).astype(int)
        assert actual.shape == expected.shape
        assert np.abs(actual - expected).max() <= 1


def test_the_gate_sample_is_a_real_tile_at_the_lane_shape(tmp_path):
    setup = Setup(tmp_path, architecture="FBCNN")
    setup.run([job(tmp_path, i) for i in range(2)])
    assert setup.samples == [((1, 3, 576, 576), (576, 576), True)]


def test_a_photo_that_fails_to_decode_or_save_fails_alone(tmp_path, monkeypatch):
    setup = Setup(tmp_path)
    jobs = [job(tmp_path, i) for i in range(6)]
    for index in (0, 2):
        bad = tmp_path / f"corrupt-{index}.png"
        bad.write_bytes(b"not an image")
        jobs[index]["image_path"] = str(bad)
    from localsr.core import image_io

    real_publish = image_io.publish_output

    def publish(source, destination, *args):
        if str(destination) == jobs[4]["output_path"]:
            raise OSError("disk full")
        real_publish(source, destination, *args)

    monkeypatch.setattr(image_io, "publish_output", publish)
    assert setup.run(jobs) == []
    assert setup.terminal() == [
        (str(i), "job_failed" if i in (0, 2, 4) else "job_completed") for i in range(6)
    ]
    assert "disk full" in setup.of("job_failed", "4")[0]["error_message"]
    assert not (tmp_path / "out-4.png").exists()
    assert not any(any((tmp_path / f"scratch-{i}").iterdir()) for i in range(6))


@pytest.mark.parametrize(
    "behaviour",
    [
        lambda output, _image: torch.full_like(output, float("nan")).half(),
        lambda output, _image: (output * 0 + 9).half(),  # SPAN's extreme values
    ],
    ids=["non-finite", "unstable-span"],
)
def test_a_photo_the_lanes_cannot_render_returns_to_the_normal_runner(tmp_path, behaviour):
    def only_photo_one(output, image):
        # Photo 1 is the only one whose pixels are all 1.
        return behaviour(output, image) if np.all(image == 1.0) else output

    setup = Setup(tmp_path, behaviour=only_photo_one)
    jobs = [job(tmp_path, i) for i in range(4)]
    Image.new("RGB", (19, 17), (255, 255, 255)).save(jobs[1]["image_path"])
    assert setup.run(jobs) == [jobs[1]]
    assert setup.terminal() == [(str(i), "job_completed") for i in (0, 2, 3)]
    assert not os.path.exists(jobs[1]["output_path"])
    assert not list((tmp_path / "scratch-1").iterdir())


def test_without_accepted_lanes_every_photo_keeps_the_normal_runner(tmp_path):
    setup = Setup(tmp_path, lanes=False)
    jobs = [job(tmp_path, i) for i in range(3)]
    assert setup.run(jobs) == jobs
    assert setup.terminal() == []


def test_a_corrupt_first_photo_fails_and_the_next_one_supplies_the_gate_tile(tmp_path):
    setup = Setup(tmp_path, lanes=False)
    jobs = [job(tmp_path, i) for i in range(3)]
    (tmp_path / "bad.png").write_bytes(b"broken")
    jobs[0]["image_path"] = str(tmp_path / "bad.png")
    assert setup.run(jobs) == jobs[1:]
    assert setup.terminal() == [("0", "job_failed")]
    assert len(setup.samples) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"device": "cpu"},
        {"neural_engine": False},
        # Each photo resolves its own size from its own pixels: the normal runner does that.
        {"target_size": {"max_width": 40}, "output_scale": None},
        {
            "stages": [
                {"kind": "restore", "model_id": "fix", "model_path": "fix.pth"},
                {"kind": "upscale", "model_id": "span", "model_path": "span.pth"},
            ]
        },
    ],
)
def test_fixes_and_other_routes_keep_the_normal_runner(tmp_path, change):
    data = job(tmp_path, 0)
    assert batch_settings(data) is not None
    data.update(change)
    assert batch_settings(data) is None


@pytest.mark.parametrize(
    "jobs",
    [
        lambda tmp: [job(tmp, 0)],
        lambda tmp: [job(tmp, 0), {**job(tmp, 1), "model_path": "other.pth"}],
        lambda tmp: [job(tmp, 0), {**job(tmp, 1), "halo": 32}],
        lambda tmp: [job(tmp, 0), {**job(tmp, 1), "device": "cpu"}],
    ],
    ids=["single", "two-models", "two-settings", "one-not-eligible"],
)
def test_photos_that_do_not_share_one_recipe_keep_the_normal_runner(tmp_path, jobs):
    setup = Setup(tmp_path)
    jobs = jobs(tmp_path)
    assert setup.run(jobs) == jobs
    assert setup.messages == [] and "load" not in setup.order


def test_an_architecture_the_neural_engine_does_not_run_keeps_the_normal_runner(tmp_path):
    setup = Setup(tmp_path, architecture="HAT")
    jobs = [job(tmp_path, i) for i in range(3)]
    assert setup.run(jobs) == jobs
    assert "load" not in setup.order


def test_cancel_before_the_batch_cancels_every_photo(tmp_path):
    setup = Setup(tmp_path)
    setup.cancel.set()
    jobs = [job(tmp_path, i) for i in range(4)]
    assert setup.run(jobs) == []
    assert setup.terminal() == [(str(i), "job_cancelled") for i in range(4)]
    assert not setup.calls


def test_cancel_during_the_batch_stops_and_cleans_every_photo(tmp_path):
    def cancel_on_photo_two(output, image):
        if np.all(image == 1.0):
            setup.cancel.set()
        return output

    setup = Setup(tmp_path, behaviour=cancel_on_photo_two)
    jobs = [job(tmp_path, i, size=(400, 400)) for i in range(6)]
    Image.new("RGB", (400, 400), (255, 255, 255)).save(jobs[2]["image_path"])
    assert setup.run(jobs) == []
    statuses = dict(setup.terminal())
    assert len(statuses) == 6
    assert all(statuses[str(i)] == "job_cancelled" for i in range(2, 6))
    for i in range(6):
        assert not list((tmp_path / f"scratch-{i}").iterdir())
        if statuses[str(i)] == "job_cancelled":
            assert not os.path.exists(jobs[i]["output_path"])


def test_the_power_source_is_read_at_most_once_per_interval():
    reads = []
    now = [0.0]

    def read():
        reads.append(now[0])
        return len(reads) == 1

    power = PowerSource(read=read, interval=5.0, clock=lambda: now[0])
    assert power.on_ac() is True
    now[0] = 4.9
    assert power.on_ac() is True
    now[0] = 5.0
    assert power.on_ac() is False
    assert reads == [0.0, 5.0]


@pytest.mark.parametrize(
    "stdout, expected",
    [
        ("Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged;\n", True),
        ("Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t80%;\n", False),
        ("unrecognized", False),
    ],
)
def test_only_positive_evidence_of_ac_power_enables_the_gpu_lane(monkeypatch, stdout, expected):
    monkeypatch.setattr(
        image_batch.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=stdout)
    )
    assert read_ac_power() is expected


def test_an_unreadable_power_source_counts_as_battery(monkeypatch):
    def fail(*_args, **_kwargs):
        raise OSError("pmset missing")

    monkeypatch.setattr(image_batch.subprocess, "run", fail)
    assert read_ac_power() is False


def test_a_photo_saved_without_a_tag_that_was_too_big_for_a_jpeg_says_so(tmp_path):
    source = tmp_path / "0.png"
    image = Image.fromarray(np.random.default_rng(0).integers(0, 256, (17, 19, 3), dtype=np.uint8))
    exif = image.getexif()
    exif[315] = "x" * 120_000
    image.save(source, exif=exif)
    photos = [job(tmp_path, index) for index in range(4)]
    for photo in photos:
        photo.update(output_format="jpg", output_path=str(tmp_path / f"out-{photo['job_id']}.jpg"))
    setup = Setup(tmp_path)
    assert setup.run(photos) == []
    done = {m["data"]["job_id"]: m["data"] for m in setup.messages if m["type"] == "job_completed"}
    assert "artist text was too long to fit a JPEG" in done["0"]["notes"]
    assert all(done[str(index)]["notes"] == "" for index in (1, 2, 3))
    assert Image.open(tmp_path / "out-0.jpg").getexif().get(315) is None


def test_photos_whose_output_format_cannot_work_are_refused_before_inference(tmp_path, monkeypatch):
    from localsr.core import target_size

    # A JPEG/PNG batch asked for DNG fails every photo before loading or inferring.
    dng_setup = Setup(tmp_path / "dng")
    (tmp_path / "dng").mkdir()
    dng_jobs = [
        {
            **job(tmp_path / "dng", index),
            "output_format": "dng",
            "output_bit_depth": 16,
            "output_path": str(tmp_path / "dng" / f"out-{index}.dng"),
        }
        for index in range(3)
    ]
    assert dng_setup.run(dng_jobs) == []
    assert dng_setup.calls == []
    assert "load" not in dng_setup.order
    assert dng_setup.terminal() == [(str(index), "job_failed") for index in range(3)]
    assert "camera RAW" in dng_setup.of("job_failed", "0")[0]["error_message"]

    # An unsupported bit depth for the format also fails before any inference.
    jpg16_setup = Setup(tmp_path / "jpg16")
    (tmp_path / "jpg16").mkdir()
    jpg16_jobs = [
        {
            **job(tmp_path / "jpg16", index),
            "output_format": "jpg",
            "output_bit_depth": 16,
            "output_path": str(tmp_path / "jpg16" / f"out-{index}.jpg"),
        }
        for index in range(2)
    ]
    assert jpg16_setup.run(jpg16_jobs) == []
    assert jpg16_setup.calls == []
    assert jpg16_setup.terminal() == [(str(index), "job_failed") for index in range(2)]
    assert "16-bit" in jpg16_setup.of("job_failed", "0")[0]["error_message"]

    # When only one photo in a batch exceeds the format's dimension limit, that photo is
    # refused before its tiles run while the valid photo finishes on the lanes.
    monkeypatch.setitem(target_size.FORMAT_MAX_EDGE, "webp", 50)
    edge_setup = Setup(tmp_path / "webp")
    (tmp_path / "webp").mkdir()
    edge_jobs = [
        {
            **job(tmp_path / "webp", 0, size=(19, 17)),
            "output_format": "webp",
            "output_path": str(tmp_path / "webp" / "out-0.webp"),
        },
        {
            **job(tmp_path / "webp", 1, size=(30, 20)),
            "output_format": "webp",
            "output_path": str(tmp_path / "webp" / "out-1.webp"),
        },
    ]
    assert edge_setup.run(edge_jobs) == []
    assert len(edge_setup.calls) == 1
    assert edge_setup.terminal() == [("0", "job_completed"), ("1", "job_failed")]
    assert "WebP" in edge_setup.of("job_failed", "1")[0]["error_message"]
    # Photo 1 failed before starting, so it does not emit JobStarted over a running photo.
    assert edge_setup.of("job_started", "1") == []

    # In a mixed RAW + raster batch asked for DNG, the RAW photo saves a DNG while the
    # raster photo is refused before any tile of it runs.
    from tests.test_dng_output import make_bayer_dng

    raw_dir = tmp_path / "mixed_dng"
    raw_dir.mkdir()
    raw_path = make_bayer_dng(raw_dir / "0.dng", width=128, height=128)
    mixed_setup = Setup(raw_dir)
    mixed_jobs = [
        {
            **job(raw_dir, 0),
            "image_path": str(raw_path),
            "output_format": "dng",
            "output_bit_depth": 16,
            "output_path": str(raw_dir / "out-0.dng"),
        },
        {
            **job(raw_dir, 1),
            "output_format": "dng",
            "output_bit_depth": 16,
            "output_path": str(raw_dir / "out-1.dng"),
        },
    ]
    assert mixed_setup.run(mixed_jobs) == []
    assert len(mixed_setup.calls) == 1
    assert mixed_setup.terminal() == [("0", "job_completed"), ("1", "job_failed")]
    assert (raw_dir / "out-0.dng").is_file()
    assert "camera RAW" in mixed_setup.of("job_failed", "1")[0]["error_message"]


def test_interrupted_first_photo_decode_cancels_the_batch_instead_of_failing(tmp_path, monkeypatch):
    def interrupted_load(_self, _path, **_kwargs):
        raise InterruptedError("cancelled inside load")

    monkeypatch.setattr(image_batch.ImageManager, "load", interrupted_load)
    setup = Setup(tmp_path)
    jobs = [job(tmp_path, index) for index in range(3)]
    assert setup.run(jobs) == []
    assert setup.calls == []
    assert setup.terminal() == [(str(index), "job_cancelled") for index in range(3)]


def test_a_stop_for_one_photo_of_a_batch_that_cannot_run_hands_the_others_back(tmp_path):
    """No photo can be saved as a 16-bit JPEG. A stop for photo 1 while photo 0 fails cancels
    only photo 1; photo 2 goes back to the normal runner, which reports it."""
    setup = Setup(tmp_path)
    jobs = [
        {**job(tmp_path, index), "output_format": "jpg", "output_bit_depth": 16}
        for index in range(3)
    ]
    emit = setup.runner.emit

    def emit_and_stop(message):
        emit(message)
        if message.__class__.__name__ == "JobFailed":
            setup.cancel.set()

    setup.runner.emit = emit_and_stop
    setup.runner.stopped = lambda job_id: job_id == "1"
    assert setup.run(jobs) == [jobs[2]]
    assert setup.calls == []
    assert setup.terminal() == [("0", "job_failed"), ("1", "job_cancelled")]


def test_overlapping_photo_preview_warning_keeps_its_own_job_id(tmp_path, monkeypatch):
    """A live-preview failure on photo 0 after photo 1 has announced still warns for photo 0."""
    import localsr.core.live_preview as live_preview

    job1_started = threading.Event()
    warning_emitted = threading.Event()
    photo0_tile_started = threading.Event()

    # Photo 0 has 2 tiles (width > core=352); hold its second tile until photo 1 starts,
    # and make live preview encoding fail on photo 0 after photo 1 has taken focus.
    tile_index = itertools.count()

    def slow_for_overlap(output, _image):
        if next(tile_index) == 0:
            photo0_tile_started.set()
            job1_started.wait(timeout=5)
        return output

    setup = Setup(tmp_path, behaviour=slow_for_overlap)
    orig_emit = setup.runner.emit

    def watch_emit(message):
        orig_emit(message)
        if message.__class__.__name__ == "JobStarted" and message.job_id == "1":
            job1_started.set()
        elif message.__class__.__name__ == "LivePreviewWarning":
            warning_emitted.set()

    setup.runner.emit = watch_emit

    orig_encode = live_preview.encode_preview_jpeg

    def failing_encode(pixels, max_dimension, quality):
        # Photo 0 has height 100 -> 2x tile height 200; photo 1 has height 17 -> 34.
        if pixels.shape[1] == 200:
            job1_started.wait(timeout=5)
            raise ValueError("broken preview frame")
        return orig_encode(pixels, max_dimension, quality)

    monkeypatch.setattr(live_preview, "encode_preview_jpeg", failing_encode)

    orig_save = image_batch.save_output

    def wait_for_warning_then_save(manager, writer, image, info, data, cancel):
        if str(data["job_id"]) == "0":
            warning_emitted.wait(timeout=5)
        return orig_save(manager, writer, image, info, data, cancel)

    monkeypatch.setattr(image_batch, "save_output", wait_for_warning_then_save)

    jobs = [
        {**job(tmp_path, 0, size=(700, 100)), "preview_enabled": True},
        {**job(tmp_path, 1, size=(19, 17)), "preview_enabled": True},
    ]
    assert setup.run(jobs) == []
    assert setup.terminal() == [("0", "job_completed"), ("1", "job_completed")]
    warnings = [m["data"] for m in setup.messages if m["type"] == "live_preview_warning"]
    assert warnings, "expected a live_preview_warning from photo 0"
    assert all(w["job_id"] == "0" and "broken preview frame" in w["message"] for w in warnings), (
        warnings
    )


def _read_raw_fits_f32(path) -> np.ndarray:
    """Decode raw BITPIX=-32 FITS physical pixel values without re-normalizing."""
    from localsr.core.fits_io import read_fits_header

    raw_bytes = path.read_bytes()
    header = read_fits_header(raw_bytes, name=path.name)
    assert header.bitpix == -32
    payload = np.frombuffer(
        raw_bytes[header.data_offset : header.data_offset + header.data_bytes], dtype=">f4"
    )
    if header.mono:
        arr = payload.reshape((header.height, header.width))
    else:
        arr = payload.reshape((3, header.height, header.width)).transpose(1, 2, 0)
    if header.row_order == "BOTTOM-UP":
        arr = arr[::-1]
    return np.ascontiguousarray(arr, dtype=np.float32)


def test_overlapped_fits_save_matches_synchronous_numerical_values_and_metadata(tmp_path):
    """Overlapped batch FITS saves preserve physical float values, mono flag, and header cards."""
    from localsr.core.fits_io import read_fits_header, write_fits
    from localsr.core.inference import InferenceEngine
    from localsr.protocol.messages import JobCompleted
    from localsr.worker.image_job import ImageJobRunner, SavePipeline
    from localsr.worker.request_validation import validate_image_job

    class _IdentityModel(torch.nn.Module):
        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return x

    def _card(keyword: str, value: object) -> bytes:
        key = keyword.ljust(8)[:8]
        if isinstance(value, str):
            quoted = f"'{value:<8s}'" if len(value) < 8 else f"'{value}'"
            body = f"{key}= {quoted:<20s}"
        else:
            body = f"{key}= {value:>20.10G}"
        return body.encode("ascii").ljust(80, b" ")[:80]

    source_pixels = np.tile(np.array([0.0, 1000.0, 65535.0], dtype=np.float32), (8, 4)).astype(
        np.float32
    )
    src = tmp_path / "float_adu.fits"
    write_fits(
        src,
        source_pixels,
        header_cards=[_card("OBJECT", "M42 Orion"), _card("EXPTIME", 180.0)],
        mono=True,
        row_order="BOTTOM-UP",
    )

    info = NormalizedModelInfo("Identity", 1, 3, 3, True, False, 1, 1, "identity.pth", [])
    adapter = SimpleNamespace(
        inspect=lambda _path: info,
        load=lambda _path, _dev, _prec: (_IdentityModel().eval(), info),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
        allow_unverified_checkpoints=True,
        approved_checkpoint=None,
    )
    engine = InferenceEngine(adapter)

    def _run(name: str, *, overlap: bool) -> tuple[list[object], object, list[dict]]:
        out = tmp_path / f"{name}.fits"
        scratch = tmp_path / f"scratch-{name}"
        scratch.mkdir(exist_ok=True)
        emitted: list[object] = []
        captured_images: list[dict] = []
        pipeline = SavePipeline() if overlap else None
        if pipeline is not None:
            orig_submit = pipeline.submit

            def _record_submit(task):
                captured_images.append(dict(task.image))
                orig_submit(task)

            pipeline.submit = _record_submit  # type: ignore[method-assign]

        runner = ImageJobRunner(
            engine=engine,
            model_adapter=adapter,
            cancel_event=threading.Event(),
            emit=emitted.append,
            emit_preview=lambda _pkt: None,
            preview_factory=lambda *a, **k: SimpleNamespace(
                close=lambda: None, submit=lambda **_: False
            ),
            save_pipeline=pipeline,
            overlap_save=overlap,
        )
        data = {
            "job_id": f"job-{name}",
            "image_path": str(src),
            "model_path": "identity.pth",
            "output_path": str(out),
            "scratch_directory": str(scratch),
            "output_temporary_directory": str(scratch),
            "output_format": "fits",
            "device": "cpu",
            "tile_size": 64,
            "halo": 4,
            "precision": "fp32",
            "jpeg_quality": 98,
            "preserve_metadata": True,
            "safe_memory": False,
            "preview_enabled": False,
            "output_scale": 1,
        }
        validate_image_job(data)
        try:
            runner.run(str(data["job_id"]), data)
        finally:
            if pipeline is not None:
                pipeline.close()
        return emitted, out, captured_images

    sync_events, sync_out, _ = _run("sync", overlap=False)
    ovl_events, ovl_out, captured = _run("overlap", overlap=True)

    assert any(isinstance(m, JobCompleted) for m in sync_events), sync_events
    assert any(isinstance(m, JobCompleted) for m in ovl_events), ovl_events

    sync_raw = _read_raw_fits_f32(sync_out)
    ovl_raw = _read_raw_fits_f32(ovl_out)
    assert np.allclose(sync_raw, source_pixels, atol=1e-2)
    assert np.allclose(ovl_raw, source_pixels, atol=1e-2)
    assert np.allclose(ovl_raw, sync_raw, atol=1e-5)

    assert len(captured) == 1
    assert "fits_header" in captured[0]
    assert captured[0].get("fits_mono") is True
    assert captured[0].get("fits_value_range") == (0.0, 65535.0)
    assert "tensor" not in captured[0] and "pixels" not in captured[0]

    sync_hdr = read_fits_header(sync_out)
    ovl_hdr = read_fits_header(ovl_out)
    assert ovl_hdr.mono is True and sync_hdr.mono is True
    assert ovl_hdr.row_order == sync_hdr.row_order == "BOTTOM-UP"
    ovl_text = b"".join(ovl_hdr.cards).decode("ascii")
    assert "M42 Orion" in ovl_text and "EXPTIME" in ovl_text


def test_fits_batch_stays_off_parallel_lanes_and_serializes_overlapped_saves_at_budget(
    tmp_path, monkeypatch
):
    """FITS batches bypass Mac parallel encoders and serialize overlapped saves at budget."""
    import localsr.worker.image_job as image_job_module
    from localsr.core import disk_space
    from localsr.core.fits_io import write_fits
    from localsr.core.inference import InferenceEngine
    from localsr.protocol.messages import JobCompleted
    from localsr.worker.image_job import ImageJobRunner, SavePipeline
    from localsr.worker.request_validation import validate_image_job

    class _IdentityModel(torch.nn.Module):
        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return x

    pixels = np.full((100, 100, 3), 0.25, dtype=np.float32)
    sources = []
    for index in range(2):
        src = tmp_path / f"src-{index}.fits"
        write_fits(src, pixels)
        sources.append(src)

    # 1. FITS batches must stay off ImageBatchRunner's parallel Mac encoder path.
    lane_jobs = []
    for index, src in enumerate(sources):
        scratch = tmp_path / f"lane-scratch-{index}"
        scratch.mkdir()
        lane_jobs.append(
            {
                **job(tmp_path, index),
                "image_path": str(src),
                "output_path": str(tmp_path / f"lane-out-{index}.fits"),
                "output_format": "fits",
                "output_bit_depth": 16,
                "scratch_directory": str(scratch),
                "output_temporary_directory": str(scratch),
            }
        )
    assert batch_settings(lane_jobs[0]) is None
    lane_setup = Setup(tmp_path)
    assert lane_setup.run(lane_jobs) == lane_jobs
    assert lane_setup.calls == []
    assert "load" not in lane_setup.order

    # 2. SavePipeline applies the FITS float-buffer estimate and serializes combined saves.
    info = NormalizedModelInfo("Identity", 1, 3, 3, True, False, 1, 1, "identity.pth", [])
    adapter = SimpleNamespace(
        inspect=lambda _path: info,
        load=lambda _path, _dev, _prec: (_IdentityModel().eval(), info),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
        allow_unverified_checkpoints=True,
        approved_checkpoint=None,
    )
    engine = InferenceEngine(adapter)

    fits_need = disk_space.save_memory_bytes(100 * 100, 100 * 100, "fits", bit_depth=16)
    assert fits_need >= 36 * 100 * 100

    # Budget between old 32 B/px (320 KB) and real FITS need (>=360 KB): single save must not overlap.
    tight_avail = (32 * 100 * 100 + 20_000) * 4
    monkeypatch.setattr(
        image_job_module.psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=tight_avail, total=16 * 1024**3),
    )
    tight_pipeline = SavePipeline()
    submitted_tight: list[str] = []
    orig_tight_submit = tight_pipeline.submit
    tight_pipeline.submit = lambda task: (
        submitted_tight.append(task.job_id),
        orig_tight_submit(task),
    )  # type: ignore[method-assign]
    tight_events: list[object] = []
    tight_scratch = tmp_path / "tight-scratch"
    tight_scratch.mkdir()
    tight_data = {
        "job_id": "tight-0",
        "image_path": str(sources[0]),
        "model_path": "identity.pth",
        "output_path": str(tmp_path / "tight-0.fits"),
        "scratch_directory": str(tight_scratch),
        "output_temporary_directory": str(tight_scratch),
        "output_format": "fits",
        "output_bit_depth": 16,
        "device": "cpu",
        "tile_size": 128,
        "halo": 4,
        "precision": "fp32",
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": False,
        "preview_enabled": False,
        "output_scale": 1,
    }
    validate_image_job(tight_data)
    try:
        ImageJobRunner(
            engine=engine,
            model_adapter=adapter,
            cancel_event=threading.Event(),
            emit=tight_events.append,
            emit_preview=lambda _pkt: None,
            preview_factory=lambda *a, **k: SimpleNamespace(
                close=lambda: None, submit=lambda **_: False
            ),
            save_pipeline=tight_pipeline,
            overlap_save=True,
        ).run("tight-0", tight_data)
    finally:
        tight_pipeline.close()
    assert any(isinstance(m, JobCompleted) for m in tight_events), tight_events
    assert submitted_tight == []

    # Budget holds 1.5x one FITS save: photo 0 overlaps, but photo 1 drains before inferring
    # because combined allocation (2x) exceeds the budget.
    combined_avail = int(fits_need * 1.5) * 4
    monkeypatch.setattr(
        image_job_module.psutil,
        "virtual_memory",
        lambda: SimpleNamespace(available=combined_avail, total=16 * 1024**3),
    )
    save0_done = threading.Event()
    infer1_saw_save0_done = {"ok": False}
    real_save_output = image_job_module.save_output

    def delayed_save(manager, writer, image, mod_info, data, cancel_event, preview=None):
        if data["job_id"] == "comb-0":
            time.sleep(0.05)
        result = real_save_output(manager, writer, image, mod_info, data, cancel_event, preview)
        if data["job_id"] == "comb-0":
            save0_done.set()
        return result

    monkeypatch.setattr(image_job_module, "save_output", delayed_save)
    orig_process = engine.process_image
    process_calls = [0]

    def watch_process(*args, **kwargs):
        process_calls[0] += 1
        if process_calls[0] == 2:
            infer1_saw_save0_done["ok"] = save0_done.is_set()
        return orig_process(*args, **kwargs)

    monkeypatch.setattr(engine, "process_image", watch_process)

    comb_pipeline = SavePipeline()
    submitted_comb: list[str] = []
    orig_comb_submit = comb_pipeline.submit
    comb_pipeline.submit = lambda task: (submitted_comb.append(task.job_id), orig_comb_submit(task))  # type: ignore[method-assign]
    comb_events: list[object] = []
    try:
        for index, src in enumerate(sources):
            scratch = tmp_path / f"comb-scratch-{index}"
            scratch.mkdir()
            data = {
                **tight_data,
                "job_id": f"comb-{index}",
                "image_path": str(src),
                "output_path": str(tmp_path / f"comb-{index}.fits"),
                "scratch_directory": str(scratch),
                "output_temporary_directory": str(scratch),
            }
            ImageJobRunner(
                engine=engine,
                model_adapter=adapter,
                cancel_event=threading.Event(),
                emit=comb_events.append,
                emit_preview=lambda _pkt: None,
                preview_factory=lambda *a, **k: SimpleNamespace(
                    close=lambda: None, submit=lambda **_: False
                ),
                save_pipeline=comb_pipeline,
                overlap_save=(index == 0),
            ).run(f"comb-{index}", data)
    finally:
        comb_pipeline.close()
    assert submitted_comb == ["comb-0"]
    assert infer1_saw_save0_done["ok"] is True
    completed_ids = [m.job_id for m in comb_events if isinstance(m, JobCompleted)]
    assert completed_ids == ["comb-0", "comb-1"]


def test_direct_auto_depth_batch_preserves_16bit_values_and_keeps_resolved_batches_fast(
    tmp_path, monkeypatch
):
    """Direct unresolved/inconsistent depth batches route to the normal runner before disk
    planning and preserve 16-bit values; resolved desktop batches keep the parallel lane route."""
    from localsr.core.image_io_16bit import read_png_16, write_png_16
    from localsr.core.inference import InferenceEngine
    from localsr.protocol.messages import JobCompleted
    from localsr.worker.image_job import ImageJobRunner
    from localsr.worker.request_validation import validate_image_job

    # 40000 is not a multiple of 257 (nearest 8-bit values are 39835 and 40092).
    non_8bit_value = 40_000
    assert non_8bit_value % 257 != 0

    src_paths = []
    for index in range(2):
        src = tmp_path / f"src16-{index}.png"
        write_png_16(src, np.full((17, 19, 3), non_8bit_value, dtype=np.uint16))
        src_paths.append(src)

    # Direct worker request with numeric default output_bit_depth=8 and photo_bit_depth="auto".
    auto_jobs = []
    for index, src in enumerate(src_paths):
        scratch = tmp_path / f"auto-scratch-{index}"
        scratch.mkdir()
        item = {
            **job(tmp_path, index),
            "job_id": f"auto-{index}",
            "image_path": str(src),
            "output_path": str(tmp_path / f"auto-out-{index}.png"),
            "output_format": "png",
            "output_bit_depth": 8,
            "photo_bit_depth": "auto",
            "scratch_directory": str(scratch),
            "output_temporary_directory": str(scratch),
        }
        validate_image_job(item)
        auto_jobs.append(item)

    # Inconsistent numeric vs photo_bit_depth combinations must also fall back before disk planning.
    inconsistent_16 = [{**item, "photo_bit_depth": "16"} for item in auto_jobs]
    inconsistent_8 = [
        {**item, "output_bit_depth": 16, "photo_bit_depth": "8"} for item in auto_jobs
    ]
    for candidate in (auto_jobs[0], inconsistent_16[0], inconsistent_8[0]):
        validate_image_job(candidate)
        assert batch_settings(candidate) is None

    auto_setup = Setup(tmp_path)
    monkeypatch.setattr(
        auto_setup.runner,
        "_encoders_that_fit",
        lambda *_a, **_k: pytest.fail("batch disk planning must not run for unresolved depths"),
    )
    returned = auto_setup.run(auto_jobs)
    assert returned == auto_jobs
    assert auto_setup.calls == []
    assert auto_setup.run(inconsistent_16) == inconsistent_16
    assert auto_setup.run(inconsistent_8) == inconsistent_8

    # The normal runner processes the returned direct auto-depth jobs and preserves 40000.
    class _Nearest2xModel(torch.nn.Module):
        def forward(self, x: torch.Tensor) -> torch.Tensor:
            return F.interpolate(x, scale_factor=2, mode="nearest")

    info = NormalizedModelInfo("SPAN", 2, 3, 3, True, False, 1, 1, "span.pth", [])
    adapter = SimpleNamespace(
        inspect=lambda _path: info,
        load=lambda _path, _dev, _prec: (_Nearest2xModel().eval(), info),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
        allow_unverified_checkpoints=True,
        approved_checkpoint=None,
    )
    engine = InferenceEngine(adapter)
    normal_events: list[object] = []
    for item in returned:
        cpu_item = {**item, "device": "cpu"}
        ImageJobRunner(
            engine=engine,
            model_adapter=adapter,
            cancel_event=threading.Event(),
            emit=normal_events.append,
            emit_preview=lambda _pkt: None,
            preview_factory=lambda *a, **k: SimpleNamespace(
                close=lambda: None, submit=lambda **_: False
            ),
        ).run(str(cpu_item["job_id"]), cpu_item)
        decoded = read_png_16(item["output_path"])
        assert decoded is not None, f"expected 16-bit PNG for {item['output_path']}"
        pixels_out, _ = decoded
        assert pixels_out.dtype == np.uint16
        assert abs(int(pixels_out[0, 0, 0]) - non_8bit_value) <= 1
    assert len([m for m in normal_events if isinstance(m, JobCompleted)]) == 2

    # Correctly resolved desktop batches (output_bit_depth=16, no photo_bit_depth) stay on the
    # optimized parallel Mac lane route and preserve the 16-bit value too.
    resolved_dir = tmp_path / "resolved"
    resolved_dir.mkdir()
    resolved_jobs = []
    for index, src in enumerate(src_paths):
        scratch = resolved_dir / f"scratch-{index}"
        scratch.mkdir()
        item = {
            **job(resolved_dir, index),
            "job_id": f"res-{index}",
            "image_path": str(src),
            "output_path": str(resolved_dir / f"out-{index}.png"),
            "output_format": "png",
            "output_bit_depth": 16,
            "scratch_directory": str(scratch),
            "output_temporary_directory": str(scratch),
        }
        validate_image_job(item)
        assert batch_settings(item) is not None
        resolved_jobs.append(item)

    resolved_setup = Setup(resolved_dir)
    assert resolved_setup.run(resolved_jobs) == []
    assert len(resolved_setup.calls) >= 2
    assert resolved_setup.terminal() == [("res-0", "job_completed"), ("res-1", "job_completed")]
    for item in resolved_jobs:
        decoded = read_png_16(item["output_path"])
        assert decoded is not None
        pixels_out, _ = decoded
        assert pixels_out.dtype == np.uint16
        assert abs(int(pixels_out[0, 0, 0]) - non_8bit_value) <= 1
