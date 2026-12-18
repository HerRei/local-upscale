"""The unscored architecture sweep (benchmark_sweep.py): what it times, in which order, what it
sends, and that it leaves nothing behind."""

from __future__ import annotations

import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from localsr.core import benchmark_sweep, speed_probe
from localsr.core.coreml_runtime import NEURAL_ENGINE
from localsr.core.model_catalog import MODEL_CATALOG

CPU = {"id": "cpu", "type": "cpu", "base_device_id": "cpu", "name": "CPU"}
MPS = {"id": "mps", "type": "mps", "base_device_id": "mps", "name": "GPU"}
NE = {
    "id": "neural-engine",
    "type": "coreml",
    "base_device_id": "mps",
    "name": "Neural Engine",
    "neural_engine": True,
}

TINY = {
    "architecture": "SPAN",
    "scale": 4,
    "halo": 16,
    "relative_time": 0.086,
    "shared_tile_statistics": False,
    "digest": "a" * 64,
    "entries": [{"name": "w", "shape": [4, 4], "scale": 0.5, "offset": 0.0}],
    "models": ["span_photo_x4"],
}
HEAVY = {
    **TINY,
    "architecture": "HAT",
    "relative_time": 19.0,
    "digest": "b" * 64,
    "models": ["hat_l_x4_imagenet"],
}


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


@pytest.fixture
def two_profiles(monkeypatch):
    monkeypatch.setattr(
        benchmark_sweep,
        "profiles",
        lambda: {"sweep_revision": 1, "profiles": {"hat_b": HEAVY, "span_a": TINY}},
    )
    monkeypatch.setattr(benchmark_sweep, "fits_memory", lambda profile, device: True)


def score_rows(best_seconds=7.683):
    return [
        {
            "preset": "best",
            "device": "mps",
            "seconds_per_input_mp": best_seconds,
            "recommended": True,
        },
        {"preset": "quick", "device": "mps", "seconds_per_input_mp": 0.6, "recommended": True},
    ]


def context(clock, engine):
    return SimpleNamespace(
        engine=engine,
        model_adapter=SimpleNamespace(),
        cancel_event=threading.Event(),
        clock=clock,
        started_at=0.0,
        stage_index=10,
        emit=lambda *args, **kwargs: None,
    )


def test_cheapest_profiles_first_and_the_neural_engine_only_where_core_ml_takes_it(two_profiles):
    items = benchmark_sweep.plan(score_rows(), [CPU, MPS, NE])
    assert [(i.model_id, i.neural_engine) for i in items] == [
        ("arch-span_a", False),
        ("arch-span_a", True),
        ("arch-hat_b", False),
    ]
    assert all(i.device == "mps" and i.precision == "auto" and i.kind == "tiled" for i in items)


def test_sweep_rows_carry_the_profile_digest_and_no_file_is_left(
    two_profiles, monkeypatch, tmp_path
):
    clock = Clock()
    seen_paths = []
    released = []
    engine = SimpleNamespace(
        neural_engine_enabled=True,
        active_model=SimpleNamespace(model=SimpleNamespace(active_unit=NEURAL_ENGINE)),
        release_model=released.append,
    )

    def fake_probe(item, job_id, *, resolve, clock, **kwargs):
        path = Path(resolve(item))
        assert path.exists()
        seen_paths.append(path)
        clock_owner.now += 3.0
        return speed_probe._row(
            item, job_id, speed_probe.OK, backend="mps", precision="float16", seconds=0.5, samples=4
        )

    clock_owner = clock
    monkeypatch.setattr(speed_probe, "probe_item", fake_probe)
    sent = []
    result = benchmark_sweep.run_sweep(
        context(clock, engine),
        score_rows(best_seconds=30.0),
        [CPU, MPS, NE],
        model_speed_callback=sent.append,
        work_directory=tmp_path,
    )
    assert result["sweep_revision"] == benchmark_sweep.SWEEP_REVISION
    # HAT-L would take about 250 s on this computer: left out, it keeps its catalog estimate.
    assert [(r["model_id"], r["neural_engine"]) for r in sent] == [
        ("arch-span_a", False),
        ("arch-span_a", True),
    ]
    assert all(r["model_sha256"] == "a" * 64 for r in sent)
    assert all(r["requested_precision"] == "auto" and "job_id" not in r for r in sent)
    assert result["model_speeds"] == sent
    # One file per profile, reused by the Neural Engine route, then deleted with its folder.
    assert len(set(seen_paths)) == 1
    assert not any(p.exists() for p in seen_paths)
    assert list(tmp_path.iterdir()) == []
    assert released == [str(seen_paths[0])]
    assert engine.neural_engine_enabled is True


