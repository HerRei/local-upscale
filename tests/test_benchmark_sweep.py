"""The unscored architecture sweep (benchmark_sweep.py): what it times, in which order, what it
sends, and that it leaves nothing behind."""

from __future__ import annotations

import os
import subprocess
import sys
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
    monkeypatch.setattr(benchmark_sweep, "probe_tile", lambda profile, device: 256)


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


# Run in a child process: the NAFNet stand-ins are 0.3 and 0.5 GB of weights, and a test
# worker would hold that memory for the rest of the run.
GUARD_CHILD = """
import sys

import spandrel
import torch

from localsr.core import benchmark_sweep
from localsr.core import synthetic_weights as sw
from localsr.core.benchmark_v4_spec import Scene, scene_tensor
from localsr.core.inference import _nafnet_unstable
from localsr.core.model_adapter import MODEL_REGISTRY

chosen = [
    p for p in benchmark_sweep.profiles()["profiles"].values() if p["architecture"] == sys.argv[1]
]
assert chosen
source = scene_tensor(Scene("guard", 96, 96, 96)).unsqueeze(0)
for profile in chosen:
    state = {k: torch.from_numpy(v) for k, v in sw.build_state(profile["entries"]).items()}
    model = spandrel.ModelLoader(registry=MODEL_REGISTRY).load_from_state_dict(state).model
    del state
    with torch.inference_mode():
        output = model.eval().float()(source)
    del model
    assert not bool(_nafnet_unstable(output, source)), profile["models"]
print("ok", len(chosen))
"""


@pytest.mark.parametrize("architecture", ["NAFNet"])
def test_a_stand_in_passes_the_output_guard_a_real_job_runs(architecture):
    """The engine refuses NAFNet output that adds faint patterns (inference._nafnet_unstable);
    a stand-in it refuses is retried with more context and then reported as failed, never timed.
    """
    child = subprocess.run(
        [sys.executable, "-c", GUARD_CHILD, architecture],
        env=dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src")),
        capture_output=True,
        text=True,
        timeout=280,
    )
    assert child.returncode == 0, child.stderr[-4000:]
    assert child.stdout.strip().splitlines()[-1].startswith("ok ")


GIB = 1024**3


