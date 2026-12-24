"""The optional `timing` sample on `stage_completed`, for the host's per-model speed table."""

import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from test_speed_progress import (
    BACKEND,
    MEGAPIXELS,
    REAL_SECONDS,
    STAGES,
    TILES,
    Job,
    table_at,
)

from localsr.core.pipeline import ImagePipeline, PipelineStage
from localsr.protocol.messages import StageCompleted
from localsr.worker.job_progress import ImageJobProgress


def completed(job: Job) -> list[dict]:
    return [
        json.loads(message.to_json())["data"]
        for message in job.messages
        if isinstance(message, StageCompleted)
    ]


def test_two_stages_give_two_timings_that_match_their_work_units(tmp_path):
    job = Job(table_at(tmp_path))
    job.stage(0, STAGES[0])
    job.stage(3, STAGES[3])
    first, last = completed(job)
    assert first["timing"]["unit"] == last["timing"]["unit"] == "out_mp"
    # A stage of three tiles or more leaves its first tile (warm-up) out of the sample, seconds
    # and units alike: the sample is the work units less that tile's share.
    for timing, index in ((first["timing"], 0), (last["timing"], 3)):
        measured = (TILES[index] - 1) / TILES[index]
        assert timing["units"] == pytest.approx(job.progress.work_units[index] * measured)
        assert timing["seconds"] == pytest.approx(REAL_SECONDS[index] * measured)
    assert first["timing"]["units"] == pytest.approx(MEGAPIXELS[0] * 5 / 6)
    assert first["timing"]["backend"] == "mps+coreml".split(":")[0]
    assert first["timing"]["precision"] == BACKEND[1]


def test_a_fixed_size_stage_is_one_run(tmp_path):
    job = Job(table_at(tmp_path))
    job.stage(1, STAGES[1])
    (timing,) = (item["timing"] for item in completed(job))
    assert timing["unit"] == "run" and timing["units"] == 1.0
    assert timing["seconds"] == pytest.approx(REAL_SECONDS[1])


def test_a_cut_short_stage_gives_no_timing(tmp_path):
    job = Job(table_at(tmp_path))
    job.stage(0, STAGES[0], reset_at=2)  # tiles started over at a smaller size
    for item in completed(job):
        assert "timing" not in item


def test_a_stage_finished_without_being_measured_gives_no_timing(tmp_path):
    job = Job(table_at(tmp_path))
    job.progress.start(0, STAGES[0])
    job.progress.complete(0, STAGES[0])
    (item,) = completed(job)
    assert "timing" not in item


def test_json_without_timing_is_what_old_hosts_got():
    message = StageCompleted(job_id="j", stage_index=0, stage_count=2, stage_kind="restore")
    assert message.to_json() == (
        '{"type": "stage_completed", "data": {"job_id": "j", "stage_index": 0, '
        '"stage_count": 2, "stage_kind": "restore", "step": "", "fix": ""}}'
    )


def test_a_batch_photo_leaves_its_speed_to_the_batch(tmp_path):
    job = Job(table_at(tmp_path))
    job.progress.rate = SimpleNamespace(seconds_per_unit=lambda: None)
    job.stage(0, STAGES[0])
    assert all("timing" not in item for item in completed(job))


def test_a_batch_photo_reports_its_pixels_at_the_batch_speed(tmp_path):
    # A2-06: Quick runs most photos as one batch. Its photos must be measured too, or the
    # time of the next Quick photo is borrowed from another model.
    job = Job(table_at(tmp_path))
    job.progress.rate = SimpleNamespace(seconds_per_unit=lambda: 2e-6)
    job.stage(0, STAGES[0])
    (item,) = completed(job)
    timing = item["timing"]
    assert timing["unit"] == "out_mp"
    assert timing["units"] == pytest.approx(MEGAPIXELS[0])
    assert timing["seconds"] == pytest.approx(2e-6 * MEGAPIXELS[0] * 1e6)
    assert timing["backend"] == BACKEND[0] and timing["precision"] == BACKEND[1]


def _run(stage, *, loaded_at_start: bool, tile_core=256, halo=16, fallback_at=None):
    now = [100.0]
    messages: list = []
    state = {"loaded": loaded_at_start, "fallback": False}

    def backend(_stage):
        if state["fallback"]:
            return ("cpu", "fp32")
        return BACKEND if state["loaded"] else None

    progress = ImageJobProgress(
        "job",
        ImagePipeline((stage,), 0),
        "mps",
        messages.append,
        Mock(),
        clock=lambda: now[0],
        backend=backend,
    )
    progress.configure_work(512, 256, 1)
    progress.start(0, stage)
    now[0] += 2.0  # loading
    state["loaded"] = True
    for number in range(2):
        tile = SimpleNamespace(
            out_x=number * tile_core,
            out_y=0,
            out_w=tile_core,
            out_h=tile_core,
            core_w=tile_core,
            core_h=tile_core,
            halo_w=tile_core + 2 * halo,
            halo_h=tile_core + 2 * halo,
        )
        progress.tile("started", tile, None, number, 2, 512, 256, tile_core)
        now[0] += 1.0
        if number == fallback_at:
            state["fallback"] = True
        progress.tile("completed", tile, None, number + 1, 2, 512, 256, tile_core)
    progress.complete(0, stage)
    return [json.loads(m.to_json())["data"] for m in messages if isinstance(m, StageCompleted)]


def test_timing_names_the_tile_the_halo_and_whether_the_model_was_loaded_for_it():
    stage = PipelineStage("upscale", "span_photo_x4", "/m/up.pth", role="primary")
    (cold,) = _run(stage, loaded_at_start=False)
    assert cold["timing"]["cold"] is True
    assert cold["timing"]["tile"] == 256 and cold["timing"]["halo"] == 16
    (warm,) = _run(stage, loaded_at_start=True)
    assert warm["timing"]["cold"] is False
    # The model's load never counts as the stage's work.
    assert warm["timing"]["seconds"] == pytest.approx(1.0, abs=1.01)


def test_automatic_cpu_fallback_corrects_the_first_tile_backend_and_omits_mixed_timings():
    stage = PipelineStage("upscale", "span_photo_x4", "/m/up.pth", role="primary")
    (first,) = _run(stage, loaded_at_start=False, fallback_at=0)
    assert first["timing"]["backend"] == "cpu"
    (mixed,) = _run(stage, loaded_at_start=False, fallback_at=1)
    assert "timing" not in mixed
