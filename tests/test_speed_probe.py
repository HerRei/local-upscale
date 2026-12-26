"""speed_probe_v1: timing installed models on a fake clock, with tiny fake models."""

from __future__ import annotations

import json
import threading
from types import SimpleNamespace

import numpy as np
import pytest
import torch

from localsr.core import speed_probe
from localsr.core.speed_probe import ProbeItem, run_speed_probe


class GpuRouteRejected(RuntimeError):
    """Named like the engine's own refusal of a GPU route."""


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class FakeEngine:
    """A model that costs ``pass_seconds`` per pass on the fake clock and ``load_seconds`` to load."""

    def __init__(self, clock: Clock, *, pass_seconds=0.5, load_seconds=3.0, cancel=None) -> None:
        self.clock = clock
        self.pass_seconds = pass_seconds
        self.load_seconds = load_seconds
        self.neural_engine_enabled = True
        self.loads: list[tuple[str, str, str, bool]] = []
        self.passes: list[tuple[int, int]] = []
        self.reject: set[str] = set()
        self.cancel = cancel
        self.cancel_on_path: str | None = None
        self.active_model = SimpleNamespace()
        self.seen_ne: list[bool] = []

    def load_model(self, path, device, precision, _info):
        if path in self.reject:
            raise GpuRouteRejected("The GPU gave different results.")
        self.clock.now += self.load_seconds
        self.loads.append((path, device, precision, self.neural_engine_enabled))
        self.current = path
        return torch.device("cpu"), torch.float32

    def backend_of(self, path):
        return ("mps+coreml" if self.neural_engine_enabled else "mps", "float16")

    def process_frame(self, **kwargs):
        if self.cancel is not None and self.current == self.cancel_on_path:
            self.cancel.set()
            raise InterruptedError("cancelled")
        tensor = kwargs["img_tensor"]
        self.passes.append((tensor.shape[1], kwargs["tile_size"]))
        self.clock.now += self.pass_seconds
        return np.zeros((3, tensor.shape[1] * 4, tensor.shape[2] * 4), dtype=np.uint8)


def adapter(architecture="PULSE", scale=4):
    return SimpleNamespace(
        inspect=lambda _path: SimpleNamespace(architecture=architecture, scale=scale)
    )


def item(model_id="m1", **kw):
    base = {"kind": "tiled", "device": "mps", "precision": "fp32", "path": f"/m/{model_id}.pth"}
    return ProbeItem(model_id=model_id, **{**base, **kw})


def run(items, engine, clock, *, resolve=None, kandinsky=None, cancel=None, adapter_=None):
    sent: list[dict] = []
    count, cancelled = run_speed_probe(
        items,
        "probe-1",
        engine=engine,
        model_adapter=adapter_ or adapter(),
        resolve=resolve or (lambda it: it.bundle or it.path),
        kandinsky=kandinsky,
        cancel_event=cancel or threading.Event(),
        send_item=sent.append,
        clock=clock,
    )
    return sent, count, cancelled


def test_an_item_times_the_cold_load_a_warm_pass_and_passes_until_three_and_two_seconds():
    clock = Clock()
    engine = FakeEngine(clock, pass_seconds=0.5, load_seconds=3.0)
    (row,), count, cancelled = run([item(tile=128, halo=8)], engine, clock)
    assert (count, cancelled) == (1, False)
    assert row["status"] == "ok" and row["unit"] == "out_mp"
    assert row["load_seconds"] == pytest.approx(3.0)
    # 1 warm pass + timed passes until >= 3 passes and >= 2 s: 4 passes of 0.5 s.
    assert row["samples"] == 4 and len(engine.passes) == 5
    assert all(side == 256 and tile == 128 for side, tile in engine.passes)  # a 2 x 2 tile scene
    out_mp = (256 * 4) ** 2 / 1e6
    assert row["seconds"] == pytest.approx(0.5 / out_mp, rel=1e-3)
    assert (row["tile"], row["halo"]) == (128, 8)
    assert (row["backend"], row["precision"]) == ("mps", "float16")
    assert row["cv_percent"] == 0.0