def test_a_profile_is_timed_on_the_largest_tile_whose_measured_peak_fits(monkeypatch):
    """HAT-L's weights are 160 MB, but timing it on a 256 px tile takes over 6 GB."""
    memory = SimpleNamespace(total=8 * GIB, available=6 * GIB)
    monkeypatch.setattr(benchmark_sweep.psutil, "virtual_memory", lambda: memory)
    tile = benchmark_sweep.probe_tile
    assert tile({**TINY, "peak_bytes": {"256": 1 * GIB, "128": GIB // 2}}, "mps") == 256
    assert tile({**HEAVY, "peak_bytes": {"256": 4 * GIB, "128": 1 * GIB}}, "mps") == 128
    assert tile({**HEAVY, "peak_bytes": {"256": 6 * GIB, "128": 3 * GIB}}, "mps") is None
    memory.total, memory.available = 32 * GIB, 20 * GIB
    assert tile({**HEAVY, "peak_bytes": {"256": 4 * GIB, "128": 1 * GIB}}, "mps") == 256
    # A profile without a measured peak is not guessed at.
    assert tile(TINY, "mps") is None


def test_every_shipped_profile_carries_its_measured_peak_per_tile():
    for profile_id, profile in benchmark_sweep.profiles()["profiles"].items():
        peaks = profile.get("peak_bytes") or {}
        for tile in benchmark_sweep.PROBE_TILES:
            assert isinstance(peaks.get(str(tile)), int) and peaks[str(tile)] > 0, profile_id


def test_the_sweep_first_hands_back_the_scores_memory(two_profiles, monkeypatch, tmp_path):
    clock = Clock()
    calls = []
    engine = SimpleNamespace(
        neural_engine_enabled=False,
        release_model=lambda path: calls.append(("release", path)),
        release_under_memory_pressure=lambda: calls.append(("free all", None)),
    )
    monkeypatch.setattr(
        benchmark_sweep, "_clear_device_cache", lambda device: calls.append(("cache", str(device)))
    )

    def fake_probe(item, job_id, **kwargs):
        calls.append(("probe", item.model_id))
        tiles.append(item.tile)
        return speed_probe._row(item, job_id, speed_probe.OK, seconds=0.5, samples=4)

    tiles = []
    monkeypatch.setattr(
        benchmark_sweep, "probe_tile", lambda profile, device: 128 if profile is HEAVY else 256
    )

    monkeypatch.setattr(speed_probe, "probe_item", fake_probe)
    benchmark_sweep.run_sweep(
        context(clock, engine), score_rows(), [CPU, MPS], work_directory=tmp_path
    )
    assert calls[:2] == [("free all", None), ("cache", "mps")]
    # After each profile its model goes and the device's cache is emptied before the next one.
    first = calls.index(("probe", "arch-span_a"))
    assert calls[first + 1][0] == "release" and calls[first + 2] == ("cache", "mps")
    # Each profile runs on the tile its memory allows.
    assert tiles == [256, 128]


def test_sweep_uses_work_directory_and_removes_stale_killed_sweep_folders_only_inside_it(
    two_profiles, monkeypatch, tmp_path
):
    import time

    import psutil

    work_dir = tmp_path / "app" / "work"
    work_dir.mkdir(parents=True)
    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()

    old = psutil.Process().create_time() - 60.0
    future = time.time() + 60.0

    stale = work_dir / "localsr-sweep-killed"
    stale.mkdir()
    (stale / "nafnet_570a4296.safetensors").write_bytes(b"leftover")
    os.utime(stale, (old, old))

    newer = work_dir / "localsr-sweep-newer"
    newer.mkdir()
    (newer / "active.safetensors").write_bytes(b"active")
    os.utime(newer, (future, future))

    unrelated = work_dir / "keep-other-dir"
    unrelated.mkdir()
    (unrelated / "keep.bin").write_bytes(b"keep")
    os.utime(unrelated, (old, old))

    outside_stale = outside_dir / "localsr-sweep-outside"
    outside_stale.mkdir()
    (outside_stale / "outside.safetensors").write_bytes(b"outside")
    os.utime(outside_stale, (old, old))

    link_target = outside_dir / "linked-target"
    link_target.mkdir()
    (link_target / "precious.png").write_bytes(b"precious")
    link = work_dir / "localsr-sweep-link"
    link.symlink_to(link_target, target_is_directory=True)
    if os.utime in os.supports_follow_symlinks:
        os.utime(link, (old, old), follow_symlinks=False)

    clock = Clock()
    seen_paths: list[Path] = []
    engine = SimpleNamespace(neural_engine_enabled=False, release_model=lambda path: None)

    def fake_probe(item, job_id, *, resolve, **kwargs):
        seen_paths.append(Path(resolve(item)))
        return speed_probe._row(item, job_id, speed_probe.OK, seconds=0.5, samples=4)

    monkeypatch.setattr(speed_probe, "probe_item", fake_probe)
    benchmark_sweep.run_sweep(
        context(clock, engine),
        score_rows(),
        [CPU, MPS],
        work_directory=work_dir,
    )

    assert seen_paths and all(p.is_relative_to(work_dir) for p in seen_paths)
    assert not stale.exists()
    assert newer.exists()
    assert unrelated.exists()
    assert outside_stale.exists()
    assert (link_target / "precious.png").exists()


def test_sweep_defaults_to_app_work_directory_not_os_temp(two_profiles, monkeypatch, tmp_path):
    app_work = tmp_path / "portable" / "work"
    monkeypatch.setenv("LOCALSR_WORK_DIR", str(app_work))

    clock = Clock()
    seen_paths: list[Path] = []
    engine = SimpleNamespace(neural_engine_enabled=False, release_model=lambda path: None)

    def fake_probe(item, job_id, *, resolve, **kwargs):
        seen_paths.append(Path(resolve(item)))
        return speed_probe._row(item, job_id, speed_probe.OK, seconds=0.5, samples=4)

    monkeypatch.setattr(speed_probe, "probe_item", fake_probe)
    benchmark_sweep.run_sweep(context(clock, engine), score_rows(), [CPU, MPS])

    assert seen_paths and all(p.is_relative_to(app_work) for p in seen_paths)


def test_sweep_tolerates_permission_error_unlinking_weights_file(
    two_profiles, monkeypatch, tmp_path
):
    clock = Clock()
    engine = SimpleNamespace(neural_engine_enabled=False, release_model=lambda path: None)
    real_unlink = Path.unlink
    denied_attempts = []

    def flaky_unlink(self, missing_ok=False):
        if self.suffix == ".safetensors":
            denied_attempts.append(self.name)
            raise PermissionError(13, "file still mapped", str(self))
        return real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", flaky_unlink)
    monkeypatch.setattr(
        speed_probe,
        "probe_item",
        lambda item, job_id, **kwargs: speed_probe._row(
            item, job_id, speed_probe.OK, seconds=0.5, samples=4
        ),
    )

    result = benchmark_sweep.run_sweep(
        context(clock, engine),
        score_rows(),
        [CPU, MPS],
        work_directory=tmp_path,
    )
    assert [r["model_id"] for r in result["model_speeds"]] == ["arch-span_a", "arch-hat_b"]
    assert denied_attempts