def test_a_neural_engine_row_that_ran_elsewhere_is_not_a_time(two_profiles, monkeypatch, tmp_path):
    clock = Clock()
    engine = SimpleNamespace(
        neural_engine_enabled=True,
        active_model=SimpleNamespace(model=SimpleNamespace(active_unit="CPU_AND_GPU")),
        release_model=lambda path: None,
    )
    monkeypatch.setattr(
        speed_probe,
        "probe_item",
        lambda item, job_id, **kwargs: speed_probe._row(
            item, job_id, speed_probe.OK, seconds=0.5, samples=4
        ),
    )
    sent = []
    benchmark_sweep.run_sweep(
        context(clock, engine),
        score_rows(),
        [CPU, MPS, NE],
        model_speed_callback=sent.append,
        work_directory=tmp_path,
    )
    neural = [r for r in sent if r["neural_engine"]]
    assert neural and all(
        r["status"] == speed_probe.FAILED and r["seconds"] is None for r in neural
    )
    assert all("model_sha256" not in r for r in neural)


def test_no_budget_left_means_no_sweep(two_profiles, monkeypatch, tmp_path):
    clock = Clock()
    clock.now = benchmark_sweep.TOTAL_SECONDS
    monkeypatch.setattr(speed_probe, "probe_item", lambda *a, **k: pytest.fail("timed"))
    ctx = context(clock, SimpleNamespace(neural_engine_enabled=False, release_model=print))
    result = benchmark_sweep.run_sweep(ctx, score_rows(), [CPU, MPS], work_directory=tmp_path)
    assert result["model_speeds"] == []


def test_profiles_cover_every_model_the_sweep_can_time():
    found = {m for p in benchmark_sweep.profiles()["profiles"].values() for m in p["models"]}
    eligible = {
        m.model_id
        for m in MODEL_CATALOG
        if m.stage in {"upscale", "deblock", "restore"}
        and not m.filename.endswith(".onnx")
        and m.architecture not in {"DDColor"}
    }
    assert eligible <= found
    for profile_id, profile in benchmark_sweep.profiles()["profiles"].items():
        assert profile_id.replace("_", "").isalnum() and profile_id == profile_id.lower()
        assert len(profile["digest"]) == 64
        # Only layout buffers keep values; nothing trained into a checkpoint is shipped.
        kept = [entry["name"] for entry in profile["entries"] if "values" in entry]
        assert not [
            name
            for name in kept
            if name.endswith((".running_mean", ".running_var", ".num_batches_tracked"))
            or not any(word in name for word in ("position", "rpe", "init_pos", "index"))
        ], (profile_id, kept)


def test_a_buffer_the_architecture_reads_keeps_its_values():
    """DAT reads its window size from a buffer's values, so a profile keeps small buffers."""
    from localsr.core import synthetic_weights as sw

    entries = [
        {"name": "rpe", "shape": [2, 2], "dtype": "float32", "values": [0.0, -3.0, 3.0, 7.0]},
        {"name": "index", "shape": [3], "dtype": "int64"},
        {"name": "w", "shape": [2, 2], "scale": 0.5, "offset": 0.0},
    ]
    state = sw.build_state(entries)
    assert state["rpe"].tolist() == [[0.0, -3.0], [3.0, 7.0]]
    assert state["index"].dtype.name == "int64" and not state["index"].any()
    assert state["w"].shape == (2, 2) and state["w"].dtype.name == "float32"