def test_the_timed_passes_stop_at_the_cap_whatever_the_count():
    clock = Clock()
    engine = FakeEngine(clock, pass_seconds=3.0)
    (row,), _, _ = run([item()], engine, clock)
    # A pass of 3 s: the cap of 8 s is passed after the third timed pass; never a fourth.
    assert row["samples"] == 3 and len(engine.passes) == 4


def test_a_pass_longer_than_the_cap_is_the_one_sample():
    clock = Clock()
    engine = FakeEngine(clock, pass_seconds=20.0)
    (row,), _, _ = run([item()], engine, clock)
    assert row["samples"] == 1 and len(engine.passes) == 1
    assert row["cv_percent"] is None


def test_a_fixed_size_model_times_one_run():
    clock = Clock()
    engine = FakeEngine(clock, pass_seconds=0.4)
    (row,), _, _ = run(
        [item("ddcolor", kind="fixed")], engine, clock, adapter_=adapter("DDColor", scale=1)
    )
    assert row["status"] == "ok" and row["unit"] == "run"
    assert row["samples"] == 1 and len(engine.passes) == 2  # warm + the one run
    assert row["seconds"] == pytest.approx(0.4)
    assert engine.passes[0][0] == 512


def test_a_rejected_gpu_route_is_reported_for_that_item_only():
    clock = Clock()
    engine = FakeEngine(clock)
    engine.reject.add("/m/bad.pth")
    rows, count, cancelled = run([item("bad"), item("good")], engine, clock)
    assert count == 2 and not cancelled
    assert [r["status"] for r in rows] == ["route_rejected", "ok"]
    assert "same result" in rows[0]["reason"]
    assert rows[0]["seconds"] is None and rows[0]["samples"] == 0


def test_a_file_that_is_not_there_is_missing_and_nothing_is_loaded():
    clock = Clock()
    engine = FakeEngine(clock)

    def resolve(it):
        if it.model_id == "gone":
            raise FileNotFoundError(it.path)
        return it.path

    rows, _, _ = run([item("gone"), item("here")], engine, clock, resolve=resolve)
    assert [r["status"] for r in rows] == ["missing", "ok"]
    assert "not installed" in rows[0]["reason"]
    assert [load[0] for load in engine.loads] == ["/m/here.pth"]


def test_a_failing_model_is_a_row_and_the_next_one_still_runs():
    clock = Clock()
    engine = FakeEngine(clock)

    def failing_adapter_inspect(path):
        if "broken" in path:
            raise ValueError("unreadable checkpoint")
        return SimpleNamespace(architecture="PULSE", scale=4)

    rows, _, _ = run(
        [item("broken"), item("fine")],
        engine,
        clock,
        adapter_=SimpleNamespace(inspect=failing_adapter_inspect),
    )
    assert [r["status"] for r in rows] == ["failed", "ok"]
    assert "unreadable checkpoint" in rows[0]["reason"]


def test_cancel_keeps_the_items_already_sent():
    clock = Clock()
    cancel = threading.Event()
    engine = FakeEngine(clock, cancel=cancel)
    engine.cancel_on_path = "/m/c.pth"
    rows, count, cancelled = run(
        [item("a"), item("b"), item("c"), item("d")], engine, clock, cancel=cancel
    )
    assert cancelled and count == 2
    assert [r["model_id"] for r in rows] == ["a", "b"]
    assert "/m/d.pth" not in [load[0] for load in engine.loads]


def test_the_neural_engine_flag_reaches_the_load_and_is_put_back():
    clock = Clock()
    engine = FakeEngine(clock)
    rows, _, _ = run(
        [item("ne", neural_engine=True), item("gpu", neural_engine=False)], engine, clock
    )
    assert [load[3] for load in engine.loads] == [True, False]
    assert [(r["neural_engine"], r["backend"]) for r in rows] == [
        (True, "mps+coreml"),
        (False, "mps"),
    ]
    assert engine.neural_engine_enabled is True


