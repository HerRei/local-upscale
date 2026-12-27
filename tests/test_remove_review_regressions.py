"""Regression cases for painted object removal."""

import numpy as np
import pytest

from localsr.core import exemplar_fill as exemplar
from localsr.core import remove_objects as removal


def constant(value, calls=None):
    def fill(window, hole, seed):
        if calls is not None:
            calls.append(seed)
        out = window.copy()
        out[hole] = value
        return out

    return fill


def test_classic_recovers_when_coarse_level_has_no_sources(monkeypatch):
    monkeypatch.setattr(exemplar, "FINEST_ROUNDS", 0)
    image = np.full((128, 128, 3), 0.5, np.float32)
    hole = np.ones((128, 128), bool)
    hole[:, :8] = False
    result = exemplar.exemplar_fill(image, hole)
    assert result.shape == image.shape
    assert np.isfinite(result).all()


def test_classic_rejects_fully_masked_window():
    with pytest.raises(ValueError, match="known|unmasked"):
        exemplar.exemplar_fill(np.ones((16, 16, 3), np.float32), np.ones((16, 16), bool))


def test_auto_keeps_each_objects_assigned_method():
    image = np.zeros((260, 300, 3), np.float32)
    mask = np.zeros(image.shape[:2], bool)
    mask[40:140, 50:60] = True
    mask[70:150, 115:195] = True
    classic, gan = [], []
    result = removal.remove_objects(
        image,
        mask,
        method="auto",
        fills={"classic": constant(0.25, classic), "gan": constant(0.75, gan)},
    )
    assert classic == [0] and gan == [0]
    assert result.method == "classic+gan"
    np.testing.assert_allclose(result.picture[100, 150], 0.75, atol=1e-5)


def test_thin_cells_do_not_double_blend_the_feather():
    image = np.zeros((80, 1000, 3), np.float32)
    mask = np.zeros(image.shape[:2], bool)
    mask[40, 100:900] = True
    result = removal.remove_objects(image, mask, method="gan", fills={"gan": constant(0.5)})
    assert np.ptp(result.picture[38, 300:700, 0]) < 1e-6


def test_large_tone_ring_survives_downsampling():
    image = np.full((2048, 2048, 3), 0.5, np.float32)
    fill = np.full_like(image, 0.4)
    hole = np.zeros(image.shape[:2], bool)
    hole[512:1536, 512:1536] = True
    result = removal.match_tone(fill, image, hole)
    np.testing.assert_allclose(result[1024, 1024], 0.5, atol=0.005)


def test_feather_does_not_extend_beyond_band():
    hole = np.zeros((21, 21), bool)
    hole[10, 10] = True
    assert removal.feather_weight(hole, 3)[10, 14] == 0


def test_auto_variants_use_replayable_classic_seed():
    image = np.zeros((600, 600, 3), np.float32)
    mask = np.zeros(image.shape[:2], bool)
    mask[20:120, 20:30] = True
    mask[300:400, 300:400] = True
    classic = []
    fills = {"classic": constant(0.2, classic), "generative": constant(0.5)}
    removal.remove_objects(image, mask, method="auto", fills=fills, seed=40, variations=2)
    assert classic == [40, 41]


def test_auto_reported_variation_seed_replays_the_picture():
    image = np.zeros((600, 600, 3), np.float32)
    mask = np.zeros(image.shape[:2], bool)
    mask[20:120, 20:30] = True
    mask[300:400, 300:400] = True

    def seeded(window, hole, seed):
        out = window.copy()
        out[hole] = seed / 100
        return out

    fills = {"classic": seeded, "generative": seeded}
    result = removal.remove_objects(image, mask, method="auto", fills=fills, seed=40, variations=2)
    replay = removal.remove_objects(image, mask, method="auto", fills=fills, seed=41)
    assert result.variations[0][0] == 41
    np.testing.assert_array_equal(result.variations[0][1], replay.picture)


def test_variation_seed_must_be_replayable():
    with pytest.raises(ValueError, match="seed"):
        removal.remove_objects(
            np.zeros((20, 20, 3), np.float32),
            np.eye(20, dtype=bool),
            method="generative",
            fills={"generative": constant(0.5)},
            seed=2_147_483_647,
            variations=2,
        )


def test_stage_rejects_unreplayable_variation_seed():
    from localsr.core.steps import STEPS_BY_ID, validate_step_params

    with pytest.raises(ValueError, match="seed"):
        validate_step_params(
            STEPS_BY_ID["remove"], {"remove_seed": 2_147_483_647, "remove_variations": 2}
        )