class FakeKandinsky:
    def __init__(self, clock: Clock, *, refuse: str | None = None) -> None:
        self.clock = clock
        self.refuse = refuse
        self.loaded: list[str] = []
        self.tiles: list[int] = []

    def load(self, it, directory):
        if self.refuse:
            raise type("KandinskyRefused", (RuntimeError,), {})(self.refuse)
        self.clock.now += 40.0
        self.loaded.append(directory)
        return object()

    def run_one_tile(self, _handle, it):
        self.clock.now += 28.7
        self.tiles.append(it.factor)

    def resolved(self, _handle):
        return "mps", "bfloat16"


def test_kandinsky_runs_exactly_one_tile_at_the_plans_factor():
    clock = Clock()
    engine = FakeEngine(clock)
    runner = FakeKandinsky(clock)
    kand = ProbeItem(
        "kandinsky_imagesr_2_q8", "kandinsky", "mps", "auto", bundle="/m/kand", factor=2
    )
    (row,), _, _ = run([kand], engine, clock, kandinsky=runner)
    assert runner.tiles == [2] and runner.loaded == ["/m/kand"]
    assert engine.loads == [] and engine.passes == []
    assert row["unit"] == "tile1024" and row["samples"] == 1
    assert row["seconds"] == pytest.approx(28.7) and row["load_seconds"] == pytest.approx(40.0)
    assert (row["backend"], row["precision"]) == ("mps", "bfloat16")


def test_a_refused_kandinsky_admission_is_a_route_rejection_with_its_own_words():
    clock = Clock()
    runner = FakeKandinsky(clock, refuse="Kandinsky needs a Mac with at least 16 GB of memory.")
    kand = ProbeItem("kandinsky_imagesr_2_q8", "kandinsky", "mps", "auto", bundle="/m/kand")
    (row,), _, _ = run([kand], FakeEngine(clock), clock, kandinsky=runner)
    assert row["status"] == "route_rejected" and "16 GB" in row["reason"]


def test_an_item_message_has_the_documented_fields():
    from localsr.protocol.messages import SpeedProbeDone, SpeedProbeItem

    clock = Clock()
    (row,), _, _ = run([item()], FakeEngine(clock), clock)
    data = json.loads(SpeedProbeItem(**row).to_json())
    assert data["type"] == "speed_probe_item"
    assert set(data["data"]) == {
        "job_id", "model_id", "device", "backend", "precision", "tile", "halo", "unit",
        "seconds", "samples", "cv_percent", "load_seconds", "status", "reason", "neural_engine",
    }  # fmt: skip
    done = json.loads(SpeedProbeDone(job_id="probe-1", items=1).to_json())
    assert done == {
        "type": "speed_probe_done",
        "data": {"job_id": "probe-1", "items": 1, "cancelled": False},
    }


def test_speed_probe_module_name_is_the_one_the_worker_imports():
    assert speed_probe.CAP_SECONDS == 8.0 and speed_probe.MIN_PASSES == 3


def test_a_real_tiny_model_is_timed_through_the_real_engine(tmp_path):
    """The engine's own load and tiled pass (no fakes), on a tiny PULSE with random weights."""
    from safetensors.torch import save_file

    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter
    from localsr.image_models.pulse import PULSE

    torch.manual_seed(0)
    network = PULSE(dim=16, scale=4, n_blocks=2).eval()
    path = tmp_path / "tiny.safetensors"
    save_file({k: v.contiguous() for k, v in network.state_dict().items()}, str(path))
    adapter_ = ModelAdapter(allow_unverified_checkpoints=True)
    engine = InferenceEngine(adapter_)
    ticks = iter(range(10_000))
    # A clock that moves 0.7 s per reading: the loop's own stop rules are what is tested.
    rows, count, cancelled = run(
        [item("tiny", path=str(path), device="cpu", precision="fp32", tile=64, halo=4)],
        engine,
        lambda: next(ticks) * 0.7,
        adapter_=adapter_,
    )
    assert (count, cancelled) == (1, False)
    (row,) = rows
    assert row["status"] == "ok", row["reason"]
    assert row["unit"] == "out_mp" and row["samples"] >= 1 and row["seconds"] > 0
    assert row["backend"] and row["load_seconds"] > 0