def test_generative_feature_requires_runtime_mask_flag(tmp_path, monkeypatch):
    import subprocess

    from localsr.core import dereflect, image_edit, remove_generative

    runtime = tmp_path / "sd-cli"
    runtime.touch()
    monkeypatch.setattr(dereflect, "bundled_runtime", lambda: runtime)
    monkeypatch.setattr(remove_generative, "bundles", lambda: [object()])
    monkeypatch.setattr(remove_generative, "runs_on_unified_memory", lambda: True)
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda *_: subprocess.CompletedProcess(
            [], 0, stdout=" ".join(image_edit.REQUIRED_FLAGS), stderr=""
        ),
    )
    assert not remove_generative.feature_available()


def test_classic_checks_cancellation_during_initial_batches(monkeypatch):
    original = exemplar._patch_vectors
    calls = 0
    checked = False

    def vectors(*args):
        nonlocal calls
        calls += 1
        if calls > 3 and not checked:
            raise AssertionError("initial batches ran without a cancellation check")
        return original(*args)

    def cancel():
        nonlocal checked
        checked = True
        raise InterruptedError("cancelled")

    monkeypatch.setattr(exemplar, "_patch_vectors", vectors)
    image = np.zeros((40, 40, 3), np.float32)
    hole = np.zeros((40, 40), bool)
    hole[10:30, 10:30] = True
    with pytest.raises(InterruptedError):
        exemplar.exemplar_fill(image, hole, check_cancelled=cancel)


def test_open_fill_requires_runtime_mask_flag(tmp_path, monkeypatch):
    import subprocess
    import threading

    from localsr.core import dereflect, image_edit, remove_generative

    runtime = tmp_path / "sd-cli"
    runtime.touch()
    monkeypatch.setattr(dereflect, "bundled_runtime", lambda: runtime)
    monkeypatch.setattr(
        image_edit,
        "probe_runtime",
        lambda *_: subprocess.CompletedProcess(
            [], 0, stdout=" ".join(image_edit.REQUIRED_FLAGS), stderr=""
        ),
    )
    monkeypatch.setattr(remove_generative, "bundle_entry", lambda _: {})
    monkeypatch.setattr(remove_generative, "plan_fill", lambda *_: None)
    monkeypatch.setattr(image_edit, "verify_bundle", lambda *_: {})
    monkeypatch.setattr(image_edit, "resolve_edit_gpu", lambda *_: "0")
    monkeypatch.setattr(dereflect, "runtime_backend", lambda *_: "vulkan")
    with pytest.raises(ValueError, match="mask"):
        remove_generative.open_fill(
            "test", tmp_path, "cuda", threading.Event(), tmp_path, sampler=lambda _: object()
        )


def test_generative_window_has_a_deadline(tmp_path, monkeypatch):
    import io
    import threading

    from localsr.core import image_edit
    from localsr.core.edit_memory import EditMemory, EditPlan

    class Process:
        stdin = io.BytesIO()
        stdout = io.BytesIO()
        returncode = None

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            self.returncode = 0
            return 0

    process = Process()
    monkeypatch.setattr(image_edit.subprocess, "Popen", lambda *a, **k: process)
    monkeypatch.setattr(image_edit, "track", lambda p: p)
    with pytest.raises(TimeoutError, match="timed out"):
        image_edit.run_guarded(
            [],
            EditPlan(0, 0, 0, 512, 0),
            EditMemory(1, 1),
            tmp_path,
            threading.Event(),
            on_line=lambda _: None,
            on_wait=lambda: None,
            deadline_seconds=0.01,
        )
    assert process.stdin.closed


def test_generative_rechecks_selected_gpu_before_each_window(tmp_path, monkeypatch):
    import threading

    from localsr.core import image_edit, remove_generative
    from localsr.core.edit_memory import GIB, EditMemory, EditPlan

    memory = EditMemory(16 * GIB, 12 * GIB, gpu_total=12 * GIB, gpu_free=11 * GIB)
    low = EditMemory(16 * GIB, 12 * GIB, gpu_total=12 * GIB, gpu_free=2 * GIB)
    bundle = {
        "model_id": "test",
        "name": "Test",
        "family": "sd15-inpaint",
        "min_vram_gb": 8,
        "files": [],
    }
    monkeypatch.setattr(image_edit, "run_guarded", lambda *args, **kwargs: None)
    monkeypatch.setattr(remove_generative, "build_command", lambda *args: [])
    monkeypatch.setattr(
        remove_generative, "read_output", lambda *_: np.zeros((64, 64, 3), np.float32)
    )
    fill = remove_generative.GenerativeFill(
        tmp_path / "runtime",
        remove_generative.Bundle(bundle, {}),
        EditPlan(0, 0, 0, 512, 0),
        memory,
        "0",
        tmp_path,
        threading.Event(),
    )
    fill.sampler = lambda _: low
    fill.device = "cuda:0"
    with pytest.raises(MemoryError, match="free graphics memory"):
        fill(np.zeros((64, 64, 3), np.float32), np.ones((64, 64), bool), 0)


def _stalled_window(tmp_path, monkeypatch, **options):
    """Runs a real guard around a program that stays alive and does nothing; returns what
    ``run_guarded`` raised, the pid of the program, and the monotonic times of the call, of the
    program's "ready" line (None if it never came) and of the return."""
    import sys
    import threading
    import time
    from pathlib import Path

    from localsr.core import image_edit
    from localsr.core.edit_memory import EditMemory, EditPlan, read_host_memory

    source = str(Path(image_edit.__file__).resolve().parents[2])
    monkeypatch.setenv("PYTHONPATH", source)
    pid_file = tmp_path / "stalled.pid"
    program = (
        f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); "
        "print('stalled-ready', flush=True); time.sleep(120)"
    )
    cancel = threading.Event()
    # Only a safety net so a broken deadline cannot hang the suite; a loaded machine must
    # never reach it before the deadline.
    timer = threading.Timer(options.pop("cancel_after", 90.0), cancel.set)
    timer.start()
    times = {"call": time.monotonic(), "ready": None}

    def on_line(line):
        if "stalled-ready" in line and times["ready"] is None:
            times["ready"] = time.monotonic()

    error = None
    unified = sys.platform == "darwin"
    try:
        image_edit.run_guarded(
            [sys.executable, "-c", program],
            EditPlan(0, 0, 0, 512, 1 << 40),
            # The swap already in use when the edit starts, as the engine passes it: the guard
            # stops on swap that grows during the edit, not on what the machine swapped before.
            EditMemory(
                1 << 34,
                1 << 33,
                swap_used=read_host_memory(unified).swap_used,
                unified=unified,
            ),
            tmp_path,
            cancel,
            on_line=on_line,
            on_wait=lambda: None,
            **options,
        )
    except BaseException as caught:  # noqa: BLE001 - the test inspects what was raised
        error = caught
    times["returned"] = time.monotonic()
    timer.cancel()
    timer.join()
    pid = int(pid_file.read_text()) if pid_file.exists() else 0
    return error, pid, times


def _alive(pid):
    """Whether a process with this pid still runs. ``os.kill(pid, 0)`` is no probe on Windows
    (any signal but CTRL_C/CTRL_BREAK ends the process there and a dead pid is a WinError 87),
    so ask psutil, which the engine itself uses to stop process trees."""
    import psutil

    if not pid or not psutil.pid_exists(pid):
        return False
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def test_a_stalled_window_is_stopped_with_its_process_tree_at_the_deadline(tmp_path, monkeypatch):
    import os
    import time

    deadline = (
        12.0 if os.name == "nt" else 6.0
    )  # long enough that a loaded machine has started the program before it
    error, pid, times = _stalled_window(tmp_path, monkeypatch, deadline_seconds=deadline)
    try:
        assert isinstance(error, TimeoutError), repr(error)
        assert times["ready"] is not None, "the program never started before the deadline"
        assert times["ready"] - times["call"] < deadline, "the program started after the deadline"
        # Not before the deadline, and promptly after it: the stop itself gets a generous
        # margin, measured from the deadline rather than from the start of the test.
        elapsed = times["returned"] - times["call"]
        assert deadline <= elapsed < deadline + 20, f"stopped after {elapsed:.1f} s"
        stop_by = time.monotonic() + 10
        while pid and _alive(pid) and time.monotonic() < stop_by:
            time.sleep(0.1)
        assert pid and not _alive(pid), "the stalled program was left running"
    finally:
        if pid and _alive(pid):
            import psutil

            psutil.Process(pid).kill()


def test_the_shipped_catalog_has_no_fill_bundle_so_the_generative_fill_is_not_offered():
    from localsr.core import remove_generative
    from localsr.worker.server import _engine_features

    assert remove_generative.bundles() == []
    assert not remove_generative.feature_available()
    assert "image_remove_objects_generative" not in _engine_features([])
